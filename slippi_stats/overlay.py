"""Live overlays for OBS.

A stream overlay wants three things this program already knows: what rank the
player is, how the session is going, and which way the rating has moved since
it started. None of that needs a live connection to Dolphin -- it comes from
finished replays and from the same slippi.gg lookup the site already makes --
so this module is a presentation layer over `stats`, `ratings` and `rank`,
plus a small server to hand it to OBS.

The design is deliberately boring:

* One background thread refreshes a snapshot. Requests only ever read the
  last snapshot, so a slow or failed network call can never stall a browser
  source, and OBS with the server switched off simply shows nothing rather
  than an error page in the middle of a stream.
* The replay folder is rescanned often and cheaply -- `build_index` skips
  files whose size and mtime it has already seen -- while slippi.gg is polled
  slowly, and jumped on only when a new replay lands. That keeps the number
  moving seconds after a set ends without hammering somebody else's API.
* Every page is one self-contained file with no external requests, so the
  overlay works with the machine offline.
"""

import hashlib
import json
import os
import re
import threading
import time
from datetime import datetime, timedelta

from . import index as index_mod
from . import rank as rank_mod
from . import ratings as ratings_mod
from . import stats as stats_mod

# What counts as "the session" the numbers are about.
WINDOWS = ("today", "session", "stream")
WINDOW_LABEL = {"today": "today", "session": "this session", "stream": "this stream"}

# Set rules live in stats, where the report uses them too, so the overlay and
# the stats page can never disagree about what counts as a set.
SET_WINS_NEEDED = stats_mod.SET_WINS_NEEDED
SET_OPEN_MINUTES = stats_mod.SET_OPEN_MINUTES

# How many recent games to pull when working out the window. A session of
# several hundred games would be a record; this is far past any real one and
# keeps the query off the full archive.
LOOKBACK = 600


def _build_stamp():
    """A fingerprint of this file, so a page can tell it has been superseded.

    Hashing the module rather than keeping a version number by hand means it
    cannot be forgotten on the one update where it matters.
    """
    try:
        with open(__file__, "rb") as fh:
            return hashlib.md5(fh.read()).hexdigest()[:8]
    except (OSError, NameError):
        return "dev"


BUILD = _build_stamp()


def _parse(stamp):
    """A local wall-clock time, always naive.

    `start_local` may carry an offset depending on how the index was built,
    but it is already local time either way, and everything here compares it
    against `datetime.now()`. Keeping one kind of datetime avoids the
    naive/aware subtraction that would otherwise blow up mid-stream.
    """
    try:
        return datetime.fromisoformat(stamp).replace(tzinfo=None)
    except (TypeError, ValueError, AttributeError):
        return None


def recent_games(conn, code, filters, limit=LOOKBACK):
    """The newest games first, with what a session needs and nothing more."""
    return stats_mod._query(
        conn,
        "g.start_utc AS start_utc, g.start_local AS start_local, "
        "g.local_date AS local_date, g.match_id AS match_id, "
        "g.game_number AS game_number, me.won AS won, "
        "me.character AS character, opp.code AS opponent",
        filters, code, order_by="g.start_utc DESC", limit=limit)


def window_games(rows, window, now, gap_minutes=90, started_at=None):
    """Cut the newest games down to the ones the overlay is talking about.

    `rows` are newest first. 'today' is the local calendar day, which is what
    a viewer means and what survives restarting the overlay mid-stream.
    'session' walks back while the gaps stay short. 'stream' counts from when
    the overlay was started.
    """
    if window == "today":
        today = now.date().isoformat()
        return [r for r in rows if r["local_date"] == today]

    if window == "stream":
        start = started_at or now
        return [r for r in rows
                if (_parse(r["start_local"]) or now) >= start]

    # 'session': keep walking back while each game is close to the one after
    # it. The run has to reach the present too -- a session that ended hours
    # ago is over, and the overlay should say 0, not last night's total.
    gap = timedelta(minutes=gap_minutes)
    out = []
    previous = now
    for row in rows:
        when = _parse(row["start_local"])
        if when is None or previous - when > gap:
            break
        out.append(row)
        previous = when
    return out


def sets_from(games, now, open_minutes=SET_OPEN_MINUTES):
    """Ranked sets from these games, newest first. See stats.score_sets.

    It used to group *any* match id, which was wrong: direct and unranked
    games carry ids as well, and one direct id can cover a whole friendlies
    lobby. Run without --ranked, that lobby would have been scored as a
    single first-to-two set.
    """
    return stats_mod.score_sets(games, now, open_minutes=open_minutes)


def session_record(games, now):
    """Games and sets for the window, as a stream would read them out."""
    wins = sum(1 for g in games if g["won"] == 1)
    losses = sum(1 for g in games if g["won"] == 0)
    sets = sets_from(games, now)
    decided = [s for s in sets if s["won"] is not None]
    return {
        "games": len(games),
        "game_wins": wins,
        "game_losses": losses,
        "sets": len(decided),
        "set_wins": sum(1 for s in decided if s["won"]),
        "set_losses": sum(1 for s in decided if not s["won"]),
        # Only ranked games form sets (see stats.score_sets). A window with
        # games but none ranked has no sets to count, and should say so.
        "sets_known": bool(sets) or not games,
        "set_open": bool(sets and sets[0]["open"]),
        "open_wins": sets[0]["wins"] if sets and sets[0]["open"] else 0,
        "open_losses": sets[0]["losses"] if sets and sets[0]["open"] else 0,
        # The newest set, whatever state it is in. `/live` holds a finished
        # one on screen for a moment before it goes; the age it needs for
        # that is added by the Feed, which is the only thing that knows when
        # the set was first seen to be over.
        "last_set": ({
            "id": sets[0]["match_id"],
            "wins": sets[0]["wins"],
            "losses": sets[0]["losses"],
            "won": sets[0]["won"],
            # Reached two, not merely gone quiet. An abandoned set is only
            # called after SET_OPEN_MINUTES of silence, and holding *that* on
            # screen would flash a stale score a quarter of an hour late.
            "complete": sets[0]["complete"],
            "age": None,
        } if sets else None),
        "first_game": games[-1]["start_local"] if games else None,
        "last_game": games[0]["start_local"] if games else None,
    }


