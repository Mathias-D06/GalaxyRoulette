"""Finds GOG Galaxy's main window and follows it, without touching Galaxy.

Galaxy often starts hidden in the tray, so a running GalaxyClient.exe isn't enough: we follow
its main window (a visible, unowned, top-level window of GalaxyClient.exe) with SetWinEventHook,
plus a 2 s poll as a fallback. LOCATIONCHANGE is hooked for Galaxy's process only, because it
fires for every caret and cursor move system-wide.

Docking uses window ownership: our popup's owner (GWLP_HWNDPARENT) is set to Galaxy's window, so
Windows keeps it above Galaxy only and it goes behind other apps with Galaxy. That's the only
thing written, and it's written to our own window.
"""
from __future__ import annotations

import ctypes
import logging
import os
import re
from ctypes import wintypes as wt

from PySide6.QtCore import QObject, Qt, QTimer, Signal

log = logging.getLogger(__name__)

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
# argtypes for every call taking a handle: without them a handle above 0x7FFFFFFF overflows
for _name, _args, _res in (
        ("GetWindowLongPtrW", [wt.HWND, ctypes.c_int], ctypes.c_ssize_t),
        ("SetWindowLongPtrW", [wt.HWND, ctypes.c_int, ctypes.c_ssize_t], ctypes.c_ssize_t),
        ("GetForegroundWindow", [], wt.HWND),
        ("GetAncestor", [wt.HWND, wt.UINT], wt.HWND),
        ("GetWindow", [wt.HWND, wt.UINT], wt.HWND),
        ("GetClassNameW", [wt.HWND, wt.LPWSTR, ctypes.c_int], ctypes.c_int),
        ("GetWindowTextW", [wt.HWND, wt.LPWSTR, ctypes.c_int], ctypes.c_int),
        ("GetWindowThreadProcessId", [wt.HWND, ctypes.POINTER(wt.DWORD)], wt.DWORD),
        ("IsWindow", [wt.HWND], wt.BOOL), ("IsWindowVisible", [wt.HWND], wt.BOOL),
        ("IsIconic", [wt.HWND], wt.BOOL),
        ("GetWindowRect", [wt.HWND, ctypes.POINTER(wt.RECT)], wt.BOOL),
        ("GetClientRect", [wt.HWND, ctypes.POINTER(wt.RECT)], wt.BOOL),
        ("ClientToScreen", [wt.HWND, ctypes.POINTER(wt.POINT)], wt.BOOL),
        ("GetDpiForWindow", [wt.HWND], wt.UINT),
        ("MonitorFromWindow", [wt.HWND, wt.DWORD], wt.HANDLE),
        ("GetMonitorInfoW", [wt.HANDLE, ctypes.c_void_p], wt.BOOL),
        ("SetWindowPos", [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                          ctypes.c_int, wt.UINT], wt.BOOL),
        ("UnhookWinEvent", [wt.HANDLE], wt.BOOL)):
    _f = getattr(user32, _name)
    _f.argtypes, _f.restype = _args, _res
kernel32.OpenProcess.restype = wt.HANDLE
kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
kernel32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR,
                                                ctypes.POINTER(wt.DWORD)]
kernel32.CloseHandle.argtypes = [wt.HANDLE]
kernel32.GetCurrentProcess.argtypes = []
kernel32.GetCurrentProcess.restype = wt.HANDLE
kernel32.SetProcessWorkingSetSize.argtypes = [wt.HANDLE, ctypes.c_size_t, ctypes.c_size_t]
kernel32.SetProcessWorkingSetSize.restype = wt.BOOL
shell32.SHQueryUserNotificationState.argtypes = [ctypes.POINTER(ctypes.c_int)]

WinEventProc = ctypes.WINFUNCTYPE(None, wt.HANDLE, wt.DWORD, wt.HWND, wt.LONG, wt.LONG,
                                  wt.DWORD, wt.DWORD)
user32.SetWinEventHook.restype = wt.HANDLE
user32.SetWinEventHook.argtypes = [wt.DWORD, wt.DWORD, wt.HMODULE, WinEventProc, wt.DWORD,
                                   wt.DWORD, wt.DWORD]
EnumProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
user32.EnumWindows.argtypes, user32.EnumWindows.restype = [EnumProc, wt.LPARAM], wt.BOOL

