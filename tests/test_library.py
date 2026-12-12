"""library.py against a small synthetic galaxy-2.0.db with the real table and column names."""
import json
import sqlite3
from datetime import datetime

import pytest

from galaxy_roulette import library as lib

NOW = datetime(2026, 12, 12, 12, 0, 0)
USER = 42

SCHEMA = """
CREATE TABLE LibraryReleases (id INTEGER PRIMARY KEY, userId INTEGER, releaseKey TEXT);
CREATE TABLE UserReleaseProperties (userId INTEGER, releaseKey TEXT, isHidden INTEGER, hasTagsFetched INTEGER);
CREATE TABLE ReleaseProperties (releaseKey TEXT, isDlc INTEGER, isVisibleInLibrary INTEGER, gameId TEXT);
CREATE TABLE InstalledBaseProducts (productId INTEGER, installationPath TEXT);
CREATE TABLE Platforms (id INTEGER PRIMARY KEY, name TEXT);
CREATE TABLE InstalledExternalProducts (id INTEGER PRIMARY KEY, platformId INTEGER, productId TEXT);
CREATE TABLE PlayTasks (id INTEGER PRIMARY KEY, gameReleaseKey TEXT, userId INTEGER, "order" INTEGER, typeId INTEGER, isPrimary INTEGER);
CREATE TABLE PlayTaskLaunchParameters (playTaskId INTEGER, executablePath TEXT, commandLineArgs TEXT, label TEXT);
CREATE TABLE GamePieceTypes (id INTEGER PRIMARY KEY, type TEXT);
CREATE TABLE GamePieces (releaseKey TEXT, gamePieceTypeId INTEGER, userId INTEGER, value TEXT, languageId INTEGER);
CREATE TABLE GameTimes (userId INTEGER, releaseKey TEXT, minutesInGame INTEGER);
CREATE TABLE LastPlayedDates (userId INTEGER, gameReleaseKey TEXT, lastPlayedDate TEXT);
CREATE TABLE UserReleaseTags (userId INTEGER, releaseKey TEXT, tag TEXT);
CREATE TABLE WebCache (id INTEGER PRIMARY KEY, releaseKey TEXT, userId INTEGER);
CREATE TABLE WebCacheResourceTypes (id INTEGER PRIMARY KEY, type TEXT);
CREATE TABLE WebCacheResources (webCacheId INTEGER, webCacheResourceTypeId INTEGER, filename TEXT);
"""

# key: (title, originalTitle, installed, minutes, last played, tags, achievements)
GAMES = {
    "gog_1": ("Witcher", None, True, 600, "2026-12-10 20:00:00", ["RPG", "Favourites"], (18, 111)),
    "steam_2": (None, "Hades II", True, 0, None, ["Roguelike"], None),
    "epic_3": ("Edited Title", "Original Title", False, 90, "2026-01-01 10:00:00", [], None),
    "psn_4": ("Console Only", None, False, 0, None, ["RPG"], None),
    "steam_5": ("Hidden Game", None, True, 0, None, [], None),
    "gog_6": ("Some DLC", None, False, 0, None, [], None),
    "xboxone_7": ("Backlogged", None, False, 119, None, [], None),
}


