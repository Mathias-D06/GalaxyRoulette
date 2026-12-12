"""The docked popup and the round 🎲 button, styled with Galaxy's own tokens (theme.py).

Popup states: idle ("Can't decide? Spin") -> shuffling (a carousel of covers that slows onto the
pick) -> counting (5 s, then launch) -> held (countdown stopped). Nothing launches unless Spin was
pressed. Keys, once you've clicked into it: Space spins, Enter plays now, Esc stops the countdown
or, with none running, collapses to the 🎲 button.

Both windows are owned by Galaxy's window and never take focus when they appear
(WS_EX_NOACTIVATE). Clicking into the popup makes it the active window so the keys work.
"""
from __future__ import annotations

import ctypes
import hashlib
import io
import ipaddress
import logging
import os
import random
import socket
import threading
import urllib.parse
import urllib.request
from collections import deque
from ctypes import wintypes as wt
from pathlib import Path

from PySide6.QtCore import (QEasingCurve, QEvent, QObject, QPointF, QRectF, QRunnable, Qt,
                            QThreadPool, QTimer, QVariantAnimation, Signal, Slot)
from PySide6.QtGui import (QColor, QFont, QImage, QKeySequence, QLinearGradient, QPainter,
                           QPainterPath, QPen, QShortcut)
from PySide6.QtWidgets import (QCheckBox, QComboBox, QHBoxLayout, QLabel, QPushButton,
                               QSizePolicy, QStyle, QStyleOptionButton, QVBoxLayout, QWidget)

from . import APP_DIR, galaxy_window as gw, launcher
from .library import INSTALLED, Game, filter_options, filtered
from .theme import TOKENS, color

log = logging.getLogger(__name__)

COUNTDOWN_S = 5
AUTO_COLLAPSE_MS = 20_000
CARD_W = 400                      # DIP, without the shadow margin
SHADOW = 16                       # DIP of transparent margin the shadow is painted into
PAD = 20
TILE_W = 132
TILE_H = round(TILE_W * TOKENS["cover_ratio"])
TILE_GAP = 12
CAROUSEL_LEN = 12                 # covers in one spin, the pick last
SPIN_MS = 1500
COVER_CACHE = APP_DIR / "covers"
MAX_IMAGE_BYTES = 10 * 1024 * 1024     # 10 MiB hard cap on cover/art files and downloads
MAX_IMAGE_PIXELS = 20_000_000          # guard Pillow against decompression bombs
MAX_CACHE_FILES = 500
MAX_CACHE_BYTES = 100 * 1024 * 1024    # 100 MiB total cover cache cap
MAX_REDIRECTS = 5
WM_MOUSEACTIVATE, MA_ACTIVATE, MA_NOACTIVATE = 0x21, 1, 3

user32 = ctypes.WinDLL("user32")
user32.SystemParametersInfoW.argtypes = [wt.UINT, wt.UINT, ctypes.c_void_p, wt.UINT]
user32.SystemParametersInfoW.restype = wt.BOOL
_cache_prune_lock = threading.Lock()


def validate_image_url(url: str) -> str:
    """Allow only https:// URLs on port 443 resolving exclusively to globally routable IPs."""
    if not isinstance(url, str) or not url or len(url) > 2048:
        raise ValueError("invalid image URL")
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme.lower() != "https":
        raise ValueError(f"disallowed image URL scheme: {parsed.scheme!r}")
    if parsed.username or parsed.password:
        raise ValueError("credentials not allowed in image URL")
    host = parsed.hostname
    if not host:
        raise ValueError("missing host in image URL")
    port = parsed.port
    if port not in (None, 443):
        raise ValueError(f"disallowed port in image URL: {port}")
    try:
        infos = socket.getaddrinfo(host, port or 443, type=socket.SOCK_STREAM)
    except OSError as e:
        raise ValueError(f"couldn't resolve image host {host!r}: {e}") from e
    if not infos:
        raise ValueError(f"no addresses for image host {host!r}")
    for _family, _kind, _proto, _canon, sockaddr in infos:
        ip = ipaddress.ip_address(sockaddr[0])
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        if not ip.is_global:
            raise ValueError(f"disallowed non-public image host IP: {ip}")
    return url


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    max_redirections = MAX_REDIRECTS

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.parse.urljoin(req.full_url, newurl)
        validate_image_url(target)
        return super().redirect_request(req, fp, code, msg, headers, target)


def _safe_opener() -> urllib.request.OpenerDirector:
    """HTTPS-only opener (no file://, ftp://, http:// or data: handlers)."""
    opener = urllib.request.OpenerDirector()
    for handler in (
        urllib.request.ProxyHandler(),
        urllib.request.HTTPSHandler(),
        _SafeRedirectHandler(),
        urllib.request.HTTPErrorProcessor(),
        urllib.request.HTTPDefaultErrorHandler(),
    ):
        opener.add_handler(handler)
    return opener


