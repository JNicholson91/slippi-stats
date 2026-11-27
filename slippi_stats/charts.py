"""Hand-rolled inline SVG charts.

No plotting library, no CDN: the report has to open from a local folder years
from now with nothing installed. Colors come in as CSS custom properties so
light and dark mode swap in one place.
"""

import math
from html import escape

from . import icons as icons_mod

# A stock icon plus the gap between it and the name it belongs to.
ICON_PX = 24
ICON_GAP = 8
# Rough width of one character of a .cat label at its CSS size, measured in the
# browser. Only used to size the label column, so an estimate is enough.
CHAR_PX = 7.3

MUTED = "var(--muted)"
GRID = "var(--gridline)"
SERIES = "var(--series-1)"
INK = "var(--text-primary)"
INK2 = "var(--text-secondary)"
# A goal is status, not data -- so it uses the status colour, the one
# thing in this palette that is never a series.
GOAL = "var(--good)"


def _bar_h(x0, y, x1, h, r=4):
    """Horizontal bar path, rounded on the value end only."""
    w = x1 - x0
    if w <= 0.5:
        return "M %.1f,%.1f h 1 v %.1f h -1 Z" % (x0, y, h)
    r = min(r, w, h / 2.0)
    return ("M %.1f,%.1f H %.1f Q %.1f,%.1f %.1f,%.1f V %.1f "
            "Q %.1f,%.1f %.1f,%.1f H %.1f Z") % (
        x0, y, x1 - r, x1, y, x1, y + r, y + h - r,
        x1, y + h, x1 - r, y + h, x0)


def _bar_v(x, y0, y1, w, r=4):
    """Vertical bar path anchored to the baseline y0, rounded on top."""
    h = y0 - y1
    if h <= 0.5:
        return "M %.1f,%.1f h %.1f v -1 h -%.1f Z" % (x, y0, w, w)
    r = min(r, h, w / 2.0)
    return ("M %.1f,%.1f V %.1f Q %.1f,%.1f %.1f,%.1f H %.1f "
            "Q %.1f,%.1f %.1f,%.1f V %.1f Z") % (
        x, y0, y1 + r, x, y1, x + r, y1, x + w - r,
        x + w, y1, x + w, y1 + r, y0)


def _pct(v):
    return "--" if v is None else "%.0f%%" % (v * 100)


def _label(row, key):
    """Careful: an hour of 0 and a count of 0 are both falsy but not missing."""
    value = row.get(key)
    return "?" if value is None or value == "" else str(value)


def _tip(row, label_key, extra=""):
    label = _label(row, label_key)
    return escape("%s -- %s of %d (%dW %dL)%s" % (
        label, _pct(row.get("win_rate")), row.get("games", 0),
        row.get("wins", 0), row.get("losses", 0), extra))


def _ci_tip(row):
    lo, hi = _interval(row)
    if lo is None:
        return ""
    return " -- likely %.0f-%.0f%%" % (lo * 100, hi * 100)


def _open_svg(width, height):
    """Cap the drawing at its natural width so a one-row chart cannot balloon."""
    return ('<svg class="chart" viewBox="0 0 %d %d" role="img" '
            'style="max-width:%dpx" preserveAspectRatio="xMinYMin meet">'
            % (width, height, width))


def auto_label_w(rows, label_key, icon=False, low=90, high=210):
    """Fit the label column to the longest name in these rows.

    A fixed width either clips 'Mr. Game & Watch' or wastes 60px on a page
    whose longest name is 'Fox'. Sizing it to the data does neither.
    """
    longest = max([len(_label(r, label_key)) for r in rows] or [0])
    need = longest * CHAR_PX + 12 + ((ICON_PX + ICON_GAP) if icon else 0)
    return int(max(low, min(high, math.ceil(need))))


def _icon_and_label(row, label_key, label_w, mid, icon):
    """The label column: name right-aligned, icon sitting against the bar.

    Keeping the icons in one column next to the bars gives the eye a rail to
    track along, and a character the icon pack does not cover simply keeps the
    name and the space -- the rows stay aligned either way.
    """
    out = []
    name = _label(row, label_key)
    text_end = label_w - 10
    if icon:
        text_end -= ICON_PX + ICON_GAP
        out.append(icons_mod.use(name, label_w - 10 - ICON_PX,
                                 mid - ICON_PX / 2.0, ICON_PX))
    out.append('<text x="%.1f" y="%.1f" class="cat" text-anchor="end">%s</text>'
               % (text_end, mid + 4, escape(name)))
    return "".join(out)


def _interval(row):
    """The 95% range for a row, computed if the query did not carry one."""
    lo, hi = row.get("ci_low"), row.get("ci_high")
    if lo is None or hi is None:
        from .stats import wilson
        lo, hi = wilson(row.get("wins") or 0, row.get("games") or 0)
    return lo, hi


def _is_thin(row, thin):
    return bool(thin) and (row.get("games") or 0) < thin


