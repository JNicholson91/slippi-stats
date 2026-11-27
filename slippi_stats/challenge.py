"""Challenges: a goal, a start date and the rules, kept apart from the pages.

Random to Plat taught this the hard way. The page was a personal stats report
with a challenge name on it, so it never said what the challenge was, when it
started, or how far was left -- and once it was over, nothing marked it done.
A challenge is now a small record of its own, and a page points at one.

Challenges live in `challenges.json` beside publish.json. That file is part of
the tool, so it reaches the streamer with every update: John can set a start
date or add the next challenge, run release.bat, and her site picks it up on
the next publish without anyone editing her publish.json. A "challenges" list
in publish.json can override any field for one machine.

    {"id": "dk-to-diamond", "code": "WITCH#0", "name": "Donkey Kong to Diamond",
     "short": "DK to Diamond", "goal": "Diamond 1", "character": "Donkey Kong",
     "rules": "Donkey Kong only, ranked", "start": "2026-12-01"}

`start` may be null while the date is still being decided; the page then says
so instead of showing a table of zeroes. "Complete" means the first rating
reading at or over the goal, on or after the start. That moment is stamped and
stays stamped if the rating drops back, and the challenge's games stop there,
which is what turns a finished challenge's page into an archive.
"""

import json
import os
import re
from datetime import date

from . import ids
from . import rank as rank_mod
from . import ratings
from .parser import normalize_code

FILE_NAME = "challenges.json"
RANDOM = "random"
FIELDS = ("id", "type", "code", "site", "name", "short", "goal", "character", "rules",
          "start", "end", "completed", "completed_rating")
# A "hitless" challenge is a page built from hitless-recorder's attempt log
# rather than from replays; it takes the hitless page's own settings.
HITLESS_FIELDS = ("id", "type", "code", "site", "name", "short", "rules", "start",
                  "data", "profile", "milestone")
TYPES = ("melee", "hitless")
DEFAULT_HITLESS_DATA = "../hitless-recorder/data"
# Site-wide switches a challenges.json may carry beside its list, and that
# publish.json may override for one machine.
OPTIONS = ("challenges_only",)

# A rating reading taken while the account is Pending or Unranked is Slippi's
# placeholder, not a rating -- the 1100.0 that showed up on Random to Plat's
# chart the day the season reset, and stretched its axis by 600 points.
PLACEMENT_SETS = 5
PLACEHOLDER_TIERS = ("pending", "unranked")

_PLAYABLE = sorted(set(name for key, name in ids.CHARACTERS.items() if key <= 25))


class ChallengeError(ValueError):
    """A challenge that cannot be shown as written. Always names the fix."""


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")


def goal_line(goal):
    """(rating, name) for a goal given as a tier name or a plain rating."""
    if isinstance(goal, (int, float)) and not isinstance(goal, bool):
        return float(goal), "%.0f" % goal
    wanted = str(goal).strip().lower().replace(" ", "")
    for minimum, key, name, _colour in rank_mod.TIERS:
        if wanted in (key, name.lower().replace(" ", "")):
            return minimum, name
    try:
        value = float(wanted)
    except ValueError:
        raise ChallengeError(
            "unknown goal %r -- use a rank such as \"Diamond 1\" or a rating "
            "such as 2000. Ranks: %s"
            % (goal, ", ".join(name for _m, _k, name, _c in rank_mod.TIERS)))
    return value, "%.0f" % value


def _date(value, field, cid):
    if value in (None, ""):
        return None
    try:
        return date.fromisoformat(str(value).strip()).isoformat()
    except ValueError:
        raise ChallengeError('challenge %r: "%s" should be a date like '
                             '2026-12-01, not %r' % (cid, field, value))


def _character(value, cid):
    if value in (None, ""):
        return None
    text = str(value).strip()
    if text.lower() == RANDOM:
        return RANDOM
    for name in _PLAYABLE:
        if name.lower() == text.lower():
            return name
    raise ChallengeError('challenge %r: unknown "character" %r -- use "random" '
                         'or one of: %s' % (cid, value, ", ".join(_PLAYABLE)))


