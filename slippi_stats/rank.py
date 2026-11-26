"""Current ranked standing, from Slippi's own GraphQL API.

slippi.gg is a client-rendered app, so the profile page has nothing to scrape;
the numbers come from the same endpoint the Slippi Launcher uses. Standard
library only -- urllib does everything needed here.

The API returns a *rating*, not a rank name: the tier is worked out on the
client. The thresholds below are transcribed from Project Slippi's own
`calculate_rank.ts`, so a rating of 1602.8 lands on Gold 2 exactly as the site
shows it.
"""

import json
import urllib.error
import urllib.request
from datetime import datetime, timezone

from .parser import normalize_code

GRAPHQL_URL = "https://internal.slippi.gg/graphql"

QUERY = """
query UserProfilePageQuery($cc: String, $uid: String) {
  getUser(connectCode: $cc, fbUid: $uid) {
    displayName
    connectCode { code }
    rankedNetplayProfile {
      ratingOrdinal
      ratingUpdateCount
      wins
      losses
      dailyGlobalPlacement
      dailyRegionalPlacement
      continent
      characters { character gameCount }
    }
  }
}
"""

# Five rated sets before you get a tier at all.
SETS_REQUIRED_FOR_RANK = 5

# (minimum rating, key, display name, colour) -- highest first.
# Colours are Slippi's own, from the launcher's get_rank_details.ts.
TIERS = [
    (2350.00, "master3", "Master 3", "#6847BA"),
    (2275.00, "master2", "Master 2", "#6847BA"),
    (2191.75, "master1", "Master 1", "#6847BA"),
    (2136.28, "diamond3", "Diamond 3", "#5DDFF4"),
    (2073.67, "diamond2", "Diamond 2", "#5DDFF4"),
    (2003.92, "diamond1", "Diamond 1", "#5DDFF4"),
    (1927.03, "plat3", "Platinum 3", "#91E8E0"),
    (1843.00, "plat2", "Platinum 2", "#91E8E0"),
    (1751.83, "plat1", "Platinum 1", "#91E8E0"),
    (1653.52, "gold3", "Gold 3", "#F6A51E"),
    (1548.07, "gold2", "Gold 2", "#F6A51E"),
    (1435.48, "gold1", "Gold 1", "#F6A51E"),
    (1315.75, "silver3", "Silver 3", "#B5A5B7"),
    (1188.88, "silver2", "Silver 2", "#B5A5B7"),
    (1054.87, "silver1", "Silver 1", "#B5A5B7"),
    (913.72, "bronze3", "Bronze 3", "#E06A36"),
    (765.43, "bronze2", "Bronze 2", "#E06A36"),
    (0.0, "bronze1", "Bronze 1", "#E06A36"),
]

GRANDMASTER = ("grandmaster", "Grandmaster", "#E51D13")
PENDING = ("pending", "Pending", "#8b7fa0")
UNRANKED = ("none", "Unranked", "#8b7fa0")


class RankError(RuntimeError):
    """The rank could not be fetched. Never fatal -- callers fall back to cache."""


def calculate_rank(rating, has_placement=False, sets_played=0):
    """Return (key, name, colour) for a rating, matching Slippi's own logic."""
    if not sets_played:
        return UNRANKED
    if sets_played < SETS_REQUIRED_FOR_RANK:
        return PENDING
    if rating is None:
        return UNRANKED
    # Master-level with a daily placement is Grandmaster, checked first.
    if rating >= 2191.75 and has_placement:
        return GRANDMASTER
    for minimum, key, name, colour in TIERS:
        if rating >= minimum:
            return (key, name, colour)
    return UNRANKED