def win_rate_bars(rows, label_key, width=560, row_h=28, label_w=150,
                  empty="No games matched.", icon=False, href=None,
                  thin=None, ci=False):
    """Horizontal win-rate bars, one row per category, with an 'even' reference.

    Bar length is win rate; the count sits at the end of the bar as a direct
    label, so a 100% that is really 2 games can never masquerade as a trend.
    Pass label_w=None to fit the label column to the names in these rows.

    `href(row)` makes each row a link. SVG anchors are focusable and follow the
    keyboard like any other link, which is why the drill-down is built from
    them rather than from click handlers -- the page keeps working with no
    JavaScript at all.

    `ci` draws each row's 95% interval as a thin line through the bar, and
    rows under `thin` games are faded -- the two ways the page says "this one
    could easily be noise" without a footnote.
    """
    rows = [r for r in rows if r.get("games")]
    if not rows:
        return '<p class="empty">%s</p>' % escape(empty)

    if label_w is None:
        label_w = auto_label_w(rows, label_key, icon)
    if icon:
        row_h = max(row_h, ICON_PX + 6)
    pad_r = 62
    plot_x0 = label_w
    plot_w = width - label_w - pad_r
    top = 22
    height = top + row_h * len(rows) + 26

    out = [_open_svg(width, height)]

    # gridlines every 25%, plus the even line
    for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
        x = plot_x0 + plot_w * frac
        is_even = abs(frac - 0.5) < 1e-9
        out.append('<line x1="%.1f" y1="%d" x2="%.1f" y2="%d" stroke="%s" '
                   'stroke-width="1" %s/>' % (
                       x, top - 8, x, height - 26, MUTED if is_even else GRID,
                       'stroke-dasharray="3 3"' if is_even else ''))
        out.append('<text x="%.1f" y="%d" class="tick" text-anchor="middle">%d%%'
                   '</text>' % (x, height - 12, frac * 100))
    out.append('<text x="%.1f" y="%d" class="tick even" text-anchor="middle">even'
               '</text>' % (plot_x0 + plot_w * 0.5, top - 12))

    bar_h = row_h - 10
    for i, r in enumerate(rows):
        y = top + i * row_h
        mid = y + bar_h / 2.0
        rate = r.get("win_rate") or 0.0
        x1 = plot_x0 + plot_w * rate
        link = href(r) if href else None
        if link:
            out.append('<a href="%s" class="row-link">' % escape(link))
        out.append('<g class="mark%s"%s data-tip="%s">'
                   % (" thin" if _is_thin(r, thin) else "",
                      "" if link else ' tabindex="0"',
                      _tip(r, label_key, _ci_tip(r) if ci else "")))
        out.append('<rect x="0" y="%.1f" width="%d" height="%d" fill="transparent"/>'
                   % (y - 5, width, row_h))
        out.append(_icon_and_label(r, label_key, label_w, mid, icon))
        out.append('<path d="%s" fill="%s"/>' % (_bar_h(plot_x0, y, x1, bar_h), SERIES))
        label_x = x1
        if ci:
            lo, hi = _interval(r)
            if lo is not None:
                xa, xb = plot_x0 + plot_w * lo, plot_x0 + plot_w * hi
                out.append('<path class="ci" d="M%.1f %.1fH%.1fM%.1f %.1fV%.1fM%.1f %.1fV%.1f"/>'
                           % (xa, mid, xb, xa, mid - 4, mid + 4, xb, mid - 4, mid + 4))
                label_x = max(x1, xb)
        out.append('<text x="%.1f" y="%.1f" class="val">%s <tspan class="n">(%d)</tspan>'
                   '</text>' % (label_x + 8, mid + 4, _pct(r.get("win_rate")),
                                r.get("games", 0)))
        out.append('</g>')
        if link:
            out.append('</a>')
    out.append('</svg>')
    return "".join(out)


def share_text(part, total):
    """A share as a percentage, never rounding a real count down to '0.0%'."""
    if not total:
        return "--"
    pct = 100.0 * part / total
    if 0 < pct < 0.05:
        return "<0.1%"
    return "%.1f%%" % pct


def _nice_step(span, target=5):
    """A round number near span/target, so axis ticks land on 10s not 11.5s."""
    if span <= 0:
        return 1
    raw = span / float(target)
    magnitude = 10 ** math.floor(math.log10(raw))
    for multiple in (1, 2, 2.5, 5, 10):
        if raw <= magnitude * multiple:
            step = magnitude * multiple
            return int(step) if step >= 1 else step
    return int(magnitude * 10)


