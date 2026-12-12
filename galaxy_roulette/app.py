"""The background companion: watches Galaxy, docks the popup / 🎲 button to it, owns the hotkey.

Opening rules: the popup appears once each time Galaxy's window opens (from closed or from the
tray), never while a fullscreen app is in front. ✕, Esc or 20 s idle collapse it to the 🎲
button for the rest of that Galaxy session. Minimising Galaxy hides whichever is showing;
restoring brings it back. Hiding Galaxy to the tray (or quitting it) re-arms the popup.
"""
from __future__ import annotations

import ctypes
import gc
import logging
from logging.handlers import RotatingFileHandler
import os
import subprocess
import sys
import threading
from ctypes import wintypes as wt

from PySide6.QtCore import (QAbstractNativeEventFilter, QEasingCurve, QObject, QSettings,
                            QThreadPool, QTimer, QVariantAnimation, Signal)
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication, QSystemTrayIcon, QWidget

from . import APP_DIR, __version__, galaxy_window as gw, launcher, theme
from .library import INSTALLED, LibraryError, load_games
from .popup import DiceButton, Images, Popup, animations_enabled
from .tray import (IPC_MESSAGE, IPC_QUIT_MESSAGE, IPC_TITLE, Tray, already_running, notify_running,
                   refresh_startup_path, set_starts_with_windows)

log = logging.getLogger(__name__)

WM_CLOSE = 0x0010
WM_HOTKEY = 0x0312
MOD_CONTROL, MOD_SHIFT, MOD_NOREPEAT = 0x2, 0x4, 0x4000
HOTKEY_ID, HOTKEY_VK, HOTKEY_TEXT = 1, ord("R"), "Ctrl+Shift+R"
SLIDE_DIP = 12
QUIT_GRACE_MS = 30_000  # Galaxy restarting itself (an update) mustn't take us down with it

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.RegisterHotKey.argtypes = [wt.HWND, ctypes.c_int, wt.UINT, wt.UINT]
user32.RegisterHotKey.restype = wt.BOOL
user32.UnregisterHotKey.argtypes = [wt.HWND, ctypes.c_int]
user32.UnregisterHotKey.restype = wt.BOOL
user32.ShowWindowAsync.argtypes = [wt.HWND, ctypes.c_int]
user32.ShowWindowAsync.restype = wt.BOOL
user32.RegisterWindowMessageW.argtypes = [wt.LPCWSTR]
user32.RegisterWindowMessageW.restype = wt.UINT


class IpcWindow(QObject):
    """A hidden native window: a second launch posts IPC_MESSAGE to it (found by its title),
    --quit / installers post IPC_QUIT_MESSAGE (or WM_CLOSE), and Ctrl+Shift+R is registered on it."""

    show_requested = Signal()
    quit_requested = Signal()
    hotkey = Signal()

    class _Filter(QAbstractNativeEventFilter):
        def __init__(self, owner):
            super().__init__()
            self.owner = owner

        def nativeEventFilter(self, kind, message):
            if kind != b"windows_generic_MSG" or not message:
                return False, 0
            msg = wt.MSG.from_address(int(message))
            if msg.hWnd == self.owner.hwnd:
                if self.owner.message and msg.message == self.owner.message:
                    self.owner.show_requested.emit()
                    return True, 0
                if (self.owner.quit_message and msg.message == self.owner.quit_message) or msg.message == WM_CLOSE:
                    self.owner.quit_requested.emit()
                    return True, 0
                if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                    self.owner.hotkey.emit()
                    return True, 0
            return False, 0

    def __init__(self):
        super().__init__()
        self.window = QWidget()
        self.window.setWindowTitle(IPC_TITLE)
        self.hwnd = int(self.window.winId())  # created, never shown
        self.message = user32.RegisterWindowMessageW(IPC_MESSAGE)
        self.quit_message = user32.RegisterWindowMessageW(IPC_QUIT_MESSAGE)
        self.registered = False
        self._filter = IpcWindow._Filter(self)  # keep a reference: Qt doesn't own it
        QApplication.instance().installNativeEventFilter(self._filter)

    def set_hotkey(self, on: bool) -> None:
        """Registered only while Galaxy (or our popup) is in front, so games and other apps keep
        Ctrl+Shift+R."""
        if on == self.registered:
            return
        if on:
            if user32.RegisterHotKey(self.hwnd, HOTKEY_ID, MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT,
                                     HOTKEY_VK):
                self.registered = True
            else:
                log.warning("couldn't register %s (error %d): another app has it", HOTKEY_TEXT,
                            ctypes.get_last_error())
        else:
            user32.UnregisterHotKey(self.hwnd, HOTKEY_ID)
            self.registered = False


