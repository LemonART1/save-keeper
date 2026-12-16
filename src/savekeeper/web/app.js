import { api, confirmDialog, createI18n, el, toast } from "./ui.js";
import { STRINGS } from "./strings.js";

let i18n;
let data = { games: [], selected: null, backups: [], settings: { store_dir: "", keep_copies: 30 }, watching: false };
let selectedGameId = null;
let view = "game";
let activeJob = false;
let settingsDraft = null;

const t = (key, vars = {}) => i18n.t(key, vars);
const locale = () => (i18n.lang === "ru" ? "ru-RU" : "en-US");

function errorText(code) {
  const raw = String(code ?? "");
  const key = `err_${raw}`;
  if (STRINGS[i18n.lang]?.[key] || STRINGS.en?.[key]) return t(key);
  return raw ? `${t("error_generic")}: ${raw}` : t("error_generic");
}

async function call(name, body = {}) {
  try {
    return await api(name, body);
  } catch (error) {
    throw new Error(errorText(error.message));
  }
}

function formatBytes(bytes) {
  const value = Number(bytes || 0);
  const units = ["B", "KB", "MB", "GB", "TB"];
  let number = value;
  let unit = 0;
  while (number >= 1024 && unit < units.length - 1) {
    number /= 1024;
    unit += 1;
  }
  const formatted = new Intl.NumberFormat(locale(), { maximumFractionDigits: number >= 100 || unit === 0 ? 0 : 1 }).format(number);
  return `${formatted} ${units[unit]}`;
}

function formatDateTime(value) {
  if (!value) return "";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? String(value) : new Intl.DateTimeFormat(locale(), { dateStyle: "medium", timeStyle: "short" }).format(date);
}

function formatDay(value) {
  if (!value) return "-";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? String(value) : new Intl.DateTimeFormat(locale(), { dateStyle: "full" }).format(date);
}

function formatTime(value) {
  if (!value) return "";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "" : new Intl.DateTimeFormat(locale(), { hour: "2-digit", minute: "2-digit" }).format(date);
}

function displayPath(path) {
  return String(path ?? "").replaceAll("/", "\\");
}

function promoBox() {
  return el("div", { class: "promo" },
    el("small", {}, t("promo_more")),
    el("a", { href: "https://modvault.space", target: "_blank", rel: "noopener" },
      el("b", {}, "ModVault"),
      el("span", {}, t("promo_modvault"))),
    el("a", { href: "https://vault3d.app", target: "_blank", rel: "noopener" },
      el("b", {}, "Vault 3D"),
      el("span", {}, t("promo_vault3d"))));
}

function sidebar() {
  const list = el("div", { class: "side-list" });
  for (const game of data.games) {
    const selected = view === "game" && String(game.id) === String(selectedGameId ?? data.selected?.id);
    const badgeText = game.latest_backup_at ? String(game.backup_count ?? 0) : t("never");
    list.append(el("button", {
      class: selected ? "nav on" : "nav",
      onclick: async () => {
        selectedGameId = String(game.id);
        view = "game";
        await reload();
      },
    }, el("span", {}, game.name), el("span", { class: game.latest_backup_at ? "badge ok" : "badge" }, badgeText)));
  }
  return el("aside", { class: "side" },
    el("div", { class: "brand" }, el("i", {}, "S"), el("span", {}, "save-keeper")),
    el("div", { class: "side-title" }, t("games")),
    list,
    el("button", { class: "btn side-add", onclick: addGameDialog }, t("add_game")),
    el("button", { class: view === "settings" ? "btn side-settings primary" : "btn ghost side-settings", onclick: () => { view = "settings"; render(); } }, t("settings")),
    i18n.switcher(() => render()),
    promoBox());
}

async function reload() {
  try {
    const body = view === "game" ? { game_id: selectedGameId } : {};
    data = await call("state", body);
    if (data.selected?.id && view === "game") selectedGameId = String(data.selected.id);
    if (!settingsDraft) settingsDraft = { ...data.settings };
    render();
  } catch (error) {
    toast(error.message, true);
    render();
  }
}

