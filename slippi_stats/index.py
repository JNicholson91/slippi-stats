"""Build and maintain a SQLite index over a folder of .slp replays.

The index is the thing you query; parsing is a one-off cost per file. Re-running
`index` only touches files that are new or have changed, so keeping the database
current after a session takes about a second.
"""

import os
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from . import ids
from .parser import parse_file, normalize_code

SCHEMA_VERSION = 1

_SCHEMA = """
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS schema_info (
    version INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS files (
    path        TEXT PRIMARY KEY,
    size        INTEGER,
    mtime       REAL,
    indexed_at  TEXT,
    parse_error TEXT
);

CREATE TABLE IF NOT EXISTS games (
    path             TEXT PRIMARY KEY,
    start_utc        TEXT,
    start_local      TEXT,
    local_date       TEXT,
    local_weekday    INTEGER,   -- 0 = Monday
    local_hour       INTEGER,
    slippi_version   TEXT,
    mode             TEXT,      -- ranked / unranked / direct / teams / local
    match_id         TEXT,
    game_number      INTEGER,
    tiebreaker       INTEGER,
    stage_id         INTEGER,
    stage            TEXT,
    is_teams         INTEGER,
    is_pal           INTEGER,
    played_on        TEXT,
    end_method       INTEGER,
    end_method_name  TEXT,
    lras_initiator   INTEGER,
    last_frame       INTEGER,
    duration_seconds REAL,
    winner_port      INTEGER,
    has_result       INTEGER,
    num_humans       INTEGER
);

-- Slippi's API only ever reports the rating you have *now*, so a history has
-- to be accumulated one reading at a time. Every row is "this code was at this
-- rating at this moment"; where the reading came from is recorded but does not
-- change its meaning. taken_at is naive local time, matching the first 19
-- characters of games.start_local so the two can be compared directly.
CREATE TABLE IF NOT EXISTS ratings (
    code      TEXT NOT NULL,
    taken_at  TEXT NOT NULL,
    rating    REAL,
    sets      INTEGER,
    wins      INTEGER,
    losses    INTEGER,
    tier_name TEXT,
    source    TEXT NOT NULL DEFAULT 'api',
    note      TEXT,
    PRIMARY KEY (code, taken_at)
);

CREATE INDEX IF NOT EXISTS ratings_by_time ON ratings (code, taken_at);

CREATE TABLE IF NOT EXISTS players (
    path            TEXT NOT NULL,
    port            INTEGER NOT NULL,
    code            TEXT,
    display_name    TEXT,
    user_id         TEXT,
    character_id    INTEGER,
    character       TEXT,
    costume         INTEGER,
    starting_stocks INTEGER,
    team_id         INTEGER,
    placement       INTEGER,
    won             INTEGER,
    PRIMARY KEY (path, port)
);

CREATE INDEX IF NOT EXISTS idx_players_code   ON players(code);
CREATE INDEX IF NOT EXISTS idx_players_path   ON players(path);
CREATE INDEX IF NOT EXISTS idx_games_date     ON games(local_date);
CREATE INDEX IF NOT EXISTS idx_games_mode     ON games(mode);
CREATE INDEX IF NOT EXISTS idx_games_start    ON games(start_utc);
CREATE INDEX IF NOT EXISTS idx_games_match    ON games(match_id);
"""


def connect(db_path):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    row = conn.execute("SELECT version FROM schema_info").fetchone()
    if row is None:
        conn.execute("INSERT INTO schema_info (version) VALUES (?)", (SCHEMA_VERSION,))
        conn.commit()
    return conn


def set_meta(conn, key, value):
    with conn:
        conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?,?)",
                     (key, None if value is None else str(value)))