def _prune_cover_cache() -> None:
    """Keep %LOCALAPPDATA%\\GalaxyRoulette\\covers bounded in count and size."""
    if not _cache_prune_lock.acquire(blocking=False):
        return
    try:
        if not COVER_CACHE.is_dir():
            return
        entries: list[tuple[float, int, Path]] = []
        total = 0
        for p in COVER_CACHE.iterdir():
            if not p.is_file() or p.suffix == ".part":
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            entries.append((st.st_mtime, st.st_size, p))
            total += st.st_size
        if len(entries) <= MAX_CACHE_FILES and total <= MAX_CACHE_BYTES:
            return
        entries.sort()  # oldest first
        count = len(entries)
        for _mtime, size, path in entries:
            if count <= MAX_CACHE_FILES and total <= MAX_CACHE_BYTES:
                break
            try:
                path.unlink(missing_ok=True)
                total -= size
                count -= 1
            except OSError:
                pass
    finally:
        _cache_prune_lock.release()


def animations_enabled() -> bool:
    """Windows' Settings > Accessibility > Visual effects > Animation effects."""
    on = wt.BOOL(True)
    user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(on), 0)  # SPI_GETCLIENTAREAANIMATION
    return bool(on.value)


# ---------- images (worker threads) ----------

class _ImageSignals(QObject):
    done = Signal(str, QImage)  # id, image (null on failure)


class _ImageJob(QRunnable):
    """Loads Galaxy's cached copy of an image if it has one, else downloads it (GOG serves
    .webp; Pillow decodes it) and caches it. blur: the card's background, blurred and small."""

    def __init__(self, ident: str, file: Path | None, url: str | None, blur: bool,
                 signals: _ImageSignals):
        super().__init__()
        self.ident, self.file, self.url, self.blur, self.signals = ident, file, url, blur, signals

    def run(self) -> None:
        img = QImage()
        try:
            from PIL import Image, ImageFilter
            raw = self._bytes()
            if raw:
                try:
                    with Image.open(io.BytesIO(raw)) as opened:
                        if opened.width * opened.height > MAX_IMAGE_PIXELS:
                            raise ValueError(f"image too large: {opened.width}x{opened.height}")
                        pil = opened.convert("RGBA")
                except Exception:
                    if self.url:
                        self._cache_path().unlink(missing_ok=True)  # a bad download: fetch again next time
                    raise
                if self.blur:
                    pil.thumbnail((480, 480))
                    pil = pil.filter(ImageFilter.GaussianBlur(14))
                else:
                    pil.thumbnail((TILE_W * 3, TILE_H * 3))
                data = pil.tobytes()
                img = QImage(data, pil.width, pil.height, pil.width * 4,
                             QImage.Format.Format_RGBA8888).copy()
        except Exception as e:  # offline, 404, odd format: the placeholder stays
            log.warning("image %s failed: %s", self.ident, e)
        if not Images.closing:
            try:
                self.signals.done.emit(self.ident, img)
            except RuntimeError:  # the app quit while this was loading
                pass

    def _bytes(self) -> bytes:
        if self.file is not None and self.file.is_file():
            if self.file.stat().st_size > MAX_IMAGE_BYTES:
                raise ValueError("cached image exceeds size limit")
            return self.file.read_bytes()  # Galaxy's own cache: read only
        if not self.url:
            return b""
        cache = self._cache_path()
        if cache.is_file() and cache.stat().st_size <= MAX_IMAGE_BYTES:
            return cache.read_bytes()
        url = validate_image_url(self.url)
        req = urllib.request.Request(url, headers={"User-Agent": "GalaxyRoulette/2.3"})
        with _safe_opener().open(req, timeout=8) as r:
            raw = r.read(MAX_IMAGE_BYTES + 1)
        if len(raw) > MAX_IMAGE_BYTES:
            raise ValueError("downloaded image exceeds size limit")
        COVER_CACHE.mkdir(parents=True, exist_ok=True)
        tmp = cache.with_name(f"{cache.name}.{id(self)}.part")  # cover and art may share a URL
        try:
            tmp.write_bytes(raw)
            os.replace(tmp, cache)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        _prune_cover_cache()
        return raw

    def _cache_path(self) -> Path:
        return COVER_CACHE / (hashlib.sha256((self.url or "").encode()).hexdigest() + ".img")


class Images(QObject):
    """Covers and blurred backgrounds by release key, loaded once each."""

    ready = Signal(str)  # id ("cover:<key>" or "art:<key>")
    closing = False      # set on quit: loads still running stop reporting back

    def __init__(self):
        super().__init__()
        self.images: dict[str, QImage] = {}
        self.signals = _ImageSignals()
        self.signals.done.connect(self._done)

    def cover(self, g: Game) -> QImage | None:
        return self._get(f"cover:{g.release_key}", g.cover_file, g.cover_url or g.background_url, False)

    def art(self, g: Game) -> QImage | None:
        return self._get(f"art:{g.release_key}", g.background_file, g.background_url or g.cover_url, True)

    def _get(self, ident, file, url, blur) -> QImage | None:
        img = self.images.get(ident)
        if img is None:
            self.images[ident] = QImage()  # in flight
            QThreadPool.globalInstance().start(_ImageJob(ident, file, url, blur, self.signals))
            return None
        return None if img.isNull() else img

    def shutdown(self) -> None:
        Images.closing = True
        QThreadPool.globalInstance().clear()  # drop loads that haven't started

    @Slot(str, QImage)
    def _done(self, ident: str, img: QImage) -> None:
        self.images[ident] = img
        self.ready.emit(ident)