function showProgressOverlay(titleKey) {
  const bar = el("i", { style: "width:5%" });
  const text = el("div", { class: "progress-path" }, "");
  const overlay = el("div", { class: "overlay" },
    el("div", { class: "dialog progress-box", role: "dialog", "aria-modal": "true" },
      el("h2", {}, t(titleKey)),
      el("div", { class: "progress" }, bar),
      text));
  document.body.append(overlay);
  return {
    overlay,
    update(job) {
      const percent = job.total > 0 ? Math.round((job.current / job.total) * 100) : 0;
      bar.classList.toggle("indeterminate", !(job.total > 0));
      if (job.total > 0) bar.style.width = `${Math.max(3, percent)}%`;
      text.textContent = job.path ? `${job.current} / ${job.total} · ${displayPath(job.path)}` : `${job.current}`;
    },
    close() { overlay.remove(); },
  };
}

async function pollJob(job, titleKey) {
  activeJob = true;
  const progress = showProgressOverlay(titleKey);
  try {
    let current = job;
    for (;;) {
      progress.update(current);
      if (current.phase === "done" || current.phase === "error") return current;
      await new Promise((resolve) => setTimeout(resolve, 350));
      current = await call("job_status", { job_id: current.id });
    }
  } finally {
    progress.close();
    activeJob = false;
  }
}

function textDialog({ title, text, placeholder = "", initial = "", okLabel }) {
  return new Promise((resolve) => {
    const input = el("input", { type: "text", placeholder, value: initial });
    const overlay = el("div", { class: "overlay" },
      el("div", { class: "dialog", role: "dialog", "aria-modal": "true" },
        el("h2", {}, title),
        text ? el("p", {}, text) : null,
        el("div", { class: "field" }, el("span", {}, placeholder || title), input),
        el("div", { class: "row" },
          el("button", { class: "btn ghost", onclick: () => { overlay.remove(); resolve(null); } }, t("cancel")),
          el("button", { class: "btn primary", onclick: () => { const value = input.value; overlay.remove(); resolve(value); } }, okLabel))));
    document.body.append(overlay);
    setTimeout(() => input.focus(), 30);
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        const value = input.value;
        overlay.remove();
        resolve(value);
      }
    });
  });
}

async function addGameDialog() {
  const nameInput = el("input", { type: "text", placeholder: t("game_name") });
  const folderInput = el("input", { type: "text", readonly: "", placeholder: t("saves_folder") });
  const searchInput = el("input", { type: "search", placeholder: t("search_suggestions") });
  const listBox = el("div", { class: "suggest-list" }, el("p", { class: "span-muted" }, t("suggestions_hint")));

  async function loadSuggestions(query = "") {
    listBox.replaceChildren(el("p", { class: "span-muted" }, "…"));
    try {
      const result = await call("suggestions", { query });
      const items = result.suggestions ?? [];
      if (!items.length) {
        listBox.replaceChildren(el("p", { class: "span-muted" }, t("no_suggestions")));
        return;
      }
      listBox.replaceChildren(...items.map((item) => el("button", {
        type: "button",
        class: "suggest-item",
        onclick: () => {
          folderInput.value = item.path;
          if (!nameInput.value.trim()) nameInput.value = item.name;
        },
      }, el("b", {}, item.name), el("small", {}, `${t(`root_${item.root}`) || item.root} · ${displayPath(item.path)}`))));
    } catch (error) {
      listBox.replaceChildren(el("p", { class: "span-muted" }, error.message));
    }
  }
  searchInput.addEventListener("input", () => loadSuggestions(searchInput.value));

  let overlay;
  const close = () => overlay.remove();
  overlay = el("div", { class: "overlay" },
    el("div", { class: "dialog wide", role: "dialog", "aria-modal": "true" },
      el("h2", {}, t("add_game_title")),
      el("div", { class: "field" }, el("span", {}, t("game_name")), nameInput),
      el("div", { class: "field" }, el("span", {}, t("saves_folder")),
        el("div", { class: "row" }, folderInput,
          el("button", {
            class: "btn ghost",
            onclick: async () => {
              try {
                const result = await call("pick_game_folder", { title: t("saves_folder") });
                if (result.path) {
                  folderInput.value = result.path;
                  if (!nameInput.value.trim()) {
                    const parts = result.path.replaceAll("\\", "/").split("/").filter(Boolean);
                    nameInput.value = parts[parts.length - 1] || result.path;
                  }
                }
              } catch (error) {
                toast(error.message, true);
              }
            },
          }, t("browse")))),
      el("h3", {}, t("suggestions")),
      el("p", { class: "span-muted" }, t("suggestions_hint")),
      searchInput,
      listBox,
      el("div", { class: "row", style: "margin-top:14px" },
        el("button", { class: "btn ghost", onclick: close }, t("cancel")),
        el("button", {
          class: "btn primary",
          onclick: async () => {
            try {
              const result = await call("add_game", { name: nameInput.value.trim(), path: folderInput.value.trim() });
              close();
              view = "game";
              selectedGameId = String(result.game.id);
              await reload();
            } catch (error) {
              toast(error.message, true);
            }
          },
        }, t("add_game")))));
  document.body.append(overlay);
  loadSuggestions("");
  setTimeout(() => nameInput.focus(), 30);
}

