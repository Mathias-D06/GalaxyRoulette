"""Tests for security hardening and feature/bug fixes across Galaxy Roulette."""
from __future__ import annotations

import io
import json
import socket
import sqlite3
import urllib.request
from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtWidgets import QApplication

from galaxy_roulette import launcher, library as lib, popup, theme, tray


@pytest.fixture(scope="module")
def qapp():
    inst = QApplication.instance()
    if inst is None:
        inst = QApplication([])
    return inst


# ---------- launcher.py: release key & URI injection ----------

@pytest.mark.parametrize("good", [
    "gog_1207658924",
    "steam_1245620",
    "epic_Fowl",
    "epic_a1b2c3d4-e5f6-7890",
    "msstore_App.Name:1",
    "generic_01234567-89ab-cdef-0123-456789abcdef",
])
def test_validate_release_key_accepts_valid(good):
    assert launcher.validate_release_key(good) == good


@pytest.mark.parametrize("bad", [
    "",
    "gog_123 /command=evil",
    "gog_123?foo=bar",
    "gog_123#frag",
    "gog_123&x=1",
    "../../etc/passwd",
    "gog_../evil",
    "gog_123\\evil",
    'gog_123" --flag',
    "gog_123\nmalicious",
    "-leading-dash",
    "a" * 300,
])
def test_validate_release_key_rejects_injection(bad):
    with pytest.raises(ValueError):
        launcher.validate_release_key(bad)


def test_open_in_galaxy_encodes_and_validates(monkeypatch):
    opened: list[str] = []
    monkeypatch.setattr(launcher.os, "startfile", lambda url: opened.append(url), raising=False)
    launcher.open_in_galaxy("msstore_App.Name:1")
    assert opened == ["goggalaxy://openGameView/msstore_App.Name%3A1"]
    with pytest.raises(ValueError):
        launcher.open_in_galaxy("gog_1?inject=1")
    assert len(opened) == 1


def test_launch_validates_before_spawning(monkeypatch):
    spawned = []
    monkeypatch.setattr(launcher, "find_galaxy", lambda: Path("C:/GOG/GalaxyClient.exe"))
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda *a, **kw: spawned.append(a))
    with pytest.raises(ValueError):
        launcher.launch("gog_1 /evil", installed=True)
    assert spawned == []


# ---------- library.py: path traversal, config.json, type coercion, WAL retry ----------

def test_webcache_path_traversal_blocked(tmp_path):
    storage = tmp_path / "storage"
    storage.mkdir()
    con = sqlite3.connect(storage / lib.DB_NAME)
    con.executescript("""
        CREATE TABLE LibraryReleases (id INTEGER PRIMARY KEY, userId INTEGER, releaseKey TEXT);
        CREATE TABLE GamePieceTypes (id INTEGER PRIMARY KEY, type TEXT);
        CREATE TABLE GamePieces (releaseKey TEXT, gamePieceTypeId INTEGER, userId INTEGER, value TEXT, languageId INTEGER);
        CREATE TABLE WebCache (id INTEGER PRIMARY KEY, releaseKey TEXT, userId INTEGER);
        CREATE TABLE WebCacheResourceTypes (id INTEGER PRIMARY KEY, type TEXT);
        CREATE TABLE WebCacheResources (webCacheId INTEGER, webCacheResourceTypeId INTEGER, filename TEXT);
    """)
    con.execute("INSERT INTO GamePieceTypes VALUES (1, 'title')")
    con.execute("INSERT INTO WebCacheResourceTypes VALUES (1, 'verticalCover'), (2, 'background')")
    con.execute("INSERT INTO LibraryReleases VALUES (1, 42, 'gog_1')")
    con.execute("INSERT INTO LibraryReleases VALUES (2, 42, 'gog_2')")
    con.execute("INSERT INTO GamePieces VALUES ('gog_1', 1, 42, ?, 1)", (json.dumps({"title": "One"}),))
    con.execute("INSERT INTO GamePieces VALUES ('gog_2', 1, 42, ?, 1)", (json.dumps({"title": "Two"}),))
    # Traversal attempt and absolute path attempt
    con.execute("INSERT INTO WebCache VALUES (1, 'gog_1', 42)")
    con.execute("INSERT INTO WebCacheResources VALUES (1, 1, '../../secret.txt')")
    con.execute("INSERT INTO WebCacheResources VALUES (1, 2, 'C:\\\\Windows\\\\win.ini')")
    # Legitimate filename
    con.execute("INSERT INTO WebCache VALUES (2, 'gog_2', 42)")
    con.execute("INSERT INTO WebCacheResources VALUES (2, 1, 'good_cover.webp')")
    con.commit()
    con.close()

    by_key = {g.release_key: g for g in lib.load_games(storage, check_paths=False)}
    assert by_key["gog_1"].cover_file is None
    assert by_key["gog_1"].background_file is None
    assert by_key["gog_2"].cover_file == tmp_path / "webcache" / "42" / "gog" / "2" / "good_cover.webp"