EVENT_SYSTEM_FOREGROUND, EVENT_SYSTEM_MINIMIZESTART, EVENT_SYSTEM_MINIMIZEEND = 0x3, 0x16, 0x17
EVENT_OBJECT_DESTROY, EVENT_OBJECT_SHOW, EVENT_OBJECT_HIDE = 0x8001, 0x8002, 0x8003
EVENT_OBJECT_LOCATIONCHANGE = 0x800B
WINEVENT_OUTOFCONTEXT, WINEVENT_SKIPOWNPROCESS = 0x0, 0x2
GA_ROOT, GW_OWNER = 2, 4
GWL_STYLE, GWL_EXSTYLE, GWLP_HWNDPARENT = -16, -20, -8
WS_CAPTION = 0xC00000
WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE = 0x80, 0x08000000
SWP_NOSIZE, SWP_NOMOVE, SWP_NOZORDER, SWP_NOACTIVATE, SWP_NOOWNERZORDER = 0x1, 0x2, 0x4, 0x10, 0x200
GW_HWNDPREV = 3
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
GALAXY_EXE = "galaxyclient.exe"
MAIN_CLASS = re.compile(r"^Qt\d+QWindowIcon$")  # "Qt672QWindowIcon": the number is Qt's version
MAIN_TITLE = "GOG GALAXY"
SHELL_CLASSES = {"Shell_TrayWnd", "Shell_SecondaryTrayWnd", "Progman", "WorkerW"}
ACTIVE_POLL_MS = 2000
DORMANT_POLL_MS = 15_000  # slow fallback while dormant; foreground hook wakes immediately
_ACTIVE_HOOKS = (
    # foreground: our own panel coming to the front counts too (hotkey)
    (EVENT_SYSTEM_FOREGROUND, EVENT_SYSTEM_FOREGROUND, WINEVENT_OUTOFCONTEXT),
    (EVENT_SYSTEM_MINIMIZESTART, EVENT_SYSTEM_MINIMIZEEND,
     WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS),
    (EVENT_OBJECT_DESTROY, EVENT_OBJECT_HIDE,
     WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS),
)
_DORMANT_HOOKS = (
    (EVENT_SYSTEM_FOREGROUND, EVENT_SYSTEM_FOREGROUND,
     WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS),
)


# ---------- small helpers ----------

def _text(hwnd, getter) -> str:
    buf = ctypes.create_unicode_buffer(256)
    getter(hwnd, buf, 256)
    return buf.value


def class_name(hwnd) -> str:
    return _text(hwnd, user32.GetClassNameW)


def pid_of(hwnd) -> int:
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def exe_name(hwnd) -> str:
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid_of(hwnd))
    if not h:
        return ""
    buf, size = ctypes.create_unicode_buffer(1024), wt.DWORD(1024)
    ok = kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size))
    kernel32.CloseHandle(h)
    return os.path.basename(buf.value).lower() if ok else ""


def _is_main_candidate(hwnd) -> bool:
    """Unowned top-level window with a caption: Galaxy's main window has one (its title bar is
    custom-drawn, but the style is there), its helper and message windows don't."""
    return (not user32.GetWindow(hwnd, GW_OWNER)
            and has_caption(hwnd)
            and not user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE) & WS_EX_TOOLWINDOW)


def has_caption(hwnd) -> bool:
    # WS_CAPTION is WS_BORDER | WS_DLGFRAME: a border-only fullscreen window has just one of them
    return (user32.GetWindowLongPtrW(hwnd, GWL_STYLE) & WS_CAPTION) == WS_CAPTION


def _area(hwnd) -> int:
    r = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return (r.right - r.left) * (r.bottom - r.top)


def find_galaxy_window() -> int:
    """Galaxy's main window (visible or hidden in the tray), or 0. Only windows with Qt's
    top-level class are checked for their exe, so a poll with Galaxy closed stays cheap."""
    found: list[int] = []

    def visit(h, _):
        if MAIN_CLASS.match(class_name(h)) and _is_main_candidate(h) and exe_name(h) == GALAXY_EXE:
            found.append(h)
        return True

    user32.EnumWindows(EnumProc(visit), 0)
    if not found:
        return 0
    # the main window over Galaxy's other windows (settings, friends): its title, then visible,
    # then size
    return max(found, key=lambda h: (_text(h, user32.GetWindowTextW) == MAIN_TITLE,
                                     bool(user32.IsWindowVisible(h)), _area(h)))


def client_rect(hwnd) -> tuple[int, int, int, int]:
    """Galaxy's client area in screen pixels (left, top, right, bottom)."""
    r = wt.RECT()
    user32.GetClientRect(hwnd, ctypes.byref(r))
    p = wt.POINT(0, 0)
    user32.ClientToScreen(hwnd, ctypes.byref(p))
    return p.x, p.y, p.x + r.right, p.y + r.bottom