# ---------- painting helpers ----------

def rounded(rect: QRectF, radius: float) -> QPainterPath:
    path = QPainterPath()
    path.addRoundedRect(rect, radius, radius)
    return path


def draw_shadow(p: QPainter, rect: QRectF, radius: float) -> None:
    """Galaxy's 0 0 15px rgba(0,0,0,.16) + 0 1px 3px, as stacked rounded rects."""
    base = color("shadow")
    for i in range(SHADOW, 0, -2):
        c = QColor(base)
        c.setAlpha(round(base.alpha() * (1 - i / SHADOW) ** 2) + 2)
        p.fillPath(rounded(rect.adjusted(-i, -i + 1, i, i + 1), radius + i), c)


def fill_crop(p: QPainter, img: QImage, rect: QRectF) -> None:
    """Draw img over rect, scaled to cover it and centred (CSS background-size: cover)."""
    scale = max(rect.width() / img.width(), rect.height() / img.height())
    w, h = img.width() * scale, img.height() * scale
    p.drawImage(QRectF(rect.center().x() - w / 2, rect.center().y() - h / 2, w, h), img)


# ---------- docked window base ----------

class Docked(QWidget):
    """A frameless, translucent window owned by Galaxy's that never activates on show.
    activates=True: a click makes it the active window (so its keys work)."""

    def __init__(self, activates: bool):
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_AlwaysShowToolTips)
        self.activates = activates
        self.owner = 0
        self.redock = lambda: None  # set by the app: re-place this window on Galaxy
        self.hwnd = int(self.winId())
        gw.set_no_activate(self.hwnd, True)
        handle = self.windowHandle()
        if handle is not None:  # moved to a monitor with another scale: Qt resized us
            handle.screenChanged.connect(lambda _s: QTimer.singleShot(0, self, self.redock))

    def attach(self, owner: int) -> None:
        self.owner = owner
        gw.set_owner(self.hwnd, owner)

    def _reapply_owner(self) -> None:
        # Qt sets GWLP_HWNDPARENT to its own transient parent (none) when it shows a window,
        # which clears the link to Galaxy: put it back once Qt is done
        if self.owner and gw.user32.GetWindow(self.hwnd, gw.GW_OWNER) != self.owner:
            gw.set_owner(self.hwnd, self.owner)
            # shown while unowned, it went to the top of the z-order (over other apps too):
            # put it straight back above Galaxy
            gw.place_above(self.hwnd, self.owner)

    def dock(self, galaxy: int, slide: float = 0.0) -> None:
        """Bottom-right of Galaxy's client area, Galaxy's page gutter in from the edges.
        slide: DIP below the resting place (for the slide-in)."""
        left, top, right, bottom = gw.client_rect(galaxy)
        if gw.user32.IsIconic(galaxy) or right <= left or bottom <= top:
            return  # minimising: Galaxy's rect is an off-screen stub
        scale = gw.dpi(galaxy) / 96  # Galaxy's monitor; ours may still be the old one
        w, h, s = (round(v * scale) for v in (self.width(), self.height(), SHADOW))
        x = right - round(TOKENS["gutter_x"] * scale) - w + s
        y = bottom - round(TOKENS["gutter_y"] * scale) - h + s + round(slide * scale)
        x = max(left - s, x)
        y = max(top - s, y)
        work = gw.monitor_work_rect(galaxy)
        if work is not None:
            wl, wt_, wr, wb = work
            x = max(wl - s, min(x, wr - w + s))
            y = max(wt_ - s, min(y, wb - h + s + round(slide * scale)))
        gw.move(self.hwnd, x, y)

    def showEvent(self, e):
        super().showEvent(e)
        gw.set_no_activate(self.hwnd, True)
        QTimer.singleShot(0, self, self._reapply_owner)

    def nativeEvent(self, kind, message):
        if kind != b"windows_generic_MSG" or not message:
            return False, 0
        msg = wt.MSG.from_address(int(message))
        if msg.message == WM_MOUSEACTIVATE:
            if not self.activates:
                return True, MA_NOACTIVATE
            gw.set_no_activate(self.hwnd, False)
            QTimer.singleShot(0, self, self.activateWindow)
            return True, MA_ACTIVATE
        return False, 0

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() == QEvent.Type.ActivationChange and not self.isActiveWindow():
            gw.set_no_activate(self.hwnd, True)  # clicked away: back to never stealing focus


# ---------- the 🎲 button ----------