def test_galaxy_storage_rejects_unc_and_handles_bom(tmp_path, monkeypatch):
    galaxy_data = tmp_path / "Galaxy"
    galaxy_data.mkdir()
    default_storage = galaxy_data / "storage"
    default_storage.mkdir()
    custom_storage = tmp_path / "custom_storage"
    custom_storage.mkdir()
    (custom_storage / lib.DB_NAME).write_bytes(b"")

    monkeypatch.setattr(lib, "GALAXY_DATA", galaxy_data)
    monkeypatch.setattr(lib, "DEFAULT_STORAGE", default_storage)

    # UNC path must be ignored
    (galaxy_data / "config.json").write_text(
        json.dumps({"storagePath": r"\\evil-server\share\storage"}), encoding="utf-8")
    assert lib.galaxy_storage() == default_storage

    # Local path in UTF-8 with BOM must work
    (galaxy_data / "config.json").write_text(
        json.dumps({"storagePath": str(custom_storage)}), encoding="utf-8-sig")
    assert lib.galaxy_storage() == custom_storage


def test_library_coerces_malformed_types_and_retries_db_error(tmp_path, monkeypatch):
    storage = tmp_path / "storage"
    storage.mkdir()
    con = sqlite3.connect(storage / lib.DB_NAME)
    con.executescript("""
        CREATE TABLE LibraryReleases (id INTEGER PRIMARY KEY, userId INTEGER, releaseKey TEXT);
        CREATE TABLE GamePieceTypes (id INTEGER PRIMARY KEY, type TEXT);
        CREATE TABLE GamePieces (releaseKey TEXT, gamePieceTypeId INTEGER, userId INTEGER, value TEXT, languageId INTEGER);
        CREATE TABLE GameTimes (userId INTEGER, releaseKey TEXT, minutesInGame INTEGER);
    """)
    con.executemany("INSERT INTO GamePieceTypes VALUES (?, ?)", [(1, "title"), (2, "myAchievementsCount")])
    con.execute("INSERT INTO LibraryReleases VALUES (1, 1, 'gog_1')")
    con.execute("INSERT INTO LibraryReleases VALUES (2, 1, 'gog_2')")
    con.execute("INSERT INTO GamePieces VALUES ('gog_1', 1, 1, ?, 1)", (json.dumps({"title": "Valid"}),))
    con.execute("INSERT INTO GamePieces VALUES ('gog_1', 2, 1, ?, 1)", (json.dumps({"all": True, "unlocked": 5}),))
    con.execute("INSERT INTO GamePieces VALUES ('gog_2', 1, 1, ?, 1)", (json.dumps({"title": 12345}),))
    con.execute("INSERT INTO GameTimes VALUES (1, 'gog_1', -50)")
    con.commit()
    con.close()

    calls = 0
    real_once = lib._load_games_once

    def flaky_once(s, check_paths):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise sqlite3.DatabaseError("database disk image is malformed")
        return real_once(s, check_paths)

    monkeypatch.setattr(lib, "_load_games_once", flaky_once)
    monkeypatch.setattr(lib.time, "sleep", lambda _s: None)
    games = lib.load_games(storage, check_paths=False)
    assert calls == 2
    assert len(games) == 1
    assert games[0].title == "Valid"
    assert games[0].achievements is None  # bool True must not pass as int total
    assert games[0].minutes_played == 0   # negative minutes clamped to 0