async function makeCopyFlow(gameId) {
  const label = await textDialog({
    title: t("make_copy_title"),
    text: t("make_copy_text"),
    placeholder: t("label_placeholder"),
    okLabel: t("create_copy"),
  });
  if (label === null) return;
  try {
    const job = await pollJob(await call("backup_now", { game_id: gameId, label }), "progress_backup");
    if (job.phase === "done") {
      toast(job.result?.created ? t("backup_done_created") : t("backup_done_unchanged"));
    } else {
      toast(errorText(job.error), true);
    }
    await reload();
  } catch (error) {
    toast(error.message, true);
    await reload();
  }
}

async function restoreFlow(backup) {
  const ok = await confirmDialog(
    t("restore_confirm_title"),
    t("restore_confirm_text", { label: t("pre_restore_label") }),
    t("restore_this"),
    t("cancel"),
  );
  if (!ok) return;
  try {
    const job = await pollJob(await call("restore_backup", {
      game_id: data.selected.id,
      backup_id: backup.backup_id,
      safety_label: t("pre_restore_label"),
    }), "progress_restore");
    if (job.phase === "done") {
      const result = job.result || {};
      toast(t("restore_done", { restored: result.restored ?? 0, removed: result.removed_count ?? 0, errors: (result.errors ?? []).length }));
    } else {
      toast(errorText(job.error), true);
    }
    await reload();
  } catch (error) {
    toast(error.message, true);
    await reload();
  }
}

async function toggleStar(backup) {
  try {
    await call("set_starred", { game_id: data.selected.id, backup_id: backup.backup_id, starred: !backup.starred });
    await reload();
  } catch (error) {
    toast(error.message, true);
  }
}

async function editLabel(backup) {
  const label = await textDialog({
    title: t("label_dialog_title"),
    placeholder: t("label_placeholder"),
    initial: backup.label || "",
    okLabel: t("save_label"),
  });
  if (label === null) return;
  try {
    await call("set_label", { game_id: data.selected.id, backup_id: backup.backup_id, label });
    await reload();
  } catch (error) {
    toast(error.message, true);
  }
}

function backupRow(backup) {
  const labelText = backup.label?.trim() ? backup.label : t(`trigger_${backup.trigger}`) || backup.trigger || "";
  const changes = backup.changes ?? {};
  const changeText = `${t("changes_summary", { total: changes.total ?? 0 })} · +${changes.added ?? 0} · ~${changes.changed ?? 0} · -${changes.removed ?? 0}`;
  return el("div", { class: backup.starred ? "backup-row is-starred" : "backup-row" },
    el("button", {
      class: "star-btn",
      "aria-pressed": backup.starred ? "true" : "false",
      "aria-label": backup.starred ? t("starred") : t("star"),
      onclick: () => toggleStar(backup),
    }, backup.starred ? "★" : "☆"),
    el("div", { class: "backup-main" },
      el("div", {}, el("span", { class: "backup-time" }, formatTime(backup.created_at)), labelText ? ` · ${labelText}` : ""),
      el("div", { class: "backup-meta" }, `${formatBytes(backup.zip_size ?? backup.total_size ?? 0)} · ${changeText}`)),
    el("button", { class: "btn ghost", onclick: () => editLabel(backup) }, t("edit_label")),
    el("button", { class: "btn primary", disabled: activeJob ? "" : null, onclick: () => restoreFlow(backup) }, t("restore_this")));
}

function feed() {
  const backups = data.backups ?? [];
  if (!backups.length) {
    return el("div", { class: "empty" },
      el("b", {}, t("no_backups_title")),
      el("p", {}, t("no_backups_text")),
      el("button", { class: "btn primary", onclick: () => makeCopyFlow(data.selected.id), disabled: activeJob ? "" : null }, t("make_copy_now")));
  }
  const groups = new Map();
  for (const backup of backups) {
    const day = formatDay(backup.created_at);
    if (!groups.has(day)) groups.set(day, []);
    groups.get(day).push(backup);
  }
  return el("section", { class: "card" }, [...groups.entries()].flatMap(([day, items]) => [
    el("h3", { class: "day-title" }, day),
    ...items.map(backupRow),
  ]));
}