class DiceButton(Docked):
    """Galaxy's floating .circleButton: 48 DIP, rgba(0,0,0,.6), icon turns accent on hover."""

    clicked = Signal()

    def __init__(self):
        super().__init__(activates=False)
        size = TOKENS["circle_size"] + 2 * SHADOW
        self.setFixedSize(size, size)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Galaxy Roulette: pick a game (Ctrl+Shift+R)")
        self.setAccessibleName("Galaxy Roulette")
        self.hover = 0.0
        self.anim = QVariantAnimation(self, duration=TOKENS["ms_hover"])
        self.anim.valueChanged.connect(self._set_hover)

    def _set_hover(self, v) -> None:
        self.hover = float(v)
        self.update()

    def _to(self, end: float) -> None:
        self.anim.stop()
        self.anim.setStartValue(self.hover)
        self.anim.setEndValue(end)
        self.anim.setEasingCurve(QEasingCurve.Type.OutCubic if end else QEasingCurve.Type.InCubic)
        self.anim.start()

    def enterEvent(self, e):
        self._to(1.0)

    def leaveEvent(self, e):
        self._to(0.0)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self.rect().contains(e.position().toPoint()):
            self.clicked.emit()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        d = TOKENS["circle_size"]
        circle = QRectF(SHADOW, SHADOW, d, d)
        draw_shadow(p, circle, d / 2)
        bg = color("circle_bg")
        bg.setAlpha(min(255, bg.alpha() + round(40 * self.hover)))
        p.fillPath(rounded(circle, d / 2), bg)
        a, b = color("text_active"), color("primary")
        ink = QColor(round(a.red() + (b.red() - a.red()) * self.hover),
                     round(a.green() + (b.green() - a.green()) * self.hover),
                     round(a.blue() + (b.blue() - a.blue()) * self.hover))
        # a die: rounded square and three pips (Lucide "dice-3" geometry, drawn)
        pen = QPen(ink, 1.75)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        box = QRectF(circle.center().x() - 9, circle.center().y() - 9, 18, 18)
        p.drawRoundedRect(box, 3.5, 3.5)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(ink)
        for fx, fy in ((0.28, 0.28), (0.5, 0.5), (0.72, 0.72)):
            p.drawEllipse(QPointF(box.left() + box.width() * fx, box.top() + box.height() * fy), 1.7, 1.7)
        p.end()


# ---------- popup parts ----------

class Carousel(QWidget):
    """A horizontal strip of covers. pos is the (fractional) index of the centred cover; the spin
    animates it to the last one, slowing down like a flick through Galaxy's library."""

    def __init__(self, images: Images):
        super().__init__()
        self.images = images
        self.games: list[Game] = []
        self.pos = 0.0
        self.setFixedHeight(TILE_H)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        images.ready.connect(lambda ident: ident.startswith("cover:") and self.update())

    def set_games(self, games: list[Game], pos: float = 0.0) -> None:
        self.games, self.pos = games, pos
        for g in games:
            self.images.cover(g)  # start loading now
        self.update()

    def set_pos(self, v) -> None:
        self.pos = float(v)
        self.update()

    def centred(self) -> Game | None:
        if not self.games:
            return None
        return self.games[max(0, min(len(self.games) - 1, round(self.pos)))]

    def paintEvent(self, _):
        if not self.games:
            return
        # painted offscreen first: the end fades cut into the strip only, not the card behind it
        dpr = self.devicePixelRatioF()
        strip = QImage(round(self.width() * dpr), round(self.height() * dpr),
                       QImage.Format.Format_ARGB32_Premultiplied)
        strip.setDevicePixelRatio(dpr)
        strip.fill(Qt.GlobalColor.transparent)
        p = QPainter(strip)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        cx, step = self.width() / 2, TILE_W + TILE_GAP
        first = max(0, int(self.pos - cx / step) - 1)
        last = min(len(self.games) - 1, int(self.pos + cx / step) + 1)
        for i in range(first, last + 1):
            dist = min(1.0, abs(i - self.pos))
            scale = 1 - 0.14 * dist
            w, h = TILE_W * scale, TILE_H * scale
            x = cx + (i - self.pos) * step - w / 2
            rect = QRectF(x, (TILE_H - h) / 2, w, h)
            path = rounded(rect, TOKENS["radius_tile"])
            p.save()
            p.setClipPath(path)
            img = self.images.cover(self.games[i])
            if img is not None:
                fill_crop(p, img, rect)
            else:
                p.fillRect(rect, color("bg_accent"))
                p.setPen(color("text"))
                f = QFont(self.font())
                f.setPixelSize(12)
                p.setFont(f)
                p.drawText(rect.adjusted(8, 8, -8, -8),
                           Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, self.games[i].title)
            p.fillRect(rect, QColor(0, 0, 0, round(130 * dist)))  # side covers recede
            p.restore()
        # fade the strip out at both ends
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationOut)
        for left in (True, False):
            g = QLinearGradient(0, 0, 48, 0) if left else QLinearGradient(self.width(), 0, self.width() - 48, 0)
            g.setColorAt(0, QColor(0, 0, 0, 255))
            g.setColorAt(1, QColor(0, 0, 0, 0))
            p.fillRect(QRectF(0 if left else self.width() - 48, 0, 48, self.height()), g)
        p.end()
        out = QPainter(self)
        out.drawImage(0, 0, strip)
        out.end()