class Companion(QObject):
    message = Signal(str)       # emitted from any thread; shown on the GUI thread
    dormant_changed = Signal(bool)  # True when Galaxy quit for good (hide tray), False on wake

    def __init__(self, tray_notify, qss: str = "", *, settings: QSettings | None = None,
                 ipc=None, watcher=None):
        super().__init__()
        self._tray_notify = tray_notify
        self._qss = qss
        self.message.connect(self._show_message)  # queued when emitted off the GUI thread
        self.notify = self.message.emit
        self.settings = settings if settings is not None else QSettings("GalaxyRoulette",
                                                                        "GalaxyRoulette")
        self.images: Images | None = None
        self.popup: Popup | None = None
        self.dice: DiceButton | None = None
        self.ipc = ipc if ipc is not None else IpcWindow()
        self.watcher = watcher if watcher is not None else gw.GalaxyWatcher()
        self.dormant = False       # waiting quietly for Galaxy to reopen (no tray, no UI, no images)
        self.armed = True          # the next time Galaxy's window opens, pop up
        self.mode = "none"         # what this Galaxy session shows: none | popup | dice
        self.pending_spin = False  # Spin now while Galaxy was closed: spin once it opens
        self.pending_open = False  # waiting for a fullscreen app to leave the front
        self.wait_fullscreen = QTimer(self, interval=1000, timeout=self._retry_open)
        self.seen_galaxy = False  # we only go dormant after Galaxy has been running
        self.quit_timer = QTimer(self, singleShot=True, interval=QUIT_GRACE_MS,
                                 timeout=self._galaxy_gone_for_good)
        self.fade = QVariantAnimation(self, startValue=0.0, endValue=1.0)
        self.fade.valueChanged.connect(self._fade_step)
        self.fade.finished.connect(self._fade_done)
        self.fading_out = False

        self._build_ui()
        self.ipc.show_requested.connect(lambda: self.spin_now(spin=False))
        self.ipc.hotkey.connect(lambda: self.spin_now(spin=True))
        self.watcher.state_changed.connect(self._galaxy_state)
        self.watcher.moved.connect(self._galaxy_moved)
        self.watcher.foreground.connect(self._foreground)

    def _build_ui(self) -> None:
        self.images = Images()
        self.popup = Popup(self.images)
        if self._qss:
            self.popup.setStyleSheet(self._qss)
        self.dice = DiceButton()
        for w in (self.popup, self.dice):
            w.redock = lambda w=w: self._dock(w)
        self.popup.collapse_requested.connect(self.collapse)
        self.popup.filter_changed.connect(self._save_filter)
        self.popup.skip_recent_changed.connect(lambda on: self.settings.setValue("skip_recent", on))
        self.dice.clicked.connect(lambda: self.open_popup())

    def _teardown_ui(self) -> None:
        self.fade.stop()
        self.fading_out = False
        if self.popup is not None:
            self.popup.cancel()
            self.popup.idle_timer.stop()
            self.popup.art_anim.stop()
        if self.dice is not None:
            self.dice.anim.stop()
        for w in (self.popup, self.dice):
            if w is not None:
                w.hide()
                w.attach(0)
                w.redock = lambda: None
                w.close()
                w.deleteLater()
        self.popup = None
        self.dice = None
        if self.images is not None:
            QThreadPool.globalInstance().clear()
            try:
                self.images.signals.done.disconnect(self.images._done)
            except (RuntimeError, TypeError):
                pass
            self.images.images.clear()
            self.images.deleteLater()
            self.images = None

    def _enter_dormant(self) -> None:
        if self.dormant:
            return
        log.info("Galaxy quit: going dormant until Galaxy reopens")
        self.dormant = True
        self.quit_timer.stop()
        self.wait_fullscreen.stop()
        self.pending_open = self.pending_spin = False
        self.seen_galaxy = False
        self.armed, self.mode = True, "none"
        self.ipc.set_hotkey(False)
        self._teardown_ui()
        self.watcher.set_dormant(True)
        self.dormant_changed.emit(True)
        gc.collect()
        gw.trim_working_set()

    def _wake(self, reason: str) -> None:
        if not self.dormant:
            return
        log.info("%s: waking up", reason)
        self.dormant = False
        self.armed, self.mode = True, "none"
        self._build_ui()
        self.watcher.set_dormant(False)
        self.dormant_changed.emit(False)

    def _show_message(self, text: str) -> None:
        self._tray_notify(text)

    # settings
    def setting(self, name: str, default: bool) -> bool:
        return self.settings.value(name, default, type=bool)

    def _save_filter(self, kind: str, value: str) -> None:
        self.settings.setValue("filter_kind", kind)
        self.settings.setValue("filter_value", value)

    def set_popup_on_open(self, on: bool) -> None:
        self.settings.setValue("popup_on_open", on)

    def set_show_dice(self, on: bool) -> None:
        self.settings.setValue("show_dice", on)
        if not self.dormant and self.dice is not None and self.mode == "dice" and self.watcher.state == "shown":
            self._show_dice() if on else self.dice.hide()

    # Galaxy's window
    def start(self) -> None:
        self.watcher.sync()  # Galaxy already open when we start: that counts as it opening

    def _galaxy_state(self, state: str) -> None:
        if state == "gone":
            if self.dormant:
                return
            if self.seen_galaxy:
                self.quit_timer.start()
        else:
            if self.dormant:
                self._wake("Galaxy reopened")
            self.seen_galaxy = True
            self.quit_timer.stop()
        if state == "shown":
            for w in (self.popup, self.dice):
                w.attach(self.watcher.hwnd)
            if self.pending_open:  # minimised while a fullscreen app held the popup back
                self._try_open()
            elif self.armed:
                self.armed = False
                if self.pending_spin or self.setting("popup_on_open", True):
                    self._try_open()
                else:
                    self.mode = "dice"
                    self._restore()
            else:
                self._restore()
        elif state == "minimized":
            self.fade.stop()
            if self.fading_out:  # minimised mid-collapse: finish it, so the 🎲 is what returns
                self._fade_done(force=True)
            self.popup.hide()  # the popup pauses a running countdown when hidden
            self.dice.hide()
        else:  # hidden to the tray, or gone: hide, forget this session, re-arm
            self.fade.stop()
            self.fading_out = False
            self.wait_fullscreen.stop()
            self.pending_open = self.pending_spin = False
            self.popup.hide()
            self.dice.hide()
            self.popup.reset()
            for w in (self.popup, self.dice):
                w.attach(0)
            self.armed, self.mode = True, "none"
        self._foreground(int(gw.user32.GetForegroundWindow() or 0))

    def _galaxy_moved(self) -> None:
        if self.dormant:
            return
        for w in (self.popup, self.dice):
            if w is not None and w.isVisible():
                self._dock(w)

    def _dock(self, w, slide: float = 0.0) -> None:
        if self.watcher.state == "shown" and self.watcher.hwnd:
            w.dock(self.watcher.hwnd, slide)

    def _restore(self) -> None:
        """Galaxy restored (or reopened without popping up): show what this session showed."""
        if self.popup is None or self.dice is None:
            return
        if self.mode == "popup":
            self._dock(self.popup)
            self.popup.setWindowOpacity(1)
            self.popup.show()
        elif self.mode == "dice":
            self._show_dice()

    def _show_dice(self) -> None:
        if self.dice is None:
            return
        if self.setting("show_dice", True):
            self._dock(self.dice)
            self.dice.show()
        else:
            self.dice.hide()

    def _foreground(self, hwnd: int) -> None:
        if self.dormant or self.popup is None or self.dice is None:
            self.ipc.set_hotkey(False)
            return
        front = bool(hwnd) and (gw.pid_of(hwnd) == self.watcher.pid
                                or hwnd in (self.popup.hwnd, self.dice.hwnd)
                                or gw.pid_of(hwnd) == os.getpid())
        self.ipc.set_hotkey(front and self.watcher.state == "shown")

    # opening
    def _try_open(self, spin: bool = False) -> None:
        if gw.fullscreen_in_front(self.watcher.pid):
            log.info("fullscreen app in front: popup waits")
            self.pending_open = True
            self.wait_fullscreen.start()
            return
        self.open_popup(spin=spin or self.pending_spin)

    def _retry_open(self) -> None:
        if not self.pending_open or self.watcher.state != "shown":
            self.wait_fullscreen.stop()
            return
        if not gw.fullscreen_in_front(self.watcher.pid):
            self.wait_fullscreen.stop()
            self.pending_open = False
            self.open_popup(spin=self.pending_spin)

    def open_popup(self, spin: bool = False) -> None:
        """Reload the library (Galaxy may have just synced), then fade and slide the popup in."""
        self.pending_spin = False
        if self.dormant or self.popup is None or self.dice is None or self.watcher.state != "shown":
            return
        self.pending_open = False  # opened by hand while a fullscreen app held it back
        self.wait_fullscreen.stop()
        if not self.popup.isVisible() or self.fading_out:
            if self.fading_out:  # reopened during the collapse: start clean, not "launched"
                self.fade.stop()
                self.popup.reset()
            try:
                games = load_games()
            except LibraryError as e:
                self.notify(str(e))
                return
            except Exception as e:
                log.exception("library load failed")
                self.notify(f"Couldn't read the GOG Galaxy library: {e}")
                return
            log.info("library: %d games, %d installed", len(games), sum(g.installed for g in games))
            self.popup.set_games(games, self.settings.value("filter_kind", INSTALLED, type=str),
                                 self.settings.value("filter_value", "", type=str),
                                 self.setting("skip_recent", False))
            self.mode = "popup"
            self.dice.hide()
            self.fading_out = False
            self.popup.attach(self.watcher.hwnd)
            if animations_enabled():
                self.popup.setWindowOpacity(0)
                self._dock(self.popup, SLIDE_DIP)
                self.popup.show()
                self._animate(in_=True)
            else:
                self._dock(self.popup)
                self.popup.setWindowOpacity(1)
                self.popup.show()
        if spin:
            self.popup.spin()

    def collapse(self) -> None:
        """Popup -> 🎲 button, for the rest of this Galaxy session."""
        if self.dormant or self.popup is None:
            return
        self.mode = "dice"
        self.popup.cancel()  # nothing may launch once it's been dismissed
        if self.popup.isVisible() and animations_enabled():
            self.fading_out = True
            self._animate(in_=False)
        else:
            self._fade_done(force=True)

    def _animate(self, in_: bool) -> None:
        self.fade.stop()
        self.fade.setDirection(QVariantAnimation.Direction.Forward if in_
                               else QVariantAnimation.Direction.Backward)
        self.fade.setDuration(theme.TOKENS["ms_enter"])
        self.fade.setEasingCurve(QEasingCurve.Type.InOutQuad)  # Galaxy: 150ms ease-in-out
        self.fade.start()

    def _fade_step(self, v) -> None:
        if self.popup is None:
            return
        v = float(v)
        self.popup.setWindowOpacity(v)
        self._dock(self.popup, (1 - v) * SLIDE_DIP)

    def _fade_done(self, force: bool = False) -> None:
        if self.popup is None:
            return
        if force or self.fading_out:
            self.fading_out = False
            self.popup.hide()
            self.popup.reset()
            self.popup.setWindowOpacity(1)
            if self.mode == "dice" and self.watcher.state == "shown":
                self._show_dice()

    # Spin now (tray), the hotkey, and a second launch
    def spin_now(self, spin: bool) -> None:
        if self.dormant:
            self._wake("manual launch")
            self.watcher.sync()
        if self.watcher.state == "shown":
            self.open_popup(spin=spin)
            return
        # Galaxy is closed, in the tray or minimised: bring it up; the popup follows it
        self.pending_spin = spin
        self.armed = True
        if self.watcher.state == "minimized":
            user32.ShowWindowAsync(self.watcher.hwnd, 9)  # SW_RESTORE; async: Galaxy may hang
            return
        exe = launcher.find_galaxy()
        if exe is None:
            self.pending_spin = False
            self.notify("Couldn't find GOG Galaxy on this PC.")
            return
        subprocess.Popen([str(exe)], cwd=str(exe.parent), close_fds=True,
                         creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))

    def _galaxy_gone_for_good(self) -> None:
        if self.seen_galaxy and self.watcher.state == "gone" and not self.dormant:
            self._enter_dormant()

    def stop(self) -> None:
        self.quit_timer.stop()
        self.wait_fullscreen.stop()
        self.fade.stop()
        self.ipc.set_hotkey(False)
        self.watcher.stop()
        if self.images is not None:
            self.images.shutdown()
        else:
            Images.closing = True
            QThreadPool.globalInstance().clear()


