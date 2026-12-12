"""Starts a game through GOG Galaxy, so Galaxy still tracks playtime and runs the right launcher
(Steam, Epic, Xbox...) for you."""
from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path

log = logging.getLogger(__name__)

_FALLBACKS = [
    Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "GOG Galaxy" / "GalaxyClient.exe",
    Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "GOG Galaxy" / "GalaxyClient.exe",
]


def find_galaxy() -> Path | None:
    """GalaxyClient.exe, from the registry key the installer writes, else the default folders."""
    try:
        import winreg
        for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\GOG.com\GalaxyClient\paths",
                                    0, winreg.KEY_READ | view) as k:
                    exe = Path(winreg.QueryValueEx(k, "client")[0]) / "GalaxyClient.exe"
                    if exe.exists():
                        return exe
            except OSError:
                continue
    except ImportError:  # not Windows
        pass
    return next((p for p in _FALLBACKS if p.exists()), None)


def launch(release_key: str, installed: bool) -> None:
    """Installed: start the game. Not installed: open its page in Galaxy, where Install is."""
    if not installed:
        open_in_galaxy(release_key)
        return
    exe = find_galaxy()
    if exe is None:
        raise FileNotFoundError("Couldn't find GOG Galaxy (GalaxyClient.exe) on this PC.")
    log.info("launching %s via %s", release_key, exe)
    subprocess.Popen([str(exe), "/command=runGame", f"/gameId={release_key}"],
                     cwd=str(exe.parent), close_fds=True,
                     creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))


def open_in_galaxy(release_key: str) -> None:
    log.info("opening %s in Galaxy", release_key)
    os.startfile(f"goggalaxy://openGameView/{release_key}")  # type: ignore[attr-defined]