class ComboBox(QComboBox):
    """Galaxy's dropdown trigger: the stylesheet draws the box, this adds its chevron."""

    def paintEvent(self, e):
        super().paintEvent(e)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(color("text_active") if self.underMouse() else color("text"), 1.5)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        x, y = self.width() - 15, self.height() / 2
        p.drawPolyline([QPointF(x - 4, y - 2), QPointF(x, y + 2), QPointF(x + 4, y - 2)])
        p.end()


class CheckBox(QCheckBox):
    """The stylesheet draws Galaxy's box; a styled indicator loses Windows' tick, so paint it."""

    def paintEvent(self, e):
        super().paintEvent(e)
        if not self.isChecked():
            return
        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        box = QRectF(self.style().subElementRect(QStyle.SubElement.SE_CheckBoxIndicator, opt, self))
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(color("text_active"), 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        x, y, w, h = box.x(), box.y(), box.width(), box.height()
        p.drawPolyline([QPointF(x + w * 0.25, y + h * 0.52), QPointF(x + w * 0.43, y + h * 0.7),
                        QPointF(x + w * 0.76, y + h * 0.32)])
        p.end()


class ProgressLine(QWidget):
    """The countdown: a thin accent line (.progressBar__filledBar--purple)."""

    def __init__(self):
        super().__init__()
        self.value = 0.0
        self.setFixedHeight(TOKENS["progress_height"])

    def set_value(self, v: float) -> None:
        self.value = v
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect())
        radius = r.height() / 2
        p.fillPath(rounded(r, radius), QColor(255, 255, 255, 26))
        if self.value > 0:
            p.fillPath(rounded(QRectF(r.left(), r.top(), r.width() * self.value, r.height()), radius),
                       color("primary"))
        p.end()


# ---------- the popup ----------

