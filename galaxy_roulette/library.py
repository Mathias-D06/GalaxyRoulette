"""Reads the games list out of GOG Galaxy 2.0's local database.

Galaxy keeps everything in C:\\ProgramData\\GOG.com\\Galaxy\\storage\\galaxy-2.0.db (SQLite, WAL
mode). Galaxy holds it open while it runs, so we copy the database (and its -wal file, which holds
recent changes) to a temp folder and read the copy. That way we never lock or touch Galaxy's own
file.

The schema isn't documented and GOG can change it, so every query here is written to fail soft:
a missing table just means fewer games, not a crash.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import tempfile
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

MINE = "(:user IS NULL OR userId = :user)"  # this account's rows (all rows if the account is unknown)
GALAXY_DATA = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "GOG.com" / "Galaxy"
DEFAULT_STORAGE = GALAXY_DATA / "storage"
DB_NAME = "galaxy-2.0.db"

# Platforms whose games can't run on a PC, so whole-library mode leaves them out.
CONSOLE_PLATFORMS = {
    "psn", "psx", "ps2", "ps3", "ps4", "ps5", "psp", "psvita",
    "nswitch", "nwiiu", "nwii", "ncube", "ngameboy", "nds", "3ds", "n64", "nes", "snes",
    "segag", "sega32", "segacd", "saturn", "dc", "3do", "jaguar", "sms", "gg", "pce",
    "neo", "atari", "amiga", "c64", "zx", "vision", "xboxog", "xbox360", "test",
}

PLATFORM_NAMES = {
    "gog": "GOG", "steam": "Steam", "epic": "Epic Games", "xboxone": "Xbox", "uplay": "Ubisoft",
    "ubisoft": "Ubisoft", "origin": "EA", "ea": "EA", "battlenet": "Battle.net",
    "generic": "Added manually", "amazon": "Amazon", "itch": "itch.io", "humble": "Humble",
    "rockstar": "Rockstar", "bethesda": "Bethesda", "paradox": "Paradox", "riot": "Riot",
    "psn": "PlayStation", "microsoft": "Microsoft Store", "msstore": "Microsoft Store",
}


@dataclass
class Game:
    release_key: str        # e.g. "steam_1245620", "epic_Fowl", "gog_1207658924"
    title: str
    installed: bool
    minutes_played: int = 0
    cover_url: str | None = None       # tall box art
    background_url: str | None = None  # wide art, shown blurred behind the card
    cover_file: Path | None = None       # Galaxy's own cached copies (webcache), when it has them
    background_file: Path | None = None
    last_played: datetime | None = None
    achievements: tuple[int, int] | None = None  # (unlocked, total)
    tags: tuple[str, ...] = field(default_factory=tuple)  # the user's own Galaxy tags

    @property
    def platform(self) -> str:
        return self.release_key.split("_", 1)[0]

    @property
    def platform_name(self) -> str:
        return PLATFORM_NAMES.get(self.platform, self.platform.capitalize())

    @property
    def playtime_text(self) -> str:
        m = self.minutes_played
        if m <= 0:
            return "Never played"
        if m < 60:
            return f"{m} min played"
        hours = m / 60
        return f"{hours:.0f} h played" if hours >= 10 else f"{hours:.1f} h played"

    def last_played_text(self, now: datetime | None = None) -> str:
        if self.last_played is None:
            return ""
        days = ((now or datetime.now()) - self.last_played).days
        if days < 1:
            return "Last played today"
        if days < 2:
            return "Last played yesterday"
        if days < 30:
            return f"Last played {days} days ago"
        if days < 365:
            months = days // 30
            return f"Last played {months} month{'s' if months > 1 else ''} ago"
        years = days // 365
        return f"Last played {years} year{'s' if years > 1 else ''} ago"


class LibraryError(Exception):
    """Shown to the user as-is, so keep messages plain."""


def _copy_db(storage: Path) -> Path:
    src = storage / DB_NAME
    if not src.exists():
        raise LibraryError(
            "Couldn't find GOG Galaxy's library on this PC.\n"
            f"Looked for {src}.\nInstall GOG Galaxy 2.0 and sign in, then try again.")
    tmp = Path(tempfile.mkdtemp(prefix="galaxy-roulette-"))
    try:
        shutil.copy2(src, tmp / src.name)
        try:  # -shm is rebuilt by SQLite; copying it can confuse a reader
            shutil.copy2(storage / (DB_NAME + "-wal"), tmp / (DB_NAME + "-wal"))
        except FileNotFoundError:
            pass  # no -wal right now (or Galaxy just checkpointed it away)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return tmp / DB_NAME


def galaxy_storage() -> Path:
    """Where this PC's Galaxy keeps its database: config.json's storagePath, else the default."""
    try:
        raw = json.loads((GALAXY_DATA / "config.json").read_text(encoding="utf-8-sig"))
        path = raw.get("storagePath") if isinstance(raw, dict) else None
        if isinstance(path, str) and path and not path.startswith("\\\\"):
            candidate = Path(path)
            if candidate.is_dir() and (candidate / DB_NAME).is_file():
                return candidate
    except (OSError, ValueError, AttributeError):
        pass
    return DEFAULT_STORAGE


def _safe_webcache_path(webcache: Path, webcache_root: Path, *parts: str) -> Path | None:
    """Join untrusted DB path parts under webcache, rejecting traversal or absolute segments."""
    for part in parts:
        if not part or part in (".", "..") or "/" in part or "\\" in part or ":" in part or "\x00" in part:
            return None
    candidate = webcache.joinpath(*parts)
    try:
        if not candidate.resolve().is_relative_to(webcache_root):
            return None
    except (OSError, ValueError):
        return None
    return candidate


def current_user(con: sqlite3.Connection) -> int | None:
    """The account signed into Galaxy on this PC. Galaxy can keep rows for every account that
    has signed in here, and nothing names the current one, so: whoever used the client last
    (UserRecentClientLanguages.lastUsed, touched every session), else whose library synced last,
    else the only user. None (no filtering) if none of that is there."""
    for sql in ("SELECT userId FROM UserRecentClientLanguages ORDER BY lastUsed DESC LIMIT 1",
                "SELECT userId FROM GamePieceCacheUpdateDates ORDER BY updateDate DESC LIMIT 1",
                "SELECT id FROM Users"):
        rows = _rows(con, sql)
        if len(rows) == 1 and rows[0][0] is not None:
            try:
                return int(rows[0][0])
            except (TypeError, ValueError):
                continue
    return None


def _rows(con: sqlite3.Connection, sql: str, args: tuple | dict = ()) -> list[tuple]:
    try:
        return con.execute(sql, args).fetchall()
    except sqlite3.Error:
        return []


def _pieces(con: sqlite3.Connection, piece_type: str, user: int | None) -> dict[str, dict]:
    """releaseKey -> parsed JSON value for one GamePieces type ("title", "originalImages"...).
    Shared rows (no userId) and this user's rows; the user's own come last, so they win."""
    out: dict[str, dict] = {}
    for key, value in _rows(con, """
            SELECT gp.releaseKey, gp.value FROM GamePieces gp
            JOIN GamePieceTypes t ON t.id = gp.gamePieceTypeId
            WHERE t.type = :type AND (gp.userId IS NULL OR :user IS NULL OR gp.userId = :user)
            ORDER BY gp.userId IS NOT NULL""", {"type": piece_type, "user": user}):
        try:
            parsed = json.loads(value) if value else None
        except (TypeError, ValueError):
            continue
        if isinstance(parsed, dict) and parsed:  # a later empty/odd row mustn't replace a good one
            out[key] = parsed
    return out


def _installed_keys(con: sqlite3.Connection, check_paths: bool, user: int | None) -> set[str]:
    keys = {f"gog_{pid}" for (pid,) in _rows(con, "SELECT productId FROM InstalledBaseProducts")}
    keys |= {f"{name}_{pid}" for name, pid in _rows(con, """
            SELECT p.name, i.productId FROM InstalledExternalProducts i
            JOIN Platforms p ON p.id = i.platformId""")}
    # Games added by hand ("generic_...") have no install record, only a launch task pointing at
    # an exe. Count them as installed when that exe exists on this PC (it won't on the other one).
    for key, exe in _rows(con, """
            SELECT pt.gameReleaseKey, lp.executablePath FROM PlayTasks pt
            JOIN PlayTaskLaunchParameters lp ON lp.playTaskId = pt.id
            WHERE pt.gameReleaseKey LIKE 'generic_%' AND pt.isPrimary = 1
              AND (pt.userId IS NULL OR :user IS NULL OR pt.userId = :user)""", {"user": user}):
        if exe and (not check_paths or os.path.exists(exe)):
            keys.add(key)
    return keys


def load_games(storage: Path | None = None, check_paths: bool = True) -> list[Game]:
    """Every visible, non-DLC game in the signed-in user's Galaxy library."""
    storage = storage or galaxy_storage()
    last_err: Exception | None = None
    for attempt in range(2):
        try:
            return _load_games_once(storage, check_paths)
        except sqlite3.DatabaseError as e:
            last_err = e
            if attempt == 0:  # Galaxy may have checkpointed its WAL mid-copy; retry once
                time.sleep(0.15)
    raise LibraryError(f"Couldn't read GOG Galaxy's database: {last_err}")


