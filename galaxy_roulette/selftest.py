"""Checks the parts that can break on a new PC: Galaxy's database, every "Spin from" filter,
GalaxyClient.exe, Galaxy's window detection, the theme and Pillow. Writes the result to
%LOCALAPPDATA%\\GalaxyRoulette\\selftest.txt too, because the packaged exe has no console.

Galaxy's window being closed isn't a failure: it's reported as "not found".
"""
from __future__ import annotations

from . import APP_DIR


def main() -> int:
    from PySide6.QtWidgets import QApplication

    from . import galaxy_window as gw, theme
    from .launcher import find_galaxy
    from .library import TAG, filter_options, filtered, load_games

    app = QApplication.instance() or QApplication([])  # fonts and pixmaps need it
    app.processEvents()
    lines, ok = [], True

    def check(name, fn):
        nonlocal ok
        try:
            lines.append(f"selftest: {name} {fn()}")
        except Exception as e:
            ok = False
            lines.append(f"selftest: {name} FAILED: {type(e).__name__}: {e}")

    games: list = []

    def library():
        games.extend(load_games())
        return f"ok, {len(games)} games, {len(filtered(games))} installed"

    def filters():
        opts = filter_options(games)
        counts = [f"{label}={len(filtered(games, kind, value, skip_recent=True))}"
                  for label, kind, value in opts]
        filtered(games, TAG, "selftest-tag")  # the tag query runs even with no tags here
        return f"ok, {len(opts)} options: " + ", ".join(counts)

    def pillow():
        from PIL import features
        if not features.check("webp"):
            raise RuntimeError("Pillow has no webp support")
        return "ok, webp ok"

    exe = find_galaxy()

    def galaxy_exe():
        if exe is None:
            raise FileNotFoundError("GalaxyClient.exe not found")
        return f"at {exe}"

    def window():
        h = gw.find_galaxy_window()
        if not h:
            return "not found (Galaxy isn't running)"
        state = "visible" if gw.user32.IsWindowVisible(h) else "hidden in the tray"
        return f"found {hex(h)}, {state}, client {gw.client_rect(h)}, {gw.dpi(h)} dpi"

    def tokens():
        assert all(theme.color(k).isValid() for k in ("bg", "primary", "text", "circle_bg", "shadow"))
        family = theme.load_fonts(exe)
        assert "QPushButton#primary" in theme.qss(family)
        return f"ok, {len(theme.TOKENS)} tokens, font {family}"

    check("library", library)
    if games:
        check("filters", filters)
    check("Pillow", pillow)
    check("GalaxyClient.exe", galaxy_exe)
    check("Galaxy window", window)
    check("theme", tokens)
    lines.append("selftest: " + ("PASS" if ok else "FAIL"))
    text = "\n".join(lines)
    APP_DIR.mkdir(parents=True, exist_ok=True)
    (APP_DIR / "selftest.txt").write_text(text + "\n", encoding="utf-8")
    try:
        print(text)
    except Exception:
        pass
    return 0 if ok else 1