def fetch(connect_code, timeout=10.0, url=GRAPHQL_URL, opener=None):
    """Look up one connect code. Raises RankError on any failure."""
    code = normalize_code(connect_code)
    if not code:
        raise RankError("no connect code given")

    body = json.dumps({
        "operationName": "UserProfilePageQuery",
        "query": QUERY,
        # getUser resolves on whichever of the two matches.
        "variables": {"cc": code, "uid": code},
    }).encode("utf-8")

    request = urllib.request.Request(
        url, data=body,
        headers={"Content-Type": "application/json",
                 "Accept": "application/json"})
    try:
        open_it = opener or urllib.request.urlopen
        with open_it(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RankError("slippi.gg returned HTTP %s" % exc.code)
    except urllib.error.URLError as exc:
        raise RankError("could not reach slippi.gg (%s)" % exc.reason)
    except (ValueError, OSError) as exc:
        raise RankError("unreadable reply from slippi.gg (%s)" % exc)

    if payload.get("errors"):
        raise RankError("slippi.gg said: %s"
                        % payload["errors"][0].get("message", "unknown error"))

    user = (payload.get("data") or {}).get("getUser")
    if not user:
        raise RankError("no Slippi profile found for %s" % code)
    return _shape(user, code)


def _shape(user, code):
    profile = user.get("rankedNetplayProfile") or {}
    rating = profile.get("ratingOrdinal")
    sets_played = profile.get("ratingUpdateCount") or 0
    has_placement = bool(profile.get("dailyGlobalPlacement")) or \
        bool(profile.get("dailyRegionalPlacement"))
    key, name, colour = calculate_rank(rating, has_placement, sets_played)

    connect = user.get("connectCode") or {}
    return {
        "code": normalize_code(connect.get("code")) or code,
        "display_name": user.get("displayName"),
        "rating": rating,
        "sets_played": sets_played,
        "wins": profile.get("wins"),
        "losses": profile.get("losses"),
        "global_placement": profile.get("dailyGlobalPlacement"),
        "regional_placement": profile.get("dailyRegionalPlacement"),
        "continent": profile.get("continent"),
        "tier_key": key,
        "tier_name": name,
        "tier_color": colour,
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


# --- cache --------------------------------------------------------------

def cache_key(code):
    return "rank:%s" % normalize_code(code)


def load_cached(conn, code):
    from . import index as index_mod
    raw = index_mod.get_meta(conn, cache_key(code))
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None


def save_cached(conn, code, data):
    from . import index as index_mod
    index_mod.set_meta(conn, cache_key(code), json.dumps(data))


def refresh(conn, code, timeout=10.0, url=GRAPHQL_URL, opener=None):
    """Fetch and cache, or fall back to the last good answer.

    Returns (data, error). A network blip must never stop a publish, so an
    error with a cached rank still hands back the cached rank.
    """
    try:
        data = fetch(code, timeout=timeout, url=url, opener=opener)
    except RankError as exc:
        return load_cached(conn, code), str(exc)
    save_cached(conn, code, data)
    # Every successful lookup is one more point on the rating history. This is
    # the single place a live rating enters the program, so recording it here
    # means no caller can forget to -- and the API has no history of its own to
    # fall back on, so a reading missed is a reading gone.
    from . import ratings as ratings_mod
    ratings_mod.record_from_rank(conn, code, data)
    return data, None


# --- badge --------------------------------------------------------------

_NUMERALS = {"1": "I", "2": "II", "3": "III"}


def badge_svg(rank, size=64):
    """A hexagonal rank badge, drawn inline.

    Deliberately not Slippi's own artwork: keeping it inline means the page
    stays self-contained with no external requests, works offline, and carries
    no third-party image of unclear licence onto a public site. The tier
    colours are Slippi's, so it still reads as the right rank at a glance.
    """
    if not rank:
        return ""
    colour = rank.get("tier_color") or "#8b7fa0"
    key = rank.get("tier_key") or "none"

    numeral = ""
    for digit, roman in _NUMERALS.items():
        if key.endswith(digit):
            numeral = roman
    if key == "grandmaster":
        numeral = "GM"

    return (
        '<svg class="rank-badge" viewBox="0 0 100 110" width="%d" height="%d" '
        'role="img" aria-label="%s">'
        '<defs><linearGradient id="rg-%s" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0%%" stop-color="%s" stop-opacity="0.95"/>'
        '<stop offset="100%%" stop-color="%s" stop-opacity="0.55"/>'
        '</linearGradient></defs>'
        '<path d="M50 2 L95 28 L95 82 L50 108 L5 82 L5 28 Z" fill="url(#rg-%s)" '
        'stroke="%s" stroke-width="4" stroke-linejoin="round"/>'
        '<path d="M50 18 L81 36 L81 74 L50 92 L19 74 L19 36 Z" '
        'fill="rgba(0,0,0,0.30)"/>'
        '<text x="50" y="55" text-anchor="middle" dominant-baseline="central" '
        'font-family="system-ui, sans-serif" font-weight="700" '
        'font-size="%d" fill="#fff">%s</text>'
        '</svg>'
        % (size, size, _escape(rank.get("tier_name") or "Unranked"),
           key, colour, colour, key, colour,
           30 if len(numeral) < 3 else 22, numeral or "&bull;")
    )


def _escape(text):
    return (str(text).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))