function gameMain() {
  const game = data.selected;
  const backups = data.backups ?? [];
  const latest = backups[0];
  const totalSize = backups.reduce((sum, item) => sum + Number(item.zip_size ?? item.total_size ?? 0), 0);
  return el("main", { class: "main" },
    el("header", { class: "head" },
      el("div", {},
        el("h1", {}, game.name),
        el("p", {}, `${displayPath(game.path)}${data.watching ? ` · ${t("watching")}` : ""}`)),
      el("div", { class: "row" },
        el("button", {
          class: "btn ghost",
          onclick: async () => {
            try { await call("open_folder", { path: game.path }); } catch (error) { toast(error.message, true); }
          },
        }, t("open_folder")))),
    el("div", { class: "content" },
      el("div", { class: "stats" },
        el("div", { class: "stat" }, el("b", {}, String(backups.length)), el("span", {}, t("stat_copies"))),
        el("div", { class: "stat" }, el("b", {}, formatBytes(totalSize)), el("span", {}, t("stat_total_size"))),
        el("div", { class: "stat" }, el("b", {}, latest ? formatDateTime(latest.created_at) : t("never")), el("span", {}, t("stat_last_backup"))),
        el("div", { class: "stat" }, el("b", {}, String(latest?.file_count ?? 0)), el("span", {}, t("stat_files")))),
      feed()),
    el("footer", { class: "foot" },
      el("span", {}, data.watching ? t("watching") : ""),
      el("button", { class: "btn primary big", onclick: () => makeCopyFlow(game.id), disabled: activeJob ? "" : null }, t("make_copy_now"))));
}

function settingsMain() {
  if (!settingsDraft) settingsDraft = { ...data.settings };
  const storeInput = el("input", { type: "text", readonly: "", value: settingsDraft.store_dir || "" });
  const keepInput = el("input", { type: "number", min: "1", max: "500", value: String(settingsDraft.keep_copies ?? 30) });
  return el("main", { class: "main" },
    el("header", { class: "head" },
      el("div", {}, el("h1", {}, t("settings_title")), el("p", { class: "path-line" }, displayPath(settingsDraft.store_dir || data.settings.store_dir)))),
    el("div", { class: "content" },
      el("section", { class: "card" },
        el("div", { class: "settings-grid" },
          el("div", { class: "field" }, el("span", {}, t("store_folder")),
            el("div", { class: "row" }, storeInput,
              el("button", {
                class: "btn ghost",
                onclick: async () => {
                  try {
                    const result = await call("pick_store_folder", { title: t("store_folder") });
                    if (result.path) {
                      storeInput.value = result.path;
                      settingsDraft.store_dir = result.path;
                    }
                  } catch (error) { toast(error.message, true); }
                },
              }, t("change_folder")))),
          el("div", { class: "field" }, el("span", {}, t("keep_copies")), keepInput)),
        el("p", { class: "span-muted" }, t("keep_copies_hint")),
        el("p", { class: "span-muted" }, t("settings_note")),
        el("div", { class: "row", style: "justify-content:flex-end" },
          el("button", {
            class: "btn primary",
            onclick: async () => {
              try {
                const keep = Number(keepInput.value);
                const result = await call("save_settings", { store_dir: storeInput.value.trim() || null, keep_copies: keep, game_id: selectedGameId });
                data = result.state;
                settingsDraft = { ...result.settings };
                toast(t("settings_saved"));
                render();
              } catch (error) { toast(error.message, true); }
            },
          }, t("save_settings"))))),
    el("footer", { class: "foot" }, el("span", {}, "")));
}

function mainArea() {
  if (!data.games.length) {
    return el("main", { class: "main" },
      el("header", { class: "head" }, el("div", {}, el("h1", {}, t("app_name")))),
      el("div", { class: "content" },
        el("div", { class: "empty" },
          el("b", {}, t("no_games_title")),
          el("p", {}, t("no_games_text")),
          el("button", { class: "btn primary big", onclick: addGameDialog }, t("add_game")))),
      el("footer", { class: "foot" }, el("span", {}, "")));
  }
  return view === "settings" ? settingsMain() : gameMain();
}

function render() {
  document.title = t("app_name");
  document.getElementById("app").replaceChildren(el("div", { class: "app" }, sidebar(), mainArea()));
}

i18n = await createI18n(STRINGS);
await reload();
