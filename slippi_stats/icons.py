"""Stock icons for the character charts.

The 24x24 PNGs live beside this module and are embedded into the page as data
URIs, so a published report still has no external requests and still opens from
a local folder with nothing installed -- the same rule the rest of the report
follows.

Each icon is embedded once per page inside a hidden <defs> block and drawn with
<use>, so a character appearing in three charts costs its bytes once rather
than three times.
"""

import base64
import os
import re
from html import escape

ICON_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icons")

# Where our character names and the icon pack's file names disagree. Popo is
# the solo Ice Climber, and the pack draws the pair; the two Wireframes share
# one icon there too.
ALIASES = {
    "dr-mario": "doctor-mario",
    "popo": "ice-climbers",
    "wireframe-female": "wireframe",
    "wireframe-male": "wireframe",
}

_cache = {}


def slug(name):
    """'Mr. Game & Watch' -> 'mr-game-watch'."""
    key = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")
    return ALIASES.get(key, key)


def path_for(name):
    return os.path.join(ICON_DIR, slug(name) + ".png")


def has(name):
    """False for a character the pack does not cover -- Sheik, currently."""
    return bool(name) and os.path.exists(path_for(name))


def data_uri(name):
    key = slug(name)
    if key not in _cache:
        try:
            with open(path_for(name), "rb") as fh:
                encoded = base64.b64encode(fh.read()).decode("ascii")
            _cache[key] = "data:image/png;base64," + encoded
        except OSError:
            _cache[key] = None
    return _cache[key]


# The icons are 24x24 PNGs; this is the coordinate system every symbol uses.
BOX = 24


def sprite(names):
    """One hidden SVG holding every icon the page will draw.

    Each icon is a <symbol> rather than a bare <image>, because width and
    height on <use> are ignored when it points straight at an image -- the
    icon would draw at its natural 24px and get cropped by a smaller box. A
    symbol carries a viewBox, so <use> can scale it to whatever a caller asks
    for.

    Returns "" when none of the names have an icon, so a page for a character
    the pack does not cover carries no dead markup.
    """
    seen, defs = set(), []
    for name in names:
        key = slug(name)
        if key in seen or not has(name):
            continue
        seen.add(key)
        uri = data_uri(name)
        if not uri:
            continue
        defs.append('<symbol id="ic-%s" viewBox="0 0 %d %d">'
                    '<image width="%d" height="%d" href="%s" '
                    'preserveAspectRatio="xMidYMid meet"/></symbol>'
                    % (escape(key), BOX, BOX, BOX, BOX, uri))
    if not defs:
        return ""
    return ('<svg class="sprite" aria-hidden="true" focusable="false" '
            'width="0" height="0"><defs>%s</defs></svg>' % "".join(defs))


def use(name, x, y, size=BOX, title=None):
    """Draw one icon from the sprite. Empty string if the pack lacks it."""
    if not has(name):
        return ""
    return ('<use href="#ic-%s" x="%.1f" y="%.1f" width="%d" height="%d">'
            '<title>%s</title></use>'
            % (escape(slug(name)), x, y, size, size,
               escape(title or name or "")))