def dpi(hwnd) -> int:
    return user32.GetDpiForWindow(hwnd) or 96


def monitor_work_rect(hwnd) -> tuple[int, int, int, int] | None:
    """Work area (left, top, right, bottom) of the monitor nearest to hwnd, or None."""
    mon = user32.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST
    if not mon:
        return None
    info = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
    if not user32.GetMonitorInfoW(mon, ctypes.byref(info)):
        return None
    w = info.rcWork
    return w.left, w.top, w.right, w.bottom


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT),
                ("dwFlags", wt.DWORD)]


def fullscreen_in_front(galaxy_pid: int = 0) -> bool:
    """True while a game, video or presentation fills the screen, or the session is locked.
    Never true while Galaxy itself is in front."""
    fg = user32.GetForegroundWindow()
    if fg and galaxy_pid and pid_of(fg) == galaxy_pid:
        return False
    state = ctypes.c_int(0)
    # QUNS_BUSY (2) is left out: desktop overlays (live wallpapers, widgets) hold it permanently
    if shell32.SHQueryUserNotificationState(ctypes.byref(state)) == 0 and state.value in (1, 3, 4):
        return True  # not present (locked) / D3D full screen / presentation mode
    if not fg or class_name(fg) in SHELL_CLASSES:
        return False
    if has_caption(fg):
        return False  # a maximised window with an auto-hide taskbar also fills the monitor
    r = wt.RECT()
    info = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
    if not (user32.GetWindowRect(fg, ctypes.byref(r))
            and user32.GetMonitorInfoW(user32.MonitorFromWindow(fg, 2), ctypes.byref(info))):
        return False  # NEAREST monitor
    m = info.rcMonitor
    return r.left <= m.left and r.top <= m.top and r.right >= m.right and r.bottom >= m.bottom


# ---------- our own windows ----------

def set_owner(hwnd: int, owner: int) -> None:
    """Make hwnd an owned window of owner (0 = no owner). Stays above its owner only, minimises
    and restores with it."""
    user32.SetWindowLongPtrW(hwnd, GWLP_HWNDPARENT, owner)


def set_no_activate(hwnd: int, on: bool) -> None:
    ex = user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    ex = (ex | WS_EX_NOACTIVATE) if on else (ex & ~WS_EX_NOACTIVATE)
    user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ex | WS_EX_TOOLWINDOW)


def place_above(hwnd: int, owner: int) -> None:
    """Put hwnd directly above owner in the z-order (only ours moves)."""
    above = user32.GetWindow(owner, GW_HWNDPREV)
    if above == hwnd:
        return
    user32.SetWindowPos(hwnd, above or None, 0, 0, 0, 0,
                        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_NOOWNERZORDER)


def move(hwnd: int, x: int, y: int) -> None:
    user32.SetWindowPos(hwnd, None, x, y, 0, 0, SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)


def trim_working_set() -> None:
    """Ask Windows to trim unused pages from this process's working set while dormant."""
    kernel32.SetProcessWorkingSetSize(kernel32.GetCurrentProcess(),
                                      ctypes.c_size_t(-1), ctypes.c_size_t(-1))


# ---------- the watcher ----------