@pytest.fixture
def storage(tmp_path):
    con = sqlite3.connect(tmp_path / lib.DB_NAME)
    con.executescript(SCHEMA)
    con.executemany("INSERT INTO GamePieceTypes VALUES (?, ?)",
                    [(1, "title"), (2, "originalTitle"), (3, "originalImages"), (4, "myAchievementsCount")])
    con.executemany("INSERT INTO Platforms VALUES (?, ?)", [(1, "steam"), (2, "epic")])
    con.executemany("INSERT INTO WebCacheResourceTypes VALUES (?, ?)",
                    [(1, "background"), (2, "squareIcon"), (3, "verticalCover")])
    for key, (title, original, installed, minutes, played, tags, ach) in GAMES.items():
        con.execute("INSERT INTO LibraryReleases (userId, releaseKey) VALUES (?, ?)", (USER, key))
        con.execute("INSERT INTO UserReleaseProperties VALUES (?, ?, ?, 1)",
                    (USER, key, 1 if key == "steam_5" else 0))
        con.execute("INSERT INTO ReleaseProperties VALUES (?, ?, 1, NULL)",
                    (key, 1 if key == "gog_6" else 0))
        if title:
            con.execute("INSERT INTO GamePieces VALUES (?, 1, ?, ?, 1)", (key, USER, json.dumps({"title": title})))
        if original:
            con.execute("INSERT INTO GamePieces VALUES (?, 2, ?, ?, 1)",
                        (key, USER, json.dumps({"title": original})))
        con.execute("INSERT INTO GamePieces VALUES (?, 3, ?, ?, 1)", (key, USER, json.dumps(
            {"verticalCover": f"https://img/{key}_v.webp", "background": f"https://img/{key}_bg.webp"})))
        if ach:
            con.execute("INSERT INTO GamePieces VALUES (?, 4, ?, ?, 1)",
                        (key, USER, json.dumps({"all": ach[1], "unlocked": ach[0]})))
        con.execute("INSERT INTO GameTimes VALUES (?, ?, ?)", (USER, key, minutes))
        if played:
            con.execute("INSERT INTO LastPlayedDates VALUES (?, ?, ?)", (USER, key, played))
        for t in tags:
            con.execute("INSERT INTO UserReleaseTags VALUES (?, ?, ?)", (USER, key, t))
        if installed:
            platform, _, ident = key.partition("_")
            if platform == "gog":
                con.execute("INSERT INTO InstalledBaseProducts VALUES (?, 'C:/x')", (int(ident),))
            else:
                con.execute("INSERT INTO InstalledExternalProducts (platformId, productId) VALUES (1, ?)", (ident,))
    con.execute("INSERT INTO WebCache VALUES (1, 'steam_2', ?)", (USER,))
    con.execute("INSERT INTO WebCacheResources VALUES (1, 3, 'abc_glx_vertical_cover.webp')")
    con.commit()
    con.close()
    return tmp_path


@pytest.fixture
def games(storage):
    return lib.load_games(storage, check_paths=False)


def keys(gs):
    return sorted(g.release_key for g in gs)


def test_hidden_and_dlc_left_out(games):
    assert "steam_5" not in keys(games) and "gog_6" not in keys(games)


def test_title_prefers_user_edit(games):
    by_key = {g.release_key: g for g in games}
    assert by_key["epic_3"].title == "Edited Title"
    assert by_key["steam_2"].title == "Hades II"


def test_metadata(games, storage):
    by_key = {g.release_key: g for g in games}
    w = by_key["gog_1"]
    assert w.achievements == (18, 111)
    assert w.tags == ("Favourites", "RPG")
    assert w.last_played == datetime(2026, 12, 10, 20, 0, 0)
    assert by_key["steam_2"].achievements is None
    assert by_key["steam_2"].cover_file == storage.parent / "webcache" / str(USER) / "steam" / "2" / \
        "abc_glx_vertical_cover.webp"
    assert by_key["gog_1"].cover_file is None


@pytest.mark.parametrize("kind, value, expected", [
    (lib.INSTALLED, "", ["gog_1", "steam_2"]),
    (lib.ALL, "", ["epic_3", "gog_1", "steam_2", "xboxone_7"]),  # console-only psn_4 left out
    (lib.TAG, "RPG", ["gog_1"]),
    (lib.TAG, "Nope", []),
    (lib.UNPLAYED, "", ["steam_2"]),
    (lib.BACKLOG, "", ["epic_3", "steam_2", "xboxone_7"]),
    (lib.PLATFORM, "steam", ["steam_2"]),
])
def test_filters(games, kind, value, expected):
    assert keys(lib.filtered(games, kind, value, now=NOW)) == expected


def test_skip_recent(games):
    assert keys(lib.filtered(games, lib.INSTALLED, skip_recent=True, now=NOW)) == ["steam_2"]
    assert "epic_3" in keys(lib.filtered(games, lib.ALL, skip_recent=True, now=NOW))


def test_pool_compat(games):
    assert keys(lib.pool(games, True)) == ["gog_1", "steam_2"]


def test_filter_options_cover_every_kind(games):
    opts = lib.filter_options(games)
    assert opts[0] == ("Installed", lib.INSTALLED, "")
    assert ("Tag: Favourites", lib.TAG, "Favourites") in opts
    assert ("Tag: RPG", lib.TAG, "RPG") in opts
    assert ("Steam", lib.PLATFORM, "steam") in opts
    assert not any(v == "psn" for _, _, v in opts)  # console-only, not installed
    for _, kind, value in opts:
        lib.filtered(games, kind, value, skip_recent=True, now=NOW)


def test_last_played_text(games):
    w = next(g for g in games if g.release_key == "gog_1")
    assert w.last_played_text(NOW) == "Last played yesterday"