def _first_reading_from(conn, code, stamp):
    """The earliest reading at or after `stamp`, if there is one."""
    for reading in ratings_mod.history(conn, code):
        if reading["taken_at"] >= stamp and reading["rating"] is not None:
            return reading
    return None


def _games_between(rows, after, before):
    """Were any games played in this gap? Newest-first rows, naive stamps."""
    for row in rows:
        when = _parse(row["start_local"])
        if when is not None and after < when.isoformat(timespec="seconds") < before:
            return True
    return False


def rating_delta(conn, code, rank_data, window_start, first_game=None,
                 rows=(), current=None):
    """How far the rating has moved over the games in this window.

    Anchored on the first game, not on the clock. That distinction is the
    whole bug it exists to avoid: the log's newest entry can be weeks old, so
    subtracting it would open the overlay at "+63.7 today" before a single
    game had been played. With no games yet nothing has moved, and the
    overlay says so -- +0.0.

    Slippi serves one current number with no history behind it, so the
    baseline can only come from the log this program keeps.
    """
    if current is None:
        current = (rank_data or {}).get("rating")
    if current is None:
        return {"value": None, "current": None, "baseline": None, "known": False}

    if not first_game:
        return {"value": 0.0, "current": current, "baseline": current,
                "known": True}

    row = ratings_mod.preceding(conn, code, first_game)
    baseline = row["rating"] if row and row["rating"] is not None else None

    # A baseline only holds if nothing was played between it and the window.
    # Games in that gap moved the rating in ways this overlay is not showing,
    # so the reading is stale: fall back to one taken inside the window, which
    # is normally the overlay's own lookup when it started.
    stale = row is None or _games_between(rows, row["taken_at"], first_game)
    if window_start and stale:
        inside = _first_reading_from(conn, code, window_start)
        if inside is not None:
            baseline = inside["rating"]

    if baseline is None:
        return {"value": None, "current": current, "baseline": None, "known": False}
    return {"value": current - baseline, "current": current,
            "baseline": baseline, "known": True}


def _window_start(window, games, now, started_at):
    """When the window opened, as a naive local stamp the rating log can use."""
    if window == "today":
        return now.date().isoformat() + "T00:00:00"
    if window == "stream":
        return (started_at or now).isoformat(timespec="seconds")
    first = _parse(games[-1]["start_local"]) if games else None
    return (first or now).isoformat(timespec="seconds")


def snapshot(conn, code, filters, window="today", gap_minutes=90,
             started_at=None, now=None, rank_data=None):
    """Everything the overlays show, as plain data. No network, no clock skew.

    Kept separate from the server so it can be tested against a database and
    a fixed `now` instead of against a running stream.
    """
    now = now or datetime.now()
    rows = recent_games(conn, code, filters)
    games = window_games(rows, window, now, gap_minutes, started_at)
    start = _window_start(window, games, now, started_at)
    first = _parse(games[-1]["start_local"]) if games else None
    if rank_data is None:
        rank_data = rank_mod.load_cached(conn, code)

    return {
        "code": code,
        "window": window,
        "window_label": WINDOW_LABEL.get(window, window),
        "rank": {
            "tier_name": (rank_data or {}).get("tier_name"),
            "tier_key": (rank_data or {}).get("tier_key"),
            "tier_color": (rank_data or {}).get("tier_color"),
            "rating": (rank_data or {}).get("rating"),
            "sets_played": (rank_data or {}).get("sets_played"),
            "wins": (rank_data or {}).get("wins"),
            "losses": (rank_data or {}).get("losses"),
            "display_name": (rank_data or {}).get("display_name"),
            "fetched_at": (rank_data or {}).get("fetched_at"),
        },
        "session": session_record(games, now),
        "delta": rating_delta(
            conn, code, rank_data, start,
            first_game=first.isoformat(timespec="seconds") if first else None,
            rows=rows),
        "build": BUILD,
        "updated": now.isoformat(timespec="seconds"),
    }


# --- pages --------------------------------------------------------------

# Stream overlays are read at a glance, over moving footage, by someone who
# is also playing. The two presets below are starting points, not the whole
# story: every colour is overridable per URL, because "readable" depends on
# the scene underneath and only the person looking at it can judge that.
INK = {
    "light": {"ink": "#ffffff", "halo": "#000000",
              "up": "#4ade80", "down": "#f87171"},
    "dark": {"ink": "#14101c", "halo": "#ffffff",
             "up": "#15803d", "down": "#be123c"},
}

# A hex colour, with or without the '#'. Nothing else is accepted: the value
# is pasted straight into a stylesheet, so a string like "red;}body{..." would
# close the declaration and write rules of its own.
_HEX = re.compile(r"^#?([0-9a-fA-F]+)$")


def colour(value, default=None):
    """A CSS colour from a query string, or `default` if it is not one.

    Written for a URL typed into OBS, which is why the '#' is optional --
    inside a URL it starts the fragment, so `?ink=#ffffff` never reaches the
    server at all and `?ink=ffffff` is the form that actually works. Four and
    eight digit hex carry alpha, which is how a background gets its opacity
    without commas or brackets to escape.
    """
    if not value:
        return default
    match = _HEX.match(value.strip())
    if not match or len(match.group(1)) not in (3, 4, 6, 8):
        return default
    return "#" + match.group(1).lower()


def _rgb(css):
    """The three channels of a validated hex colour, 0-255."""
    digits = (css or "").lstrip("#")
    if len(digits) in (3, 4):
        digits = "".join(c * 2 for c in digits[:3])
    digits = (digits + "000000")[:6]
    return tuple(int(digits[i:i + 2], 16) for i in (0, 2, 4))


def alpha_of(css):
    """How opaque a validated hex colour is, 0.0 to 1.0."""
    digits = (css or "").lstrip("#")
    if len(digits) == 4:
        return int(digits[3] * 2, 16) / 255.0
    if len(digits) == 8:
        return int(digits[6:8], 16) / 255.0
    return 1.0 if digits else 0.0


def fade(css, alpha=0.62):
    """The same colour at a given opacity, as eight-digit hex."""
    red, green, blue = _rgb(css)
    alpha = max(0.0, min(1.0, alpha * alpha_of(css)))
    return "#%02x%02x%02x%02x" % (red, green, blue, int(round(alpha * 255)))