def count_bars(rows, label_key, width=900, row_h=26, label_w=150,
               empty="No games matched.", icon=False):
    """Horizontal bars of how many games each category holds.

    Length is the count, not a rate -- this answers "how often", and the card
    next to it answers "how well". The share of all games rides along at the
    end of each bar because 46 games means nothing without a denominator.
    Pass label_w=None to fit the label column to the names in these rows.
    """
    rows = [r for r in rows if r.get("games")]
    if not rows:
        return '<p class="empty">%s</p>' % escape(empty)

    total = sum(r["games"] for r in rows)
    biggest = max(r["games"] for r in rows)
    step = _nice_step(biggest)
    axis_max = max(step, math.ceil(biggest / float(step)) * step)

    if label_w is None:
        label_w = auto_label_w(rows, label_key, icon)
    if icon:
        row_h = max(row_h, ICON_PX + 6)
    pad_r = 86
    plot_x0 = label_w
    plot_w = width - label_w - pad_r
    top = 14
    height = top + row_h * len(rows) + 26

    out = [_open_svg(width, height)]

    tick = 0
    while tick <= axis_max + 1e-9:
        x = plot_x0 + plot_w * (tick / float(axis_max))
        out.append('<line x1="%.1f" y1="%d" x2="%.1f" y2="%d" stroke="%s" '
                   'stroke-width="1"/>' % (x, top - 6, x, height - 26, GRID))
        out.append('<text x="%.1f" y="%d" class="tick" text-anchor="middle">%d'
                   '</text>' % (x, height - 12, tick))
        tick += step

    bar_h = row_h - 9
    for i, r in enumerate(rows):
        y = top + i * row_h
        mid = y + bar_h / 2.0
        games = r["games"]
        x1 = plot_x0 + plot_w * (games / float(axis_max))
        out.append('<g class="mark" tabindex="0" data-tip="%s">'
                   % _tip(r, label_key))
        out.append('<rect x="0" y="%.1f" width="%d" height="%d" fill="transparent"/>'
                   % (y - 4, width, row_h))
        out.append(_icon_and_label(r, label_key, label_w, mid, icon))
        out.append('<path d="%s" fill="%s"/>' % (_bar_h(plot_x0, y, x1, bar_h), SERIES))
        out.append('<text x="%.1f" y="%.1f" class="val">%s '
                   '<tspan class="n">(%s)</tspan></text>'
                   % (x1 + 8, mid + 4, "{:,}".format(games),
                      share_text(games, total)))
        out.append('</g>')
    out.append('</svg>')
    return "".join(out)


def win_rate_columns(rows, label_key, width=560, height=230, empty="No games.",
                     label_chars=3, thin=None, ci=False):
    """Vertical win-rate columns -- for naturally ordered categories (weekday, hour).

    `thin` and `ci` work as they do on win_rate_bars.
    """
    rows = [r for r in rows if r.get("games")]
    if not rows:
        return '<p class="empty">%s</p>' % escape(empty)

    left, right, top, bottom = 40, 12, 26, 46
    plot_w = width - left - right
    plot_h = height - top - bottom
    base_y = top + plot_h
    slot = plot_w / len(rows)
    bar_w = min(46.0, slot * 0.62)

    # Direct labels are selective: past a dozen columns the percentages collide,
    # so the hover tooltip and the table view carry the exact numbers instead.
    label_values = slot >= 42

    out = [_open_svg(width, height)]
    for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
        y = base_y - plot_h * frac
        is_even = abs(frac - 0.5) < 1e-9
        out.append('<line x1="%d" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" '
                   'stroke-width="1" %s/>' % (
                       left, y, left + plot_w, y, MUTED if is_even else GRID,
                       'stroke-dasharray="3 3"' if is_even else ''))
        out.append('<text x="%d" y="%.1f" class="tick" text-anchor="end">%d%%</text>'
                   % (left - 8, y + 4, frac * 100))

    for i, r in enumerate(rows):
        cx = left + slot * i + slot / 2.0
        x = cx - bar_w / 2.0
        rate = r.get("win_rate") or 0.0
        y1 = base_y - plot_h * rate
        out.append('<g class="mark%s" tabindex="0" data-tip="%s">'
                   % (" thin" if _is_thin(r, thin) else "",
                      _tip(r, label_key, _ci_tip(r) if ci else "")))
        out.append('<rect x="%.1f" y="%d" width="%.1f" height="%.1f" fill="transparent"/>'
                   % (cx - slot / 2.0, top, slot, plot_h + 20))
        out.append('<path d="%s" fill="%s"/>' % (_bar_v(x, base_y, y1, bar_w), SERIES))
        label_y = y1
        if ci:
            lo, hi = _interval(r)
            if lo is not None:
                ya, yb = base_y - plot_h * lo, base_y - plot_h * hi
                out.append('<path class="ci" d="M%.1f %.1fV%.1fM%.1f %.1fH%.1fM%.1f %.1fH%.1f"/>'
                           % (cx, ya, yb, cx - 4, ya, cx + 4, cx - 4, yb, cx + 4))
                label_y = min(y1, yb)
        if label_values:
            out.append('<text x="%.1f" y="%.1f" class="val mid">%s</text>'
                       % (cx, label_y - 7, _pct(r.get("win_rate"))))
        text = _label(r, label_key)
        out.append('<text x="%.1f" y="%.1f" class="cat mid">%s</text>'
                   % (cx, base_y + 17,
                      escape(text[:label_chars] if label_chars else text)))
        out.append('<text x="%.1f" y="%.1f" class="n mid">%d</text>'
                   % (cx, base_y + 32, r.get("games", 0)))
        out.append('</g>')
    out.append('</svg>')
    return "".join(out)