def _load_games_once(storage: Path, check_paths: bool) -> list[Game]:
    db = _copy_db(storage)
    try:
        con = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)  # as_uri: %-encodes the path
        try:
            me = {"user": current_user(con)}
            try:
                library = {k for (k,) in con.execute(
                    f"SELECT releaseKey FROM LibraryReleases WHERE {MINE}", me).fetchall()}
            except sqlite3.OperationalError:
                library = set()
            if not library:
                raise LibraryError(
                    "Your GOG Galaxy library is empty on this PC.\n"
                    "Open Galaxy, sign in and let it sync, then try again.")
            hidden = {k for (k,) in _rows(con,
                      f"SELECT releaseKey FROM UserReleaseProperties WHERE isHidden = 1 AND {MINE}", me)}
            dlc = {k for (k,) in _rows(con,
                   "SELECT releaseKey FROM ReleaseProperties WHERE isDlc = 1")}
            installed = _installed_keys(con, check_paths, me["user"])  # this PC's installs
            titles = _pieces(con, "title", me["user"])
            original_titles = _pieces(con, "originalTitle", me["user"])
            images = _pieces(con, "originalImages", me["user"])
            minutes: dict[str, int] = {}
            for key, m in _rows(con, f"SELECT releaseKey, minutesInGame FROM GameTimes WHERE {MINE}", me):
                try:
                    mins = max(0, int(m or 0))
                except (TypeError, ValueError):
                    mins = 0
                minutes[key] = max(minutes.get(key, 0), mins)
            last_played: dict[str, datetime] = {}
            for key, when in _rows(con, "SELECT gameReleaseKey, lastPlayedDate FROM LastPlayedDates "
                                        f"WHERE {MINE}", me):
                try:
                    stamp = datetime.fromisoformat(str(when))
                except (TypeError, ValueError):
                    continue
                if stamp.tzinfo is not None:  # compare everything as local, naive time
                    stamp = stamp.astimezone().replace(tzinfo=None)
                last_played[key] = max(last_played.get(key, stamp), stamp)
            achievements = _pieces(con, "myAchievementsCount", me["user"])  # {"all": 111, "unlocked": 18}
            tags: dict[str, set[str]] = defaultdict(set)
            for key, tag in _rows(con, f"SELECT releaseKey, tag FROM UserReleaseTags WHERE {MINE}", me):
                if tag:
                    tags[key].add(str(tag))
            # Galaxy's own image cache: webcache\<userId>\<platform>\<id>\<file>. Read-only.
            cached: dict[tuple[str, str], Path] = {}
            webcache = storage.parent / "webcache"
            webcache_root = webcache.resolve()
            for key, user, kind, name in _rows(con, """
                    SELECT w.releaseKey, w.userId, t.type, r.filename FROM WebCache w
                    JOIN WebCacheResources r ON r.webCacheId = w.id
                    JOIN WebCacheResourceTypes t ON t.id = r.webCacheResourceTypeId
                    WHERE (:user IS NULL OR w.userId = :user)""", me):
                platform, _, ident = str(key).partition("_")
                if ident and name:
                    safe = _safe_webcache_path(webcache, webcache_root, str(user), platform, ident, str(name))
                    if safe is not None:
                        cached[(key, kind)] = safe
        finally:
            con.close()
    finally:
        shutil.rmtree(db.parent, ignore_errors=True)

    games: list[Game] = []
    for key in library - hidden - dlc:
        if not isinstance(key, str) or not key:
            continue
        title = (titles.get(key) or {}).get("title") or (original_titles.get(key) or {}).get("title")
        if not isinstance(title, str) or not title.strip():
            continue  # Galaxy hasn't fetched details for it yet
        if "roulette" in title.lower() and key.startswith("generic_"):
            continue  # this app, if it's been added to Galaxy as a custom game
        img = images.get(key) or {}
        ach = achievements.get(key) or {}
        total, unlocked = ach.get("all"), ach.get("unlocked")
        ach_pair: tuple[int, int] | None = None
        if isinstance(total, int) and not isinstance(total, bool) and total > 0:
            try:
                u = int(unlocked) if unlocked is not None and not isinstance(unlocked, bool) else 0
            except (TypeError, ValueError):
                u = 0
            ach_pair = (max(0, min(u, total)), total)
        cover_url = img.get("verticalCover")
        background_url = img.get("background")
        games.append(Game(
            release_key=key,
            title=title.strip(),
            installed=key in installed,
            minutes_played=minutes.get(key, 0),
            cover_url=cover_url if isinstance(cover_url, str) and cover_url else None,
            background_url=background_url if isinstance(background_url, str) and background_url else None,
            cover_file=cached.get((key, "verticalCover")),
            background_file=cached.get((key, "background")),
            last_played=last_played.get(key),
            achievements=ach_pair,
            tags=tuple(sorted(tags.get(key, ()), key=str.lower)),
        ))
    games.sort(key=lambda g: g.title.lower())
    return games