def normalise(raw):
    """Check one challenge and fill in its defaults. Raises ChallengeError."""
    if not isinstance(raw, dict):
        raise ChallengeError("a challenge must be an object, not %r" % (raw,))
    name = str(raw.get("name") or "").strip()
    cid = str(raw.get("id") or slug(name)).strip()
    if not cid:
        raise ChallengeError('every challenge needs a "name": %r' % (raw,))
    kind = str(raw.get("type") or "melee").strip().lower()
    if kind not in TYPES:
        raise ChallengeError('challenge %r has an unknown "type" %r -- use one of: %s'
                             % (cid, raw.get("type"), ", ".join(TYPES)))
    allowed = HITLESS_FIELDS if kind == "hitless" else FIELDS
    unknown = sorted(set(raw) - set(allowed))
    if unknown:
        raise ChallengeError('challenge %r has unknown field(s): %s\nValid fields: %s'
                             % (cid, ", ".join(unknown), ", ".join(allowed)))
    if kind == "hitless":
        if not name:
            raise ChallengeError('challenge %r needs a "name"' % cid)
        if not raw.get("code"):
            raise ChallengeError('challenge %r needs a "code" -- whose site it goes '
                                 'on, e.g. "WITCH#0"' % cid)
        return {
            "id": cid, "type": "hitless", "code": normalize_code(raw["code"]),
            "site": normalize_code(raw.get("site") or raw["code"]),
            "name": name, "short": str(raw.get("short") or name).strip(),
            "rules": str(raw.get("rules") or "").strip(),
            "start": _date(raw.get("start"), "start", cid),
            "data": raw.get("data") or None, "profile": raw.get("profile") or None,
            "milestone": raw.get("milestone") or None,
        }
    if not name:
        raise ChallengeError('challenge %r needs a "name"' % cid)
    if not raw.get("code"):
        raise ChallengeError('challenge %r needs a "code" -- whose climb it is, '
                             'e.g. "WITCH#0"' % cid)
    if raw.get("goal") in (None, ""):
        raise ChallengeError('challenge %r needs a "goal", e.g. "Diamond 1"' % cid)
    goal_line(raw["goal"])  # validates

    out = {
        "id": cid,
        "type": "melee",
        "code": normalize_code(raw["code"]),
        # Whose site the page goes on. Usually the same player, but a
        # challenge can be played on a second account (DK to Diamond is
        # BUG#0) and still belong on WitchStats.
        "site": normalize_code(raw.get("site") or raw["code"]),
        "name": name,
        "short": str(raw.get("short") or name).strip(),
        "goal": raw["goal"],
        "character": _character(raw.get("character"), cid),
        "rules": str(raw.get("rules") or "").strip(),
        "start": _date(raw.get("start"), "start", cid),
        "end": _date(raw.get("end"), "end", cid),
        "completed": _date(raw.get("completed"), "completed", cid),
        "completed_rating": None,
    }
    if raw.get("completed_rating") not in (None, ""):
        try:
            out["completed_rating"] = float(raw["completed_rating"])
        except (TypeError, ValueError):
            raise ChallengeError('challenge %r: "completed_rating" should be a '
                                 'number, not %r' % (cid, raw["completed_rating"]))
    for field in ("end", "completed"):
        if out[field] and out["start"] and out[field] < out["start"]:
            raise ChallengeError('challenge %r: "%s" (%s) is before "start" (%s)'
                                 % (cid, field, out[field], out["start"]))
    return out


def is_hitless(challenge):
    return bool(challenge) and challenge.get("type") == "hitless"


def focus(challenge):
    """The one character a main-character challenge is about, else None."""
    if not challenge or is_hitless(challenge):
        return None
    character = challenge.get("character")
    return None if character in (None, RANDOM) else character


def _read_raw(path):
    with open(path, encoding="utf-8") as fh:
        try:
            return json.load(fh)
        except ValueError as exc:
            raise ChallengeError("%s is not valid JSON: %s" % (path, exc))


def _read_file(path):
    data = _read_raw(path)
    if isinstance(data, dict):
        unknown = sorted(set(data) - set(("challenges",) + OPTIONS))
        if unknown:
            raise ChallengeError("%s has unknown key(s): %s\nValid keys: challenges, %s"
                                 % (path, ", ".join(unknown), ", ".join(OPTIONS)))
        data = data.get("challenges") or []
    if not isinstance(data, list):
        raise ChallengeError('%s should hold {"challenges": [...]}' % path)
    return data


def options(base_dir, config=None):
    """Site-wide switches: challenges.json's, with publish.json's on top."""
    out = {key: False for key in OPTIONS}
    path = os.path.join(base_dir, FILE_NAME) if base_dir else None
    if path and os.path.exists(path):
        data = _read_raw(path)
        if isinstance(data, dict):
            for key in OPTIONS:
                if key in data:
                    out[key] = bool(data[key])
    for key in OPTIONS:
        if key in (config or {}):
            out[key] = bool(config[key])
    return out


