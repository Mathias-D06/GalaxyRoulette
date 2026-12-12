"""GOG Galaxy's look, as values read from its own stylesheet (web\\client.css and the component
styles inside web\\client.js, Galaxy 2.0, dark skin). Every colour, size and timing the popup uses
comes from TOKENS, so a Galaxy redesign means editing this one dict.

The UI font is LatoWeb (SIL Open Font License, shipped with Galaxy). It's loaded at runtime from
Galaxy's install folder rather than bundled; without it the app falls back to Segoe UI Variable.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path

from PySide6.QtGui import QColor, QFontDatabase

log = logging.getLogger(__name__)

TOKENS: dict[str, object] = {
    # --c-* skin variables (:root / [i-forcedSkinDark])
    "bg": "#2C2B2E",              # --c-appBackground
    "bg_accent": "#333235",       # --c-appBackgroundAccent
    "text": "#CCCCCC",            # --c-appText
    "text_active": "#F2F2F2",     # --c-appActiveText
    "text_inactive": "#808080",   # --c-appInactiveText
    "primary": "#A380D1",         # --c-primary, .flatButton--primary
    "primary_hover": "#B092D8",   # .flatButton--primary:hover
    "primary_pressed": "#BEA5DF",  # .flatButton--primary:active
    "danger": "#FF5E51",          # --c-danger
    "badge_bg": "#424143",        # --c-badgeBackground
    "playtime": "#E9A63F",        # .gameTime__played
    "achievement": "#24C194",     # .progressionSubtabHeader__icon--green
    "secondary_edge": "rgba(255, 255, 255, 77)",         # .flatButton--secondary inset 1px .3
    "secondary_edge_hover": "rgba(255, 255, 255, 153)",  # :hover .6
    "input_edge": "rgba(242, 242, 242, 64)",             # --c-inputBorder at .25
    "input_edge_hover": "rgba(242, 242, 242, 128)",      # at .5
    "circle_bg": "rgba(0, 0, 0, 153)",                   # .circleButton--default
    "disabled_bg": "#4A4A4A",                            # flat-button[disabled]
    "disabled_text": "rgba(242, 242, 242, 102)",         # flat-button[disabled] text at .4
    "shadow": (0, 0, 0, 41),      # 0 0 15px rgba(0,0,0,.16) (.notification)
    # type: LatoWeb, 13 px body, 30 px / 900 page title, 11 px bold caps section heads
    "font_family": "LatoWeb",
    "font_fallback": "Segoe UI Variable Text",
    "size_body": 13,
    "size_small": 11,
    "size_button": 13,
    "size_title": 22,             # gameViewHeader__title is 30 px on a full page; 22 fits the card
    "weight_title": 900,
    # metrics (DIP)
    "radius_button": 5,           # flat-button
    "radius_card": 4,             # .menu, .notification
    "radius_tile": 5,             # [i-gameCover]
    "radius_input": 3,            # .dropdown__triggerButton
    "button_height": 35,          # flat-button
    "circle_size": 48,            # .circleButton
    "progress_height": 3,         # .progressBar radius 3
    "gutter_x": 40,               # .gameView__container padding 0 40px 20px
    "gutter_y": 20,
    "cover_ratio": 1.409443,      # [i-gameCover] padding-bottom 140.944%
    # motion (ms): fadeWithZoom 150 ease-in-out; hover .15s ease-out; press .1s; rest .13s
    "ms_enter": 150,
    "ms_hover": 150,
    "ms_press": 100,
    "ms_rest": 130,
}


def color(name: str) -> QColor:
    value = TOKENS[name]
    if isinstance(value, tuple):
        return QColor(*value)
    if isinstance(value, str) and value.startswith("rgba("):
        r, g, b, a = (int(v) for v in value[5:-1].split(","))
        return QColor(r, g, b, a)
    return QColor(value)


def load_fonts(galaxy_exe: Path | None) -> str:
    """Registers Galaxy's LatoWeb .ttf files with Qt; returns the family name to use."""
    if galaxy_exe is not None:
        folder = galaxy_exe.parent / "web" / "src" / "fonts" / "LatoWeb"
        families: set[str] = set()
        for ttf in sorted(folder.glob("LatoWeb-*.ttf")):
            font_id = QFontDatabase.addApplicationFont(str(ttf))
            if font_id >= 0:
                families.update(QFontDatabase.applicationFontFamilies(font_id))
        if families:
            family = "LatoWeb" if "LatoWeb" in families else sorted(families)[0]
            log.info("using Galaxy's font %s from %s", family, folder)
            return family
    log.info("Galaxy's font not found; using %s", TOKENS["font_fallback"])
    return str(TOKENS["font_fallback"])


