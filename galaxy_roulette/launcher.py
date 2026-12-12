"""Starts a game through GOG Galaxy, so Galaxy still tracks playtime and runs the right launcher
(Steam, Epic, Xbox...) for you."""
from __future__ import annotations

import logging
import os
import re
import subprocess
from pathlib import Path
from urllib.parse import quote

log = logging.getLogger(__name__)

# Galaxy release keys look like "gog_1207658924", "steam_1245620", "epic_Fowl", "generic_<uuid>".
# Reject whitespace, slashes, query/fragment chars, quotes, control chars and path traversal.
_RELEASE_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}$")

_FALLBACKS = [
    Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "GOG Galaxy" / "GalaxyClient.exe",
    Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "GOG Galaxy" / "GalaxyClient.exe",
]


def validate_release_key(release_key: str) -> str:
    """Validate a Galaxy release key before passing it to GalaxyClient.exe or a URI handler."""
    if not isinstance(release_key, str) or not _RELEASE_KEY_RE.match(release_key) or ".." in release_key:
        raise ValueError(f"Invalid Galaxy release key: {release_key!r}")
    return release_key


def find_galaxy() -> Path | None:
    """GalaxyClient.exe, from the registry key the installer writes, else the default folders."""
    try:
        import winreg
        for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\GOG.com\GalaxyClient\paths",
                                    0, winreg.KEY_READ | view) as k:
                    exe = Path(winreg.QueryValueEx(k, "client")[0]) / "GalaxyClient.exe"
                    if exe.is_file():
                        return exe
            except OSError:
                continue
    except ImportError:  # not Windows
        pass
    return next((p for p in _FALLBACKS if p.is_file()), None)


def launch(release_key: str, installed: bool) -> None:
    """Installed: start the game. Not installed: open its page in Galaxy, where Install is."""
    release_key = validate_release_key(release_key)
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
    release_key = validate_release_key(release_key)
    log.info("opening %s in Galaxy", release_key)
    os.startfile(f"goggalaxy://openGameView/{quote(release_key, safe='')}")  # type: ignore[attr-defined]