def load(base_dir, config=None):
    """Every challenge, by id: challenges.json, then publish.json on top.

    An entry in publish.json with the same id overrides field by field, so one
    machine can set its own start date without copying the whole challenge.
    """
    merged, order = {}, []

    def add(entries, where):
        for raw in entries or []:
            if not isinstance(raw, dict):
                raise ChallengeError("%s: a challenge must be an object, not %r"
                                     % (where, raw))
            cid = str(raw.get("id") or slug(raw.get("name") or "")).strip()
            if not cid:
                raise ChallengeError('%s: every challenge needs an "id" or a '
                                     '"name": %r' % (where, raw))
            if cid not in merged:
                merged[cid] = {}
                order.append(cid)
            merged[cid].update(raw)
            merged[cid]["id"] = cid

    path = os.path.join(base_dir, FILE_NAME) if base_dir else None
    if path and os.path.exists(path):
        add(_read_file(path), FILE_NAME)
    add((config or {}).get("challenges"), "publish.json")
    return {cid: normalise(merged[cid]) for cid in order}


# --- progress -------------------------------------------------------------

def is_placeholder(reading):
    sets = reading.get("sets")
    tier = str(reading.get("tier_name") or "").strip().lower()
    return (sets is not None and sets < PLACEMENT_SETS) or tier in PLACEHOLDER_TIERS


def season_starts(readings):
    """Stamps where the season's set count went backwards: a reset.

    Nothing in the API names a season, but sets played only ever grows within
    one, so a drop is the reset itself. Read from the raw history, before the
    placeholder readings around a reset are taken out.
    """
    out, previous = [], None
    for row in readings:
        sets = row.get("sets")
        if sets is None:
            continue
        if previous is not None and sets < previous:
            out.append(row["taken_at"])
        previous = sets
    return out


def _tier_name(reading):
    if reading.get("tier_name") and not is_placeholder(reading):
        return reading["tier_name"]
    return rank_mod.calculate_rank(reading["rating"], False, 99)[1]


def progress(conn, challenge, today=None):
    """Where a challenge stands, from the rating log.

    status is one of:
      unscheduled  no start date yet
      upcoming     the start date is still ahead
      active       under way
      complete     the goal was reached (stamped at the first crossing)
    """
    today = today or date.today().isoformat()
    goal_rating, goal_name = goal_line(challenge["goal"])
    rows = [r for r in ratings.history(conn, challenge["code"])
            if r.get("rating") is not None and not is_placeholder(r)]
    start = challenge["start"]
    out = {
        "goal": goal_rating, "goal_name": goal_name, "start": start,
        "end": challenge["end"], "since": start, "until": challenge["end"],
        "start_reading": None, "current": None, "best": None,
        "completed": None, "completed_rating": None, "completed_at": None,
        "change": None, "to_go": None, "fraction": None, "day": None,
        "readings": [], "tier": None,
    }

    if not start or start > today:
        out["status"] = "unscheduled" if not start else "upcoming"
        if rows:
            out["current"] = rows[-1]["rating"]
            out["tier"] = _tier_name(rows[-1])
            out["to_go"] = max(0.0, goal_rating - rows[-1]["rating"])
        out["readings"] = rows
        return out

    before = [r for r in rows if r["taken_at"][:10] < start]
    inside = [r for r in rows if r["taken_at"][:10] >= start]
    start_row = before[-1] if before else (inside[0] if inside else None)

    crossing = None
    if challenge["completed"]:
        same_day = [r for r in inside if r["taken_at"][:10] == challenge["completed"]
                    and r["rating"] >= goal_rating]
        crossing = same_day[0] if same_day else None
        out["completed"] = challenge["completed"]
        out["completed_rating"] = (challenge["completed_rating"]
                                   if challenge["completed_rating"] is not None
                                   else (crossing["rating"] if crossing else None))
    else:
        for r in inside:
            if r["rating"] >= goal_rating:
                crossing = r
                break
        if crossing:
            out["completed"] = crossing["taken_at"][:10]
            out["completed_rating"] = crossing["rating"]
    if crossing:
        out["completed_at"] = crossing["taken_at"]

    ends = [d for d in (challenge["end"], out["completed"]) if d]
    end = min(ends) if ends else None
    out["until"] = end
    if crossing:
        inside = [r for r in inside if r["taken_at"] <= crossing["taken_at"]]
    elif end:
        inside = [r for r in inside if r["taken_at"][:10] <= end]

    out["status"] = "complete" if out["completed"] else "active"
    window = ([start_row] if start_row and start_row not in inside else []) + inside
    out["readings"] = window
    out["start_reading"] = start_row

    if out["status"] == "complete" and out["completed_rating"] is not None:
        current = out["completed_rating"]
    elif inside:
        current = inside[-1]["rating"]
    elif start_row:
        current = start_row["rating"]
    else:
        current = None
    out["current"] = current
    if window:
        out["best"] = max(r["rating"] for r in window)
        if current is not None:
            out["best"] = max(out["best"], current)
    if current is not None:
        out["tier"] = rank_mod.calculate_rank(current, False, 99)[1]
        out["to_go"] = max(0.0, goal_rating - current)
        if start_row:
            out["change"] = current - start_row["rating"]
            span = goal_rating - start_row["rating"]
            if span > 0:
                out["fraction"] = min(1.0, max(0.0, (current - start_row["rating"]) / span))
        if out["status"] == "complete":
            out["fraction"] = 1.0

    last_day = end if end and end < today else today
    out["day"] = (date.fromisoformat(last_day) - date.fromisoformat(start)).days + 1
    return out