# ---------- popup.py: SSRF, scheme, redirects, size/pixel limits, cache pruning ----------

def _fake_addrinfo(ip: str):
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    return [(family, socket.SOCK_STREAM, 6, "", (ip, 443))]


@pytest.mark.parametrize("url", [
    "file:///C:/Windows/win.ini",
    "http://images.gog-statics.com/cover.webp",
    "ftp://images.gog-statics.com/cover.webp",
    "data:image/png;base64,AAAA",
    "https://user:pass@images.gog-statics.com/cover.webp",
    "https://images.gog-statics.com:8443/cover.webp",
    "https:///no-host.webp",
    "",
])
def test_validate_image_url_rejects_bad_urls(url):
    with pytest.raises(ValueError):
        popup.validate_image_url(url)


@pytest.mark.parametrize("ip", [
    "127.0.0.1",
    "10.0.0.1",
    "192.168.1.5",
    "169.254.169.254",
    "0.0.0.0",
    "::1",
    "::ffff:127.0.0.1",
    "::ffff:169.254.169.254",
    "fc00::1",
])
def test_validate_image_url_blocks_non_public_ips(ip, monkeypatch):
    monkeypatch.setattr(popup.socket, "getaddrinfo", lambda *a, **kw: _fake_addrinfo(ip))
    with pytest.raises(ValueError):
        popup.validate_image_url("https://example.com/cover.webp")


def test_validate_image_url_allows_public_https(monkeypatch):
    monkeypatch.setattr(popup.socket, "getaddrinfo", lambda *a, **kw: _fake_addrinfo("93.184.216.34"))
    assert popup.validate_image_url("https://images.gog-statics.com/cover.webp") == \
        "https://images.gog-statics.com/cover.webp"


def test_safe_redirect_handler_blocks_downgrade_and_ssrf(monkeypatch):
    monkeypatch.setattr(popup.socket, "getaddrinfo", lambda host, *a, **kw: (
        _fake_addrinfo("127.0.0.1") if host == "internal.local" else _fake_addrinfo("93.184.216.34")))
    handler = popup._SafeRedirectHandler()
    req = urllib.request.Request("https://images.gog-statics.com/a.webp")
    for target in ("http://images.gog-statics.com/a.webp", "file:///C:/Windows/win.ini",
                   "https://internal.local/secret"):
        with pytest.raises(ValueError):
            handler.redirect_request(req, None, 302, "Found", {}, target)


def test_image_job_enforces_size_limit_and_cleans_part(tmp_path, monkeypatch):
    monkeypatch.setattr(popup, "COVER_CACHE", tmp_path / "covers")
    monkeypatch.setattr(popup, "MAX_IMAGE_BYTES", 64)
    monkeypatch.setattr(popup.socket, "getaddrinfo", lambda *a, **kw: _fake_addrinfo("93.184.216.34"))

    class _HugeResp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, n=-1):
            return b"x" * (65 if n < 0 or n >= 65 else n)

    class _FakeOpener:
        def open(self, req, timeout=8):
            return _HugeResp()

    monkeypatch.setattr(popup, "_safe_opener", lambda: _FakeOpener())
    signals = popup._ImageSignals()
    job = popup._ImageJob("cover:gog_1", None, "https://images.gog-statics.com/huge.webp", False, signals)
    with pytest.raises(ValueError, match="size limit"):
        job._bytes()