def run(argv: list[str]) -> int:
    APP_DIR.mkdir(parents=True, exist_ok=True)
    log_path = APP_DIR / "roulette.log"
    handler = RotatingFileHandler(log_path, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    logging.basicConfig(handlers=[handler], level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if already_running():
        log.info("already running: asking that copy to show its popup")
        notify_running()
        return 0
    app = QApplication(argv)
    app.setApplicationName("Galaxy Roulette")
    app.setQuitOnLastWindowClosed(False)
    family = theme.load_fonts(launcher.find_galaxy())
    font = QFont(family)
    font.setPixelSize(theme.TOKENS["size_body"])
    app.setFont(font)

    holder: dict = {}

    def notify(text: str) -> None:
        tray = holder.get("tray")
        if tray is not None and tray.isVisible():
            tray.showMessage("Galaxy Roulette", text, QSystemTrayIcon.MessageIcon.Warning)

    # the panel only: the tray menu and tooltips keep Windows' own (light or dark) look
    companion = Companion(notify, qss=theme.qss(family))
    # Start with Windows is on by default: set once on the exe's first run, so unticking it sticks
    if getattr(sys, "frozen", False) and not companion.setting("startup_default_applied", False):
        try:
            set_starts_with_windows(True)
            companion.settings.setValue("startup_default_applied", True)
            log.info("Start with Windows turned on (first run)")
        except OSError:
            log.exception("couldn't turn on Start with Windows")
    tray = Tray(companion.setting("popup_on_open", True), companion.setting("show_dice", True))
    holder["tray"] = tray

    def on_error(kind, value, tb):  # never crash in the background: log it, say so once
        log.error("unexpected error", exc_info=(kind, value, tb))
        companion.notify(f"Something went wrong ({kind.__name__}). Details are in roulette.log.")

    sys.excepthook = on_error
    threading.excepthook = lambda a: on_error(a.exc_type, a.exc_value, a.exc_traceback)
    sys.unraisablehook = lambda u: on_error(type(u.exc_value), u.exc_value, u.exc_traceback)

    def quit_app():
        companion.stop()
        tray.hide()
        app.quit()

    def on_dormant(dormant: bool) -> None:
        if dormant:
            tray.hide()
        else:
            tray.sync_startup()
            tray.show()

    def open_log_file() -> None:
        try:
            os.startfile(log_path)  # type: ignore[attr-defined]
        except OSError as e:
            log.exception("couldn't open roulette.log")
            companion.notify(f"Couldn't open roulette.log: {e}")

    tray.spin_requested.connect(lambda: companion.spin_now(spin=True))
    tray.popup_on_open_toggled.connect(companion.set_popup_on_open)
    tray.dice_toggled.connect(companion.set_show_dice)
    tray.open_log.connect(open_log_file)
    tray.quit_requested.connect(quit_app)
    companion.ipc.quit_requested.connect(quit_app)
    companion.dormant_changed.connect(on_dormant)
    try:
        refresh_startup_path()
    except OSError:
        log.exception("couldn't refresh the Start with Windows entry")
    tray.show()
    companion.start()
    log.info("Galaxy Roulette %s running", __version__)
    return app.exec()