def test_timezone_aware_dates_and_odd_piece_rows(storage):
    con = sqlite3.connect(storage / lib.DB_NAME)
    # an offset-aware timestamp next to a naive one for the same game
    con.execute("INSERT INTO LastPlayedDates VALUES (?, 'gog_1', '2026-12-11T09:00:00+00:00')", (USER,))
    con.execute("INSERT INTO LastPlayedDates VALUES (?, 'steam_2', '2026-12-11T09:00:00Z')", (USER,))
    # a second, empty title row (another language) after the real one
    con.execute("INSERT INTO GamePieces VALUES ('gog_1', 1, ?, '{}', 2)", (USER,))
    con.execute("INSERT INTO GamePieces VALUES ('gog_1', 4, ?, '[]', 2)", (USER,))
    con.commit()
    con.close()
    games = lib.load_games(storage, check_paths=False)
    by_key = {g.release_key: g for g in games}
    assert by_key["gog_1"].title == "Witcher"
    assert by_key["gog_1"].achievements == (18, 111)
    assert by_key["steam_2"].last_played.tzinfo is None
    lib.filtered(games, lib.ALL, skip_recent=True)  # no aware/naive comparison error
    assert by_key["steam_2"].last_played_text()


OTHER = 77


def add_second_account(storage, me_last=True):
    """Another GOG account that signed into Galaxy on the same PC earlier (or later)."""
    con = sqlite3.connect(storage / lib.DB_NAME)
    con.executescript("""
        CREATE TABLE Users (id INTEGER PRIMARY KEY);
        CREATE TABLE UserRecentClientLanguages (languageId INTEGER, userId INTEGER, lastUsed TEXT);""")
    con.executemany("INSERT INTO Users VALUES (?)", [(USER,), (OTHER,)])
    mine, theirs = ("2026-12-12 21:30:08", "2026-11-01 10:00:00") if me_last else \
        ("2026-11-01 10:00:00", "2026-12-12 21:30:08")
    con.executemany("INSERT INTO UserRecentClientLanguages VALUES (16, ?, ?)",
                    [(USER, mine), (OTHER, theirs)])
    # their own game, their tag, their playtime and title edit on a game we both own
    con.execute("INSERT INTO LibraryReleases (userId, releaseKey) VALUES (?, 'steam_99')", (OTHER,))
    con.execute("INSERT INTO ReleaseProperties VALUES ('steam_99', 0, 1, NULL)")
    con.execute("INSERT INTO GamePieces VALUES ('steam_99', 2, NULL, ?, 1)",
                (json.dumps({"title": "Their Game"}),))
    con.execute("INSERT INTO LibraryReleases (userId, releaseKey) VALUES (?, 'gog_1')", (OTHER,))
    con.execute("INSERT INTO GamePieces VALUES ('gog_1', 1, ?, ?, 1)",
                (OTHER, json.dumps({"title": "Their Witcher Rename"})))
    con.execute("INSERT INTO GameTimes VALUES (?, 'steam_2', 5000)", (OTHER,))
    con.execute("INSERT INTO UserReleaseTags VALUES (?, 'steam_2', 'TheirTag')", (OTHER,))
    con.commit()
    con.close()


def test_only_the_signed_in_account(storage):
    add_second_account(storage)
    games = lib.load_games(storage, check_paths=False)
    by_key = {g.release_key: g for g in games}
    assert "steam_99" not in by_key
    assert by_key["gog_1"].title == "Witcher"
    assert by_key["steam_2"].minutes_played == 0
    assert "TheirTag" not in by_key["steam_2"].tags
    assert keys(games) == ["epic_3", "gog_1", "psn_4", "steam_2", "xboxone_7"]


def test_switched_account_reads_the_other_library(storage):
    add_second_account(storage, me_last=False)
    by_key = {g.release_key: g for g in lib.load_games(storage, check_paths=False)}
    assert set(by_key) == {"steam_99", "gog_1"}
    assert by_key["gog_1"].title == "Their Witcher Rename"  # their edit beats the shared title


def test_missing_tables_fail_soft(tmp_path):
    con = sqlite3.connect(tmp_path / lib.DB_NAME)
    con.execute("CREATE TABLE LibraryReleases (id INTEGER PRIMARY KEY, userId INTEGER, releaseKey TEXT)")
    con.execute("INSERT INTO LibraryReleases (userId, releaseKey) VALUES (1, 'gog_9')")
    con.commit()
    con.close()
    assert lib.load_games(tmp_path) == []  # no titles yet: nothing to show, no crash