# ---------- filters ("Spin from:") ----------

INSTALLED, ALL, TAG, UNPLAYED, BACKLOG, PLATFORM = (
    "installed", "all", "tag", "unplayed", "backlog", "platform")
BACKLOG_MINUTES = 120
RECENT_DAYS = 7


def filtered(games: list[Game], kind: str = INSTALLED, value: str = "",
             skip_recent: bool = False, now: datetime | None = None) -> list[Game]:
    """The games a spin can land on. Every kind except Installed starts from the whole library
    (console-only games left out unless they're installed)."""
    if kind == INSTALLED:
        out = [g for g in games if g.installed]
    else:
        out = [g for g in games if g.installed or g.platform not in CONSOLE_PLATFORMS]
        if kind == TAG:
            out = [g for g in out if value in g.tags]
        elif kind == UNPLAYED:
            out = [g for g in out if g.minutes_played <= 0]
        elif kind == BACKLOG:
            out = [g for g in out if g.minutes_played < BACKLOG_MINUTES]
        elif kind == PLATFORM:
            out = [g for g in out if g.platform == value]
    if skip_recent:
        cutoff = (now or datetime.now()) - timedelta(days=RECENT_DAYS)
        out = [g for g in out if g.last_played is None or g.last_played < cutoff]
    return out


def pool(games: list[Game], installed_only: bool) -> list[Game]:
    """The 1.x API: Installed or Whole library."""
    return filtered(games, INSTALLED if installed_only else ALL)


def filter_options(games: list[Game]) -> list[tuple[str, str, str]]:
    """(label, kind, value) for the "Spin from:" list, in display order. Tags and platforms
    appear only when some game has them."""
    whole = filtered(games, ALL)
    opts = [("Installed", INSTALLED, ""), ("Whole library", ALL, "")]
    opts += [(f"Tag: {t}", TAG, t)
             for t in sorted({t for g in whole for t in g.tags}, key=str.lower)]
    opts += [("Unplayed", UNPLAYED, ""), ("Backlog (under 2 h)", BACKLOG, "")]
    platforms = {g.platform for g in whole}
    opts += [(PLATFORM_NAMES.get(p, p.capitalize()), PLATFORM, p)
             for p in sorted(platforms, key=lambda p: PLATFORM_NAMES.get(p, p).lower())]
    return opts