class GalaxyWatcher(QObject):
    """state_changed(state): "shown" (visible, not minimised), "minimized", "hidden" (in the
    tray, or closed to it) or "gone" (not running). moved(): Galaxy moved or resized.
    foreground(hwnd): any window came to the front."""

    state_changed = Signal(str)
    moved = Signal()
    foreground = Signal(int)

    def __init__(self):
        super().__init__()
        self.hwnd = 0
        self.pid = 0
        self.state = "gone"
        self._dormant = False
        self._stopped = False
        self._proc = WinEventProc(self._on_event)  # keep a reference: Windows calls into it
        self._hooks: list = []
        self._location_hook = None
        self._candidate = 0
        self._soon = QTimer(self, singleShot=True, interval=0, timeout=self.sync)
        self.poll = QTimer(self, interval=ACTIVE_POLL_MS, timeout=self.sync)  # fallback for missed events
        # out-of-context hooks arrive through this thread's message loop, i.e. Qt's
        if not self._install_hooks(dormant=False):
            err = ctypes.get_last_error()
            self._unhook_all()
            raise OSError(f"SetWinEventHook failed: {err}")
        self.poll.start()

    @property
    def dormant(self) -> bool:
        return self._dormant

    def _unhook_all(self) -> None:
        for h in self._hooks + ([self._location_hook] if self._location_hook else []):
            user32.UnhookWinEvent(h)
        self._hooks, self._location_hook = [], None

    def _install_hooks(self, dormant: bool) -> bool:
        self._unhook_all()
        specs = _DORMANT_HOOKS if dormant else _ACTIVE_HOOKS
        handles = [user32.SetWinEventHook(lo, hi, None, self._proc, 0, 0, flags)
                   for lo, hi, flags in specs]
        self._hooks = [h for h in handles if h]
        return len(self._hooks) == len(specs)

    def _hook_location(self, pid: int) -> None:
        if self._location_hook:
            user32.UnhookWinEvent(self._location_hook)
            self._location_hook = None
        if pid:
            self._location_hook = user32.SetWinEventHook(
                EVENT_OBJECT_LOCATIONCHANGE, EVENT_OBJECT_LOCATIONCHANGE, None, self._proc,
                pid, 0, WINEVENT_OUTOFCONTEXT)

    def set_dormant(self, dormant: bool) -> None:
        """Switch between full window-tracking hooks and a minimal foreground hook + slow poll."""
        if dormant == self._dormant:
            return
        self._dormant = dormant
        if self._stopped:
            return
        if dormant:
            self._soon.stop()
            self.hwnd = self.pid = self._candidate = 0
            if not self._install_hooks(dormant=True):
                log.warning("SetWinEventHook (dormant) failed: %d", ctypes.get_last_error())
            self.poll.setTimerType(Qt.TimerType.VeryCoarseTimer)
            self.poll.setInterval(DORMANT_POLL_MS)
            self.poll.start()
        else:
            if not self._install_hooks(dormant=False):
                log.warning("SetWinEventHook (active) failed: %d", ctypes.get_last_error())
            if self.pid:
                self._hook_location(self.pid)
            self.poll.setTimerType(Qt.TimerType.CoarseTimer)
            self.poll.setInterval(ACTIVE_POLL_MS)
            self.poll.start()

    def stop(self) -> None:
        self._stopped = True
        self._soon.stop()
        self.poll.stop()
        self._unhook_all()

    def _on_event(self, _hook, event, hwnd, id_object, id_child, _thread, _time):
        if not hwnd or id_object != 0 or id_child != 0:
            return  # whole windows only, not carets, cursors or child objects
        if self._dormant:
            if (event == EVENT_SYSTEM_FOREGROUND and user32.GetAncestor(hwnd, GA_ROOT) == hwnd
                    and _is_main_candidate(hwnd) and exe_name(hwnd) == GALAXY_EXE):
                self._candidate = int(hwnd)
                self._soon.start()
            return
        if event == EVENT_OBJECT_LOCATIONCHANGE:
            if hwnd == self.hwnd:
                self.moved.emit()
            return
        if event == EVENT_SYSTEM_FOREGROUND:
            self.foreground.emit(int(hwnd))
        if hwnd == self.hwnd:
            self._soon.start()
        elif (event == EVENT_OBJECT_SHOW and user32.GetAncestor(hwnd, GA_ROOT) == hwnd
              and _is_main_candidate(hwnd)
              and ((self.pid and pid_of(hwnd) == self.pid) or exe_name(hwnd) == GALAXY_EXE)):
            self._candidate = int(hwnd)  # Galaxy showed a window: it may be a new main window
            self._soon.start()

    def sync(self) -> None:
        if self._stopped:
            return
        h = self.hwnd
        valid = bool(h and user32.IsWindow(h) and pid_of(h) == self.pid)
        if self._candidate or not valid or _text(h, user32.GetWindowTextW) != MAIN_TITLE:
            # a new Galaxy window appeared, ours went away, or we're following a side window
            h = find_galaxy_window() or (h if valid else 0)
        if not h and self._candidate and user32.IsWindow(self._candidate):
            h = self._candidate  # Galaxy's window class changed in an update: still follow it
        self._candidate = 0
        if h != self.hwnd:
            self._follow(h)
        if not h:
            state = "gone"
        elif not user32.IsWindowVisible(h):
            state = "hidden"
        elif user32.IsIconic(h):
            state = "minimized"
        else:
            state = "shown"
        if state != self.state:
            log.info("Galaxy window %s: %s -> %s", hex(h) if h else "-", self.state, state)
            self.state = state
            self.state_changed.emit(state)

    def _follow(self, h: int) -> None:
        self.hwnd = h
        pid = pid_of(h) if h else 0
        if pid != self.pid:
            if self._dormant:
                self._hook_location(0)
            else:
                self._hook_location(pid)
            self.pid = pid
