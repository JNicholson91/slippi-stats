"""A rating history, accumulated one reading at a time.

Slippi's API reports the rating you hold right now and nothing else -- there is
no per-set or per-day history anywhere in it, and none in the replay files. So
the only way to have a line is to keep writing down the number: once per report
run from the API, plus whatever readings you already have on paper.

A reading is just "this code was at this rating at this moment". Two of them
bracket a stretch of play, and the games in that stretch come from the replay
index, which is what lets each point on the chart carry the character that
earned the change.
"""

import re
from datetime import datetime

from .parser import normalize_code

# Readings closer together than this are the same sitting for labelling
# purposes; it matches the session gap used elsewhere in the report.
SESSION_GAP_MINUTES = 90


def normalise_when(value):
    """Accept a date, a naive timestamp or an offset-aware one; store naive local.

    Everything else in the report reasons in the player's local time, so a
    reading does too. A bare date means midnight, which puts a session-start
    reading before that day's games -- exactly where it belongs.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(microsecond=0).isoformat(timespec="seconds")
    text = str(value).strip().replace(" ", "T")
    if not text:
        return None
    # Drop any zone suffix: we store wall-clock local time, and the offset only
    # applies to the time half, never to the date.
    head, sep, tail = text.partition("T")
    tail = re.split(r"[Zz]|[+-]\d{2}:?\d{2}$", tail)[0] if sep else ""
    text = head + ("T" + tail if tail else "")
    if len(text) == 10:                           # a bare date
        text += "T00:00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        raise ValueError("cannot read %r as a date or timestamp" % value)
    return parsed.replace(microsecond=0).isoformat(timespec="seconds")


def latest(conn, code):
    row = conn.execute(
        "SELECT * FROM ratings WHERE code = ? ORDER BY taken_at DESC LIMIT 1",
        (normalize_code(code),)).fetchone()
    return dict(row) if row else None


def history(conn, code):
    """Every reading for a code, oldest first."""
    return [dict(r) for r in conn.execute(
        "SELECT * FROM ratings WHERE code = ? ORDER BY taken_at ASC",
        (normalize_code(code),))]


def preceding(conn, code, stamp):
    """The reading immediately before this moment, if there is one."""
    row = conn.execute(
        "SELECT * FROM ratings WHERE code = ? AND taken_at < ? "
        "ORDER BY taken_at DESC LIMIT 1",
        (normalize_code(code), stamp)).fetchone()
    return dict(row) if row else None


def at(conn, code, stamp):
    row = conn.execute(
        "SELECT * FROM ratings WHERE code = ? AND taken_at = ?",
        (normalize_code(code), stamp)).fetchone()
    return dict(row) if row else None


def _same_rating(row, rating):
    return row and row["rating"] is not None and abs(row["rating"] - rating) < 0.005


def record(conn, code, rating, when=None, sets=None, wins=None, losses=None,
           tier_name=None, source="api", note=None, force=False):
    """Write one reading. Returns True only if something new was stored.

    Two different kinds of duplicate get different treatment. Importing the
    same reading twice is idempotent whatever its source -- it is one fact
    stated twice. But an API poll that finds the rating unchanged since the
    reading before it is not news and is dropped, whereas a reading someone
    typed in deliberately is kept even if it repeats: they are asserting that
    a session started there, and that is worth a point on the chart.
    """
    code = normalize_code(code)
    if not code or rating is None:
        return False
    stamp = normalise_when(when or datetime.now())

    existing = at(conn, code, stamp)
    if existing and _same_rating(existing, rating) and not force:
        return False

    if source == "api" and not force:
        before = preceding(conn, code, stamp)
        # An identical rating is strong evidence nothing was played: the
        # ordinal moves on every rated set, so two sets cancelling out to the
        # same float does not happen. A set count only overrides that when we
        # actually have one on both sides to compare.
        moved_on = (sets is not None and before is not None
                    and before["sets"] is not None and before["sets"] != sets)
        if _same_rating(before, rating) and not moved_on:
            return False

    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO ratings "
            "(code, taken_at, rating, sets, wins, losses, tier_name, source, note)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (code, stamp, float(rating), sets, wins, losses, tier_name,
             source, note))
    return True


def record_from_rank(conn, code, rank_data, when=None):
    """Store whatever the API just told us, if it is news."""
    if not rank_data:
        return False
    return record(conn, code, rank_data.get("rating"), when=when,
                  sets=rank_data.get("sets_played"),
                  wins=rank_data.get("wins"), losses=rank_data.get("losses"),
                  tier_name=rank_data.get("tier_name"), source="api")


def forget(conn, code, when=None):
    """Drop one reading, or every reading for a code."""
    code = normalize_code(code)
    with conn:
        if when is None:
            cur = conn.execute("DELETE FROM ratings WHERE code = ?", (code,))
        else:
            cur = conn.execute("DELETE FROM ratings WHERE code = ? AND taken_at = ?",
                               (code, normalise_when(when)))
    return cur.rowcount


# --- pairing readings with the games between them -----------------------

# Games strictly after the previous reading and up to this one. start_local
# carries a zone offset, so both sides are compared on the naive first 19
# characters.
_WINDOW = """
FROM games g
JOIN players me ON me.path = g.path AND me.code = :code
WHERE g.num_humans = 2 AND g.has_result = 1
  AND substr(g.start_local, 1, 19) > :start
  AND substr(g.start_local, 1, 19) <= :end
