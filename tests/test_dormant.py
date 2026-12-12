"""Tests for dormant/relaunch lifecycle in app.Companion and galaxy_window.GalaxyWatcher.

No real Win32 windows, hooks, registry keys or Galaxy processes are touched.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication, QObject, QSettings, Qt, QTimer, Signal

from galaxy_roulette import app as app_mod
from galaxy_roulette import galaxy_window as gw
from galaxy_roulette import launcher
from galaxy_roulette.library import Game


@pytest.fixture(scope="module")
def qcore():
    inst = QCoreApplication.instance()
    if inst is None:
        inst = QCoreApplication([])
    return inst


class _FakeSignals(QObject):
    done = Signal(str, object)


class _FakeImages(QObject):
    ready = Signal(str)
    closing = False
    instances: list["_FakeImages"] = []

    def __init__(self):
        super().__init__()
        self.images: dict = {}
        self.signals = _FakeSignals()
        self.signals.done.connect(self._done)
        self.shut_down = False
        self.deleted = False
        _FakeImages.instances.append(self)

    def _done(self, ident, img) -> None:
        self.images[ident] = img

    def shutdown(self) -> None:
        self.shut_down = True
        _FakeImages.closing = True

    def deleteLater(self) -> None:
        self.deleted = True


class _FakeTimer:
    def __init__(self):
        self.stopped = 0

    def stop(self) -> None:
        self.stopped += 1


class _FakePopup(QObject):
    collapse_requested = Signal()
    filter_changed = Signal(str, str)
    skip_recent_changed = Signal(bool)
    instances: list["_FakePopup"] = []

    def __init__(self, images):
        super().__init__()
        self.images = images
        self.hwnd = 1000 + len(_FakePopup.instances)
        self.visible = False
        self.owner = 0
        self.qss = ""
        self.opacity = 1.0
        self.games: list[Game] = []
        self.redock = lambda: None
        self.idle_timer = _FakeTimer()
        self.art_anim = _FakeTimer()
        self.cancelled = 0
        self.reset_count = 0
        self.closed = False
        self.deleted = False
        self.spun = 0
        self.docked_to: list[int] = []
        _FakePopup.instances.append(self)

    def setStyleSheet(self, qss: str) -> None:
        self.qss = qss

    def isVisible(self) -> bool:
        return self.visible

    def show(self) -> None:
        self.visible = True

    def hide(self) -> None:
        self.visible = False

    def close(self) -> None:
        self.closed = True
        self.visible = False

    def deleteLater(self) -> None:
        self.deleted = True

    def attach(self, owner: int) -> None:
        self.owner = owner

    def dock(self, galaxy: int, slide: float = 0.0) -> None:
        self.docked_to.append(galaxy)

    def setWindowOpacity(self, v: float) -> None:
        self.opacity = v

    def set_games(self, games, kind, value, skip_recent) -> None:
        self.games = list(games)

    def spin(self) -> None:
        self.spun += 1

    def cancel(self) -> None:
        self.cancelled += 1

    def reset(self) -> None:
        self.reset_count += 1


class _FakeDice(QObject):
    clicked = Signal()
    instances: list["_FakeDice"] = []

    def __init__(self):
        super().__init__()
        self.hwnd = 2000 + len(_FakeDice.instances)
        self.visible = False
        self.owner = 0
        self.redock = lambda: None
        self.anim = _FakeTimer()
        self.closed = False
        self.deleted = False
        self.docked_to: list[int] = []
        _FakeDice.instances.append(self)

    def isVisible(self) -> bool:
        return self.visible

    def show(self) -> None:
        self.visible = True

    def hide(self) -> None:
        self.visible = False

    def close(self) -> None:
        self.closed = True
        self.visible = False

    def deleteLater(self) -> None:
        self.deleted = True

    def attach(self, owner: int) -> None:
        self.owner = owner

    def dock(self, galaxy: int, slide: float = 0.0) -> None:
        self.docked_to.append(galaxy)


class _FakeIpc(QObject):
    show_requested = Signal()
    hotkey = Signal()

    def __init__(self):
        super().__init__()
        self.hotkey_on = False
        self.hotkey_calls: list[bool] = []

    def set_hotkey(self, on: bool) -> None:
        self.hotkey_on = on
        self.hotkey_calls.append(on)


class _FakeWatcher(QObject):
    state_changed = Signal(str)
    moved = Signal()
    foreground = Signal(int)

    def __init__(self):
        super().__init__()
        self.hwnd = 0
        self.pid = 0
        self.state = "gone"
        self.dormant = False
        self.stopped = False
        self.sync_calls = 0
        self.on_sync = None

    def set_dormant(self, dormant: bool) -> None:
        self.dormant = dormant

    def stop(self) -> None:
        self.stopped = True

    def sync(self) -> None:
        self.sync_calls += 1
        if self.on_sync is not None:
            self.on_sync()

    def transition(self, state: str, hwnd: int = 0, pid: int = 0) -> None:
        self.hwnd = hwnd if state != "gone" else 0
        self.pid = pid if state != "gone" else 0
        self.state = state
        self.state_changed.emit(state)


@pytest.fixture
def env(qcore, tmp_path, monkeypatch):
    _FakeImages.instances.clear()
    _FakeImages.closing = False
    _FakePopup.instances.clear()
    _FakeDice.instances.clear()

    sample = [Game("gog_1", "Witcher", installed=True)]
    monkeypatch.setattr(app_mod, "Images", _FakeImages)
    monkeypatch.setattr(app_mod, "Popup", _FakePopup)
    monkeypatch.setattr(app_mod, "DiceButton", _FakeDice)
    monkeypatch.setattr(app_mod, "load_games", lambda: sample)
    monkeypatch.setattr(app_mod, "animations_enabled", lambda: False)
    monkeypatch.setattr(gw, "fullscreen_in_front", lambda _pid=0: False)
    monkeypatch.setattr(gw, "pid_of", lambda hwnd: 555 if hwnd in (101, 202) else 0)
    monkeypatch.setattr(gw.user32, "GetForegroundWindow", lambda: 0)
    trimmed = []
    monkeypatch.setattr(gw, "trim_working_set", lambda: trimmed.append(True))
    launched = []
    monkeypatch.setattr(launcher, "find_galaxy", lambda: Path("C:/GOG/GalaxyClient.exe"))
    monkeypatch.setattr(app_mod.subprocess, "Popen", lambda *a, **kw: launched.append((a, kw)))

    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    ipc = _FakeIpc()
    watcher = _FakeWatcher()
    notices: list[str] = []
    dormant_events: list[bool] = []
    comp = app_mod.Companion(notices.append, qss="QWidget { color: white; }",
                             settings=settings, ipc=ipc, watcher=watcher)
    comp.dormant_changed.connect(dormant_events.append)
    yield {
        "comp": comp,
        "watcher": watcher,
        "ipc": ipc,
        "notices": notices,
        "dormant_events": dormant_events,
        "trimmed": trimmed,
        "launched": launched,
    }
    comp.stop()
    _FakeImages.closing = False


def test_quit_timer_only_starts_after_galaxy_seen(env):
    comp, watcher = env["comp"], env["watcher"]
    watcher.transition("gone")
    assert not comp.quit_timer.isActive()
    comp._galaxy_gone_for_good()
    assert not comp.dormant
    assert env["dormant_events"] == []


def test_galaxy_quit_enters_dormant_after_grace_and_tears_down(env):
    comp, watcher = env["comp"], env["watcher"]
    first_popup, first_dice, first_images = comp.popup, comp.dice, comp.images
    assert first_popup.qss == "QWidget { color: white; }"

    watcher.transition("shown", hwnd=101, pid=555)
    assert comp.seen_galaxy
    assert first_popup.isVisible()

    watcher.transition("gone")
    assert comp.quit_timer.isActive()
    assert not comp.dormant
    assert env["dormant_events"] == []

    # simulate the 30 s grace timer expiring
    comp.quit_timer.stop()
    comp._galaxy_gone_for_good()

    assert comp.dormant
    assert env["dormant_events"] == [True]
    assert watcher.dormant
    assert comp.popup is None and comp.dice is None and comp.images is None
    assert first_popup.closed and first_popup.deleted
    assert first_dice.closed and first_dice.deleted
    assert first_images.deleted
    assert not _FakeImages.closing  # closing is only set on real Quit, not dormancy
    assert not env["ipc"].hotkey_on
    assert env["trimmed"] == [True]


def test_galaxy_restart_within_grace_cancels_dormancy(env):
    comp, watcher = env["comp"], env["watcher"]
    watcher.transition("shown", hwnd=101, pid=555)
    watcher.transition("gone")
    assert comp.quit_timer.isActive()

    # Galaxy comes back before 30 s (e.g. self-update)
    watcher.transition("shown", hwnd=202, pid=555)
    assert not comp.quit_timer.isActive()
    assert not comp.dormant
    assert env["dormant_events"] == []
    assert comp.popup is not None and comp.popup.isVisible()


def test_galaxy_hidden_in_tray_does_not_go_dormant(env):
    comp, watcher = env["comp"], env["watcher"]
    watcher.transition("shown", hwnd=101, pid=555)
    watcher.transition("hidden", hwnd=101, pid=555)
    assert not comp.quit_timer.isActive()
    assert not comp.dormant
    assert comp.armed


def test_reopening_galaxy_wakes_and_behaves_like_fresh_start(env, monkeypatch):
    comp, watcher = env["comp"], env["watcher"]
    watcher.transition("shown", hwnd=101, pid=555)
    comp.collapse()  # folded to dice in first session
    assert comp.mode == "dice"

    watcher.transition("gone")
    comp.quit_timer.stop()
    comp._galaxy_gone_for_good()
    assert comp.dormant

    # Galaxy reopens later in the same Windows session and is in front
    monkeypatch.setattr(gw.user32, "GetForegroundWindow", lambda: 202)
    watcher.transition("shown", hwnd=202, pid=555)

    assert not comp.dormant
    assert not watcher.dormant
    assert env["dormant_events"] == [True, False]
    assert comp.popup is not None and comp.dice is not None and comp.images is not None
    assert comp.popup.qss == "QWidget { color: white; }"
    assert comp.popup.owner == 202
    assert comp.popup.isVisible()
    assert comp.mode == "popup"
    assert env["ipc"].hotkey_on


def test_reopening_galaxy_hidden_or_minimized_wakes_armed(env):
    comp, watcher = env["comp"], env["watcher"]
    watcher.transition("shown", hwnd=101, pid=555)
    watcher.transition("gone")
    comp.quit_timer.stop()
    comp._galaxy_gone_for_good()
    assert comp.dormant

    # Galaxy starts hidden in tray, then user opens its window
    watcher.transition("hidden", hwnd=202, pid=555)
    assert not comp.dormant
    assert not watcher.dormant
    assert comp.seen_galaxy
    assert comp.armed
    assert not comp.popup.isVisible()

    watcher.transition("shown", hwnd=202, pid=555)
    assert comp.popup.isVisible()

    # second cycle: goes dormant again, wakes into minimized, then restores
    watcher.transition("gone")
    comp.quit_timer.stop()
    comp._galaxy_gone_for_good()
    assert comp.dormant

    watcher.transition("minimized", hwnd=202, pid=555)
    assert not comp.dormant
    assert comp.armed
    assert not comp.popup.isVisible()

    watcher.transition("shown", hwnd=202, pid=555)
    assert comp.popup.isVisible()


def test_second_launch_while_dormant_wakes_and_launches_galaxy(env):
    comp, watcher, ipc = env["comp"], env["watcher"], env["ipc"]
    watcher.transition("shown", hwnd=101, pid=555)
    watcher.transition("gone")
    comp.quit_timer.stop()
    comp._galaxy_gone_for_good()
    assert comp.dormant

    # user runs GalaxyRoulette.exe manually while dormant and Galaxy is closed
    ipc.show_requested.emit()
    assert not comp.dormant
    assert not watcher.dormant
    assert env["dormant_events"] == [True, False]
    assert watcher.sync_calls == 1
    assert len(env["launched"]) == 1
    assert comp.armed and not comp.pending_spin

    # Galaxy opens in response
    watcher.transition("shown", hwnd=202, pid=555)
    assert comp.popup.isVisible()


def test_second_launch_while_dormant_when_galaxy_already_open(env):
    comp, watcher, ipc = env["comp"], env["watcher"], env["ipc"]
    comp.set_popup_on_open(False)
    watcher.transition("shown", hwnd=101, pid=555)
    watcher.transition("gone")
    comp.quit_timer.stop()
    comp._galaxy_gone_for_good()
    assert comp.dormant

    # Galaxy is already shown when sync() runs on manual launch
    watcher.on_sync = lambda: watcher.transition("shown", hwnd=202, pid=555)
    ipc.show_requested.emit()
    assert not comp.dormant
    assert comp.popup.isVisible()  # explicit launch shows the panel even if popup_on_open is False
    assert env["launched"] == []


def test_tray_quit_stops_everything_without_going_dormant(env):
    comp, watcher = env["comp"], env["watcher"]
    images = comp.images
    watcher.transition("shown", hwnd=101, pid=555)
    watcher.transition("gone")
    assert comp.quit_timer.isActive()

    comp.stop()
    assert not comp.quit_timer.isActive()
    assert watcher.stopped
    assert images.shut_down
    assert not comp.dormant
    assert env["dormant_events"] == []


def test_actions_while_dormant_are_safe(env):
    comp, watcher = env["comp"], env["watcher"]
    watcher.transition("shown", hwnd=101, pid=555)
    watcher.transition("gone")
    comp.quit_timer.stop()
    comp._galaxy_gone_for_good()
    assert comp.dormant

    comp.set_show_dice(False)
    comp._galaxy_moved()
    comp._foreground(101)
    watcher.transition("gone")
    assert comp.dormant
    assert not env["ipc"].hotkey_on
    comp.stop()
    assert _FakeImages.closing


# ---------- GalaxyWatcher dormant mode (no real Win32 calls) ----------

def test_watcher_switches_hooks_and_poll_on_dormant(qcore, monkeypatch):
    installed: list[tuple[int, int, int, int]] = []
    unhooked: list[int] = []
    next_handle = iter(range(10, 100))

    def fake_set_hook(lo, hi, _mod, _proc, pid, _tid, flags):
        h = next(next_handle)
        installed.append((h, lo, hi, pid, flags))
        return h

    def fake_unhook(h):
        unhooked.append(h)
        return 1

    monkeypatch.setattr(gw.user32, "SetWinEventHook", fake_set_hook)
    monkeypatch.setattr(gw.user32, "UnhookWinEvent", fake_unhook)
    monkeypatch.setattr(gw.user32, "IsWindow", lambda h: h == 500)
    monkeypatch.setattr(gw.user32, "IsWindowVisible", lambda h: h == 500)
    monkeypatch.setattr(gw.user32, "IsIconic", lambda h: False)
    monkeypatch.setattr(gw, "pid_of", lambda h: 777 if h == 500 else 0)
    monkeypatch.setattr(gw, "find_galaxy_window", lambda: 500)
    monkeypatch.setattr(gw, "_text", lambda h, _g: gw.MAIN_TITLE if h == 500 else "")

    watcher = gw.GalaxyWatcher()
    try:
        assert len(installed) == 3  # FOREGROUND, MINIMIZE, DESTROY..HIDE
        assert watcher.poll.interval() == gw.ACTIVE_POLL_MS

        watcher.sync()
        assert watcher.state == "shown"
        assert len(installed) == 4  # + LOCATIONCHANGE for pid 777
        assert installed[-1][1] == gw.EVENT_OBJECT_LOCATIONCHANGE
        assert installed[-1][3] == 777

        # go dormant: all 4 hooks removed, only 1 FOREGROUND hook installed, slow VeryCoarseTimer
        watcher.set_dormant(True)
        assert watcher.dormant
        assert len(unhooked) == 4
        assert len(installed) == 5
        _, lo, hi, pid, flags = installed[-1]
        assert (lo, hi, pid) == (gw.EVENT_SYSTEM_FOREGROUND, gw.EVENT_SYSTEM_FOREGROUND, 0)
        assert flags == (gw.WINEVENT_OUTOFCONTEXT | gw.WINEVENT_SKIPOWNPROCESS)
        assert watcher.poll.interval() == gw.DORMANT_POLL_MS
        assert watcher.poll.timerType() == Qt.TimerType.VeryCoarseTimer
        assert watcher.hwnd == 0 and watcher.pid == 0

        # wake back up: dormant hook removed, 3 active hooks restored, 2 s poll restored
        watcher.pid = 777
        watcher.set_dormant(False)
        assert not watcher.dormant
        assert len(unhooked) == 5
        assert watcher.poll.interval() == gw.ACTIVE_POLL_MS
        assert watcher.poll.timerType() == Qt.TimerType.CoarseTimer
        # 3 active hooks + 1 location hook for pid 777
        assert len(installed) == 9
        assert installed[-1][1] == gw.EVENT_OBJECT_LOCATIONCHANGE
        assert installed[-1][3] == 777
    finally:
        watcher.stop()
    assert len(unhooked) == 9


def test_watcher_dormant_foreground_event_filters_non_galaxy(qcore, monkeypatch):
    next_handle = iter(range(1, 50))
    monkeypatch.setattr(gw.user32, "SetWinEventHook", lambda *a: next(next_handle))
    monkeypatch.setattr(gw.user32, "UnhookWinEvent", lambda h: 1)
    monkeypatch.setattr(gw.user32, "GetAncestor", lambda h, _f: h)
    monkeypatch.setattr(gw, "_is_main_candidate", lambda h: h in (111, 222))
    monkeypatch.setattr(gw, "exe_name", lambda h: gw.GALAXY_EXE if h == 222 else "chrome.exe")

    watcher = gw.GalaxyWatcher()
    try:
        fg_events: list[int] = []
        watcher.foreground.connect(fg_events.append)
        watcher.set_dormant(True)
        watcher._soon.stop()

        # non-Galaxy foreground switch: ignored completely
        watcher._on_event(0, gw.EVENT_SYSTEM_FOREGROUND, 111, 0, 0, 0, 0)
        assert fg_events == []
        assert watcher._candidate == 0
        assert not watcher._soon.isActive()

        # Galaxy foreground switch: schedules sync with candidate
        watcher._on_event(0, gw.EVENT_SYSTEM_FOREGROUND, 222, 0, 0, 0, 0)
        assert fg_events == []
        assert watcher._candidate == 222
        assert watcher._soon.isActive()
    finally:
        watcher.stop()


def test_stopped_watcher_ignores_set_dormant_and_sync(qcore, monkeypatch):
    hook_calls: list[int] = []
    monkeypatch.setattr(gw.user32, "SetWinEventHook", lambda *a: hook_calls.append(1) or len(hook_calls))
    monkeypatch.setattr(gw.user32, "UnhookWinEvent", lambda h: 1)
    monkeypatch.setattr(gw, "find_galaxy_window", lambda: 999)

    watcher = gw.GalaxyWatcher()
    watcher.stop()
    before = len(hook_calls)
    watcher.state = "shown"
    watcher.set_dormant(True)
    watcher.set_dormant(False)
    watcher.sync()
    assert len(hook_calls) == before
    assert not watcher.poll.isActive()
    assert watcher.state == "shown"
    assert isinstance(watcher._soon, QTimer)
