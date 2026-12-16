[Русская версия](README.ru.md)

# Save Keeper

Keep zip copies of game saves, watch the saves folder while the app is open, and restore any copy later.
Every restore first makes a safety copy of the current state, and extra files are moved to the store instead of being deleted.
Run it with `python -m savekeeper`, or try `python -m savekeeper --demo` with invented games in a temporary folder.

![Save Keeper main screen](docs/screenshot.png)

## How it works

1. Add a game with a name and a saves folder. The add dialog suggests real folders found in `Documents\My Games`, `Saved Games`, `%APPDATA%`, `%LOCALAPPDATA%` and `LocalLow`. Nothing is added until you pick one, and no per game paths are baked into the program.
2. While Save Keeper is open, it polls the folder every 5 seconds. When files change and then stay unchanged for 20 seconds, it makes an automatic copy as a zip with a manifest.
3. A copy with unchanged content is never created, comparison is by file hashes.
4. You can also press **Make a copy now** and give the copy your own label, for example `before the boss`.
5. Star a copy to protect it. Rotation keeps the last N unstarred copies per game, 30 by default, and starred copies do not count toward N and are never rotated out.
6. **Restore this** first makes an automatic safety copy of the current state labeled `Before restore`, then unpacks the chosen copy. Any restore can be undone by restoring the safety copy.

Copies live in `%LOCALAPPDATA%\save-keeper\store` by default and can be moved in Settings. Changing the store folder only changes where new copies go, existing copies stay in the old folder.

## Safety

- A copy is written to a temporary zip first, checked with `testzip` and per file hashes, and only then renamed into place.
- Restore unpacks into a temporary folder, checks hashes, and only then changes files. Files that are not in the copy are moved to `store\removed\<date>\` with their relative paths, not deleted.
- Every path inside the zip is validated. Escaping the saves folder is refused.
- A busy or disappearing file during copying aborts that copy instead of saving a torn one, and the watcher tries again later.
- The disk root, `Windows`, the whole profile, the whole `AppData`, Documents, the program folder and the store folder or their parents cannot be added. Links and junctions are not followed, the same rules as in Mod Undo.

## Honest limitations

- Copies are made only while Save Keeper is open. Close the app and the watcher stops, no background service is installed.
- Steam Cloud saves can overwrite a restored file after the game launches. If a game uses Steam Cloud, turn it off for that game when you need an old copy to stay.
- Automatic copies wait for about 20 seconds of quiet after the last detected change, then hash the folder again. A game that keeps rewriting saves every few seconds will get its copy only after a quiet gap.
- Rotation deletes old unstarred zip copies beyond the kept N. Star the copies you care about.
- The watcher polls by hashing files, so very large saves folders cost CPU and disk time every 5 seconds.

## Run from source

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m pip install -e .
python -m savekeeper
```

Demo mode creates invented games with real temporary save files and a real copy feed:

```powershell
python -m savekeeper --demo
```

Serve-only mode prints the local address and does not open a window, for screenshots:

```powershell
python -m savekeeper --serve-only --demo
```

## Build

```powershell
.\scripts\build.ps1
```

The script creates a clean `.venv`, installs build dependencies, runs PyInstaller in onedir mode, copies `LICENSE` and `THIRD_PARTY.md` into the dist folder together with the Python license text in `licenses\`, and packs `dist\SaveKeeper-v1.0-win64.zip`.

## Tests

```powershell
python -m pytest -q
```

## License

MIT, Copyright (c) 2026 LemonART1. See `LICENSE` and `THIRD_PARTY.md`.

More from the author: [ModVault](https://modvault.space) and [Vault 3D](https://vault3d.app), also shown in the app sidebar promo.