def test_image_job_blocks_pixel_bomb(qapp, tmp_path, monkeypatch):
    # Create a tiny compressed PNG whose dimensions exceed a lowered pixel cap
    buf = io.BytesIO()
    Image.new("RGB", (200, 200), (0, 0, 0)).save(buf, format="PNG")
    img_file = tmp_path / "bomb.png"
    img_file.write_bytes(buf.getvalue())

    monkeypatch.setattr(popup, "MAX_IMAGE_PIXELS", 10_000)
    results = []
    signals = popup._ImageSignals()
    signals.done.connect(lambda ident, qimg: results.append((ident, qimg)))
    job = popup._ImageJob("cover:gog_1", img_file, None, False, signals)
    job.run()
    assert len(results) == 1
    assert results[0][1].isNull()


def test_prune_cover_cache_bounds_files_and_keeps_part(tmp_path, monkeypatch):
    cache = tmp_path / "covers"
    cache.mkdir()
    monkeypatch.setattr(popup, "COVER_CACHE", cache)
    monkeypatch.setattr(popup, "MAX_CACHE_FILES", 2)
    monkeypatch.setattr(popup, "MAX_CACHE_BYTES", 10_000)
    for i in range(4):
        p = cache / f"{i}.img"
        p.write_bytes(b"data")
        # deterministic mtimes
        t = 1000 + i * 10
        popup.os.utime(p, (t, t))
    part = cache / "in_progress.img.part"
    part.write_bytes(b"tmp")

    popup._prune_cover_cache()
    remaining = sorted(p.name for p in cache.iterdir())
    assert remaining == ["2.img", "3.img", "in_progress.img.part"]


# ---------- theme.py: QSS injection ----------

def test_qss_sanitizes_font_family():
    out = theme.qss('Evil"; } QWidget { background: red; } /*')
    assert "Evil" not in out
    assert f'font-family: "{theme.TOKENS["font_fallback"]}";' in out
    assert 'font-family: "LatoWeb";' in theme.qss("LatoWeb")


# ---------- popup.py: UX fixes (filter switch, consecutive dupes, null guard) ----------

def test_popup_filter_switch_and_no_consecutive_duplicate(qapp, monkeypatch):
    monkeypatch.setattr(popup, "animations_enabled", lambda: False)
    imgs = popup.Images()
    p = popup.Popup(imgs)
    try:
        g1 = lib.Game("gog_1", "Alpha", installed=True, minutes_played=100)
        g2 = lib.Game("gog_2", "Beta", installed=True, minutes_played=200)
        p.set_games([g1, g2], lib.INSTALLED, "", False)
        p.current = g1
        p._set_state("held")
        assert p.again_btn.isEnabled()

        # Switch filter to Unplayed (0 games): Spin again must disable
        unplayed_idx = next(i for i in range(p.combo.count()) if p.combo.itemData(i)[0] == lib.UNPLAYED)
        p._combo_picked(unplayed_idx)
        assert not p.again_btn.isEnabled()

        # Switch back to Installed (2 games): Spin again must re-enable
        installed_idx = next(i for i in range(p.combo.count()) if p.combo.itemData(i)[0] == lib.INSTALLED)
        p._combo_picked(installed_idx)
        assert p.again_btn.isEnabled()

        # Both games already in recent: spin must NOT pick current (g1) immediately again
        p.recent.clear()
        p.recent.extend(["gog_1", "gog_2"])
        p.current = g1
        p._set_state("held")
        p.spin()
        assert p.target == g2

        # Null guard in _countdown_step
        p.current = None
        p._countdown_step()
        assert not p.tick.isActive()
    finally:
        p.close()
        imgs.shutdown()


# ---------- tray.py: mutex error codes ----------

def test_already_running_treats_access_denied_as_running(monkeypatch):
    monkeypatch.setattr(tray.kernel32, "CreateMutexW", lambda *a: 0)
    monkeypatch.setattr(tray.ctypes, "get_last_error", lambda: 5)
    assert tray.already_running() is True
    monkeypatch.setattr(tray.ctypes, "get_last_error", lambda: 183)
    assert tray.already_running() is True
    monkeypatch.setattr(tray.ctypes, "get_last_error", lambda: 0)
    assert tray.already_running() is False