def halo(css):
    """The glow that keeps text legible directly on top of moving footage."""
    return "0 2px 8px %s, 0 0 3px %s" % (fade(css, 0.9), fade(css, 0.95))


BASE_CSS = """
html, body { margin: 0; padding: 0; background: transparent; }
body { font-family: -apple-system, "Segoe UI", Roboto, Helvetica, Arial,
       sans-serif; -webkit-font-smoothing: antialiased; overflow: hidden; }
.ov { display: %(flow)s; align-items: center; gap: .5em;
  font-size: %(size)dpx; font-weight: %(weight)d; line-height: 1.15;
  color: %(ink)s; text-shadow: %(shadow)s; font-variant-numeric: tabular-nums;
  white-space: nowrap; background: %(bg)s; padding: %(padv)dpx %(padh)dpx;
  border-radius: %(radius)dpx; %(stretch)s }
.ov .dim { color: %(dim)s; font-weight: 550; }
.ov .sep { color: %(dim)s; font-weight: 400; }
.up { color: %(up)s; } .down { color: %(down)s; }
/* The badge is drawn once at a fixed size and scaled by CSS, so two pages
   asking for two different text sizes cannot fight over one shared SVG. */
.rank-badge { display: block; height: 1.35em; width: auto; }
/* A value that has just moved gets one short pulse -- enough to catch the
   eye on a replay, not enough to be a distraction for four hours. */
@keyframes bump { 0%% { transform: scale(1); } 35%% { transform: scale(1.09); }
                  100%% { transform: scale(1); } }
.bump { animation: bump .5s ease-out; }
/* If the server stops, the last numbers stay up and simply fade back rather
   than blanking out mid-stream. */
body.lost .ov { opacity: .55; transition: opacity 1.2s ease; }
@media (prefers-reduced-motion: reduce) { .bump { animation: none; } }
"""

BASE_JS = """
var last = {};
function txt(id, value) {
  var el = document.getElementById(id);
  if (!el) return;
  value = (value === null || value === undefined) ? "" : String(value);
  if (el.textContent === value) return;
  el.textContent = value;                 // textContent: never innerHTML for
  if (last[id] !== undefined) {           // anything that came from the API
    el.classList.remove("bump");
    void el.offsetWidth;
    el.classList.add("bump");
  }
  last[id] = value;
}
function show(id, on) {
  var el = document.getElementById(id);
  if (el) el.style.display = on ? "" : "none";
}
/* OBS keeps the page it first loaded, so an updated overlay would go on
   drawing the old fields against new data until somebody remembered to hit
   refresh -- which is how a removed game counter stayed on screen. The server
   stamps every response with the build it is running; when that stops
   matching the build baked into this page, the page is stale and reloads
   itself. window.name survives the reload, so a stamp that somehow never
   matches cannot put the overlay in a reload loop. */
function checkBuild(d) {
  if (!d.build || d.build === BUILD) return false;
  var mark = "reloaded-" + d.build;
  if (window.name === mark) return false;
  window.name = mark;
  location.reload();
  return true;
}
function pull() {
  fetch("data.json", {cache: "no-store"})
    .then(function (r) { return r.json(); })
    .then(function (d) {
      document.body.classList.remove("lost");
      // A server that has only just started answers with a placeholder
      // before its first real snapshot. Painting that printed
      // "undefined-undefined sets"; better to stay blank for the second.
      if (!checkBuild(d) && !d.starting) paint(d);
    })
    .catch(function () { document.body.classList.add("lost"); });
}
pull();
setInterval(pull, 1000);
"""


def _fmt_rating(value):
    return "" if value is None else "%.1f" % value


def _int(value, default, low, high):
    try:
        return max(low, min(high, int(value)))
    except (TypeError, ValueError):
        return default


def resolve_style(**opts):
    """Turn whatever came off the URL into the handful of values the CSS needs.

    Every colour is validated here rather than at the edge, so a page built
    in a test gets the same treatment as one built from a query string and
    nothing unvalidated can reach the stylesheet.

    The one piece of judgement: the halo. Text sitting directly on moving
    footage needs it, text on an opaque background is only muddied by it --
    which was exactly the complaint. So `shadow=auto` reads the background's
    own alpha and switches itself off once there is something solid behind
    the letters.
    """
    named = str(opts.get("ink") or "light").lower()
    preset = INK[named] if named in INK else INK["light"]

    ink = colour(opts.get("ink"), preset["ink"])
    bg = colour(opts.get("bg"), "transparent")
    solid = bg != "transparent" and alpha_of(bg) >= 0.5

    want = str(opts.get("shadow") or "auto").lower()
    if want in ("auto", ""):
        shade = "none" if solid else halo(preset["halo"])
    elif want in ("off", "none", "0", "false", "no"):
        shade = "none"
    elif want in ("on", "1", "true", "yes"):
        shade = halo(preset["halo"])
    else:
        shade = halo(colour(want, preset["halo"]))

    # A box wants room around the text; bare text on footage does not.
    pad = _int(opts.get("pad"), 10 if solid else 4, 0, 80)
    return {
        "size": _int(opts.get("size"), 34, 10, 160),
        "weight": _int(opts.get("weight"), 650, 100, 900),
        "ink": ink,
        "dim": colour(opts.get("dim"), fade(ink, 0.62)),
        "up": colour(opts.get("up"), preset["up"]),
        "down": colour(opts.get("down"), preset["down"]),
        "bg": bg,
        "shadow": shade,
        "padv": pad,
        "padh": _int(opts.get("padh"), pad + (4 if solid else 0), 0, 120),
        "radius": _int(opts.get("radius"), 8 if solid else 0, 0, 200),
        "flow": "flex" if _flag(opts.get("fill")) else "inline-flex",
        "stretch": ("width: 100%; box-sizing: border-box;"
                    if _flag(opts.get("fill")) else ""),
    }


def _flag(value):
    if isinstance(value, bool):
        return value
    return str(value or "").lower() in ("1", "true", "yes", "on")