class Popup(Docked):
    collapse_requested = Signal()       # ✕, Esc, idle timeout, or after a launch
    filter_changed = Signal(str, str)   # kind, value
    skip_recent_changed = Signal(bool)

    def __init__(self, images: Images):
        super().__init__(activates=True)
        self.images = images
        self.games: list[Game] = []
        self.kind, self.value, self.skip_recent = INSTALLED, "", False
        self.state = "idle"
        self.current: Game | None = None
        self.target: Game | None = None
        self.recent: deque[str] = deque(maxlen=5)
        self.next_strip: list[Game] = []
        self.art: QImage | None = None
        self.art_alpha = 0.0
        self.remaining_ms = 0

        self.tick = QTimer(self, interval=50, timeout=self._countdown_step)
        self.after_launch = QTimer(self, singleShot=True, interval=1500, timeout=self._launched_done)
        self.idle_timer = QTimer(self, singleShot=True, interval=AUTO_COLLAPSE_MS,
                                 timeout=self._idle_timeout)
        self.spin_anim = QVariantAnimation(self)
        self.spin_anim.valueChanged.connect(self._spin_step)
        self.spin_anim.finished.connect(self._landed)
        self.art_anim = QVariantAnimation(self, startValue=0.0, endValue=1.0, duration=300)
        self.art_anim.valueChanged.connect(self._set_art_alpha)
        images.ready.connect(self._image_ready)
        self._build()
        for key, slot in (("Space", self.spin), ("Return", self.play_now), ("Enter", self.play_now),
                          ("Escape", self.escape)):
            QShortcut(QKeySequence(key), self, activated=slot)
        self._set_state("idle")

    # layout
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(SHADOW + PAD, SHADOW + 14, SHADOW + PAD, SHADOW + PAD)
        root.setSpacing(0)
        root.setSizeConstraint(QVBoxLayout.SizeConstraint.SetFixedSize)

        header = QHBoxLayout()
        header.setSpacing(8)
        self.section = QLabel("SPIN FROM", objectName="section")
        self.combo = ComboBox()
        self.combo.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.combo.setCursor(Qt.CursorShape.PointingHandCursor)
        self.combo.setMinimumWidth(190)
        self.combo.setMaximumWidth(250)  # a long tag name mustn't widen the card
        self.combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo.activated.connect(self._combo_picked)
        self.close_btn = QPushButton("✕", objectName="close")
        self.close_btn.setToolTip("Hide (Esc)")
        self.close_btn.setAccessibleName("Hide Galaxy Roulette")
        header.addWidget(self.section)
        header.addWidget(self.combo)
        header.addStretch()
        header.addWidget(self.close_btn)
        root.addLayout(header)
        root.addSpacing(14)

        # idle
        self.idle_box = QWidget()
        self.idle_box.setFixedWidth(CARD_W - 2 * PAD)
        idle = QVBoxLayout(self.idle_box)
        idle.setContentsMargins(0, 0, 0, 0)
        idle.setSpacing(12)
        row = QHBoxLayout()
        self.idle_heading = QLabel("Can't decide?", objectName="heading")
        self.spin_btn = QPushButton("Spin", objectName="primary")
        self.spin_btn.setToolTip("Space")
        row.addWidget(self.idle_heading)
        row.addStretch()
        row.addWidget(self.spin_btn)
        idle.addLayout(row)
        self.skip_box = CheckBox("Skip games played in the last 7 days")
        self.skip_box.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.skip_box.toggled.connect(self._skip_toggled)
        idle.addWidget(self.skip_box)
        root.addWidget(self.idle_box)

        # result
        self.result_box = QWidget()
        res = QVBoxLayout(self.result_box)
        res.setContentsMargins(0, 0, 0, 0)
        res.setSpacing(0)
        self.carousel = Carousel(self.images)
        self.carousel.setFixedWidth(CARD_W - 2 * PAD)
        res.addWidget(self.carousel)
        res.addSpacing(14)
        self.title = QLabel(objectName="title", alignment=Qt.AlignmentFlag.AlignCenter, wordWrap=True)
        self.title.setFixedWidth(CARD_W - 2 * PAD)
        res.addWidget(self.title)
        res.addSpacing(6)
        meta = QHBoxLayout()
        meta.setSpacing(8)
        meta.addStretch()
        self.badge = QLabel(objectName="badge")
        self.playtime = QLabel(objectName="playtime")
        self.last = QLabel(objectName="meta")
        for w in (self.badge, self.playtime, self.last):
            meta.addWidget(w)
        meta.addStretch()
        res.addLayout(meta)
        res.addSpacing(4)
        self.achievements = QLabel(objectName="achievements", alignment=Qt.AlignmentFlag.AlignCenter)
        res.addWidget(self.achievements)
        res.addSpacing(14)
        self.line = ProgressLine()
        res.addWidget(self.line)
        res.addSpacing(8)
        self.status = QLabel(objectName="status", alignment=Qt.AlignmentFlag.AlignCenter, wordWrap=True)
        self.status.setFixedWidth(CARD_W - 2 * PAD)
        res.addWidget(self.status)
        res.addSpacing(12)
        buttons = QHBoxLayout()
        buttons.setSpacing(10)
        self.again_btn = QPushButton("Spin again", objectName="secondary")
        self.again_btn.setToolTip("Space")
        self.play_btn = QPushButton("Play now", objectName="primary")
        self.play_btn.setToolTip("Enter")
        buttons.addWidget(self.again_btn, 1)
        buttons.addWidget(self.play_btn, 1)
        res.addLayout(buttons)
        res.addSpacing(8)
        links = QHBoxLayout()
        links.setSpacing(16)
        links.addStretch()
        self.details_btn = QPushButton("Details", objectName="link")
        self.details_btn.setToolTip("Open this game's page in Galaxy")
        self.stop_btn = QPushButton("Stop countdown (Esc)", objectName="link")
        links.addWidget(self.details_btn)
        links.addWidget(self.stop_btn)
        links.addStretch()
        res.addLayout(links)
        root.addWidget(self.result_box)
        for wdg in (self.line, self.stop_btn):  # keep the layout still as these come and go
            sp = wdg.sizePolicy()
            sp.setRetainSizeWhenHidden(True)
            wdg.setSizePolicy(sp)

        for b in (self.close_btn, self.spin_btn, self.again_btn, self.play_btn, self.details_btn,
                  self.stop_btn):
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_btn.clicked.connect(self.collapse_requested.emit)
        self.spin_btn.clicked.connect(self.spin)
        self.again_btn.clicked.connect(self.spin)
        self.play_btn.clicked.connect(self.play_now)
        self.details_btn.clicked.connect(self.details)
        self.stop_btn.clicked.connect(self.stop_countdown)

    # data
    def set_games(self, games: list[Game], kind: str, value: str, skip_recent: bool) -> None:
        """Fresh library (it's reloaded each time the popup opens) and the saved filter."""
        self.games = games
        self.kind, self.value, self.skip_recent = kind, value, skip_recent
        self.combo.blockSignals(True)
        self.combo.clear()
        index = 0
        for i, (label, k, v) in enumerate(filter_options(games)):
            self.combo.addItem(f"{label} ({len(filtered(games, k, v, skip_recent))})", (k, v))
            if (k, v) == (kind, value):
                index = i
        self.combo.setCurrentIndex(index)
        self.kind, self.value = self.combo.itemData(index)
        self.combo.blockSignals(False)
        self.skip_box.blockSignals(True)
        self.skip_box.setChecked(skip_recent)
        self.skip_box.blockSignals(False)
        if self.current and self.current.release_key not in {g.release_key for g in games}:
            self.current = None
        self._prefetch()
        self._set_state(self.state if self.current else "idle")

    def pool(self) -> list[Game]:
        return filtered(self.games, self.kind, self.value, self.skip_recent)

    def _combo_picked(self, index: int) -> None:
        self.kind, self.value = self.combo.itemData(index)
        self.filter_changed.emit(self.kind, self.value)
        self._prefetch()
        self._touch()
        if self.state == "idle":
            self._set_state("idle")
        elif self.state in ("counting", "held"):
            self.again_btn.setEnabled(bool(self.pool()))

    def _skip_toggled(self, on: bool) -> None:
        self.skip_recent = on
        self.skip_recent_changed.emit(on)
        self.set_games(self.games, self.kind, self.value, on)
        self._touch()

    def _prefetch(self) -> None:
        """The covers the next spin will scroll past, loading before Spin is pressed."""
        games = self.pool()
        self.next_strip = random.sample(games, min(len(games), CAROUSEL_LEN - 1))
        for g in self.next_strip:
            self.images.cover(g)

    # states: idle | shuffling | counting | held | launched
    def _set_state(self, state: str) -> None:
        self.state = state
        idle = state == "idle"
        self.idle_box.setVisible(idle)
        self.result_box.setVisible(not idle)
        empty = not self.pool()
        self.spin_btn.setEnabled(not empty)
        self.idle_heading.setText("No games match this filter" if empty else "Can't decide?")
        g = self.current
        self.line.setVisible(state == "counting")
        self.stop_btn.setVisible(state == "counting")
        self.again_btn.setEnabled(state in ("counting", "held") and not empty)
        self.play_btn.setEnabled(state in ("counting", "held"))
        self.details_btn.setEnabled(state in ("counting", "held"))
        if state == "held" and g:
            self.status.setText("Play when you're ready" if g.installed
                                else "Not installed on this PC: open it in Galaxy to install")
        if g and state in ("counting", "held"):
            self.play_btn.setText("Play now" if g.installed else "Open in Galaxy")
        if state in ("idle", "held"):
            self._touch()
        else:
            self.idle_timer.stop()
        self.layout().activate()  # size now, so redock() places the new size
        self.redock()
        self.update()

    # spinning
    @Slot()
    def spin(self) -> None:
        games = self.pool()
        if not games or self.state in ("shuffling", "launched"):
            return
        self.tick.stop()
        fresh = [g for g in games if g.release_key not in self.recent]
        if not fresh and self.current is not None and len(games) > 1:
            fresh = [g for g in games if g.release_key != self.current.release_key]
        self.target = random.choice(fresh or games)
        self.recent.append(self.target.release_key)
        self.images.art(self.target)  # start loading the background while it spins
        strip = [g for g in self.next_strip if g.release_key != self.target.release_key]
        if self.current is not None:
            strip = [self.current] + [g for g in strip if g.release_key != self.current.release_key]
        strip = strip[:CAROUSEL_LEN - 1] + [self.target]
        landing = len(strip) - 1
        others = [g for g in games if g.release_key != self.target.release_key]
        strip += random.sample(others, min(2, len(others)))  # covers to the right of the pick
        self.carousel.set_games(strip, 0.0)
        self.current = None
        self.title.setText("")
        for w in (self.badge, self.playtime, self.last, self.achievements):
            w.setText("")
            w.hide()
        self.status.setText("Spinning…")
        self._set_state("shuffling")
        self.spin_anim.stop()
        self.spin_anim.setStartValue(0.0)
        self.spin_anim.setEndValue(float(landing))
        self.spin_anim.setDuration(SPIN_MS if animations_enabled() and landing > 0 else 1)
        self.spin_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.spin_anim.start()
        self._prefetch()

    def _spin_step(self, v) -> None:
        self.carousel.set_pos(v)
        g = self.carousel.centred()
        if g is not None:
            one_line = self.title.fontMetrics().elidedText(g.title, Qt.TextElideMode.ElideRight,
                                                            self.title.width())
            if self.title.text() != one_line:
                self.title.setText(one_line)

    def _landed(self, countdown: bool = True) -> None:
        if self.state != "shuffling" or self.target is None:
            return
        self.carousel.set_pos(self.carousel.games.index(self.target))
        self.current = g = self.target
        self.title.setText(g.title)
        self.badge.setText(g.platform_name.upper())
        self.playtime.setText(g.playtime_text)
        self.last.setText(g.last_played_text())
        if g.achievements:
            unlocked, total = g.achievements
            self.achievements.setText(f"{unlocked} / {total} achievements")
        for w in (self.badge, self.playtime, self.last, self.achievements):
            w.setVisible(bool(w.text()))
        self._show_art(g)
        if countdown:
            self._start_countdown()
        else:
            self._set_state("held")

    def _show_art(self, g: Game) -> None:
        img = self.images.art(g)
        if img is not None:
            self.art = img
            self.art_anim.stop()
            self.art_anim.setDuration(300 if animations_enabled() else 1)
            self.art_anim.start()

    def _image_ready(self, ident: str) -> None:
        if self.current and ident == f"art:{self.current.release_key}":
            self._show_art(self.current)

    def _set_art_alpha(self, v) -> None:
        self.art_alpha = float(v)
        self.update()

    # countdown
    def _start_countdown(self) -> None:
        self.remaining_ms = COUNTDOWN_S * 1000
        self._set_state("counting")
        self._countdown_step(first=True)
        self.tick.start()

    def _countdown_step(self, first: bool = False) -> None:
        if self.current is None:
            self.tick.stop()
            return
        if not first:
            self.remaining_ms -= self.tick.interval()
        self.line.set_value(max(0, self.remaining_ms) / (COUNTDOWN_S * 1000))
        secs = max(1, -(-self.remaining_ms // 1000))
        verb = "Launching" if self.current.installed else "Opening in Galaxy"
        self.status.setText(f"{verb} in {secs}…")
        if self.remaining_ms <= 0:
            self.tick.stop()
            self.play_now()

    @Slot()
    def stop_countdown(self) -> None:
        if self.state == "counting":
            self.tick.stop()
            self._set_state("held")

    @Slot()
    def escape(self) -> None:
        if self.state == "counting":
            self.stop_countdown()
        elif self.state != "shuffling":
            self.collapse_requested.emit()

    @Slot()
    def details(self) -> None:
        if self.current is None:
            return
        self.stop_countdown()
        try:
            launcher.open_in_galaxy(self.current.release_key)
        except Exception as e:
            log.exception("open in Galaxy failed")
            self.status.setText(f"Couldn't open it in Galaxy: {e}")

    @Slot()
    def play_now(self) -> None:
        if self.state not in ("counting", "held") or not self.current:
            return
        self.tick.stop()
        g = self.current
        try:
            launcher.launch(g.release_key, g.installed)
        except Exception as e:
            log.exception("launch failed")
            self._set_state("held")
            self.status.setText(f"Couldn't start it: {e}")
            return
        self._set_state("launched")
        self.again_btn.setEnabled(False)
        self.play_btn.setEnabled(False)
        self.status.setText(f"Starting {g.title} in GOG Galaxy…" if g.installed
                            else f"Opening {g.title} in GOG Galaxy…")
        self.layout().activate()
        self.redock()
        self.after_launch.start()

    def _launched_done(self) -> None:
        if self.state == "launched":
            self.collapse_requested.emit()

    def cancel(self) -> None:
        """Stop everything that could still launch a game or collapse the panel."""
        self.tick.stop()
        self.spin_anim.stop()
        self.after_launch.stop()

    def reset(self) -> None:
        """Back to idle: Galaxy closed, or the popup was collapsed."""
        self.cancel()
        self.current = self.target = None
        self.art, self.art_alpha = None, 0.0
        self._set_state("idle")

    # auto-collapse after 20 s without interaction; hovering holds it open
    def _touch(self) -> None:
        if self.state in ("idle", "held") and self.isVisible() and not self.underMouse():
            self.idle_timer.start()

    def _idle_timeout(self) -> None:
        if self.state in ("idle", "held") and not self.underMouse() and not self.combo.view().isVisible():
            self.collapse_requested.emit()

    def showEvent(self, e):
        super().showEvent(e)
        self._touch()  # the 20 s count only runs while it's on screen

    def hideEvent(self, e):
        if self.state == "shuffling":  # land now, but don't count down while nobody can see it
            self.spin_anim.stop()
            self._landed(countdown=False)
        elif self.state == "counting":
            self.stop_countdown()
        self.idle_timer.stop()  # last: going to "held" above starts it
        super().hideEvent(e)

    def enterEvent(self, e):
        self.idle_timer.stop()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._touch()
        super().leaveEvent(e)

    def mousePressEvent(self, e):
        self._touch()
        super().mousePressEvent(e)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        card = QRectF(self.rect()).adjusted(SHADOW, SHADOW, -SHADOW, -SHADOW)
        radius = TOKENS["radius_card"]
        draw_shadow(p, card, radius)
        path = rounded(card, radius)
        p.fillPath(path, color("bg"))
        if self.art is not None and self.state != "idle" and self.art_alpha > 0:
            # Galaxy's game page: the wide art blurred behind everything, darkened towards the text
            p.save()
            p.setClipPath(path)
            p.setOpacity(self.art_alpha)
            fill_crop(p, self.art, card)
            p.setOpacity(1.0)
            shade = QLinearGradient(card.topLeft(), card.bottomLeft())
            base = color("bg")
            for stop, alpha in ((0.0, 120), (0.45, 200), (1.0, 245)):
                c = QColor(base)
                c.setAlpha(alpha)
                shade.setColorAt(stop, c)
            p.fillRect(card, shade)
            p.restore()
        edge = QPen(QColor(255, 255, 255, 18), 1)
        edge.setCosmetic(True)
        p.strokePath(path, edge)
        p.end()
