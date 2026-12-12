"""Tray icon and menu, Start with Windows (HKCU Run key) and the single-instance guard.

A second launch doesn't start a second copy: it posts a message to the running one, which shows
the popup (see app.IpcWindow).
"""
from __future__ import annotations

import ctypes
import logging
import os
import sys
import time
import winreg
from ctypes import wintypes as wt

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QAction, QIcon, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from . import __version__
from .theme import color

log = logging.getLogger(__name__)

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "Galaxy Roulette"
MUTEX = "GalaxyRoulette.SingleInstance"
IPC_TITLE = "GalaxyRoulette.IPC"          # the running copy's hidden message window
IPC_MESSAGE = "GalaxyRoulette.ShowPopup"
IPC_QUIT_MESSAGE = "GalaxyRoulette.Quit"

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
user32.FindWindowW.restype = wt.HWND
user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.PostMessageW.restype = wt.BOOL
user32.RegisterWindowMessageW.argtypes = [wt.LPCWSTR]
user32.RegisterWindowMessageW.restype = wt.UINT
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.LPCWSTR]
kernel32.CreateMutexW.restype = ctypes.c_void_p
kernel32.OpenMutexW.argtypes = [wt.DWORD, wt.BOOL, wt.LPCWSTR]
kernel32.OpenMutexW.restype = ctypes.c_void_p
kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
kernel32.CloseHandle.restype = wt.BOOL
SYNCHRONIZE = 0x00100000


# ---------- single instance ----------

def already_running() -> bool:
    """True if another copy holds the named mutex. The handle is kept for the process lifetime."""
    already_running.handle = kernel32.CreateMutexW(None, False, MUTEX)
    err = ctypes.get_last_error()
    return err in (183, 5)  # ERROR_ALREADY_EXISTS or ERROR_ACCESS_DENIED


def _post_ipc(message_name: str) -> bool:
    hwnd = user32.FindWindowW(None, IPC_TITLE)
    if not hwnd:
        return False
    msg = user32.RegisterWindowMessageW(message_name)
    return bool(msg and user32.PostMessageW(hwnd, msg, 0, 0))


def notify_running() -> bool:
    """Ask the running copy to show its popup."""
    return _post_ipc(IPC_MESSAGE)


def _mutex_exists() -> bool:
    h = kernel32.OpenMutexW(SYNCHRONIZE, False, MUTEX)
    if h:
        kernel32.CloseHandle(h)
        return True
    return ctypes.get_last_error() == 5  # ERROR_ACCESS_DENIED => held by elevated instance


def request_quit(timeout_s: float = 5.0) -> bool:
    """Ask a running copy (active or dormant) to quit cleanly, and wait until it exits."""
    sent = _post_ipc(IPC_QUIT_MESSAGE)
    if not sent and not _mutex_exists():
        return True
    deadline = time.monotonic() + max(0.0, timeout_s)
    while time.monotonic() < deadline:
        if not _mutex_exists() and not user32.FindWindowW(None, IPC_TITLE):
            return True
        time.sleep(0.05)
    return not _mutex_exists()


# ---------- start with Windows ----------

def launch_command() -> str:
    """This app, without a console, wherever it lives right now."""
    if getattr(sys, "frozen", False):  # the PyInstaller exe
        return f'"{sys.executable}"'
    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    run_py = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "run.py")
    return f'"{pythonw}" "{run_py}"'


def starts_with_windows() -> str | None:
    """The registered command, or None."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            return str(winreg.QueryValueEx(k, RUN_VALUE)[0])
    except OSError:
        return None


def set_starts_with_windows(enabled: bool) -> None:
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if enabled:
            winreg.SetValueEx(k, RUN_VALUE, 0, winreg.REG_SZ, launch_command())
        else:
            try:
                winreg.DeleteValue(k, RUN_VALUE)
            except FileNotFoundError:
                pass


def refresh_startup_path() -> None:
    """If Start with Windows is on but the exe has moved, point it at where it is now."""
    current = starts_with_windows()
    if current is not None and current != launch_command():
        set_starts_with_windows(True)
        log.info("Start with Windows updated to %s", launch_command())


# ---------- the icon ----------

def icon() -> QIcon:
    result = QIcon()
    for size in (16, 20, 24, 32, 40, 48, 64):
        pm = QPixmap(size, size)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(QRectF(0.5, 0.5, size - 1, size - 1), size * 0.24, size * 0.24)
        p.fillPath(path, color("primary"))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color("text_active"))
        r = size * 0.085
        for fx, fy in ((0.3, 0.3), (0.5, 0.5), (0.7, 0.7)):
            p.drawEllipse(QPointF(size * fx, size * fy), r, r)
        p.end()
        result.addPixmap(pm)
    return result


# ---------- the tray ----------

class Tray(QSystemTrayIcon):
    spin_requested = Signal()
    popup_on_open_toggled = Signal(bool)
    dice_toggled = Signal(bool)
    open_log = Signal()
    quit_requested = Signal()

    def __init__(self, popup_on_open: bool, show_dice: bool):
        super().__init__(icon())
        self.setToolTip(f"Galaxy Roulette {__version__}")
        menu = QMenu()
        menu.addAction("Spin now", self.spin_requested.emit)
        menu.addSeparator()
        self.popup_action = QAction("Pop up when Galaxy opens", menu, checkable=True,
                                    checked=popup_on_open)
        self.popup_action.toggled.connect(self.popup_on_open_toggled.emit)
        self.dice_action = QAction("Show 🎲 button on Galaxy", menu, checkable=True,
                                   checked=show_dice)
        self.dice_action.toggled.connect(self.dice_toggled.emit)
        self.startup_action = QAction("Start with Windows", menu, checkable=True,
                                      checked=starts_with_windows() is not None)
        self.startup_action.toggled.connect(self._startup)
        for a in (self.popup_action, self.dice_action, self.startup_action):
            menu.addAction(a)
        menu.addSeparator()
        menu.addAction("Open log", self.open_log.emit)
        menu.addAction("Quit", self.quit_requested.emit)
        self.menu = menu  # keep a reference: the tray doesn't own it
        self.setContextMenu(menu)
        self.activated.connect(lambda reason: self.spin_requested.emit()
                               if reason == QSystemTrayIcon.ActivationReason.Trigger else None)

    def sync_startup(self) -> None:
        self.startup_action.blockSignals(True)
        self.startup_action.setChecked(starts_with_windows() is not None)
        self.startup_action.blockSignals(False)

    def _startup(self, enabled: bool) -> None:
        try:
            set_starts_with_windows(enabled)
        except OSError as e:
            log.exception("Start with Windows")
            self.sync_startup()
            self.showMessage("Galaxy Roulette", f"Couldn't change Start with Windows: {e}",
                             QSystemTrayIcon.MessageIcon.Warning)