_SAFE_FONT_RE = re.compile(r"^[A-Za-z0-9 _.-]+$")


def qss(family: str) -> str:
    t = TOKENS
    safe_family = family.strip() if isinstance(family, str) else ""
    if not safe_family or not _SAFE_FONT_RE.match(safe_family):
        safe_family = str(t["font_fallback"])
    return f"""
* {{ font-family: "{safe_family}"; font-size: {t['size_body']}px; color: {t['text_active']}; }}
QLabel {{ background: transparent; }}
QLabel#heading {{ font-size: 16px; font-weight: 700; }}
QLabel#title {{ font-size: {t['size_title']}px; font-weight: {t['weight_title']}; }}
QLabel#meta {{ color: {t['text']}; }}
QLabel#playtime {{ color: {t['playtime']}; }}
QLabel#achievements {{ color: {t['achievement']}; }}
QLabel#badge {{ color: {t['text']}; background: {t['badge_bg']}; border-radius: 3px;
                padding: 2px 7px; font-size: {t['size_small']}px; font-weight: 700; }}
QLabel#status {{ color: {t['text']}; }}
QLabel#section {{ color: {t['text']}; font-size: {t['size_small']}px; font-weight: 700; }}
QPushButton {{ min-height: {t['button_height']}px; max-height: {t['button_height']}px;
               padding: 0 16px; border-radius: {t['radius_button']}px; border: none;
               font-size: {t['size_button']}px; font-weight: 600; color: {t['text_active']}; }}
QPushButton#primary {{ background: {t['primary']}; }}
QPushButton#primary:hover {{ background: {t['primary_hover']}; }}
QPushButton#primary:pressed {{ background: {t['primary_pressed']}; }}
QPushButton#secondary {{ background: transparent; border: 1px solid {t['secondary_edge']}; }}
QPushButton#secondary:hover {{ border-color: {t['secondary_edge_hover']}; }}
QPushButton#secondary:pressed {{ border-color: {t['text_active']}; }}
QPushButton#primary:disabled {{ background: {t['disabled_bg']}; color: {t['disabled_text']}; }}
QPushButton#secondary:disabled {{ border-color: {t['input_edge']}; color: {t['disabled_text']}; }}
QPushButton#link:disabled {{ color: {t['text_inactive']}; }}
QPushButton#link {{ background: transparent; padding: 0 4px; min-height: 22px; max-height: 22px;
                    color: {t['primary']}; font-weight: 600; }}
QPushButton#link:hover {{ color: {t['primary_pressed']}; }}
QPushButton#close {{ background: transparent; padding: 0; min-width: 25px; max-width: 25px;
                     min-height: 25px; max-height: 25px; border-radius: 3px;
                     color: {t['text']}; font-size: 15px; font-weight: 400; }}
QPushButton#close:hover {{ background: rgba(255, 255, 255, 43); color: {t['text_active']}; }}
QPushButton#close:pressed {{ background: rgba(255, 255, 255, 69); }}
QComboBox {{ min-height: 30px; padding: 0 28px 0 10px; border: 1px solid {t['input_edge']};
             border-radius: {t['radius_input']}px; background: rgba(0, 0, 0, 13); }}
QComboBox:hover {{ border-color: {t['input_edge_hover']}; }}
QComboBox:focus, QComboBox:on {{ border-color: {t['primary']}; }}
QComboBox::drop-down {{ border: none; width: 22px; }}
QComboBox QAbstractItemView {{ background: {t['bg']}; border: none; outline: none; padding: 6px;
                               selection-background-color: {t['bg_accent']};
                               selection-color: {t['text_active']}; }}
QCheckBox {{ color: {t['text']}; spacing: 8px; }}
QCheckBox::indicator {{ width: 15px; height: 15px; border-radius: 3px;
                        border: 1px solid {t['input_edge']}; background: rgba(0, 0, 0, 13); }}
QCheckBox::indicator:hover {{ border-color: {t['input_edge_hover']}; }}
QCheckBox::indicator:checked {{ background: {t['primary']}; border-color: {t['primary']}; }}
"""