def live_code(conn, challenges, site, today=None):
    """The connect code the live Melee challenge on `site` is played on.

    Live = not complete: under way or not started yet. The first such challenge
    in challenges.json order wins. None when there is none, so the caller keeps
    the code it was given. This is what lets the stream overlay follow a
    challenge onto a second account without anyone editing a .bat file.
    """
    site = normalize_code(site)
    for ch in challenges.values():
        if is_hitless(ch) or ch["site"] != site:
            continue
        if progress(conn, ch, today=today)["status"] != "complete":
            return ch["code"]
    return None


def describe(challenge, prog):
    """One line for the command line."""
    if is_hitless(challenge):
        return "%s (%s) | hitless page" % (challenge["name"], challenge["code"])
    bits = ["%s (%s)" % (challenge["name"], challenge["code"]),
            "goal %s" % prog["goal_name"]]
    status = prog["status"]
    if status == "unscheduled":
        bits.append("start date not set")
    elif status == "upcoming":
        bits.append("starts %s" % challenge["start"])
    elif status == "complete":
        bits.append("COMPLETED %s%s" % (prog["completed"],
                    " at %.1f" % prog["completed_rating"]
                    if prog["completed_rating"] is not None else ""))
    else:
        bits.append("day %d" % prog["day"])
    if status != "complete" and prog["current"] is not None:
        bits.append("now %.1f, %.0f to go" % (prog["current"], prog["to_go"]))
    return " | ".join(bits)


# --- what a challenge page shows -------------------------------------------

def is_running(prog):
    """Under way or finished: the start date has arrived."""
    return prog["status"] in ("active", "complete")


def filters_for(challenge, prog):
    """The stats.Filters arguments for a challenge's games.

    Ranked only, the challenge's character if it has one, and the window from
    the start date to the end or the completion day. Before it starts there is
    no window yet, so the page shows every ranked game on that character as the
    run-up instead of an empty table.
    """
    out = {"mode": "ranked"}
    character = focus(challenge)
    if character:
        out["character"] = character
    if is_running(prog):
        out["since"] = prog["start"]
        if prog.get("until"):
            out["until"] = prog["until"]
    return out


def reading_keep(prog):
    """A filter for ratings.timeline(keep=...): the readings this challenge owns.

    Placement placeholders never count. Once the challenge is running, the
    window opens on the last reading before the start (the baseline the climb
    is measured from) and closes on the reading that crossed the goal, so a
    finished challenge's chart stops where the challenge did.
    """
    running = is_running(prog)
    start = prog.get("start")
    first = (prog.get("start_reading") or {}).get("taken_at")
    crossed = prog.get("completed_at")
    until = prog.get("until")

    def keep(reading):
        if reading.get("rating") is None or is_placeholder(reading):
            return False
        if not running:
            return True
        stamp = reading.get("taken_at") or ""
        if stamp[:10] < start and stamp != first:
            return False
        if crossed:
            return stamp <= crossed
        if until:
            return stamp[:10] <= until
        return True
    return keep