"""


def _window_sql(select, mode, tail=""):
    clause = " AND g.mode = :mode" if mode else ""
    return "SELECT " + select + " " + _WINDOW + clause + tail


def _naive(stamp):
    return (stamp or "")[:19]


def _session_for(reading, sessions, window_hours):
    """The sitting a reading belongs to.

    Which side to look depends on how the reading was made, and the two kinds
    genuinely differ. A reading someone typed in is a session *start* -- the
    number they saw before sitting down -- so its session is the one that
    begins next. A reading the report took is written after a run, so its
    session is the one that just finished. Guessing a single direction for both
    would put the wrong character on half the points.
    """
    if not sessions:
        return None
    stamp = _naive(reading["taken_at"])
    forward = reading.get("source") != "api"
    window = window_hours * 3600.0
    best, best_gap = None, None
    for session in sessions:
        start, end = _naive(session["start_local"]), _naive(session["end_local"])
        if start <= stamp <= end:
            return session
        if forward and start >= stamp:
            gap = _seconds_between(stamp, start)
        elif not forward and end <= stamp:
            gap = _seconds_between(end, stamp)
        else:
            continue
        if gap <= window and (best_gap is None or gap < best_gap):
            best, best_gap = session, gap
    return best


def _seconds_between(earlier, later):
    try:
        return (datetime.fromisoformat(later)
                - datetime.fromisoformat(earlier)).total_seconds()
    except ValueError:
        return float("inf")


def timeline(conn, code, mode=None, window_hours=24, filters=None, keep=None):
    """Readings in order, each carrying its sitting and its change.

    Two different windows meet on one row and they are not the same thing:
    `delta` is the rating change since the previous *reading*, while the games
    and character describe the *session* this reading belongs to. When someone
    plays twice between readings, the delta covers both sittings and the icon
    names one of them.
    """
    from . import stats as stats_mod

    code = normalize_code(code)
    rows = history(conn, code)
    if keep is not None:
        # Filtered before deltas are worked out, so a dropped reading leaves
        # no phantom -512 / +478 pair behind it.
        rows = [r for r in rows if keep(r)]
    if not rows:
        return []

    if filters is None:
        filters = stats_mod.Filters(mode=mode,
                                    ranked_day_config=None)
    sessions = stats_mod.sessions(conn, code, filters, min_games=1)

    out = []
    for i, row in enumerate(rows):
        point = dict(row)
        point["delta"] = None
        point["games"] = 0
        point["wins"] = point["losses"] = 0
        point["main_character"] = None
        point["main_games"] = 0
        point["main_tied"] = 0
        point["tied_with"] = []
        point["win_rate"] = None
        point["session_date"] = None

        if i and rows[i - 1]["rating"] is not None and row["rating"] is not None:
            point["delta"] = row["rating"] - rows[i - 1]["rating"]

        session = _session_for(row, sessions, window_hours)
        if session:
            point["games"] = session["games"]
            point["wins"] = session["wins"]
            point["losses"] = session["losses"]
            point["win_rate"] = session["win_rate"]
            point["main_character"] = session["main_character"]
            point["main_games"] = session["main_character_games"]
            point["main_tied"] = session.get("main_character_tied") or 0
            point["tied_with"] = [c for c in (session.get("characters_tied") or [])
                                  if c != session["main_character"]]
            point["session_date"] = session["local_date"]
            point["session_key"] = session["start_local"]
        else:
            # No sitting to belong to: it stands alone rather than being
            # folded in with the reading before it.
            point["session_key"] = "solo:" + str(row["taken_at"])
        out.append(point)
    return out


def by_session(conn, code, mode=None, window_hours=24, filters=None, keep=None):
    """One point per sitting instead of one per reading.

    The overlay takes a reading after every set, which is right for the log
    and wrong for a chart: a stream leaves thirty readings inside one evening,
    and on an axis measured in weeks they land on the same pixel and pile into
    an unreadable stack of icons. A sitting is the unit the chart was always
    about -- one point, one character, one net movement.

    Each point sits at the session's last reading and carries its rating, so
    the line reads as where she finished. `session_change` is what the sitting
    itself did (None when only one reading covers it, as with the readings
    typed in by hand); `delta` stays what it always was, the change since the
    previous point on the chart.
    """
    rows = timeline(conn, code, mode=mode, window_hours=window_hours,
                    filters=filters, keep=keep)
    if not rows:
        return []

    groups = []
    for row in rows:                       # oldest first, so groups are too
        if groups and groups[-1][0]["session_key"] == row["session_key"]:
            groups[-1].append(row)
        else:
            groups.append([row])

    out = []
    for i, group in enumerate(groups):
        point = dict(group[-1])            # where the sitting ended up
        first, last = group[0]["rating"], group[-1]["rating"]
        point["readings"] = len(group)
        moved = len(group) > 1 and first is not None and last is not None
        point["session_change"] = (last - first) if moved else None
        previous = out[i - 1]["rating"] if i else None
        point["delta"] = (point["rating"] - previous
                          if i and previous is not None
                          and point["rating"] is not None else None)
        out.append(point)
    return out