def get_meta(conn, key, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row[0] if row else default


def load_ranked_day(conn):
    """The free-ranked-day schedule, from the database or the built-in default."""
    from .stats import RankedDay
    defaults = RankedDay()
    return RankedDay(
        anchor=get_meta(conn, "rd_anchor") or defaults.anchor,
        period_days=get_meta(conn, "rd_period") or defaults.period_days,
        start_hour=get_meta(conn, "rd_start_hour") or defaults.start_hour,
        length_hours=get_meta(conn, "rd_length_hours") or defaults.length_hours,
    )


def save_ranked_day(conn, rd):
    set_meta(conn, "rd_anchor", rd.anchor)
    set_meta(conn, "rd_period", rd.period_days)
    set_meta(conn, "rd_start_hour", rd.start_hour)
    set_meta(conn, "rd_length_hours", rd.length_hours)


class UnknownTimezone(ValueError):
    """A timezone name this machine has no database entry for."""

    def __init__(self, name):
        self.name = name
        super().__init__(
            "this machine has no timezone database entry for %r (Windows ships "
            "without one; `pip install tzdata` adds it)" % name)


def is_local_tz(name):
    return not name or str(name).strip().lower() in ("local", "system", "machine")


def resolve_tz(name):
    """Return a tzinfo for `name`, or None to mean 'use the machine's local time'.

    None is a perfectly good answer, not a failure: `datetime.astimezone()` with
    no argument uses the OS local zone and gets DST right on every platform. It
    is also the *correct* zone whenever the replays were recorded on the machine
    doing the indexing, which is the normal case.
    """
    if is_local_tz(name):
        return None
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:
        raise UnknownTimezone(name)


def reset_index(conn):
    """Drop every indexed row, keeping the settings in `meta`."""
    with conn:
        for table in ("files", "games", "players"):
            conn.execute("DELETE FROM %s" % table)


def find_replays(root):
    """Yield every .slp under `root`, sorted so runs are reproducible."""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            if name.lower().endswith(".slp"):
                yield os.path.join(dirpath, name)


def _localize(dt, tz=None):
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(tz) if tz else dt.astimezone()


def relative_key(path, root):
    """Store paths relative to the replay root, with forward slashes.

    That keeps the database portable: move or rename the Slippi folder, or open
    the same archive from another machine, and the index still lines up.
    """
    try:
        rel = os.path.relpath(path, root)
    except ValueError:  # different drive on Windows
        rel = path
    return rel.replace(os.sep, "/")


def _rows_for(game, key, tz=None):
    local = _localize(game.start_at, tz)
    winner = game.winner_port
    has_result = game.has_result

    game_row = (
        key,
        game.start_at.isoformat() if game.start_at else None,
        local.isoformat() if local else None,
        local.strftime("%Y-%m-%d") if local else None,
        local.weekday() if local else None,
        local.hour if local else None,
        ".".join(str(v) for v in game.slippi_version) if game.slippi_version else None,
        game.mode,
        game.match_id,
        game.game_number,
        game.tiebreaker_number,
        game.stage_id,
        game.stage,
        int(bool(game.is_teams)) if game.is_teams is not None else None,
        int(bool(game.is_pal)) if game.is_pal is not None else None,
        game.played_on,
        game.end_method,
        ids.end_method_name(game.end_method),
        game.lras_initiator,
        game.last_frame,
        game.duration_seconds,
        winner,
        int(has_result),
        len(game.humans),
    )

    player_rows = []
    for p in game.players:
        if p.player_type == 3:  # empty slot
            continue
        won = None
        if has_result and winner is not None:
            won = 1 if p.port == winner else 0
        player_rows.append((
            key,
            p.port,
            normalize_code(p.connect_code),
            p.display_name,
            p.user_id,
            p.character_id,
            p.character,
            p.costume,
            p.starting_stocks,
            p.team_id,
            p.placement,
            won,
        ))
    return game_row, player_rows


class IndexResult:
    def __init__(self):
        self.scanned = 0
        self.parsed = 0
        self.skipped = 0
        self.failed = 0
        self.pruned = 0
        self.errors = []

    def __repr__(self):
        return ("<IndexResult scanned=%d parsed=%d skipped=%d failed=%d pruned=%d>"
                % (self.scanned, self.parsed, self.skipped, self.failed, self.pruned))


def build_index(root, db_path, tz=None, tz_name=None, workers=8, force=False,
                prune=True, progress=None):
    """Index every replay under `root` into `db_path`.

    Files whose size and mtime already match the database are skipped unless
    `force` is set. Returns an IndexResult.
    """
    root = os.path.abspath(root)
    conn = connect(db_path)
    result = IndexResult()
    set_meta(conn, "root", root)
    set_meta(conn, "tz", tz_name or "")

    known = {r["path"]: (r["size"], r["mtime"])
             for r in conn.execute("SELECT path, size, mtime FROM files")}
    seen = set()
    todo = []

    for path in find_replays(root):
        result.scanned += 1
        key = relative_key(path, root)
        seen.add(key)
        try:
            st = os.stat(path)
        except OSError as exc:
            result.failed += 1
            result.errors.append((path, str(exc)))
            continue
        prev = known.get(key)
        if not force and prev and prev[0] == st.st_size and abs(prev[1] - st.st_mtime) < 1e-6:
            result.skipped += 1
            continue
        todo.append((path, key, st))

    now = datetime.now(timezone.utc).isoformat()
    batch_games, batch_players, batch_files = [], [], []

    def flush():
        if not batch_files:
            return
        with conn:
            conn.executemany("DELETE FROM games   WHERE path = ?",
                             [(f[0],) for f in batch_files])
            conn.executemany("DELETE FROM players WHERE path = ?",
                             [(f[0],) for f in batch_files])
            conn.executemany(
                "INSERT OR REPLACE INTO files (path,size,mtime,indexed_at,parse_error)"
                " VALUES (?,?,?,?,?)", batch_files)
            if batch_games:
                conn.executemany(
                    "INSERT INTO games VALUES (%s)" % ",".join("?" * 24), batch_games)
            if batch_players:
                conn.executemany(
                    "INSERT INTO players VALUES (%s)" % ",".join("?" * 12), batch_players)
        batch_files.clear()
        batch_games.clear()
        batch_players.clear()

    def work(item):
        path, key, st = item
        return key, parse_file(path, stat=st)

    done = 0
    if todo:
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            for key, game in pool.map(work, todo):
                done += 1
                st_size = game.file_size
                st_mtime = game.file_mtime
                if game.parse_error:
                    result.failed += 1
                    result.errors.append((game.path, game.parse_error))
                    batch_files.append((key, st_size, st_mtime, now, game.parse_error))
                else:
                    result.parsed += 1
                    grow, prows = _rows_for(game, key, tz)
                    batch_files.append((key, st_size, st_mtime, now, None))
                    batch_games.append(grow)
                    batch_players.extend(prows)
                if len(batch_files) >= 500:
                    flush()
                if progress and done % 250 == 0:
                    progress(done, len(todo))
        flush()
        if progress:
            progress(done, len(todo))

    if prune:
        stale = [p for p in known if p not in seen]
        if stale:
            with conn:
                conn.executemany("DELETE FROM files   WHERE path = ?", [(p,) for p in stale])
                conn.executemany("DELETE FROM games   WHERE path = ?", [(p,) for p in stale])
                conn.executemany("DELETE FROM players WHERE path = ?", [(p,) for p in stale])
            result.pruned = len(stale)

    conn.execute("ANALYZE")
    conn.commit()
    conn.close()
    return result


def default_progress(done, total):
    pct = 100.0 * done / total if total else 100.0
    sys.stderr.write("\r  indexed %d/%d (%.0f%%)" % (done, total, pct))
    sys.stderr.flush()
    if done >= total:
        sys.stderr.write("\n")