def _page(kind, title, markup, paint, **opts):
    css = BASE_CSS % resolve_style(**opts)
    return ("<!doctype html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
            "<title>%s</title>\n<style>%s</style>\n</head>\n<body>\n%s\n"
            "<script>\nvar BUILD = \"%s\";\n%s\nfunction paint(d) {\n%s\n}\n"
            "</script>\n</body>\n</html>\n"
            % (title, css, markup, BUILD, BASE_JS, paint))


def rank_page(**opts):
    markup = ('<div class="ov" id="ov">'
              '<span id="badge"></span>'
              '<span id="tier"></span>'
              '<span id="rating" class="dim"></span>'
              '<span class="sep" id="sep">&middot;</span>'
              '<span id="record" class="dim"></span>'
              '</div>')
    paint = """
  var r = d.rank || {};
  var b = document.getElementById("badge");
  if (b && b.getAttribute("data-tier") !== (r.tier_key || "")) {
    b.innerHTML = d.badge || "";          // our own SVG, built server-side
    b.setAttribute("data-tier", r.tier_key || "");
  }
  txt("tier", r.tier_name || "");
  txt("rating", r.rating === null ? "" : r.rating.toFixed(1));
  txt("record", (r.wins === null || r.wins === undefined)
      ? "" : r.wins + "-" + r.losses);
  show("sep", r.wins !== null && r.wins !== undefined);
"""
    return _page("rank", "Rank", markup, paint, **opts)


def _live_span(opts):
    """The (1-0 live) marker, unless the URL asked for it to stay out.

    It is the one thing on the overlay that appears and disappears mid-set,
    which is exactly what some people do not want moving on their layout. Left
    out entirely rather than hidden: paint() calls txt("live", ...) either way
    and txt returns early on an element that is not there.
    """
    return ('<span id="live" class="dim"></span>'
            if _flag(opts.get("live", "1")) else "")


def session_page(**opts):
    markup = ('<div class="ov" id="ov">'
              '<span id="sets"></span>'
              '<span class="dim">sets</span>'
              '%s</div>' % _live_span(opts))
    paint = """
  var s = d.session || {};
  txt("sets", s.set_wins + "-" + s.set_losses);
  txt("live", s.set_open ? "(" + s.open_wins + "-" + s.open_losses + " live)" : "");
"""
    return _page("session", "Session", markup, paint, **opts)


def delta_page(**opts):
    # The number alone by default. The "today" / "this stream" label is opt-in
    # (label=1): on a layout that already says what the box is, it is noise.
    # Left out of the markup rather than hidden, so the box hugs the number;
    # paint() still calls txt("label", ...) and txt returns early.
    label = ('<span id="label" class="dim"></span>'
             if _flag(opts.get("label")) else "")
    markup = ('<div class="ov" id="ov">'
              '<span id="delta"></span>%s'
              '</div>' % label)
    paint = """
  var t = d.delta || {};
  var el = document.getElementById("delta");
  if (!t.known) { txt("delta", "\\u2014"); txt("label", ""); 
                  el.className = ""; return; }
  var v = t.value;
  txt("delta", (v >= 0 ? "+" : "\\u2212") + Math.abs(v).toFixed(1));
  el.className = v > 0.05 ? "up" : (v < -0.05 ? "down" : "");
  txt("label", d.window_label || "");
"""
    return _page("delta", "Rating change", markup, paint, **opts)


def live_page(**opts):
    """The set being played right now, and nothing else.

    A source of its own rather than a marker riding on the set counter. The
    marker version changes the width of whatever line it sits on every time a
    game lands, so anyone wanting the live score somewhere specific had to
    crop a moving target out of a browser source. Alone in its own source it
    can be placed once and left.

    It paints nothing between sets -- and hides the whole box, not just the
    text, so an opaque background does not leave a coloured rectangle sitting
    on the scene while nothing is being played.
    """
    markup = '<div class="ov" id="ov"><span id="live"></span></div>'
    paint = """
  var s = d.session || {}, last = s.last_set;
  var open = s.set_open, w = s.open_wins, l = s.open_losses;
  var el = document.getElementById("live");
  if (%(demo)s && !open) { open = true; w = %(decider)d; l = %(decider)d; }
  if (open) {
    // Level with one to win is the decider, and naming it reads better on
    // stream than repeating a score that already implies it.
    var decider = (w === %(decider)d && l === %(decider)d);
    txt("live", decider ? "Game %(games)d" : (w + "-" + l));
    el.className = "";
    show("ov", true);
  } else if (last && last.complete && last.age !== null && last.age <= %(hold)d) {
    // Hold the result for a moment so a set that just ended can be read.
    txt("live", last.wins + "-" + last.losses);
    el.className = last.won ? "up" : "down";
    show("ov", true);
  } else {
    show("ov", false);
  }
""" % {"demo": "true" if _flag(opts.get("demo")) else "false",
       "decider": SET_WINS_NEEDED - 1,
       "games": SET_WINS_NEEDED * 2 - 1,
       "hold": _int(opts.get("hold"), 6, 0, 120)}
    return _page("live", "Live set", markup, paint, **opts)


def bar_page(**opts):
    """All three on one line, for anyone who would rather place one source."""
    opts.setdefault("size", 30)
    markup = ('<div class="ov" id="ov">'
              '<span id="badge"></span><span id="tier"></span>'
              '<span id="rating" class="dim"></span>'
              '<span id="delta"></span>'
              '<span class="sep">&middot;</span>'
              '<span id="sets"></span><span class="dim">sets</span>'
              '%s</div>' % _live_span(opts))
    paint = """
  var r = d.rank || {}, s = d.session || {}, t = d.delta || {};
  var b = document.getElementById("badge");
  if (b && b.getAttribute("data-tier") !== (r.tier_key || "")) {
    b.innerHTML = d.badge || "";
    b.setAttribute("data-tier", r.tier_key || "");
  }
  txt("tier", r.tier_name || "");
  txt("rating", r.rating === null ? "" : r.rating.toFixed(1));
  var el = document.getElementById("delta");
  txt("delta", t.known ? ((t.value >= 0 ? "+" : "\\u2212")
      + Math.abs(t.value).toFixed(1)) : "");
  el.className = !t.known ? "" : (t.value > 0.05 ? "up"
      : (t.value < -0.05 ? "down" : ""));
  txt("sets", s.set_wins + "-" + s.set_losses);
  txt("live", s.set_open ? "(" + s.open_wins + "-" + s.open_losses + " live)" : "");
"""
    return _page("bar", "Stream bar", markup, paint, **opts)