def win_rate_line(rows, label_key, width=760, height=250, empty="Not enough history.",
                  label_fmt=None, min_label_gap=72):
    """Win rate over time. One series, so no legend -- the title names it.

    `label_fmt` shortens the axis text without touching the tooltip or the
    table, which still carry the full value.
    """
    rows = [r for r in rows if r.get("games")]
    if len(rows) < 2:
        return '<p class="empty">%s</p>' % escape(empty)

    left, right, top, bottom = 40, 16, 22, 44
    plot_w = width - left - right
    plot_h = height - top - bottom
    base_y = top + plot_h
    step = plot_w / max(1, len(rows) - 1)

    def px(i):
        return left + step * i

    def py(rate):
        return base_y - plot_h * (rate or 0.0)

    out = [_open_svg(width, height)]
    for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
        y = base_y - plot_h * frac
        is_even = abs(frac - 0.5) < 1e-9
        out.append('<line x1="%d" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" '
                   'stroke-width="1" %s/>' % (
                       left, y, left + plot_w, y, MUTED if is_even else GRID,
                       'stroke-dasharray="3 3"' if is_even else ''))
        out.append('<text x="%d" y="%.1f" class="tick" text-anchor="end">%d%%</text>'
                   % (left - 8, y + 4, frac * 100))

    pts = " ".join("%.1f,%.1f" % (px(i), py(r.get("win_rate")))
                   for i, r in enumerate(rows))
    out.append('<polyline points="%s" fill="none" stroke="%s" stroke-width="2" '
               'stroke-linejoin="round" stroke-linecap="round"/>' % (pts, SERIES))

    # Space the labels from the newest point backwards. Labelling every Nth
    # from the left and then forcing the last one is what collides two dates on
    # top of each other when the count does not divide evenly.
    every = max(1, int(-(-min_label_gap // step)) if step else 1)
    labelled = set(range(len(rows) - 1, -1, -every))

    for i, r in enumerate(rows):
        x, y = px(i), py(r.get("win_rate"))
        out.append('<g class="mark" tabindex="0" data-tip="%s">' % _tip(r, label_key))
        out.append('<rect x="%.1f" y="%d" width="%.1f" height="%.1f" fill="transparent"/>'
                   % (x - step / 2.0, top, step, plot_h))
        out.append('<circle cx="%.1f" cy="%.1f" r="4.5" fill="%s" stroke="var(--surface-1)" '
                   'stroke-width="2"/>' % (x, y, SERIES))
        out.append('</g>')
        if i in labelled:
            text = _label(r, label_key)
            out.append('<text x="%.1f" y="%.1f" class="cat mid tiny">%s</text>'
                       % (x, base_y + 18,
                          escape(label_fmt(text) if label_fmt else text)))
    out.append('</svg>')
    return "".join(out)


def running_line(points, baseline=None, width=560, height=210,
                 empty="Not enough games yet."):
    """Win rate as games accumulate, against an overall reference.

    The early part of any such line is violent -- one game in, it is 0% or
    100% -- so the first few points are drawn faintly: they are arithmetic,
    not evidence. `baseline` is the player's overall rate, which turns each
    reading into "above or below my own average" rather than a bare number.
    """
    points = [p for p in points if p.get("n")]
    if len(points) < 2:
        return '<p class="empty">%s</p>' % escape(empty)

    left, right, top, bottom = 40, 14, 16, 34
    plot_w = width - left - right
    plot_h = height - top - bottom
    base_y = top + plot_h
    last = points[-1]["n"]

    def px(n):
        return left + plot_w * ((n - 1) / float(max(1, last - 1)))

    def py(rate):
        return base_y - plot_h * (rate or 0.0)

    out = [_open_svg(width, height)]
    for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
        y = py(frac)
        out.append('<line x1="%d" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" '
                   'stroke-width="1"/>' % (left, y, left + plot_w, y, GRID))
        out.append('<text x="%d" y="%.1f" class="tick" text-anchor="end">%d%%'
                   '</text>' % (left - 6, y + 4, frac * 100))

    if baseline is not None:
        y = py(baseline)
        out.append('<line x1="%d" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" '
                   'stroke-width="1" stroke-dasharray="4 3"/>'
                   % (left, y, left + plot_w, y, MUTED))
        out.append('<text x="%.1f" y="%.1f" class="tick">%s overall</text>'
                   % (left + 4, y - 5, _pct(baseline)))

    # Below this many games the running rate is still mostly noise, so the
    # line is drawn faint there and solid once it means something.
    settled = 10
    early = [p for p in points if p["n"] <= settled]
    if len(early) > 1:
        out.append('<polyline points="%s" fill="none" stroke="%s" '
                   'stroke-width="2" stroke-opacity="0.35" '
                   'stroke-linejoin="round"/>'
                   % (" ".join("%.1f,%.1f" % (px(p["n"]), py(p["win_rate"]))
                               for p in early), SERIES))
    rest = [p for p in points if p["n"] >= settled]
    if len(rest) > 1:
        out.append('<polyline points="%s" fill="none" stroke="%s" '
                   'stroke-width="2" stroke-linejoin="round"/>'
                   % (" ".join("%.1f,%.1f" % (px(p["n"]), py(p["win_rate"]))
                               for p in rest), SERIES))

    final = points[-1]
    out.append('<circle cx="%.1f" cy="%.1f" r="4" fill="%s" '
               'stroke="var(--surface-1)" stroke-width="2"/>'
               % (px(final["n"]), py(final["win_rate"]), SERIES))
    out.append('<text x="%d" y="%.1f" class="cat tiny">game 1</text>'
               % (left, base_y + 20))
    out.append('<text x="%.1f" y="%.1f" class="cat tiny" text-anchor="end">'
               'game %d</text>' % (left + plot_w, base_y + 20, last))
    out.append('</svg>')
    return "".join(out)


def _rating_axis(values, target=5):
    """A y-range that frames the ratings, since a rating scale has no zero."""
    low, high = min(values), max(values)
    if high - low < 1:
        low, high = low - 10, high + 10
    step = _nice_step(high - low, target)
    floor = math.floor(low / step) * step
    ceiling = math.ceil(high / step) * step
    if ceiling - floor < step * 2:
        ceiling = floor + step * 2
    return floor, ceiling, step


def rating_line(rows, width=900, height=300, icon=True, tiers=None, goal=None,
                empty="No rating readings yet.", seasons=None):
    """Rating over time, each point wearing that session's character.

    x is real elapsed time, not reading number, so a fortnight's gap looks like
    a fortnight. `tiers` is a list of (rating, name) drawn as rank cutoffs, and
    `goal` is one (rating, name) picked out as the target -- the axis stretches
    to include it, because a goal you cannot see on the chart is not a goal.
    `seasons` is a list of timestamps where a new ranked season began; each
    inside the plotted span gets a labelled marker, so a reset reads as an
    event rather than as a collapse.
    """
    rows = [r for r in rows if r.get("rating") is not None and r.get("taken_at")]
    if len(rows) < 2:
        # One reading is a dot, not a line. Say which of the two it is, so
        # "nothing here" does not look the same as "not enough here yet".
        if len(rows) == 1:
            return ('<p class="empty">Only one reading so far (%.1f on %s). '
                    'The line starts at two.</p>'
                    % (rows[0]["rating"], escape(_short_day(rows[0]["taken_at"]))))
        return '<p class="empty">%s</p>' % escape(empty)

    def epoch(row):
        # Naive local ISO sorts and subtracts fine as a date ordinal.
        d = row["taken_at"][:10]
        y, m, day = int(d[0:4]), int(d[5:7]), int(d[8:10])
        seconds = 0
        if len(row["taken_at"]) >= 19:
            seconds = (int(row["taken_at"][11:13]) * 3600
                       + int(row["taken_at"][14:16]) * 60)
        return _days_from_civil(y, m, day) * 86400.0 + seconds

    times = [epoch(r) for r in rows]
    span = max(times) - min(times) or 1.0
    values = [r["rating"] for r in rows]
    framed = list(values)
    if goal:
        framed.append(goal[0])
    floor, ceiling, step = _rating_axis(framed)

    # Room on the right for the cutoff names, but only if there are any.
    left, right, top, bottom = 54, 20, 26, 46
    if tiers or goal:
        right = 96
    plot_w = width - left - right
    plot_h = height - top - bottom
    base_y = top + plot_h

    # Points are markers with width, so the first and last need room inside the
    # plot or they overhang the axis and the cutoff labels.
    inset = 15 if icon else 6
    inner = max(1.0, plot_w - inset * 2)

    def px(t):
        return left + inset + inner * ((t - times[0]) / span)

    def py(v):
        return base_y - plot_h * ((v - floor) / float(ceiling - floor))

    out = [_open_svg(width, height)]

    tick = floor
    while tick <= ceiling + 1e-9:
        y = py(tick)
        out.append('<line x1="%d" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" '
                   'stroke-width="1"/>' % (left, y, left + plot_w, y, GRID))
        out.append('<text x="%d" y="%.1f" class="tick" text-anchor="end">%d</text>'
                   % (left - 8, y + 4, round(tick)))
        tick += step

    # Rank cutoffs sit behind the line: they are the ladder being climbed, not
    # a second series. The goal gets the status colour, since that is what it
    # is -- a target, not data.
    goal_rating = goal[0] if goal else None
    for rating, name in (tiers or []):
        if not floor <= rating <= ceiling:
            continue
        if goal_rating is not None and abs(rating - goal_rating) < 0.01:
            continue
        y = py(rating)
        out.append('<line x1="%d" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" '
                   'stroke-width="1" stroke-dasharray="2 4"/>'
                   % (left, y, left + plot_w, y, MUTED))
        out.append('<text x="%.1f" y="%.1f" class="tick">%s</text>'
                   % (left + plot_w + 8, y + 4, escape(name)))

    if goal and floor <= goal_rating <= ceiling:
        y = py(goal_rating)
        out.append('<line x1="%d" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" '
                   'stroke-width="2" stroke-dasharray="6 4"/>'
                   % (left, y, left + plot_w, y, GOAL))
        out.append('<text x="%.1f" y="%.1f" class="goal">%s</text>'
                   % (left + plot_w + 8, y + 4, escape(goal[1])))

    for stamp in seasons or []:
        t = epoch({"taken_at": stamp})
        if not times[0] <= t <= times[-1]:
            continue
        x = px(t)
        out.append('<line class="season" x1="%.1f" y1="%d" x2="%.1f" y2="%.1f"/>'
                   % (x, top - 6, x, base_y))
        out.append('<text x="%.1f" y="%d" class="tick season-label">new season</text>'
                   % (x + 5, top + 6))

    points = " ".join("%.1f,%.1f" % (px(t), py(v)) for t, v in zip(times, values))
    out.append('<polyline points="%s" fill="none" stroke="%s" stroke-width="2" '
               'stroke-linejoin="round" stroke-linecap="round"/>' % (points, SERIES))

    # Date labels along the bottom, spaced so they cannot collide.
    last_x = None
    for r, t in zip(rows, times):
        x = px(t)
        if last_x is not None and x - last_x < 76:
            continue
        last_x = x
        out.append('<text x="%.1f" y="%.1f" class="cat mid tiny">%s</text>'
                   % (x, base_y + 30, escape(_short_day(r["taken_at"]))))

    radius = 13 if icon else 5
    for r, t, v in zip(rows, times, values):
        x, y = px(t), py(v)
        out.append('<g class="mark" tabindex="0" data-tip="%s">' % _rating_tip(r))
        out.append('<rect x="%.1f" y="%d" width="%.1f" height="%.1f" '
                   'fill="transparent"/>' % (x - 16, top, 32, plot_h))
        name = r.get("main_character")
        if icon and name and icons_mod.has(name):
            out.append('<circle cx="%.1f" cy="%.1f" r="%d" fill="var(--surface-1)" '
                       'stroke="%s" stroke-width="2"/>' % (x, y, radius, SERIES))
            out.append(icons_mod.use(name, x - 10, y - 10, 20, title=name))
        else:
            out.append('<circle cx="%.1f" cy="%.1f" r="4.5" fill="%s" '
                       'stroke="var(--surface-1)" stroke-width="2"/>'
                       % (x, y, SERIES))
        out.append('</g>')
    out.append('</svg>')
    return "".join(out)


def _days_from_civil(y, m, d):
    """Days since 1970-01-01, Howard Hinnant's algorithm -- no imports needed."""
    y -= m <= 2
    era = (y if y >= 0 else y - 399) // 400
    yoe = y - era * 400
    doy = (153 * (m + (-3 if m > 2 else 9)) + 2) // 5 + d - 1
    doe = yoe * 365 + yoe // 4 - yoe // 100 + doy
    return era * 146097 + doe - 719468


_MONTHS_SHORT = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
                 "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _short_day(stamp):
    try:
        return "%s %d" % (_MONTHS_SHORT[int(stamp[5:7]) - 1], int(stamp[8:10]))
    except (ValueError, IndexError):
        return stamp[:10]


def _rating_tip(row):
    bits = ["%s -- %.1f" % (_short_day(row["taken_at"]), row["rating"])]
    if row.get("delta") is not None:
        bits.append("%+.1f" % row["delta"])
    if row.get("games"):
        bits.append("%d games %dW %dL" % (row["games"], row["wins"], row["losses"]))
    if row.get("main_character"):
        played = "mostly %s (%d)" % (row["main_character"], row["main_games"])
        # Say when the icon is one of several equals rather than a winner.
        if row.get("main_tied", 0) > 1:
            others = row.get("tied_with") or []
            played += (" -- level with %s" % ", ".join(others[:3])
                       + (" and %d more" % (len(others) - 3) if len(others) > 3
                          else ""))
        bits.append(played)
    return escape(" | ".join(bits))


# A witch hat traced as if it were a plotted series: outline first, then the
# hat band. Coordinates are percentages of the plot area, y measured from the
# bottom like a real chart, so the shape sits on the grid the same way data does.
_HAT_OUTLINE = [
    (8, 27), (19, 32), (30, 34),                  # brim, left half
    (37, 53), (46, 72), (56, 86),                 # up the tapering cone
    (66, 94), (75, 92), (79, 84), (71, 79),       # the tip, curling over
    (62, 70), (57, 52), (60, 34),                 # back down the right side
    (73, 32), (92, 27),                           # brim, right half
    (76, 18), (50, 14), (24, 18),                 # under the brim
]
# Sits clear of the brim so the two do not read as one tangle of points.
_HAT_BAND = [(32, 40), (45, 42), (58, 40)]


def _short_tier(name):
    return name.replace("Platinum", "Plat").replace("Diamond", "Dia")


def progress_track(start, current, best, goal, goal_name, tiers=None, width=900,
                   complete=False):
    """The road from where a challenge began to its goal, with the rank steps on it.

    One filled bar from the starting rating to the current one, the rank
    cut-offs in between as labelled ticks, and a small mark for the best
    reading so far. Before a challenge starts there is no starting rating, so
    the road begins at the floor of the current rank instead. A finished
    challenge is drawn full, in the status green.
    """
    if current is None or goal is None:
        return ""
    if start is None:
        floors = [t for t, _n in (tiers or []) if t <= current]
        start = max(floors) if floors else current
    left = min(start, current, goal - 1.0)
    right = max(goal, current)
    span = (right - left) or 1.0
    pad_l, pad_r = 12, 12
    plot_w = width - pad_l - pad_r
    height, track_y, track_h = 74, 30, 12

    def px(v):
        return pad_l + plot_w * (min(max(v, left), right) - left) / span

    out = [_open_svg(width, height)]
    out.append('<rect class="track" x="%d" y="%d" width="%d" height="%d" rx="6"/>'
               % (pad_l, track_y, plot_w, track_h))
    fill_to = right if complete else current
    if fill_to > start:
        out.append('<rect class="%s" x="%.1f" y="%d" width="%.1f" height="%d" rx="6"/>'
                   % ("track-done" if complete else "track-fill",
                      px(start), track_y, px(fill_to) - px(start), track_h))
    for rating, name in tiers or []:
        if left < rating < goal:
            x = px(rating)
            out.append('<line class="track-tick" x1="%.1f" y1="%d" x2="%.1f" y2="%d"/>'
                       % (x, track_y - 4, x, track_y + track_h + 4))
            out.append('<text class="tick mid" x="%.1f" y="%d">%s</text>'
                       % (x, track_y + track_h + 18, escape(_short_tier(name))))
    if best is not None and best > current and not complete:
        x = px(best)
        out.append('<g class="mark" tabindex="0" data-tip="Best so far: %.1f">'
                   '<line class="track-best" x1="%.1f" y1="%d" x2="%.1f" y2="%d"/></g>'
                   % (best, x, track_y - 6, x, track_y + track_h + 6))
    if not complete:
        out.append('<g class="mark" tabindex="0" data-tip="Now: %.1f">'
                   '<circle class="track-now" cx="%.1f" cy="%.1f" r="8"/></g>'
                   % (current, px(current), track_y + track_h / 2.0))
    out.append('<text class="tick" x="%d" y="%d">%.0f</text>' % (pad_l, track_y - 10, left))
    out.append('<text class="goal" x="%d" y="%d" text-anchor="end">%s &middot; %.0f</text>'
               % (width - pad_r, track_y - 10, escape(goal_name), goal))
    out.append("</svg>")
    return "".join(out)


def witch_hat(width=520, height=230, label="Witch hat"):
    """A decorative panel drawn in the same language as the real charts.

    Alice's idea: the gridlines, the connecting line and the round markers of a
    plotted series, but the points trace her witch hat instead of data. It
    carries no numbers, no axis labels and no reference line -- those are what
    make a chart a claim, and this one is not making any.
    """
    # Tighter margins than a data chart: there are no tick labels to leave room
    # for, and the 40px gutter a real chart reserves would throw the hat off
    # centre.
    left, right, top, bottom = 16, 16, 14, 14
    plot_w = width - left - right
    plot_h = height - top - bottom
    base_y = top + plot_h

    # Gridlines span the full panel like any other chart, but the hat is drawn
    # into a centred square keyed off the height. A plot area is typically far
    # wider than it is tall, and mapping 0-100 onto both axes independently
    # would squash the hat into a puddle.
    hat_w = min(plot_w, plot_h)
    hat_x0 = left + (plot_w - hat_w) / 2.0

    def px(x):
        return hat_x0 + hat_w * (x / 100.0)

    def py(y):
        return base_y - plot_h * (y / 100.0)

    out = [_open_svg(width, height).replace(
        'class="chart"', 'class="chart decor"').replace(
        'role="img"', 'role="img" aria-label="%s"' % escape(label))]
    out.append("<title>%s</title>" % escape(label))

    # The same recessive grid the data charts sit on -- but no tick numbers,
    # and no dashed "even" rule, because there is nothing to be even with.
    for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
        y = base_y - plot_h * frac
        out.append('<line x1="%d" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" '
                   'stroke-width="1"/>' % (left, y, left + plot_w, y, GRID))

    points = " ".join("%.1f,%.1f" % (px(x), py(y)) for x, y in _HAT_OUTLINE)
    first = _HAT_OUTLINE[0]
    out.append('<polygon points="%s" fill="var(--witch)" fill-opacity="0.16" '
               'stroke="none"/>' % points)
    out.append('<polyline points="%s %.1f,%.1f" fill="none" stroke="var(--witch)" '
               'stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>'
               % (points, px(first[0]), py(first[1])))
    out.append('<polyline points="%s" fill="none" stroke="var(--witch)" '
               'stroke-width="2" stroke-linejoin="round" stroke-linecap="round" '
               'opacity="0.75"/>'
               % " ".join("%.1f,%.1f" % (px(x), py(y)) for x, y in _HAT_BAND))

    for x, y in _HAT_OUTLINE + _HAT_BAND:
        out.append('<circle cx="%.1f" cy="%.1f" r="4" fill="var(--witch)" '
                   'stroke="var(--surface-1)" stroke-width="2"/>'
                   % (px(x), py(y)))
    out.append("</svg>")
    return "".join(out)


def bands(rows, empty="Not enough games."):
    """The three length bands as a compact row-per-band summary.

    Deliberately not a chart: three numbers with their definitions read better
    as a small table of records than as three more bars under a bar chart.
    """
    rows = [r for r in rows if r.get("games")]
    if not rows:
        return '<p class="empty">%s</p>' % escape(empty)
    out = ['<div class="bands">']
    for r in rows:
        share = r.get("share")
        share_text = "" if share is None else " &middot; %.0f%% of games" % (share * 100)
        note = ""
        if r.get("thin"):
            # Say it plainly rather than letting a big percentage off a dozen
            # games sit there looking authoritative.
            note = ('<div class="band-thin">too few games to read%s</div>'
                    % (" &mdash; try %s" % escape(r["suggestion"])
                       if r.get("suggestion") else ""))
        out.append(
            '<div class="band%s">'
            '<div class="band-label">%s</div>'
            '<div class="band-range">%s &middot; avg %s</div>'
            '<div class="band-rate">%s</div>'
            '<div class="band-n">%dW %dL of %s games%s</div>%s'
            '</div>'
            % (" thin" if r.get("thin") else "",
               escape(r.get("label") or "?"), escape(r.get("range") or ""),
               escape(r.get("avg_length") or "--"), _pct(r.get("win_rate")),
               r.get("wins", 0), r.get("losses", 0),
               "{:,}".format(r.get("games", 0)), share_text, note))
    out.append('</div>')
    return "".join(out)


class Html(str):
    """A formatter result that is already markup and must not be escaped again.

    Everything else a column formatter returns is escaped, so this is the one
    deliberate way to put a tag in a cell.
    """


def tie_note(tied):
    """'(3-way tie)' when a most-played is really several equals."""
    return " (%d-way tie)" % tied if tied and tied > 1 else ""


def icon_name(name, count=None, tied=0):
    """An icon and its name for a table cell, the way the charts pair them.

    Falls back to the bare name when the icon pack has no file for it, so a
    cell is never left empty. The drawn size is CSS's business -- the viewBox
    matches the symbol so the icon scales instead of being cropped.
    """
    if not name:
        return Html("")
    label = str(name)
    mark = ""
    if icons_mod.has(name):
        mark = ('<svg class="ic" viewBox="0 0 %d %d" aria-hidden="true">'
                '<use href="#ic-%s"/></svg>'
                % (icons_mod.BOX, icons_mod.BOX, escape(icons_mod.slug(name))))
    tail = ""
    if count is not None:
        tail = ('<span class="n">(%s)%s</span>'
                % ("{:,}".format(count), escape(tie_note(tied))))
    return Html('<span class="who">%s<span>%s</span>%s</span>'
                % (mark, escape(label), tail))


def table(rows, columns, empty="Nothing to show.", row_class=None):
    """The table view every chart is required to have an accessible twin of."""
    if not rows:
        return '<p class="empty">%s</p>' % escape(empty)
    head = "".join('<th%s>%s</th>' % (' class="num"' if c[2] else "", escape(c[1]))
                   for c in columns)
    body = []
    for r in rows:
        cells = []
        for key, _title, numeric, fmt in columns:
            val = fmt(r) if callable(fmt) else r.get(key)
            text = ("" if val is None else
                    val if isinstance(val, Html) else escape(str(val)))
            cells.append('<td%s>%s</td>' % (' class="num"' if numeric else "",
                                            text))
        cls = row_class(r) if row_class else None
        body.append("<tr%s>%s</tr>" % (' class="%s"' % escape(cls) if cls else "",
                                       "".join(cells)))
    return ('<table class="grid"><thead><tr>%s</tr></thead><tbody>%s</tbody></table>'
            % (head, "".join(body)))
