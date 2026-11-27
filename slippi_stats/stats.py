"""Queries over the replay index.

Every function here takes a connection and a `Filters`, and returns plain dicts
or lists of dicts, so the CLI, the HTML report and an interactive notebook can
all share the same logic.
"""

import math
from datetime import datetime, timedelta

from .parser import normalize_code

WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday",
            "Friday", "Saturday", "Sunday"]


class RankedDay:
    """The recurring free-ranked-day window.

    Slippi opens ranked to everyone on a cycle: a window that runs from 4 AM to
    4 AM the next morning, every four days. Nothing in the replay marks it, so
    the schedule is config rather than data -- anchor it on one known ranked day
    and the rest follow by arithmetic.

    Anchoring on a 4 AM boundary rather than midnight is deliberate: a session
    that runs past midnight belongs to the day you sat down, which is also how
    the in-game countdown treats it.
    """

    def __init__(self, anchor="2026-08-19", period_days=4, start_hour=4,
                 length_hours=24):
        self.anchor = anchor
        self.period_days = int(period_days)
        self.start_hour = int(start_hour)
        self.length_hours = int(length_hours)

    @property
    def length_days(self):
        return max(1, -(-self.length_hours // 24))  # ceil

    def params(self):
        return {"rd_anchor": self.anchor, "rd_period": self.period_days,
                "rd_start": self.start_hour, "rd_days": self.length_days}

    def date_sql(self, alias="g"):
        """The ranked-day date a game belongs to, shifting pre-4 AM games back."""
        return ("CASE WHEN {a}.local_hour >= :rd_start THEN {a}.local_date "
                "ELSE date({a}.local_date, '-1 day') END").format(a=alias)

    def offset_sql(self, alias="g"):
        """0 on a ranked day, 1..period-1 on the days between."""
        return ("(((CAST(julianday(%s) - julianday(:rd_anchor) AS INTEGER) %% "
                ":rd_period) + :rd_period) %% :rd_period)" % self.date_sql(alias))

    def is_ranked_day_sql(self, alias="g"):
        return "(%s < :rd_days)" % self.offset_sql(alias)

    def describe(self):
        return ("every %d days, %02d:00 to %02d:00 (%dh), anchored on %s"
                % (self.period_days, self.start_hour,
                   (self.start_hour + self.length_hours) % 24,
                   self.length_hours, self.anchor))

    def contains(self, day):
        """Is `day` (a datetime.date) a ranked day?"""
        anchor = datetime.strptime(self.anchor, "%Y-%m-%d").date()
        return (day - anchor).days % self.period_days < self.length_days

    def upcoming(self, around=None, before=2, after=3):
        """Ranked-day dates near `around` (default today), oldest first."""
        anchor = datetime.strptime(self.anchor, "%Y-%m-%d").date()
        today = around or datetime.now().date()
        offset = (today - anchor).days % self.period_days
        current = today - timedelta(days=offset)
        return [current + timedelta(days=self.period_days * i)
                for i in range(-before, after + 1)]


class Filters:
    """Which games to count.

    mode        'ranked', 'unranked', 'direct', 'local', or None for all
    since/until inclusive local dates, 'YYYY-MM-DD'
    character   restrict to games where the player picked this character
    opponent_character / opponent_code / stage  restrict the other side
    include_unfinished  count aborted and unresolved games too (off by default)
    """

    def __init__(self, mode=None, since=None, until=None, character=None,
                 opponent_character=None, opponent_code=None, stage=None,
                 include_unfinished=False, weekday=None, ranked_day=None,
                 ranked_day_config=None):
        self.ranked_day = ranked_day        # True, False, or None for both
        self.rd = ranked_day_config or RankedDay()
        self.mode = mode
        self.since = since
        self.until = until
        self.character = character
        self.opponent_character = opponent_character
        self.opponent_code = normalize_code(opponent_code) if opponent_code else None
        self.stage = stage
        self.include_unfinished = include_unfinished
        self.weekday = weekday

    def replace(self, **changes):
        """A copy with some fields overridden."""
        clone = Filters()
        clone.__dict__.update(self.__dict__)
        clone.__dict__.update(changes)
        return clone

    def describe(self):
        bits = []
        bits.append(self.mode if self.mode else "all modes")
        if self.since or self.until:
            bits.append("%s to %s" % (self.since or "start", self.until or "now"))
        if self.character:
            bits.append("as %s" % self.character)
        if self.opponent_character:
            bits.append("vs %s" % self.opponent_character)
        if self.opponent_code:
            bits.append("vs %s" % self.opponent_code)
        if self.stage:
            bits.append("on %s" % self.stage)
        if self.weekday is not None:
            bits.append("on %ss" % WEEKDAYS[self.weekday])
        if self.ranked_day is True:
            bits.append("ranked days only")
        elif self.ranked_day is False:
            bits.append("excluding ranked days")
        if self.include_unfinished:
            bits.append("including unfinished")
        return ", ".join(bits)


_BASE = """
FROM games g
JOIN players me  ON me.path  = g.path AND me.code = :code
JOIN players opp ON opp.path = g.path AND opp.port <> me.port
WHERE g.num_humans = 2
"""


def _where(filters, params):
    sql = ""
    if not filters.include_unfinished:
        sql += " AND g.has_result = 1"
    if filters.mode:
        sql += " AND g.mode = :mode"
        params["mode"] = filters.mode
    if filters.since:
        sql += " AND g.local_date >= :since"
        params["since"] = filters.since
    if filters.until:
        sql += " AND g.local_date <= :until"
        params["until"] = filters.until
    if filters.character:
        sql += " AND me.character = :character"
        params["character"] = filters.character
    if filters.opponent_character:
        sql += " AND opp.character = :opp_character"
        params["opp_character"] = filters.opponent_character
    if filters.opponent_code:
        sql += " AND opp.code = :opp_code"
        params["opp_code"] = filters.opponent_code
    if filters.stage:
        sql += " AND g.stage = :stage"
        params["stage"] = filters.stage
    if filters.weekday is not None:
        sql += " AND g.local_weekday = :weekday"
        params["weekday"] = filters.weekday
    if filters.ranked_day is not None:
        sql += " AND %s = %d" % (filters.rd.is_ranked_day_sql("g"),
                                 1 if filters.ranked_day else 0)
    return sql


def _query(conn, select, filters, code, group_by=None, order_by=None, limit=None):
    params = {"code": normalize_code(code)}
    params.update(filters.rd.params())
    sql = "SELECT " + select + " " + _BASE + _where(filters, params)
    if group_by:
        sql += " GROUP BY " + group_by
    if order_by:
        sql += " ORDER BY " + order_by
    if limit:
        sql += " LIMIT %d" % int(limit)
    return [dict(r) for r in conn.execute(sql, params)]


_TALLY = ("COUNT(*) AS games, "
          "SUM(COALESCE(me.won, 0)) AS wins, "
          "SUM(CASE WHEN me.won = 0 THEN 1 ELSE 0 END) AS losses")


def _finish(rows, key=None):
    for r in rows:
        g = r.get("games") or 0
        w = r.get("wins") or 0
        r["wins"] = w
        r["losses"] = r.get("losses") or 0
        r["win_rate"] = (w / g) if g else None
        lo, hi = wilson(w, g)
        r["ci_low"], r["ci_high"] = lo, hi
    return rows


def wilson(wins, games, z=1.96):
    """95% Wilson interval.

    Not shown anywhere in the CLI or the report -- the game count next to every
    win rate does that job -- but every row still carries `ci_low` / `ci_high`
    for anyone querying these functions directly.
    """
    if not games:
        return (None, None)
    p = wins / games
    denom = 1 + z * z / games
    centre = p + z * z / (2 * games)
    margin = z * math.sqrt((p * (1 - p) + z * z / (4 * games)) / games)
    return ((centre - margin) / denom, (centre + margin) / denom)


# --- discovery ----------------------------------------------------------

def list_codes(conn, search=None, limit=50):
    """Connect codes present in the index, most games first."""
    sql = """
        SELECT p.code,
               COUNT(*) AS games,
               MAX(g.start_utc) AS last_seen,
               MIN(g.start_utc) AS first_seen,
               (SELECT display_name FROM players p2
                 WHERE p2.code = p.code AND p2.display_name IS NOT NULL
                 ORDER BY p2.rowid DESC LIMIT 1) AS display_name
        FROM players p JOIN games g ON g.path = p.path
        WHERE p.code IS NOT NULL
    """
    params = {}
    if search:
        sql += " AND (UPPER(p.code) LIKE :q OR UPPER(COALESCE(p.display_name,'')) LIKE :q)"
        params["q"] = "%" + search.upper() + "%"
    sql += " GROUP BY p.code ORDER BY games DESC LIMIT %d" % int(limit)
    return [dict(r) for r in conn.execute(sql, params)]


def index_summary(conn):
    row = conn.execute("""
        SELECT COUNT(*) AS games,
               SUM(has_result) AS decided,
               MIN(local_date) AS first_date,
               MAX(local_date) AS last_date
        FROM games""").fetchone()
    out = dict(row) if row else {}
    out["files"] = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
    out["failed"] = conn.execute(
        "SELECT COUNT(*) FROM files WHERE parse_error IS NOT NULL").fetchone()[0]
    out["modes"] = [dict(r) for r in conn.execute(
        "SELECT mode, COUNT(*) AS games FROM games GROUP BY mode ORDER BY games DESC")]
    return out


# --- headline -----------------------------------------------------------

def overview(conn, code, filters):
    rows = _query(conn, _TALLY + ", "
                  "AVG(g.duration_seconds) AS avg_seconds, "
                  "MIN(g.local_date) AS first_date, "
                  "MAX(g.local_date) AS last_date, "
                  "COUNT(DISTINCT opp.code) AS opponents, "
                  "COUNT(DISTINCT g.local_date) AS days_played",
                  filters, code)
    out = _finish(rows)[0]
    out["code"] = normalize_code(code)
    out["filters"] = filters.describe()
    return out


# --- breakdowns ---------------------------------------------------------

def by_character(conn, code, filters, min_games=1):
    rows = _query(conn, "me.character AS character, " + _TALLY,
                  filters, code, group_by="me.character", order_by="games DESC, character ASC")
    return _finish([r for r in rows if r["games"] >= min_games])


def by_opponent_character(conn, code, filters, min_games=1):
    rows = _query(conn, "opp.character AS character, " + _TALLY,
                  filters, code, group_by="opp.character", order_by="games DESC, character ASC")
    return _finish([r for r in rows if r["games"] >= min_games])


def by_stage(conn, code, filters, min_games=1):
    rows = _query(conn, "g.stage AS stage, g.stage_id AS stage_id, " + _TALLY,
                  filters, code, group_by="g.stage_id", order_by="games DESC, stage ASC")
    return _finish([r for r in rows if r["games"] >= min_games])


def by_weekday(conn, code, filters):
    rows = _query(conn, "g.local_weekday AS weekday, " + _TALLY,
                  filters, code, group_by="g.local_weekday", order_by="g.local_weekday")
    for r in rows:
        r["weekday_name"] = WEEKDAYS[r["weekday"]] if r["weekday"] is not None else "?"
    return _finish(rows)


def by_hour(conn, code, filters):
    rows = _query(conn, "g.local_hour AS hour, " + _TALLY,
                  filters, code, group_by="g.local_hour", order_by="g.local_hour")
    return _finish(rows)


def by_ranked_day(conn, code, filters):
    """Ranked days against everything else -- the comparison, in two rows."""
    rows = _query(conn, "%s AS on_ranked_day, %s"
                  % (filters.rd.is_ranked_day_sql("g"), _TALLY),
                  filters, code, group_by="on_ranked_day",
                  order_by="on_ranked_day DESC")
    for r in rows:
        r["window"] = "Ranked day" if r["on_ranked_day"] else "Other days"
    return _finish(rows)


def ranked_days(conn, code, filters, limit=30):
    """One row per ranked-day window you actually played in, newest first."""
    rows = _query(conn, "%s AS ranked_date, %s" % (filters.rd.date_sql("g"), _TALLY),
                  filters.replace(ranked_day=True), code,
                  group_by="ranked_date", order_by="ranked_date DESC", limit=limit)
    for r in rows:
        try:
            day = datetime.strptime(r["ranked_date"], "%Y-%m-%d").date()
            r["weekday_name"] = WEEKDAYS[day.weekday()]
        except (TypeError, ValueError):
            r["weekday_name"] = ""
    return _finish(rows)


# Candidate starts for session buckets when sessions run long. Widths grow
# with depth because every game deep in a sitting is also a sample for each
# position before it, so the tail is always the thin end.
SESSION_EDGES = (1, 2, 4, 6, 11, 16, 26, 41, 61, 101, 151, 201)


def _session_positions(conn, code, filters, gap_minutes):
    """(position, won) for every game, positions counted within each sitting."""
    rows = _query(conn, "g.start_utc AS start_utc, me.won AS won",
                  filters, code, order_by="g.start_utc ASC")
    gap = gap_minutes * 60
    out = []
    last = None
    position = 0
    for r in rows:
        try:
            ts = datetime.fromisoformat(r["start_utc"])
        except (TypeError, ValueError):
            continue
        if last is None or (ts - last).total_seconds() > gap:
            position = 1
        else:
            position += 1
        last = ts
        out.append((position, r["won"]))
    return out


def session_edges(positions, max_position=10, min_bucket_games=30, share=0.08):
    """Bucket starts fitted to how long this player's sittings actually run.

    None means the default (1, 2, ... max_position, then one "+" bucket) already
    fits. Random to Plat is why this exists: Alice's sittings ran about 54
    games, so the default put 82% of her games into its last bucket, "11+".
    The tail is merged until the last bucket holds a real sample.
    """
    if not positions:
        return None
    total = len(positions)
    beyond = sum(1 for p, _w in positions if p > max_position)
    if beyond <= total * 0.25:
        return None
    floor = max(min_bucket_games, int(total * share))
    deepest = max(p for p, _w in positions)
    edges = [e for e in SESSION_EDGES if e <= deepest]

    def count_from(start):
        return sum(1 for p, _w in positions if p >= start)

    while len(edges) > 2 and count_from(edges[-1]) < floor:
        edges.pop()
    return edges


def _edge_label(start, nxt):
    if nxt is None:
        return "%d+" % start
    if nxt - start == 1:
        return str(start)
    return "%d-%d" % (start, nxt - 1)


def by_session_position(conn, code, filters, gap_minutes=90, max_position=10,
                        edges=None):
    """Win rate by how deep into a sitting each game was.

    Games are chained into sessions by the same quiet gap `sessions()` uses, then
    tallied by their position in the chain: the 1st game of a session, the 2nd,
    and so on, with everything past `max_position` collapsed into one bucket so
    the tail keeps a usable sample size.

    `edges` replaces that with explicit bucket starts (1, 2, 4, 6, 11, ...), and
    `edges="auto"` picks them from the player's own sittings (session_edges),
    falling back to the default when that already fits.

    This is where warm-up shows up, and it is invisible in a by-hour breakdown --
    9 PM means nothing on its own; the *first* game at 9 PM means quite a lot.
    """
    positions = _session_positions(conn, code, filters, gap_minutes)
    if edges == "auto":
        edges = session_edges(positions, max_position=max_position)
    if not edges:
        edges = list(range(1, max_position + 2))
    edges = sorted(set(int(e) for e in edges))
    if edges[0] != 1:
        edges = [1] + edges

    tally = {}
    for position, won in positions:
        start = edges[0]
        for e in edges:
            if position >= e:
                start = e
        bucket = tally.setdefault(start, {"position": start, "games": 0, "wins": 0,
                                          "losses": 0})
        bucket["games"] += 1
        if won == 1:
            bucket["wins"] += 1
        elif won == 0:
            bucket["losses"] += 1

    out = [tally[k] for k in sorted(tally)]
    for r in out:
        i = edges.index(r["position"])
        r["label"] = _edge_label(r["position"], edges[i + 1] if i + 1 < len(edges) else None)
    return _finish(out)


def by_session_minutes(conn, code, filters, gap_minutes=90, bucket_minutes=30,
                       min_bucket_games=50):
    """Win rate by how long you had been playing when each game started.

    The companion to `by_session_position`: that one counts games, this one
    counts clock time, and on a five hour session those are different questions.

    The trailing buckets are merged until the last one holds at least
    `min_bucket_games`, because the far tail of a session is always thin -- a
    lone 13-game bucket will happily draw a dramatic cliff that means nothing.
    Merging adapts to whoever is being measured instead of hard-coding a cutoff.
    """
    rows = _query(conn, "g.start_utc AS start_utc, me.won AS won",
                  filters, code, order_by="g.start_utc ASC")
    gap = gap_minutes * 60
    span = max(1, bucket_minutes) * 60
    counts = {}
    started = None
    last = None

    for r in rows:
        try:
            ts = datetime.fromisoformat(r["start_utc"])
        except (TypeError, ValueError):
            continue
        if last is None or (ts - last).total_seconds() > gap:
            started = ts
        last = ts

        index = int((ts - started).total_seconds() // span)
        bucket = counts.setdefault(index, {"bucket": index, "games": 0,
                                           "wins": 0, "losses": 0})
        bucket["games"] += 1
        if r["won"] == 1:
            bucket["wins"] += 1
        elif r["won"] == 0:
            bucket["losses"] += 1

    if not counts:
        return []

    indexes = sorted(counts)
    cut = indexes[-1]
    tail = counts[cut]["games"]
    while cut > 0 and tail < min_bucket_games:
        cut -= 1
        tail += counts.get(cut, {}).get("games", 0)

    out = []
    for i in indexes:
        if i >= cut:
            continue
        row = counts[i]
        row["label"] = _clock(i * bucket_minutes)
        out.append(row)

    merged = {"bucket": cut, "games": 0, "wins": 0, "losses": 0,
              "label": _clock(cut * bucket_minutes) + "+"}
    for i in indexes:
        if i >= cut:
            for key in ("games", "wins", "losses"):
                merged[key] += counts[i][key]
    out.append(merged)
    return _finish(out)


def _clock(minutes):
    return "%d:%02d" % (minutes // 60, minutes % 60)


def mmss(seconds):
    if seconds is None:
        return "--"
    seconds = int(round(seconds))
    return "%d:%02d" % (seconds // 60, seconds % 60)


def parse_duration(text):
    """Accept '2:19', '2m', '139' -- all meaning seconds."""
    if text is None:
        return None
    if isinstance(text, (int, float)):
        return float(text)
    text = str(text).strip().lower().rstrip("s")
    if ":" in text:
        minutes, _, seconds = text.partition(":")
        return int(minutes) * 60 + float(seconds or 0)
    if text.endswith("m"):
        return float(text[:-1]) * 60
    return float(text)


def _percentile(sorted_values, fraction):
    if not sorted_values:
        return None
    index = min(len(sorted_values) - 1,
                max(0, int(round(fraction * (len(sorted_values) - 1)))))
    return sorted_values[index]


def resolve_threshold(value, sorted_durations, default_fraction):
    """Turn a band threshold into seconds.

    Accepts an absolute time ('5:00', '300', '5m') or a percentile of this
    player's own games ('p90'). Percentiles are the safer choice for an
    "outlier" band: a fixed time can select almost nothing once the
    distribution shifts, whereas 'the longest 10%' is always the longest 10%.
    """
    if value is None:
        return _percentile(sorted_durations, default_fraction)
    text = str(value).strip().lower()
    if text.startswith("p"):
        try:
            fraction = float(text[1:]) / 100.0
        except ValueError:
            raise ValueError("bad percentile %r -- write it like p90" % value)
        if not 0.0 <= fraction <= 1.0:
            raise ValueError("percentile %r is outside p0-p100" % value)
        return _percentile(sorted_durations, fraction)
    return parse_duration(text)


def by_game_length(conn, code, filters, bucket_seconds=30, min_bucket_games=30):
    """Win rate by how long the match itself lasted.

    Buckets are `bucket_seconds` wide and labelled by their lower bound. Both
    ends are merged inward until every bar holds at least `min_bucket_games`,
    because the extremes of a length distribution are always a handful of games
    and a 3-game bar will draw a cliff that means nothing.
    """
    rows = _query(conn, "g.duration_seconds AS duration, me.won AS won",
                  filters, code)
    span = max(1, bucket_seconds)
    counts = {}
    for r in rows:
        if r["duration"] is None:
            continue
        index = int(r["duration"] // span)
        bucket = counts.setdefault(index, {"bucket": index, "games": 0,
                                           "wins": 0, "losses": 0})
        bucket["games"] += 1
        if r["won"] == 1:
            bucket["wins"] += 1
        elif r["won"] == 0:
            bucket["losses"] += 1

    if not counts:
        return []

    indexes = sorted(counts)
    low, high = indexes[0], indexes[-1]

    head = counts[low]["games"]
    while head < min_bucket_games and low < high:
        low += 1
        head += counts.get(low, {}).get("games", 0)

    tail = counts[high]["games"]
    while tail < min_bucket_games and high > low:
        high -= 1
        tail += counts.get(high, {}).get("games", 0)

    def merge(from_index, to_index, label):
        row = {"bucket": from_index, "games": 0, "wins": 0, "losses": 0,
               "label": label}
        for i in indexes:
            if from_index <= i <= to_index:
                for key in ("games", "wins", "losses"):
                    row[key] += counts[i][key]
        return row

    out = []
    if low > indexes[0]:
        out.append(merge(indexes[0], low, "<%s" % mmss((low + 1) * span)))
    else:
        out.append(dict(counts[low], label=mmss(low * span)))
    for i in indexes:
        if low < i < high:
            out.append(dict(counts[i], label=mmss(i * span)))
    if high > low:
        if high < indexes[-1]:
            out.append(merge(high, indexes[-1], "%s+" % mmss(high * span)))
        else:
            out.append(dict(counts[high], label=mmss(high * span)))
    return _finish(out)


BAND_LABELS = [("short", "Shorter games"), ("average", "Average games"),
               ("long", "Longer games")]


def game_length_bands(conn, code, filters, short_under=None, long_over=None,
                      min_band_games=20):
    """Short / average / long matches, with the win rate in each.

    The default cut points are this player's own quartiles rather than fixed
    times, so "short" always means *short for them*. Melee ranked games cluster
    hard around three minutes, so a guessed threshold like "6 minutes and up"
    can easily select a handful of games; quartiles cannot.

    Override with an absolute time ("5:00") or a percentile of their own games
    ("p90" = the longest tenth). Any band holding fewer than `min_band_games`
    is marked `thin`, and carries a `suggestion` for a threshold that would
    give a readable sample.
    """
    rows = _query(conn, "g.duration_seconds AS duration, me.won AS won",
                  filters, code)
    durations = sorted(r["duration"] for r in rows if r["duration"] is not None)
    if not durations:
        return []

    low = resolve_threshold(short_under, durations, 0.25)
    high = resolve_threshold(long_over, durations, 0.75)
    if high < low:
        low, high = high, low

    buckets = {key: {"key": key, "label": label, "games": 0, "wins": 0,
                     "losses": 0, "seconds": 0.0}
               for key, label in BAND_LABELS}
    for r in rows:
        d = r["duration"]
        if d is None:
            continue
        key = "short" if d < low else ("long" if d >= high else "average")
        bucket = buckets[key]
        bucket["games"] += 1
        bucket["seconds"] += d
        if r["won"] == 1:
            bucket["wins"] += 1
        elif r["won"] == 0:
            bucket["losses"] += 1

    total = len(durations)
    out = []
    for key, _label in BAND_LABELS:
        bucket = buckets[key]
        bucket["avg_seconds"] = (bucket["seconds"] / bucket["games"]
                                 if bucket["games"] else None)
        bucket["avg_length"] = mmss(bucket["avg_seconds"])
        bucket["share"] = bucket["games"] / total if total else 0.0
        # A band this small cannot support a percentage, however confident the
        # number looks sitting on its own.
        bucket["thin"] = bucket["games"] < min_band_games
        if key == "short":
            bucket["range"] = "under %s" % mmss(low)
            bucket["suggestion"] = mmss(_percentile(durations, 0.10))
        elif key == "long":
            bucket["range"] = "%s and up" % mmss(high)
            bucket["suggestion"] = mmss(_percentile(durations, 0.90))
        else:
            bucket["range"] = "%s - %s" % (mmss(low), mmss(high))
            bucket["suggestion"] = None
        bucket.pop("seconds", None)
        out.append(bucket)
    return _finish(out)


def first_game_of_session(conn, code, filters, gap_minutes=90):
    """Just the cold-start row, for a headline figure."""
    rows = by_session_position(conn, code, filters, gap_minutes=gap_minutes)
    return rows[0] if rows and rows[0]["position"] == 1 else None


def by_date(conn, code, filters, min_games=1):
    rows = _query(conn, "g.local_date AS date, " + _TALLY,
                  filters, code, group_by="g.local_date", order_by="g.local_date")
    return _finish([r for r in rows if r["games"] >= min_games])


def by_month(conn, code, filters):
    rows = _query(conn, "substr(g.local_date,1,7) AS month, " + _TALLY,
                  filters, code, group_by="substr(g.local_date,1,7)",
                  order_by="month")
    return _finish(rows)


def by_week(conn, code, filters, limit=None):
    """Week by week, each row keyed by the Monday that starts it.

    Weeks tell a stream more than months do: a month is four or five sessions
    smeared into one dot, whereas a week is close enough to "how did I play
    lately" that a slump or a run of form is still visible in it.

    `limit` keeps only the most recent N weeks. Two years of weekly points is
    a hairball; a season of them is a shape you can talk about on stream.
    """
    # date(d, 'weekday 0') is the coming Sunday (or d itself on a Sunday), so
    # backing off six days lands on that week's Monday either way.
    week = "date(g.local_date, 'weekday 0', '-6 days')"
    rows = _query(conn, "%s AS week, " % week + _TALLY,
                  filters, code, group_by=week, order_by="week")
    rows = _finish(rows)
    return rows[-limit:] if limit else rows


def running_by_character(conn, code, filters, min_games=1):
    """Win rate with each character as their games accumulate.

    Not a calendar series: x is the nth game played with that character, y is
    the win rate up to and including it. At 30-odd games each, a weekly line
    would be six games a point -- about forty points of noise either way, which
    is a chart of coin flips. Running the total instead starts unsteady and
    settles, and the shape answers the question actually being asked: is this
    character getting better.
    """
    return _running(conn, code, filters, "me.character", min_games)


def running_by_opponent_character(conn, code, filters, min_games=1):
    """running_by_character, keyed by the character on the other side.

    For a one-character challenge the question is no longer "which of mine is
    improving" but "which matchup is", so the same shape is drawn per
    opponent. Rows still carry the name under "character" so the drill-down
    code can draw either.
    """
    return _running(conn, code, filters, "opp.character", min_games)


def _running(conn, code, filters, column, min_games):
    rows = _query(conn,
                  column + " AS character, me.won AS won, "
                  "g.start_local AS start_local, g.local_date AS local_date",
                  filters, code, order_by="g.start_utc ASC")
    series = {}
    for r in rows:
        name = r["character"]
        if not name or r["won"] is None:
            continue
        point = series.setdefault(name, {"character": name, "points": [],
                                         "wins": 0, "games": 0})
        point["games"] += 1
        point["wins"] += 1 if r["won"] else 0
        point["points"].append({
            "n": point["games"],
            "won": bool(r["won"]),
            "win_rate": point["wins"] / float(point["games"]),
            "date": r["local_date"],
        })
    out = []
    for name in sorted(series):
        row = series[name]
        if row["games"] < min_games:
            continue
        row["losses"] = row["games"] - row["wins"]
        row["win_rate"] = row["wins"] / float(row["games"])
        out.append(row)
    return out


def by_opponent(conn, code, filters, min_games=1, limit=25):
    rows = _query(conn,
                  "opp.code AS opponent, "
                  "MAX(opp.display_name) AS display_name, " + _TALLY,
                  filters, code, group_by="opp.code", order_by="games DESC, opponent ASC",
                  limit=limit * 4)
    rows = [r for r in rows if r["opponent"] and r["games"] >= min_games]
    return _finish(rows)[:limit]


def matchups(conn, code, filters, min_games=3, limit=40):
    """Own character x opponent character grid."""
    rows = _query(conn,
                  "me.character AS character, opp.character AS opponent_character, " + _TALLY,
                  filters, code, group_by="me.character, opp.character",
                  order_by="games DESC, character ASC, opponent_character ASC")
    rows = [r for r in rows if r["games"] >= min_games]
    return _finish(rows)[:limit]


def stage_by_character(conn, code, filters, min_games=3):
    rows = _query(conn, "me.character AS character, g.stage AS stage, " + _TALLY,
                  filters, code, group_by="me.character, g.stage",
                  order_by="games DESC, character ASC, stage ASC")
    return _finish([r for r in rows if r["games"] >= min_games])


def stage_by_opponent(conn, code, filters):
    """Opponent character x stage, every cell kept -- the caller fades thin ones.

    Where to take each matchup is the question a one-character player can
    actually act on, which makes this the main-character page's counterpick
    map.
    """
    rows = _query(conn, "opp.character AS opponent_character, g.stage AS stage, " + _TALLY,
                  filters, code, group_by="opp.character, g.stage",
                  order_by="games DESC, opponent_character ASC, stage ASC")
    return _finish([r for r in rows if r["opponent_character"] and r["stage"]])


def games(conn, code, filters, limit=200, newest_first=True):
    order = "g.start_utc DESC" if newest_first else "g.start_utc ASC"
    return _query(conn,
                  "g.path, g.start_local, g.local_date, g.mode, g.stage, "
                  "g.duration_seconds, g.end_method_name, g.match_id, g.game_number, "
                  "me.character AS my_character, me.won AS won, "
                  "opp.code AS opponent, opp.display_name AS opponent_name, "
                  "opp.character AS opponent_character",
                  filters, code, order_by=order, limit=limit)


# --- sessions -----------------------------------------------------------

def sessions(conn, code, filters, gap_minutes=90, min_games=3):
    """Split the timeline into play sessions separated by a quiet gap.

    'Win % on certain days' is often really a question about sessions -- two
    hours on Tuesday night is a different thing from three games at lunch.
    """
    rows = _query(conn,
                  "g.start_utc AS start_utc, g.start_local AS start_local, "
                  "g.local_date AS local_date, me.won AS won, "
                  "me.character AS my_character, g.mode AS mode",
                  filters, code, order_by="g.start_utc ASC")
    out = []
    current = None
    gap = gap_minutes * 60

    for r in rows:
        try:
            ts = datetime.fromisoformat(r["start_utc"])
        except (TypeError, ValueError):
            continue
        if current and (ts - current["_last"]).total_seconds() > gap:
            out.append(current)
            current = None
        if current is None:
            current = {"start_local": r["start_local"], "local_date": r["local_date"],
                       "games": 0, "wins": 0, "losses": 0, "characters": {},
                       "modes": {}, "_last": ts, "_first": ts}
        current["games"] += 1
        if r["won"] == 1:
            current["wins"] += 1
        elif r["won"] == 0:
            current["losses"] += 1
        if r["my_character"]:
            current["characters"][r["my_character"]] = \
                current["characters"].get(r["my_character"], 0) + 1
        if r["mode"]:
            current["modes"][r["mode"]] = current["modes"].get(r["mode"], 0) + 1
        current["_last"] = ts
        current["end_local"] = r["start_local"]

    if current:
        out.append(current)

    cleaned = []
    for s in out:
        if s["games"] < min_games:
            continue
        s["duration_minutes"] = (s["_last"] - s["_first"]).total_seconds() / 60.0
        # Ties are the normal case for someone on random select: with a dozen
        # games across 26 characters, about half of all sessions have no single
        # most-played character. Picking by dictionary order would hand back
        # whichever happened to be played first, which is both arbitrary and
        # invisible. Sort by count then by name so the answer is stable, and
        # say how many were level so the page can admit it.
        if s["characters"]:
            ranked = sorted(s["characters"].items(),
                            key=lambda kv: (-kv[1], kv[0]))
            s["main_character"], s["main_character_games"] = ranked[0]
            s["main_character_tied"] = sum(
                1 for _name, n in ranked if n == ranked[0][1])
            s["characters_tied"] = [name for name, n in ranked
                                    if n == ranked[0][1]]
        else:
            s["main_character"] = None
            s["main_character_games"] = 0
            s["main_character_tied"] = 0
            s["characters_tied"] = []
        s.pop("_last"); s.pop("_first")
        cleaned.append(s)
    return _finish(cleaned)


def streaks(conn, code, filters):
    """Longest win and loss streaks, and the current one."""
    rows = _query(conn, "me.won AS won", filters, code, order_by="g.start_utc ASC")
    best_w = best_l = cur = 0
    cur_sign = 0
    for r in rows:
        if r["won"] is None:
            continue
        sign = 1 if r["won"] else -1
        cur = cur + sign if sign == cur_sign else sign
        cur_sign = sign
        if cur > best_w:
            best_w = cur
        if cur < best_l:
            best_l = cur
    return {"longest_win_streak": best_w,
            "longest_loss_streak": abs(best_l),
            "current_streak": cur}


# --- sets ---------------------------------------------------------------

# Slippi ranked is best of three: two games take a set. Direct and unranked
# games carry match ids too, but they are not sets -- in a real archive one
# direct id covered a 93-game lobby with a friend -- so only ids with the
# ranked prefix are ever grouped. Checked against 7,492 ranked games: every
# one has the prefix, no other mode does, and no ranked id holds more than 3.
SET_WINS_NEEDED = 2
RANKED_PREFIX = "mode.ranked-"

# A set short of two is either still being played or was abandoned; this is
# how long after its last game it is still given the benefit of the doubt. A
# game plus character select runs several minutes, so it has to clear one.
SET_OPEN_MINUTES = 15.0


def _local(stamp):
    try:
        return datetime.fromisoformat(stamp).replace(tzinfo=None)
    except (TypeError, ValueError, AttributeError):
        return None


def score_sets(games, now, open_minutes=SET_OPEN_MINUTES):
    """Group games into ranked sets and score them. Newest first in and out.

    Each game needs `match_id`, `won` and `start_local`; anything else on the
    rows (opponent, name) is carried through on the set's `games` list.

    A set is over the moment either side has two. What is left stopped short:
    the newest such set is `open` while its last game is fresh, and any other
    goes to whoever was ahead -- the likeliest reading of a disconnect -- or
    stays undecided (`won` None) when it was level. The overlay and the report
    both score sets here so the two can never disagree about what a set is.
    """
    groups = []
    for row in games:
        key = row.get("match_id") or ""
        if not key.startswith(RANKED_PREFIX):
            continue
        if groups and groups[-1]["match_id"] == key:
            groups[-1]["games"].append(row)
        else:
            groups.append({"match_id": key, "games": [row]})

    for i, group in enumerate(groups):
        wins = sum(1 for g in group["games"] if g["won"] == 1)
        losses = sum(1 for g in group["games"] if g["won"] == 0)
        last = _local(group["games"][0]["start_local"])
        fresh = last is not None and now - last <= timedelta(minutes=open_minutes)

        group["wins"], group["losses"] = wins, losses
        group["complete"] = wins >= SET_WINS_NEEDED or losses >= SET_WINS_NEEDED
        if group["complete"]:
            group["won"], group["open"] = wins > losses, False
        elif i == 0 and fresh:
            group["won"], group["open"] = None, True
        else:
            group["won"] = None if wins == losses else wins > losses
            group["open"] = False
    return groups


def ranked_sets(conn, code, filters, now=None):
    """Every ranked set in the filtered games, oldest first, decided or not."""
    rows = _query(conn,
                  "g.start_local AS start_local, g.match_id AS match_id, "
                  "me.won AS won, opp.code AS opponent, "
                  "opp.display_name AS display_name",
                  filters, code, order_by="g.start_utc DESC")
    sets = score_sets(rows, now or datetime.now())
    for s in sets:
        first = s["games"][-1]               # games are newest first
        s["opponent"] = first["opponent"]
        s["display_name"] = s["games"][0]["display_name"]
        s["start_local"] = first["start_local"]
    sets.reverse()
    return sets


def set_streaks(conn, code, filters, now=None):
    """The streak tiles, counted in sets rather than games.

    Only decided sets count. One still being played has no result yet, and a
    set abandoned level at one apiece never gets one -- neither breaks a run
    or extends it.
    """
    best_w = best_l = cur = 0
    decided = 0
    for s in ranked_sets(conn, code, filters, now=now):
        if s["won"] is None:
            continue
        decided += 1
        sign = 1 if s["won"] else -1
        if cur and (cur > 0) == (sign > 0):
            cur += sign                      # the run continues
        else:
            cur = sign                       # it breaks, or starts
        best_w = max(best_w, cur)
        best_l = min(best_l, cur)
    return {"longest_win_streak": best_w,
            "longest_loss_streak": abs(best_l),
            "current_streak": cur,
            "sets": decided}


def by_opponent_sets(conn, code, filters, min_sets=2, limit=25, now=None):
    """Most-played opponents, by sets. Ties go to the code, alphabetically."""
    table = {}
    for s in ranked_sets(conn, code, filters, now=now):
        if s["won"] is None or not s["opponent"]:
            continue
        row = table.setdefault(s["opponent"], {
            "opponent": s["opponent"], "display_name": None,
            "sets": 0, "wins": 0, "losses": 0})
        row["sets"] += 1
        row["wins" if s["won"] else "losses"] += 1
        if s["display_name"]:
            row["display_name"] = s["display_name"]   # sets are oldest first,
                                                      # so this ends on the newest
    rows = [r for r in table.values() if r["sets"] >= min_sets]
    for r in rows:
        r["win_rate"] = r["wins"] / r["sets"]
    rows.sort(key=lambda r: (-r["sets"], r["opponent"]))
    return rows[:limit]