PAGES = {"rank": rank_page, "session": session_page,
         "delta": delta_page, "live": live_page, "bar": bar_page}

# The picker page, served at /style. Plain HTML on purpose: it has to run
# in whatever browser the person opens, with no build step and no network.
STYLE_PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Overlay colours</title>
<style>
:root { --card:#1d1730; --line:#332a47; --text:#f2eef8; --soft:#b8abcd; }
* { box-sizing: border-box; }
body { font:15px/1.55 -apple-system,"Segoe UI",Roboto,sans-serif; margin:0;
  background:#120e1c; color:var(--text); }
.wrap { max-width:1060px; margin:0 auto; padding:26px 20px 60px; }
h1 { font-size:20px; margin:0 0 4px; }
p.lede { color:var(--soft); margin:0 0 22px; }
.panel { display:grid; grid-template-columns:repeat(auto-fit,minmax(150px,1fr));
  gap:14px 18px; background:var(--card); border:1px solid var(--line);
  border-radius:12px; padding:16px 18px; margin-bottom:18px; }
label { display:block; font-size:12px; color:var(--soft); margin-bottom:5px;
  text-transform:uppercase; letter-spacing:.04em; }
input[type=color] { width:100%; height:34px; padding:0; border:1px solid var(--line);
  border-radius:7px; background:none; cursor:pointer; }
input[type=range] { width:100%; }
select, input[type=number] { width:100%; background:#120e1c; color:var(--text);
  border:1px solid var(--line); border-radius:7px; padding:6px 8px; font:inherit; }
.val { font-size:12px; color:var(--soft); font-variant-numeric:tabular-nums; }
.stage { border:1px solid var(--line); border-radius:12px; overflow:hidden;
  margin-bottom:8px; }
.stage .shots { display:grid; gap:0; }
.stage iframe { width:100%; border:0; display:block; height:78px; }
.backdrops { display:flex; gap:8px; margin-bottom:18px; flex-wrap:wrap; }
.backdrops button { border:1px solid var(--line); background:var(--card);
  color:var(--soft); border-radius:999px; padding:5px 13px; font:inherit;
  font-size:13px; cursor:pointer; }
.backdrops button[aria-pressed=true] { background:#7c3aed; color:#fff;
  border-color:transparent; }
.urls { background:var(--card); border:1px solid var(--line); border-radius:12px;
  padding:6px 18px 16px; }
.urls h2 { font-size:13px; text-transform:uppercase; letter-spacing:.05em;
  color:var(--soft); margin:14px 0 8px; }
.row { display:flex; gap:10px; align-items:center; margin-bottom:8px; }
.row code { flex:1; background:#120e1c; border:1px solid var(--line);
  border-radius:7px; padding:8px 10px; font-size:12.5px; overflow-x:auto;
  white-space:nowrap; }
.row button { border:1px solid var(--line); background:#2a2140; color:var(--text);
  border-radius:7px; padding:8px 12px; font:inherit; font-size:13px; cursor:pointer; }
.note { color:var(--soft); font-size:13px; margin:14px 0 0; }
.contrast { font-variant-numeric:tabular-nums; }
.good { color:#4ade80; } .warn { color:#fbbf24; } .bad { color:#fb7185; }
</style></head><body><div class="wrap">
<h1>Overlay colours</h1>
<p class="lede">Pick the colours, watch the real overlays change, then copy the
URL into the OBS browser source. Nothing here is saved &mdash; the URL is the
setting.</p>

<div class="panel">
  <div><label for="ink">Text</label><input type="color" id="ink" value="#ffffff"></div>
  <div><label for="dim">Secondary</label><input type="color" id="dim" value="#ffffff">
    <div class="val"><input type="range" id="dima" min="20" max="100" value="62">
      <span id="dimav">62%</span> opacity</div></div>
  <div><label for="up">Rating up</label><input type="color" id="up" value="#4ade80"></div>
  <div><label for="down">Rating down</label><input type="color" id="down" value="#f87171"></div>
  <div><label for="bg">Background</label><input type="color" id="bg" value="#1a1425">
    <div class="val"><input type="range" id="bga" min="0" max="100" value="0">
      <span id="bgav">0%</span> opacity</div></div>
  <div><label for="hold">Hold a finished set</label>
    <input type="range" id="hold" min="0" max="30" value="6">
    <div class="val"><span id="holdv">6</span> s on the live strip</div></div>
  <div><label for="live">In-progress set</label>
    <select id="live">
      <option value="1">Show (1-0 live) mid-set</option>
      <option value="0">Hide it &mdash; only finished sets</option>
    </select></div>
  <div><label for="shadow">Halo</label>
    <select id="shadow">
      <option value="auto">Auto &mdash; off once solid</option>
      <option value="on">Always on</option>
      <option value="off">Always off</option>
    </select></div>
  <div><label for="size">Text size</label>
    <input type="range" id="size" min="14" max="80" value="34">
    <div class="val"><span id="sizev">34</span> px</div></div>
  <div><label for="weight">Weight</label>
    <input type="range" id="weight" min="400" max="900" step="50" value="650">
    <div class="val"><span id="weightv">650</span></div></div>
  <div><label for="radius">Corner radius</label>
    <input type="range" id="radius" min="0" max="40" value="8">
    <div class="val"><span id="radiusv">8</span> px</div></div>
  <div><label for="pad">Padding</label>
    <input type="range" id="pad" min="0" max="40" value="10">
    <div class="val"><span id="padv">10</span> px</div></div>
</div>

<div class="backdrops" id="backdrops"></div>
<div class="stage" id="stage"><div class="shots">
  <iframe id="f-bar" title="bar"></iframe>
  <iframe id="f-rank" title="rank"></iframe>
  <iframe id="f-session" title="session"></iframe>
  <iframe id="f-delta" title="delta"></iframe>
  <iframe id="f-live" title="live"></iframe>
</div></div>
<p class="note" id="contrast"></p>

<div class="urls" id="urls"></div>
<p class="note">The <b>live</b> strip shows the set being played &mdash;
<b>Game 3</b> once it is level at one apiece &mdash; then holds the result for
a few seconds and vanishes. It is blank between sets, so it is showing a sample
here to style against; the URL you copy does not carry that.</p>
<p class="note">These start from a file on your computer, so OBS can open
them before the overlay window is running &mdash; they wait, then fill in by
themselves. In OBS leave <b>Local file</b> unticked and paste the whole URL.</p>
<p class="note">A <code>#</code> cannot travel in a URL &mdash; it starts the
fragment &mdash; so the colours above are written as bare hex. The last two
digits of the background are its opacity.</p>
</div>
<script>
var NAMES = ["bar", "rank", "session", "delta", "live"];
// Set by the server: the launcher file's URL, or null if it could
// not be written. Copied URLs go through it so OBS never has to
// reach the server on its first load.
var LAUNCHER = __LAUNCHER__;
var BACKDROPS = [
  ["Dark scene", "linear-gradient(90deg,#161221,#241a33)"],
  ["Bright stage", "linear-gradient(90deg,#f3ead8,#cfd8e4)"],
  ["Busy footage", "linear-gradient(90deg,#1b2a3a 0%,#7a5a2f 45%,#c9b9a0 100%)"],
  ["Checker", "repeating-conic-gradient(#3a3350 0 25%,#241d33 0 50%) 0 0/28px 28px"]
];
function el(id) { return document.getElementById(id); }
function hex(id) { return el(id).value.replace("#", ""); }
function alpha(id) {
  var n = Math.round(parseInt(el(id).value, 10) * 255 / 100);
  return ("0" + n.toString(16)).slice(-2);
}
function query() {
  var q = ["ink=" + hex("ink"),
           "dim=" + hex("dim") + alpha("dima"),
           "up=" + hex("up"),
           "down=" + hex("down"),
           "shadow=" + el("shadow").value,
           "size=" + el("size").value,
           "weight=" + el("weight").value,
           "pad=" + el("pad").value,
           "radius=" + el("radius").value,
           "live=" + el("live").value,
           "hold=" + el("hold").value];
  if (parseInt(el("bga").value, 10) > 0) {
    q.push("bg=" + hex("bg") + alpha("bga"));
  }
  return q.join("&");
}
/* Contrast is judged against what is actually behind the letters: the chosen
   background composited over the backdrop, not the background alone. */
function rgb(h) {
  h = h.replace("#", "");
  return [parseInt(h.slice(0,2),16), parseInt(h.slice(2,4),16), parseInt(h.slice(4,6),16)];
}
function lum(c) {
  var v = c.map(function (x) {
    x /= 255; return x <= 0.03928 ? x/12.92 : Math.pow((x+0.055)/1.055, 2.4);
  });
  return 0.2126*v[0] + 0.7152*v[1] + 0.0722*v[2];
}
function ratio(a, b) {
  var l1 = lum(a), l2 = lum(b);
  return (Math.max(l1,l2) + 0.05) / (Math.min(l1,l2) + 0.05);
}
var backdropRGB = [22, 18, 33];
function showContrast() {
  var a = parseInt(el("bga").value, 10) / 100;
  var bg = rgb(el("bg").value);
  var behind = bg.map(function (c, i) { return c*a + backdropRGB[i]*(1-a); });
  var r = ratio(rgb(el("ink").value), behind);
  var word = r >= 4.5 ? ["good", "comfortable"]
           : r >= 3 ? ["warn", "readable at this size, tight for small text"]
           : ["bad", "hard to read"];
  var halo = el("shadow").value !== "off" && a < 0.5;
  el("contrast").innerHTML = 'Text against what is behind it: <span class="contrast '
    + word[0] + '">' + r.toFixed(1) + ':1</span> \u2014 ' + word[1]
    + (halo ? ' (the halo is doing some of the work here)' : '')
    + (a >= 0.5 ? ' (halo off \u2014 the background is carrying it)' : '');
}
var timer = null;
function refresh() {
  ["dima:dimav:%", "bga:bgav:%", "size:sizev:", "weight:weightv:",
   "radius:radiusv:", "pad:padv:", "hold:holdv:"].forEach(function (spec) {
    var p = spec.split(":");
    el(p[1]).textContent = el(p[0]).value + p[2];
  });
  showContrast();
  var q = query();
  clearTimeout(timer);
  timer = setTimeout(function () {
    NAMES.forEach(function (n) {
      el("f-" + n).src = "/" + n + "?" + q + (n === "live" ? "&demo=1" : "");
    });
  }, 120);
  el("urls").innerHTML = "<h2>URLs for OBS</h2>" + NAMES.map(function (n) {
    var url = LAUNCHER ? LAUNCHER + "?page=" + n + "&" + q
                       : location.origin + "/" + n + "?" + q;
    return '<div class="row"><code>' + url + '</code>'
         + '<button data-url="' + url + '">copy</button></div>';
  }).join("");
}
document.querySelectorAll("input,select").forEach(function (node) {
  node.addEventListener("input", refresh);
});
el("urls").addEventListener("click", function (e) {
  var b = e.target.closest("button");
  if (!b) return;
  navigator.clipboard.writeText(b.dataset.url).then(function () {
    b.textContent = "copied";
    setTimeout(function () { b.textContent = "copy"; }, 1200);
  }, function () { b.textContent = "select it"; });
});
var bar = el("backdrops");
BACKDROPS.forEach(function (b, i) {
  var button = document.createElement("button");
  button.textContent = b[0];
  button.setAttribute("aria-pressed", i === 0 ? "true" : "false");
  button.addEventListener("click", function () {
    el("stage").style.background = b[1];
    backdropRGB = i === 1 ? [225, 220, 210] : i === 2 ? [122, 90, 47] : [30, 25, 44];
    Array.prototype.forEach.call(bar.children, function (other) {
      other.setAttribute("aria-pressed", String(other === button));
    });
    showContrast();
  });
  bar.appendChild(button);
});
el("stage").style.background = BACKDROPS[0][1];
refresh();
</script></body></html>
"""


def style_page(launcher=None, **_kw):
    """A colour picker that writes the URL for you.

    Not an overlay: a workbench. Iterating on colours by editing a URL and
    reloading an OBS source is a miserable loop, and the only judge of
    "readable" is somebody looking at it over their own scene. So this shows
    the real pages in iframes -- not a mock-up of them -- over a few stand-in
    backdrops, and hands back the URL at the end.
    """
    return STYLE_PAGE.replace("__LAUNCHER__", json.dumps(launcher))


def overlay_url(name, port, launcher=None, query=""):
    """What to paste into OBS for one overlay.

    The launcher's file:// URL when there is one, because that survives OBS
    opening before the server; the plain http URL only as a fallback.
    """
    if launcher:
        return launcher + "?page=" + name + ("&" + query if query else "")
    return "http://127.0.0.1:%d/%s%s" % (port, name, "?" + query if query else "")


def index_page(port, window, launcher=None):
    """A plain list of the URLs to paste into OBS. Not an overlay itself."""
    rows = "".join(
        '<li><code>%s</code> &mdash; %s</li>'
        % (overlay_url(name, port, launcher), blurb) for name, blurb in (
            ("rank", "rank badge, tier, rating and season record"),
            ("session", "sets won and lost %s" % WINDOW_LABEL.get(window, window)),
            ("delta", "how far the rating has moved %s"
                      % WINDOW_LABEL.get(window, window)),
            ("live", "the set being played right now, on its own &mdash; "
                     "blank between sets"),
            ("bar", "all three on one line")))
    how = ("<p>In OBS: <b>+</b> &rarr; <b>Browser</b>, leave <b>Local file</b> "
           "unticked, paste one of these as the URL, set the size, and leave "
           "the background transparent.</p>"
           "<p>These start from a file on your computer, so OBS can open them "
           "before this window is running &mdash; they wait, then fill in by "
           "themselves. No refreshing.</p>" if launcher else
           "<p>In OBS: <b>+</b> &rarr; <b>Browser</b>, paste one of these as the "
           "URL, set the size, and leave the background transparent.</p>")
    join = "&amp;" if launcher else "?"
    return (
        "<!doctype html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<title>Overlays</title><style>"
        "body{font:15px/1.6 -apple-system,Segoe UI,Roboto,sans-serif;"
        "max-width:52em;margin:3em auto;padding:0 1.5em;background:#14101c;"
        "color:#f2eef8}code{background:#241d33;padding:2px 6px;border-radius:5px;"
        "word-break:break-all}"
        "h1{font-size:19px}li{margin:.6em 0}p{color:#c0b6d2}</style></head><body>"
        "<h1>Stream overlays</h1>%s<ul>%s</ul>"
        "<p><b><a href=\"/style\" style=\"color:#c4a5ff\">Pick your colours "
        "&rarr;</a></b> &mdash; choose the text, background and opacity, watch "
        "the real overlays change, and copy the finished URL.</p>"
        "<p>Or hand-edit the URL: <code>%ssize=48</code> for bigger text, "
        "<code>%sink=ffcc00</code> for a colour (no <code>#</code> &mdash; it "
        "will not survive a URL), <code>%sbg=000000cc</code> for a background "
        "where the last two digits are the opacity.</p>"
        "<p>Close this window when you are done &mdash; the overlays keep "
        "working as long as the black overlay window stays open.</p>"
        "</body></html>" % (how, rows, join, join, join))


# --- server -------------------------------------------------------------

class Feed(object):
    """Keeps one snapshot fresh in the background.

    Nothing here touches a request thread: handlers read `current()` and
    return, so a ten second timeout talking to slippi.gg cannot hold up a
    browser source. The sqlite connection lives on this thread alone, which
    is also what sqlite wants.
    """

    def __init__(self, db_path, code, filters, root=None, window="today",
                 gap_minutes=90, scan_seconds=5.0, poll_seconds=90.0,
                 settle_seconds=8.0, offline=False, clock=None):
        self.db_path = db_path
        self.code = code
        self.filters = filters
        self.root = root
        self.window = window
        self.gap_minutes = gap_minutes
        self.scan_seconds = scan_seconds
        self.poll_seconds = poll_seconds
        self.settle_seconds = settle_seconds
        self.offline = offline
        self.clock = clock or time.time
        self.started_at = datetime.now()

        self._lock = threading.Lock()
        self._snapshot = {"code": code, "window": window, "starting": True}
        self._stop = threading.Event()
        self._thread = None
        self.error = None
        self.games_seen = None
        # (set id, when this process first saw it finished). `_cold` marks the
        # very first rebuild, where a set found already over is history rather
        # than something that just happened.
        self._set_done = None
        self._cold = True
        self._next_scan = 0.0
        self._next_poll = 0.0

    # -- lifecycle

    def start(self):
        self._thread = threading.Thread(target=self._run, name="overlay-feed")
        self._thread.daemon = True
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)

    def current(self):
        with self._lock:
            return dict(self._snapshot)

    # -- work

    def _run(self):
        conn = index_mod.connect(self.db_path)
        try:
            while not self._stop.is_set():
                try:
                    self.tick(conn)
                except Exception as exc:            # a stream must not stop
                    self.error = str(exc)
                self._stop.wait(1.0)
        finally:
            conn.close()

    def tick(self, conn):
        """One pass: rescan, maybe poll, rebuild. Safe to call from a test."""
        now = self.clock()

        if self.root and now >= self._next_scan:
            self._next_scan = now + self.scan_seconds
            count = self.rescan(conn)
            # A new replay means a set just ended, so ask slippi.gg shortly --
            # after a pause, because the rating lands a moment behind the game.
            if count is not None and self.games_seen is not None \
                    and count != self.games_seen:
                self._next_poll = min(self._next_poll, now + self.settle_seconds)
            if count is not None:
                self.games_seen = count

        polling = not self.offline and now >= self._next_poll
        if polling and self._cold:
            # First pass: put up what the cache already knows before asking
            # slippi.gg, which can take its whole timeout on a bad connection.
            # Otherwise a stream opens on blank overlays for ten seconds.
            self.rebuild(conn)
        if polling:
            self._next_poll = now + self.poll_seconds
            _data, error = rank_mod.refresh(conn, self.code)
            self.error = error

        self.rebuild(conn)

    def rescan(self, conn):
        """Pick up replays written since the last pass. Cheap by design."""
        try:
            index_mod.build_index(
                self.root, self.db_path,
                tz_name=index_mod.get_meta(conn, "tz") or None, prune=False)
        except Exception as exc:
            self.error = str(exc)
            return None
        return conn.execute("SELECT COUNT(*) FROM games").fetchone()[0]

    def _age_last_set(self, snap):
        """How long ago the newest set was first seen to be over.

        Measured from when this process noticed, not from the last replay's
        start time: a replay is stamped when its game *began*, so subtracting
        that would count the several minutes the game itself took and no hold
        worth having would ever fire.

        A set that was already finished when the overlay started gets a huge
        age, so launching mid-session does not pop a stale result on screen.
        """
        last = snap["session"].get("last_set")
        if not last or not last["complete"]:
            return
        now = self.clock()
        if self._set_done is None or self._set_done[0] != last["id"]:
            seen = now - 1e6 if self._set_done is None and self._cold else now
            self._set_done = (last["id"], seen)
        last["age"] = now - self._set_done[1]

    def rebuild(self, conn):
        snap = snapshot(conn, self.code, self.filters, window=self.window,
                        gap_minutes=self.gap_minutes,
                        started_at=self.started_at)
        snap["badge"] = (rank_mod.badge_svg(snap["rank"], size=64)
                         if snap["rank"].get("tier_key") else "")
        self._age_last_set(snap)
        self._cold = False
        snap["error"] = self.error
        with self._lock:
            self._snapshot = snap
        return snap


# Everything a URL may set. Anything else in the query string is ignored,
# and every one of these is validated in resolve_style before it reaches CSS.
STYLE_KEYS = ("size", "weight", "ink", "dim", "up", "down", "bg", "shadow",
              "pad", "padh", "radius", "fill", "live", "demo", "hold",
              "label")


def _query_options(query):
    """Pull the style keys off a URL. Validation happens in resolve_style."""
    from urllib.parse import parse_qs
    q = parse_qs(query or "")
    return {key: q[key][0] for key in STYLE_KEYS if q.get(key)}


def make_handler(feed, port, launcher=None):
    from http.server import BaseHTTPRequestHandler
    from urllib.parse import urlsplit

    class Handler(BaseHTTPRequestHandler):
        server_version = "slippi-stats-overlay"

        def log_message(self, *_args):
            pass                    # OBS polls once a second; do not narrate it

        def _send(self, body, content_type="text/html; charset=utf-8",
                  status=200):
            raw = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(raw)))
            # The numbers change every second; a cached overlay is a dead one.
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(raw)
            except (BrokenPipeError, ConnectionResetError):
                pass                # OBS closed the source mid-write

        def do_GET(self):
            split = urlsplit(self.path)
            route = split.path.strip("/").lower()

            if route in ("", "index.html"):
                return self._send(index_page(port, feed.window, launcher))
            if route == "style":
                return self._send(style_page(launcher))
            if route == "ping.js":
                # The launcher's probe. Any answer at all means "up".
                return self._send("/* up */", "text/javascript; charset=utf-8")
            if route == "data.json":
                return self._send(json.dumps(feed.current()),
                                  "application/json; charset=utf-8")
            if route in PAGES:
                return self._send(PAGES[route](**_query_options(split.query)))
            self._send("<h1>404</h1><p>Try / for the list of overlays.</p>",
                       status=404)

    return Handler


# --- launcher -----------------------------------------------------------

# The one page OBS can always load. Browser sources pointed straight at the
# server break whenever OBS opens them before the server is listening: the
# request is refused, OBS shows Chromium's own error page, and that page has
# none of our code in it -- nothing to retry, nothing to recover -- so it sits
# blank until somebody refreshes it by hand. A file on disk cannot be refused.
# This one waits for the server and then hands over to the real overlay,
# which already survives the server going away and coming back.
#
# The probe is a <script> tag rather than fetch(): a page loaded from disk has
# no origin the server could grant CORS to, and a classic script load needs no
# permission to tell "answered" from "refused".
LAUNCHER = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Overlay</title>
<style>html, body { margin: 0; background: transparent; }</style>
</head><body>
<script>
(function () {
  var PAGES = %(pages)s;
  var BASE = "http://127.0.0.1:%(port)d/";
  var q = new URLSearchParams(location.search);
  var page = q.get("page");
  if (PAGES.indexOf(page) < 0) page = "bar";
  q.delete("page");
  var rest = q.toString();
  var target = BASE + page + (rest ? "?" + rest : "");
  function probe() {
    var s = document.createElement("script");
    s.src = BASE + "ping.js?t=" + Date.now();
    s.onload = function () { location.replace(target); };
    s.onerror = function () { s.remove(); setTimeout(probe, 2000); };
    document.head.appendChild(s);
  }
  probe();
})();
</script>
</body></html>
"""

LAUNCHER_NAME = "obs-overlay.html"


def launcher_html(port):
    return LAUNCHER % {"port": port,
                       "pages": json.dumps(sorted(PAGES))}


def write_launcher(folder, port):
    """Put the launcher next to the database; return its file:// URL, or None.

    Rewritten only when its content changes, so its timestamp means something.
    A folder that cannot be written to is not fatal -- the http URLs still
    work, they just cannot outlast the server.
    """
    from pathlib import Path
    path = Path(folder).resolve() / LAUNCHER_NAME
    html = launcher_html(port)
    try:
        if not path.exists() or path.read_text(encoding="utf-8") != html:
            path.write_text(html, encoding="utf-8")
    except OSError:
        return None
    return path.as_uri()


def serve(feed, port=8777, host="127.0.0.1"):
    """Start the background feed and a loopback server. Blocks until stopped.

    Loopback only: this is somebody's stream machine, not a public service,
    and OBS reads it from the same computer.
    """
    from http.server import ThreadingHTTPServer

    launcher = write_launcher(os.path.dirname(os.path.abspath(feed.db_path)),
                              port)
    feed.start()
    httpd = ThreadingHTTPServer((host, port),
                                make_handler(feed, port, launcher))
    httpd.daemon_threads = True
    httpd.launcher_url = launcher
    return httpd
