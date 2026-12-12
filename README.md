# Galaxy Roulette

**Version 2.3.0** · Windows 10/11 · needs GOG Galaxy 2.0

Can't decide what to play? Galaxy Roulette sits in the tray and docks a small panel inside
GOG Galaxy's window whenever you open Galaxy. Press **Spin**, watch the covers slow down onto a
random game from your library, and it starts through Galaxy after 5 seconds unless you stop it.

It's a separate app. It never changes Galaxy (see [What it doesn't do](#what-it-doesnt-do)).

## Install

1. Download and run **`GalaxyRoulette-Setup-2.3.0.exe`** from the GitHub Releases page.
   The installer isn't signed, so SmartScreen may warn: choose **More info → Run anyway**.
2. Follow the setup wizard. It installs per-user (no admin prompt) into
   `%LOCALAPPDATA%\Programs\GalaxyRoulette\` (creating the folder and installing all files
   automatically), adds a Start Menu shortcut, and registers an uninstaller in Windows
   **Installed apps**.
   The same installer works on every PC: each one reads its own Galaxy library, for the GOG
   account signed into Galaxy there. If several accounts have signed into Galaxy on one PC, it
   reads the one that used Galaxy last. It also follows Galaxy's own `config.json` if the
   database was moved from `C:\ProgramData\GOG.com\Galaxy\storage`.
3. **Starts with Windows by default.** The installer ticks **Start Galaxy Roulette with Windows**
   for you (adding a `Galaxy Roulette` entry to `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`).
   Untick it during setup — or later from the tray menu — and it stays off.
4. Find the purple dice icon in the tray. Windows 11 puts new icons in the hidden overflow (the
   **^** arrow); drag it onto the taskbar to keep it visible.

**To upgrade:** just run the new installer. It cleanly stops any running (or dormant) copy of
Galaxy Roulette, replaces the files in place, and keeps your settings.

**To uninstall:** remove **Galaxy Roulette** from Windows **Settings → Apps → Installed apps**.
The uninstaller stops any running copy, removes the installed files and startup entry, and asks
whether you also want to clear your settings, logs, and cached covers.

## How it behaves

**When Galaxy opens**, from fully closed or from its tray icon, the panel slides in at the
bottom-right of Galaxy's window: *Can't decide? Spin*. Nothing launches unless you press Spin.

- It never pops up while a fullscreen game, video or presentation is in front. It waits until
  that's gone.
- It doesn't take keyboard focus when it appears: you keep typing in Galaxy. Click it to use
  its keys.
- It belongs to Galaxy's window: it moves and resizes with Galaxy, hides when Galaxy is
  minimised, and goes behind other apps along with Galaxy. It's never "always on top".

**After a spin** you get 5 seconds:

| Do this | Key | What happens |
|---|---|---|
| Spin again | Space | Picks another game and restarts the 5 seconds |
| Play now | Enter | Starts it now, through Galaxy |
| Stop countdown | Esc | Keeps the pick on screen without launching it |
| Details | | Opens the game's page in Galaxy and stops the countdown |
| Do nothing | | Starts when the timer runs out |

If the pick isn't installed on this PC, **Open in Galaxy** opens its page so you can install it.

**The 🎲 button.** ✕, Esc (with no countdown running) or 20 seconds without touching the panel
fold it into a round 🎲 button in the same corner. Hovering over the panel stops the 20 seconds.
The panel also folds away after a game starts. Click 🎲 to bring it back. It stays a button for the
rest of that Galaxy session. The next time Galaxy opens, the panel pops up again. Untick
**Show 🎲 button on Galaxy** in the tray menu to hide the button.

**Ctrl+Shift+R** spins, but only while Galaxy (or the panel) is the window in front. The app
registers the hotkey when Galaxy comes to the front and releases it when anything else does, so
games and other apps keep Ctrl+Shift+R.

**Spin from** (top of the panel) chooses the pool. The number in brackets is how many games are
in it:

- **Installed** (default): games installed on this PC. Games you added to Galaxy by hand count
  when their .exe is on this PC.
- **Whole library**: everything you own, except console-only games you can't run on a PC.
- **Tag: …**: one entry per tag you've created in Galaxy. Shown only once you have tags.
- **Unplayed**: 0 minutes played. **Backlog**: under 2 hours played.
- **Steam, Epic Games, GOG, Xbox…**: one entry per platform in your library.

Tick **Skip games played in the last 7 days** to leave out what you've just played. Hidden games
and DLC are always left out. The app doesn't repeat your last 5 picks, and it remembers your
choices. It reloads the library each time the panel opens, because Galaxy may have just synced.

**Tray menu:** Spin now (left-clicking the icon does the same), Pop up when Galaxy opens,
Show 🎲 button on Galaxy, Start with Windows, Open log, Quit. Launching the exe while it's already
running shows the panel instead of starting a second copy. If Galaxy is closed, Spin now opens
Galaxy and spins once its window appears.

**When you quit Galaxy** (fully, not just to its tray icon), Galaxy Roulette hides its tray icon,
drops its windows and cached covers, and goes dormant about 30 seconds later; the wait lets Galaxy
restart itself for an update without interrupting it. Opening Galaxy again in the same session
wakes it back up and brings the panel and tray icon straight back. Use **Quit** in the tray menu
if you want it stopped completely until the next Windows start or a manual launch.

## What it doesn't do

- **It never modifies Galaxy:** no files in Galaxy's folder are changed, nothing is injected,
  Galaxy's database is never written, and Galaxy's remote debugging is not enabled. Galaxy's
  official integrations API can only add game platforms, not UI, so it isn't used.
- It only **reads**: a temporary copy of `galaxy-2.0.db`, the cover images Galaxy has already
  cached in `C:\ProgramData\GOG.com\Galaxy\webcache`, and the Lato font in Galaxy's install
  folder (used only if it's there; otherwise Segoe UI Variable).
- "Docked" means a separate window that Windows keeps attached to Galaxy's. If Galaxy freezes,
  the panel freezes with it until Galaxy recovers, because Windows links the two windows' input.
- It doesn't bundle GOG's logos, icons or fonts. The colours, sizes and timings are copied as
  numbers from Galaxy's own stylesheet (`galaxy_roulette\theme.py` lists each one with its source).

## Build

Needs Python 3.12 (`py -3.12`) and [Inno Setup 6](https://jrsoftware.org/isinfo.php) (`winget install JRSoftware.InnoSetup`). From the project folder:

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build.ps1
```

The first run creates `.venv` and installs PySide6, Pillow, PyInstaller, pyflakes and pytest.
Then it builds `dist\GalaxyRoulette\`, runs its self-test, and compiles the release installer
`dist\GalaxyRoulette-Setup-2.3.0.exe`. The self-test checks:

- the library reads, and a query for every "Spin from" filter runs
- Pillow can decode covers
- `GalaxyClient.exe` is found
- Galaxy's window detection runs (it reports *not found* when Galaxy isn't open; that's not a
  failure)
- the theme tokens and font load

It ends with `selftest: PASS` and prints the installer size and path.

- Run from source: `.venv\Scripts\python run.py`. Add `--selftest` for the checks only, or `--quit`
  to cleanly stop a running or dormant copy.
- Tests: `.venv\Scripts\python -m pytest tests` (a synthetic database with Galaxy's table
  layout).
- Lint: `.venv\Scripts\python -m pyflakes galaxy_roulette tests run.py`.

## Files

| File | What's in it |
|---|---|
| `library.py` | Every SQL query, and the filters |
| `galaxy_window.py` | Finding and following Galaxy's window, the fullscreen check |
| `popup.py` | The panel, the cover carousel and the 🎲 button |
| `app.py` | What happens when Galaxy opens/closes, the hotkey, single instance |
| `tray.py` | Tray menu, Start with Windows |
| `theme.py` | Galaxy's colours, sizes, radii and timings |

The app writes only to `%LOCALAPPDATA%\GalaxyRoulette`: downloaded covers Galaxy hadn't cached
(`covers\`), `roulette.log` and `selftest.txt`. Settings are kept in
`HKCU\Software\GalaxyRoulette\GalaxyRoulette`.

## If something's off

- **No panel when Galaxy opens:** check that **Pop up when Galaxy opens** is ticked in the tray
  menu, and that no fullscreen app was in front. `roulette.log` records each time Galaxy's window
  opens, minimises or closes.
- **"No games match this filter":** Galaxy only knows about games it can see. Open the game in
  Galaxy, check it shows as installed there (Steam and Epic need their integration connected),
  then reopen the panel.
- **A game doesn't launch:** try **Play** on it inside Galaxy. If that fails too, the problem is
  in Galaxy or the store's launcher.
- **Ctrl+Shift+R does nothing:** another app has registered it. The log says so.
- **A Galaxy update breaks it:** GOG doesn't document the database or the window. The database
  queries are all in `library.py`, and window detection is in `galaxy_window.py`.

## Licence

MIT (see `LICENSE`). GOG and GOG GALAXY are trademarks of their owners; this project is not affiliated with or endorsed by GOG.
