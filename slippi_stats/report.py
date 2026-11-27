"""Render a self-contained HTML dashboard for one connect code."""

import os
from datetime import datetime
from html import escape

from . import challenge as challenge_mod
from . import charts, icons, ratings, stats

_CSS = """
/* Purple data, green for "ahead", on faintly purple surfaces. Every colour
   below was run through the palette validator against these exact surfaces:
   the series purple clears the lightness band, the chroma floor and 3:1 in both
   modes, and every ink clears 4.5:1. Green stays reserved for status -- it is
   never a series colour -- so nothing depends on telling purple from green. */
:root { color-scheme: light dark; }
.viz-root {
  color-scheme: light;
  --surface-1: #fdfcfe; --page: #f7f4fb;
  --text-primary: #1a1425; --text-secondary: #574b68; --muted: #756989;
  --gridline: #e7e1f0; --baseline: #cfc5de;
  --series-1: #7c3aed; --good: #15803d; --critical: #be123c;
  --border: rgba(26,20,37,0.12);
  --glow: rgba(124,58,237,0.07);
  /* Alice's green. One value for both themes: 3.2:1 on this surface and
     5.5:1 on the dark one, so it reads on black and on white as asked. */
  --witch: #16a34a;
}
@media (prefers-color-scheme: dark) {
  :root:where(:not([data-theme="light"])) .viz-root {
    color-scheme: dark;
    --surface-1: #191325; --page: #0e0a15;
    --text-primary: #f5f1fa; --text-secondary: #c3b6d6; --muted: #9c8fb2;
    --gridline: #2a2138; --baseline: #3a2f4d;
    --series-1: #9d7bf5; --good: #4ade80; --critical: #fb7185;
    --border: rgba(245,241,250,0.12);
    --glow: rgba(157,123,245,0.10);
    --witch: #16a34a;
  }
}
:root[data-theme="dark"] .viz-root {
  color-scheme: dark;
  --surface-1: #191325; --page: #0e0a15;
  --text-primary: #f5f1fa; --text-secondary: #c3b6d6; --muted: #9c8fb2;
  --gridline: #2a2138; --baseline: #3a2f4d;
  --series-1: #9d7bf5; --good: #4ade80; --critical: #fb7185;
  --border: rgba(245,241,250,0.12);
  --glow: rgba(157,123,245,0.10);
  --witch: #16a34a;
}

* { box-sizing: border-box; }
body { margin: 0; background: var(--page); color: var(--text-primary);
  font-family: system-ui, -apple-system, "Segoe UI", sans-serif; font-size: 14px;
  line-height: 1.5; }
.wrap { max-width: 1180px; margin: 0 auto; padding: 28px 20px 64px; }

header.top { display: flex; align-items: baseline; gap: 14px; flex-wrap: wrap;
  margin-bottom: 4px; }
h1 { font-size: 26px; margin: 0; letter-spacing: -0.01em; color: var(--series-1); }
h1 .name { color: var(--text-secondary); font-weight: 400; }
.sub { color: var(--text-secondary); margin: 0 0 22px; }
.sub code { background: var(--surface-1); border: 1px solid var(--border);
  border-radius: 5px; padding: 1px 6px; }

button.theme { margin-left: auto; background: var(--surface-1); color: var(--text-secondary);
  border: 1px solid var(--border); border-radius: 8px; padding: 6px 12px;
  cursor: pointer; font: inherit; font-size: 13px; }
button.theme:hover { color: var(--text-primary); }

/* The rank rides in the header next to the code and name -- it is part of who
   this page is about, not a separate finding. */
.rank { display: inline-flex; align-items: center; gap: 9px; padding: 4px 13px 4px 5px;
  background: var(--surface-1); border: 1px solid var(--border);
  border-radius: 999px; text-decoration: none; color: inherit;
  align-self: center; }
.rank svg.rank-badge { flex: none; display: block; }
.rank .tier { font-size: 15px; font-weight: 650; letter-spacing: -0.01em; }
.rank .rating { font-size: 12.5px; color: var(--text-secondary);
  font-variant-numeric: tabular-nums; }
.rank:hover .tier { text-decoration: underline; }
@media (max-width: 560px) { .rank .rating { display: none; } }

/* The decorative panel. Same card, same grid, same markers as a real chart --
   but no numbers, no axis labels and no reference line, so it never reads as a
   claim about anything. */
/* Shrink-wrapped and centred: a full-width panel around a hat this size would
   read as a chart that failed to load. */
.decor-card { display: flex; align-items: center; justify-content: center;
  padding: 14px 18px; margin: 0 auto 20px; width: max-content; max-width: 100%; }

/* The tiles keep their four-across grid and the hat takes the column beside
   them, stretched to the same height as the two rows. */
.stats-row { display: grid; grid-template-columns: minmax(0, 1fr) 300px;
  gap: 18px; align-items: stretch; margin-bottom: 30px; }
.stats-row .tiles { margin-bottom: 0; }
.stats-row .decor-card { margin: 0; width: auto; height: 100%; }
@media (max-width: 1000px) { .stats-row { grid-template-columns: 1fr; } }

nav.views { display: flex; flex-wrap: wrap; gap: 8px; margin: 0 0 20px; }
nav.views a { text-decoration: none; font-size: 13px; padding: 6px 13px;
  border-radius: 999px; border: 1px solid var(--border);
  background: var(--surface-1); color: var(--text-secondary); }
nav.views a:hover { color: var(--text-primary); }
nav.views a[aria-current="page"] { background: var(--series-1); color: #fff;
  border-color: transparent; font-weight: 600; }

/* Four across, so the eight tiles make two full rows instead of a ragged one. */
.tiles { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px; margin-bottom: 30px; }
@media (max-width: 900px) { .tiles { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
@media (max-width: 420px) { .tiles { grid-template-columns: 1fr; } }
.tile { background: var(--surface-1); border: 1px solid var(--border);
  border-radius: 12px; padding: 14px 16px; }
.tile .label { color: var(--text-secondary); font-size: 12px; text-transform: uppercase;
  letter-spacing: 0.05em; }
.tile .value { font-size: 30px; font-weight: 650; letter-spacing: -0.02em;
  margin-top: 2px; white-space: nowrap; }
.tile .value.long { font-size: 23px; }
.tile .note { color: var(--muted); font-size: 12px; }
.tile .value.good { color: var(--good); }
.tile .value.bad { color: var(--critical); }

section.card { background: var(--surface-1); border: 1px solid var(--border);
  border-radius: 12px; padding: 18px 20px 16px; margin-bottom: 18px; }
section.card.feature { box-shadow: 0 0 0 1px var(--glow), 0 6px 26px var(--glow); }
section.card h2 { font-size: 15px; margin: 0 0 2px; letter-spacing: -0.005em; }
section.card p.hint { color: var(--text-secondary); font-size: 12.5px; margin: 0 0 12px; }
/* stretch, not start: two cards sitting side by side should end level, even
   when one has three times the rows. */
.cols { display: grid; grid-template-columns: repeat(auto-fit, minmax(330px, 1fr));
  gap: 18px; align-items: stretch; }
.split { display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr));
  gap: 22px; align-items: start; }
.split h3 { font-size: 12px; margin: 0 0 6px; color: var(--text-secondary);
  text-transform: uppercase; letter-spacing: 0.05em; }

.bands { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
  gap: 12px; margin-top: 16px; padding-top: 16px;
  border-top: 1px solid var(--gridline); }
.band-label { font-size: 13px; font-weight: 600; }
.band-range { color: var(--muted); font-size: 12px; margin-top: 1px; }
.band-rate { font-size: 26px; font-weight: 650; color: var(--series-1);
  letter-spacing: -0.02em; margin-top: 6px; font-variant-numeric: tabular-nums; }
.band-n { color: var(--text-secondary); font-size: 12px; }
.band.thin .band-rate { color: var(--muted); }
.band-thin { color: var(--critical); font-size: 12px; margin-top: 2px; }

svg.chart { width: 100%; height: auto; overflow: visible; display: block; }
/* The icon sprite: present in the DOM so <use> can reach it, occupying nothing. */
svg.sprite { position: absolute; width: 0; height: 0; overflow: hidden; }
svg.chart text { font-family: inherit; }
.tick { fill: var(--muted); font-size: 11px; }
.goal { fill: var(--good); font-size: 11px; font-weight: 650; }
.tick.even { fill: var(--text-secondary); font-size: 10.5px; letter-spacing: 0.04em; }
.cat { fill: var(--text-primary); font-size: 12.5px; }
.cat.tiny { font-size: 11px; fill: var(--text-secondary); }
/* Knock the surface colour out from behind value labels so a gridline or the
   "even" rule never runs through the digits. */
.val { fill: var(--text-secondary); font-size: 12px; font-variant-numeric: tabular-nums;
  paint-order: stroke; stroke: var(--surface-1); stroke-width: 3px;
  stroke-linejoin: round; }
.val .n, .n { fill: var(--muted); font-size: 11px; }
.mid { text-anchor: middle; }
g.mark { cursor: default; }
g.mark:hover path, g.mark:focus path, g.mark:hover circle, g.mark:focus circle
  { filter: brightness(1.12); }
g.mark:focus { outline: none; }

details.tv { margin-top: 10px; }
details.tv > summary { cursor: pointer; color: var(--text-secondary); font-size: 12.5px;
  list-style: none; }
details.tv > summary::before { content: "table "; color: var(--muted); }
details.tv[open] > summary { margin-bottom: 8px; }

table.grid { border-collapse: collapse; width: 100%; font-size: 13px; }
table.grid th, table.grid td { text-align: left; padding: 6px 10px 6px 0;
  border-bottom: 1px solid var(--gridline); }
table.grid th { color: var(--text-secondary); font-weight: 600; font-size: 12px;
  text-transform: uppercase; letter-spacing: 0.04em; }
table.grid td.num, table.grid th.num { text-align: right;
  font-variant-numeric: tabular-nums; padding-right: 14px; }
table.grid tbody tr:hover { background: color-mix(in srgb, var(--series-1) 7%, transparent); }
/* Icon and name in a table cell. The icon never shrinks and never pushes the
   row height around. */
/* The per-character drill-down. Panels are hidden until one is targeted by
   a link, so this needs no script and no state. They live in their own
   full-width card: opening one inside the character card would stretch its
   neighbour in .cols and leave a void beside it. */
section.card.detail { scroll-margin-top: 16px; }
/* Jumping to a panel should land on the card's title, not crop it off. */
.drill-panel { display: none; scroll-margin-top: 76px; }
.drill-panel:target { display: block; }
.drill-panel:focus { outline: none; }
/* CSS cannot look backwards without :has(), so the panel shown by default
   sits after the others and a plain sibling selector hides it. */
.drill-panel:target ~ .drill-default { display: none; }
.drill-note { font-size: 12px; color: var(--muted); margin-left: auto; }
.drill-head { display: flex; align-items: center; gap: 12px; flex-wrap: wrap;
  margin: 4px 0 8px; }
.drill-record { color: var(--text-secondary); font-size: 13px;
  font-variant-numeric: tabular-nums; }
.drill-gap { font-size: 12px; font-variant-numeric: tabular-nums; }
.drill-gap.good { color: var(--good); }
.drill-gap.bad { color: var(--critical); }
.drill-close { margin-left: auto; font-size: 12px; color: var(--muted); }
svg.chart a.row-link { cursor: pointer; }
svg.chart a.row-link:hover .cat, svg.chart a.row-link:focus .cat {
  fill: var(--series-1); }
svg.chart a.row-link:focus { outline: 2px solid var(--series-1);
  outline-offset: -2px; }

.who { display: inline-flex; align-items: center; gap: 6px; }
.who svg.ic { width: 18px; height: 18px; flex: none; display: block; }
.who .n { color: var(--muted); font-size: 12px; font-variant-numeric: tabular-nums; }
.w { color: var(--good); font-weight: 600; }
.l { color: var(--critical); font-weight: 600; }

p.empty { color: var(--muted); font-size: 13px; margin: 6px 0 2px; }

/* Challenge pages. The hero is the first thing on the page because progress
   toward the goal is the story; win rate and record sit below it. */
section.card.hero { padding: 18px 22px 14px; margin-bottom: 18px; }
.hero-head { display: flex; flex-wrap: wrap; align-items: baseline; gap: 6px 14px;
  margin-bottom: 12px; }
.hero-status { font-size: 13px; font-weight: 650; color: var(--series-1);
  text-transform: uppercase; letter-spacing: 0.06em; }
.hero-rules { color: var(--text-secondary); font-size: 13px; }
.hero-tiles { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px; margin-bottom: 6px; }
@media (max-width: 900px) { .hero-tiles { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
.hero-tiles .tile { border: none; padding: 4px 0; background: none; }
.hero-records { color: var(--text-secondary); font-size: 12.5px; margin-top: 4px;
  font-variant-numeric: tabular-nums; }
.hero-records b { color: var(--text-primary); font-weight: 600; }
.hero-note { color: var(--muted); font-size: 12.5px; margin: 8px 0 0; }
.stamp { display: inline-block; border: 2px solid var(--good); color: var(--good);
  border-radius: 8px; padding: 4px 12px; font-weight: 700; font-size: 15px;
  letter-spacing: 0.02em; }
.track { fill: var(--gridline); }
.track-fill { fill: var(--series-1); }
.track-done { fill: var(--good); }
.track-tick { stroke: var(--baseline); stroke-width: 1.5; }
.track-best { stroke: var(--text-secondary); stroke-width: 2; }
.track-now { fill: var(--surface-1); stroke: var(--series-1); stroke-width: 3; }
.banner { display: flex; flex-wrap: wrap; gap: 6px 12px; align-items: baseline;
  background: var(--surface-1); border: 1px solid var(--border);
  border-left: 4px solid var(--series-1); border-radius: 10px;
  padding: 10px 14px; margin: 0 0 18px; font-size: 13.5px; }
.banner a { color: var(--series-1); font-weight: 600; }
/* Noise: a rate on too few games is drawn faint, and every bar carries its
   likely range, so a 100% off three games cannot pass for a result. */
g.mark.thin path, g.mark.thin .val { opacity: 0.45; }
path.ci { stroke: var(--text-secondary); stroke-width: 1.5; fill: none; }
tr.thin td { color: var(--muted); }
line.season { stroke: var(--muted); stroke-width: 1.5; }
.season-label { font-style: italic; }
table.grid td.cp { text-align: center; font-variant-numeric: tabular-nums;
  padding-right: 6px; }
table.grid th.cp { text-align: center; }
td.cp .n { display: block; }
td.cp.thin { color: var(--muted); }
td.cp.good { color: var(--good); font-weight: 600; }
td.cp.bad { color: var(--critical); font-weight: 600; }
footer { color: var(--muted); font-size: 12px; margin-top: 26px; }

#tip { position: fixed; z-index: 9; pointer-events: none; opacity: 0;
  transition: opacity .1s; background: var(--surface-1); color: var(--text-primary);
  border: 1px solid var(--border); border-radius: 8px; padding: 6px 10px;
  font-size: 12.5px; box-shadow: 0 6px 20px rgba(0,0,0,.16); max-width: 300px; }
#tip.on { opacity: 1; }

@media print { button.theme { display: none; } details.tv { display: block; } }
"""

_JS = """
(function () {
  var tip = document.getElementById('tip');
  function show(e, text) {
    tip.textContent = text;
    tip.classList.add('on');
    var x = (e.clientX || 0) + 14, y = (e.clientY || 0) + 16;
    var w = tip.offsetWidth, h = tip.offsetHeight;
    if (x + w > window.innerWidth - 8) x = window.innerWidth - w - 8;
    if (y + h > window.innerHeight - 8) y = (e.clientY || 0) - h - 12;
    tip.style.left = x + 'px'; tip.style.top = y + 'px';
  }
  function hide() { tip.classList.remove('on'); }
  document.addEventListener('mousemove', function (e) {
    var g = e.target.closest ? e.target.closest('g.mark') : null;
    if (g && g.dataset.tip) show(e, g.dataset.tip); else hide();
  });
  document.addEventListener('focusin', function (e) {
    var g = e.target.closest ? e.target.closest('g.mark') : null;
    if (!g || !g.dataset.tip) return hide();
    var r = g.getBoundingClientRect();
    show({ clientX: r.left + r.width / 2, clientY: r.top }, g.dataset.tip);
  });
  document.addEventListener('focusout', hide);
  document.addEventListener('scroll', hide, true);

  var btn = document.getElementById('theme');
  btn.addEventListener('click', function () {
    var dark = document.documentElement.getAttribute('data-theme') === 'dark';
    if (!document.documentElement.hasAttribute('data-theme')) {
      dark = window.matchMedia('(prefers-color-scheme: dark)').matches;
    }
    document.documentElement.setAttribute('data-theme', dark ? 'light' : 'dark');
    btn.textContent = dark ? 'Dark mode' : 'Light mode';
  });
})();
"""


def _pct(v):
    return "--" if v is None else "%.1f%%" % (v * 100)


def _tile(label, value, note="", cls=""):
    value = str(value)
    if len(value) > 8:
        cls = (cls + " long").strip()
    return ('<div class="tile"><div class="label">%s</div>'
            '<div class="value%s">%s</div><div class="note">%s</div></div>'
            % (escape(label), (" " + cls) if cls else "", escape(value),
               escape(note)))


def _rate_cols(label_title, label_key):
    return [
        (label_key, label_title, False, None),
        ("games", "Games", True, None),
        ("wins", "W", True, None),
        ("losses", "L", True, None),
        ("win_rate", "Win %", True, lambda r: _pct(r["win_rate"])),
    ]


def _card(title, hint, chart_html, table_html, feature=False):
    """A titled card. An empty hint renders nothing, not an empty line."""
    return ('<section class="card%s"><h2>%s</h2>%s%s'
            '<details class="tv"><summary>view</summary>%s</details></section>'
            % (" feature" if feature else "", escape(title),
               ('<p class="hint">%s</p>' % escape(hint)) if hint else "",
               chart_html, table_html))


def _nav_html(nav):
    if not nav or len(nav) < 2:
        return ""
    links = "".join(
        '<a href="%s"%s>%s</a>'
        % (escape(item["href"]),
           ' aria-current="page"' if item.get("active") else "",
           escape(item["title"]))
        for item in nav)
    return '<nav class="views">%s</nav>' % links


# Half a year of weekly points: long enough to show form, short enough that
# the line is still a shape rather than a hairball.
WEEKS_SHOWN = 26

_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
           "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _short_date(iso):
    """'2026-08-24' -> 'Aug 24', for axis labels only."""
    try:
        year, month, day = (int(part) for part in iso.split("-"))
        return "%s %d" % (_MONTHS[month - 1], day)
    except (ValueError, IndexError):
        return iso


SORTS = ("rate", "name", "games")


def _sorted(rows, name_key, how):
    """Order a category breakdown for display.

    'rate' makes the bars a clean staircase, which is what a horizontal bar
    chart is for; 'name' is easier to look a character up in; 'games' keeps
    the order the query returned, biggest sample first.
    """
    def name_of(row):
        return str(row.get(name_key) or "").lower()

    if how == "rate":
        # Ties broken by sample size, so the 100%-off-two-games rows do not
        # outrank a real result they happen to match -- then by name, so an
        # order that is arbitrary is at least the same every run.
        return sorted(rows, key=lambda r: (-(r.get("win_rate") or 0.0),
                                           -(r.get("games") or 0), name_of(r)))
    if how == "name":
        return sorted(rows, key=name_of)
    return sorted(rows, key=lambda r: (-(r.get("games") or 0), name_of(r)))


def _drill_id(name, prefix="c-"):
    return prefix + icons.slug(name)


def _drillable(mine, running):
    """Characters with enough games to draw a line for."""
    series = {r["character"]: r for r in running}
    out = []
    for row in mine:
        run = series.get(row["character"])
        if run and len(run["points"]) > 1:
            out.append(run)
    return out


def _character_card(mine, running, title="Character Win Rate", card_id="characters",
                    prefix="c-", table_title="Character", thin=None, ci=False,
                    width=520, extra_hint=""):
    """Win rate by character. The bars are links into the detail card below."""
    linked = {r["character"] for r in _drillable(mine, running)}
    hint = " ".join(bit for bit in (
        "Pick a character to chart it below." if linked else "", extra_hint) if bit)
    return ('<section class="card" id="%s"><h2>%s</h2>'
            '%s%s<details class="tv"><summary>view</summary>%s</details>'
            '</section>'
            % (escape(card_id), escape(title),
               '<p class="hint">%s</p>' % escape(hint) if hint else "",
               charts.win_rate_bars(
                   mine, "character", width=width, label_w=None, icon=True,
                   thin=thin, ci=ci,
                   href=lambda r: ("#" + _drill_id(r["character"], prefix)
                                   if r["character"] in linked else None)),
               charts.table(mine, _rate_cols(table_title, "character"),
                            row_class=_thin_row(thin))))


def _drill_panel(run, baseline, default=False, prefix="c-", back="characters"):
    """One character's running win rate, headed by its record.

    The default panel is the same markup under a class the CSS shows when
    nothing is targeted, so the card is never an empty box waiting to be
    clicked -- it opens on the character with the most games.
    """
    name = run["character"]
    gap = (run["win_rate"] - baseline) if baseline is not None else None
    return ('<div class="%s" %stabindex="-1">'
            '<div class="drill-head">%s'
            '<span class="drill-record">%d-%d &middot; %s</span>%s%s</div>%s</div>'
            % ("drill-default" if default else "drill-panel",
               "" if default else 'id="%s" ' % escape(_drill_id(name, prefix)),
               charts.icon_name(name, run["games"]),
               run["wins"], run["losses"], _pct(run["win_rate"]),
               "" if gap is None else
               ('<span class="drill-gap %s">%+.0f vs overall</span>'
                % ("good" if gap >= 0 else "bad", gap * 100)),
               ('<span class="drill-note">most played &mdash; pick another '
                'above</span>' if default else
                '<a class="drill-close" href="#%s">close</a>' % escape(back)),
               # Wide enough to fill the card at the page's full width
               # (1180 less the wrap and card padding), and it scales down
               # from there on its viewBox.
               charts.running_line(run["points"], baseline=baseline,
                                   width=1096, height=250)))


def _character_detail(mine, running, baseline, title="Character Win Rate Over Time",
                      prefix="c-", back="characters", card_id="character-detail"):
    """One full-width card holding every character's panel, one shown at a time.

    It lives outside the two-column row on purpose: opening a panel inside the
    left card grew it, and a stretched grid dragged the card beside it along
    with it, leaving a tall empty box. Down here the chart also gets the full
    width instead of half.

    The default panel sits *after* the others in the markup so that a plain
    sibling selector can hide it once one is targeted -- CSS cannot look
    backwards without :has(), and this way the card never needs it.
    """
    rows = _drillable(mine, running)
    if not rows:
        return ""

    panels = [_drill_panel(run, baseline, prefix=prefix, back=back) for run in rows]
    # Ties on games go to the alphabetically first name, as everywhere else.
    opening = min(rows, key=lambda r: (-r["games"], r["character"]))
    panels.append(_drill_panel(opening, baseline, default=True, prefix=prefix,
                               back=back))

    return ('<section class="card detail" id="%s">'
            '<h2>%s</h2>%s</section>'
            % (escape(card_id), escape(title), "".join(panels)))


def _rank_lines(goal_rank):
    """The rank ladder as (rating, name) pairs, and the goal picked out of it.

    The thresholds live in rank.py, transcribed from Slippi's own
    calculate_rank.ts, so the lines here and the tier on the badge can never
    disagree.
    """
    from . import rank as rank_mod
    tiers = [(minimum, name) for minimum, _key, name, _colour in rank_mod.TIERS
             if minimum > 0]
    if not goal_rank:
        return tiers, None
    wanted = str(goal_rank).strip().lower().replace(" ", "")
    for minimum, key, name, _colour in rank_mod.TIERS:
        if wanted in (key, name.lower().replace(" ", "")):
            return tiers, (minimum, name)
    raise ValueError(
        "unknown goal rank %r -- try one of: %s"
        % (goal_rank, ", ".join(name for _m, _k, name, _c in rank_mod.TIERS)))


def _goal_note(goal_line, rating_rows):
    """How far off the goal is, in the same words a stream would use."""
    if not goal_line:
        return ""
    current = rating_rows[-1].get("rating")
    if current is None:
        return ""
    gap = goal_line[0] - current
    if gap <= 0:
        return " %s reached." % goal_line[1]
    return " %.0f to go for %s." % (gap, goal_line[1])


def _rank_chip(rank_data, code):
    """The current ranked standing, inline with the code and name."""
    if not rank_data:
        return ""
    from . import rank as rank_mod

    bits = []
    rating = rank_data.get("rating")
    if rating is not None:
        bits.append("%.1f" % rating)
    wins, losses = rank_data.get("wins"), rank_data.get("losses")
    if wins is not None and losses is not None:
        bits.append("%d-%d" % (wins, losses))
    placement = rank_data.get("global_placement")
    if placement:
        bits.append("#%d" % placement)

    slug = (code or "").lower().replace("#", "-")
    return (
        '<a class="rank" href="https://slippi.gg/user/%s" target="_blank" '
        'rel="noopener">%s<span class="tier">%s</span>%s</a>'
        % (escape(slug), rank_mod.badge_svg(rank_data, size=30),
           escape(rank_data.get("tier_name") or "Unranked"),
           ('<span class="rating">%s</span>'
            % " &middot; ".join(escape(bit) for bit in bits)) if bits else ""))


def _rank_note(rank_data):
    """When the rank was last looked up -- kept out of the chip itself."""
    if not rank_data or not rank_data.get("fetched_at"):
        return ""
    return " &middot; rank as of %s" % escape(
        rank_data["fetched_at"].replace("T", " ").replace("+00:00", " UTC"))


def _decor_card(width, height):
    return ('<section class="card decor-card">%s</section>'
            % charts.witch_hat(width, height))



# A rate on fewer games than this is drawn faint on challenge pages. Random to
# Plat's "toughest matchup" rested on 5 games; 30 is where a win rate's 95%
# range narrows to roughly +/-18 points.
THIN_GAMES = 30
# Matchup detail (the per-opponent lines, the counterpick grid's rows) wants
# a real sample before it is worth a line of its own.
MATCHUP_MIN = 20
COUNTERPICK_CELL_MIN = 10
RATING_TABLE_ROWS = 20


def _thin_row(thin):
    if not thin:
        return None
    return lambda r: "thin" if (r.get("games") or 0) < thin else None


def _hero_tile(label, value, note="", cls=""):
    return _tile(label, value, note, cls)


def _status_text(challenge, prog):
    status = prog["status"]
    if status == "complete":
        return None
    if status == "unscheduled":
        return "Start date to be announced"
    if status == "upcoming":
        return "Starts %s" % challenge["start"]
    return "Day %d &middot; started %s" % (prog["day"], escape(challenge["start"]))


def _hero(challenge, prog, rank_data, ov):
    """Progress first: where the climb stands against its goal."""
    status = prog["status"]
    head = []
    if status == "complete":
        head.append('<span class="stamp">Completed %s%s</span>'
                    % (escape(prog["completed"]),
                       " at %.1f" % prog["completed_rating"]
                       if prog.get("completed_rating") is not None else ""))
        if prog.get("day"):
            head.append('<span class="hero-rules">in %d days, from %s</span>'
                        % (prog["day"], escape(challenge["start"])))
    else:
        head.append('<span class="hero-status">%s</span>' % _status_text(challenge, prog))
    if challenge.get("rules"):
        head.append('<span class="hero-rules">%s</span>' % escape(challenge["rules"]))

    goal_name = prog["goal_name"]
    current, best = prog.get("current"), prog.get("best")
    tiles = []
    running = challenge_mod.is_running(prog)
    if current is not None:
        tiles.append(_hero_tile("Rating", "%.1f" % current, prog.get("tier") or ""))
    else:
        tiles.append(_hero_tile("Rating", "--", "no reading yet"))
    if status == "complete":
        tiles.append(_hero_tile("Goal", goal_name, "reached", "good"))
    elif prog.get("to_go") is not None:
        tiles.append(_hero_tile("To %s" % goal_name, "%.0f" % prog["to_go"],
                                "rating points to go"))
    if running and prog.get("change") is not None:
        change = prog["change"]
        tiles.append(_hero_tile("Since start", "%+.1f" % change,
                                "from %.1f" % prog["start_reading"]["rating"],
                                "good" if change > 0 else ("bad" if change < 0 else "")))
    if running and best is not None and status != "complete":
        tiles.append(_hero_tile("Best so far", "%.1f" % best,
                                "highest reading this challenge"))
    who = challenge_mod.focus(challenge)

    from . import rank as rank_mod
    ladder = [(m, n) for m, _k, n, _c in rank_mod.TIERS if m > 0]
    start_rating = (prog.get("start_reading") or {}).get("rating") if running else None
    track = charts.progress_track(start_rating, current, best, prog["goal"], goal_name,
                                  tiers=ladder, complete=status == "complete",
                                  width=1096)

    # Two records that count different things, so each says what it counts:
    # Slippi's is sets this season, the page's is games in the challenge.
    records = []
    if (rank_data and rank_data.get("wins") is not None and status != "complete"
            and running):
        records.append("This season on Slippi: <b>%d-%d</b> sets"
                       % (rank_data["wins"], rank_data.get("losses") or 0))
        records.append("Challenge games: <b>%d-%d</b>"
                       % (ov.get("wins") or 0, ov.get("losses") or 0))

    note = ""
    if not running:
        note = ("The challenge has not started yet, so the stats below are %s. "
                "They switch to challenge games only from the start date."
                % ("every ranked %s game so far" % who if who else "every ranked game so far"))
    elif status == "complete":
        note = ("Finished: the stats below stop at the reading that crossed %s, "
                "so this page stays as the record of the run." % goal_name)

    return ('<section class="card hero feature">'
            '<div class="hero-head">%s</div>'
            '<div class="hero-tiles">%s</div>%s%s%s</section>'
            % ("".join(head), "".join(tiles), track,
               ('<div class="hero-records">%s</div>' % " &middot; ".join(records))
               if records else "",
               '<p class="hero-note">%s</p>' % escape(note) if note else ""))


def _banner(banner):
    """On a challenge player's other pages: the live challenge, one click away."""
    if not banner:
        return ""
    return ('<div class="banner"><span>Current challenge:</span>'
            '<a href="%s">%s</a><span>%s</span></div>'
            % (escape(banner["href"]), escape(banner["title"]),
               escape(banner.get("line") or "")))


def _counterpick(cells, stage_order, baseline):
    """Opponent x stage: where to take each matchup.

    Rows are the opponents with a real sample, columns the stages in order of
    games played. A cell under COUNTERPICK_CELL_MIN games is printed but faded;
    well clear of the overall rate it is marked green or red.
    """
    by_opp = {}
    for c in cells:
        by_opp.setdefault(c["opponent_character"], {})[c["stage"]] = c
    totals = sorted(((sum(v["games"] for v in row.values()), opp)
                     for opp, row in by_opp.items()), reverse=True)
    opps = [opp for games, opp in totals if games >= MATCHUP_MIN][:10]
    if not opps or not stage_order:
        return '<p class="empty">No matchup has %d games yet.</p>' % MATCHUP_MIN
    head = "".join('<th class="cp">%s</th>' % escape(st) for st in stage_order)
    body = []
    for opp in opps:
        row = by_opp[opp]
        tds = []
        for st in stage_order:
            c = row.get(st)
            if not c:
                tds.append('<td class="cp thin">&middot;</td>')
                continue
            cls = "cp"
            if c["games"] < COUNTERPICK_CELL_MIN:
                cls += " thin"
            elif baseline is not None and c.get("ci_low") is not None:
                if c["ci_low"] > baseline:
                    cls += " good"
                elif c["ci_high"] < baseline:
                    cls += " bad"
            tds.append('<td class="%s" title="%s: %d-%d">%s<span class="n">%d</span></td>'
                       % (cls, escape("%s on %s" % (opp, st)), c["wins"], c["losses"],
                          "%.0f%%" % (c["win_rate"] * 100), c["games"]))
        body.append("<tr><td>%s</td>%s</tr>" % (charts.icon_name(opp), "".join(tds)))
    return ('<table class="grid"><thead><tr><th>Opponent</th>%s</tr></thead>'
            '<tbody>%s</tbody></table>' % (head, "".join(body)))


def render(conn, code, filters, min_games=1, recent=40, short_under=None,
           long_over=None, nav=None, site_title=None, rank_data=None,
           decoration=None, sort="rate", goal_rank=None, challenge=None,
           progress=None, seasons=None, banner=None):
    """The dashboard for one code.

    With `challenge` (and its `progress` from challenge.progress) the page
    becomes that challenge's page: a progress hero first, the rating chart
    cut to the challenge's window with season resets marked, rates under
    THIN_GAMES faded and every bar carrying its 95% range, and the modules
    chosen by the rules -- a one-character run trades the pick-rate and
    character cards for matchup and counterpick detail, a random run keeps
    them. `filters` should already be the challenge's (challenge.filters_for).
    """
    if sort not in SORTS:
        raise ValueError("unknown sort %r -- pick one of %s"
                         % (sort, ", ".join(SORTS)))
    if challenge is not None and progress is None:
        progress = challenge_mod.progress(conn, challenge)
    focus = challenge_mod.focus(challenge)
    thin = THIN_GAMES if challenge else None
    ci = bool(challenge)
    ov = stats.overview(conn, code, filters)
    # Streaks and opponents count sets when every game on the page is ranked:
    # rating moves per set, and a set is what a viewer means by a win. On a
    # page that mixes in direct and unranked play they stay in games -- those
    # modes carry no sets, so counting sets there would quietly drop them
    # while every other tile on the page still included them.
    by_sets = filters.mode == "ranked"
    st = (stats.set_streaks(conn, code, filters) if by_sets
          else stats.streaks(conn, code, filters))

    picks = stats.by_character(conn, code, filters, min_games=min_games)
    running = stats.running_by_character(conn, code, filters,
                                         min_games=min_games)
    mine = _sorted(picks, "character", sort)
    # Usage is a count, so ranking it by win rate would be nonsense -- the only
    # real choice here is biggest-first or alphabetical.
    usage = _sorted(picks, "character", "name" if sort == "name" else "games")
    theirs = _sorted(
        stats.by_opponent_character(conn, code, filters, min_games=min_games),
        "character", sort)
    stage = _sorted(stats.by_stage(conn, code, filters, min_games=min_games),
                    "stage", sort)
    weekday = stats.by_weekday(conn, code, filters)
    position = stats.by_session_position(conn, code, filters,
                                         edges="auto" if challenge else None)
    elapsed = stats.by_session_minutes(conn, code, filters)
    length = stats.by_game_length(conn, code, filters)
    band_rows = stats.game_length_bands(conn, code, filters,
                                        short_under=short_under,
                                        long_over=long_over)
    week = stats.by_week(conn, code, filters, limit=WEEKS_SHOWN)
    # The rating history is a log, not a query -- filters narrow which games
    # count toward each point's character, not which readings exist.
    # One point per sitting, not per reading: the overlay logs a reading after
    # every set, and thirty of those inside one evening land on the same pixel.
    rating_rows = ratings.by_session(
        conn, code, mode=filters.mode,
        keep=challenge_mod.reading_keep(progress) if challenge else None)
    rday = stats.by_ranked_day(conn, code, filters)
    rday_list = stats.ranked_days(conn, code, filters, limit=10)
    cold = stats.first_game_of_session(conn, code, filters)
    opponents = (stats.by_opponent_sets(conn, code, filters, min_sets=2, limit=20)
                 if by_sets else
                 stats.by_opponent(conn, code, filters,
                                   min_games=max(2, min_games), limit=20))
    grid_min = MATCHUP_MIN if challenge else max(3, min_games)
    grid = stats.matchups(conn, code, filters, min_games=grid_min, limit=30)
    sess = stats.sessions(conn, code, filters)
    recent_games = stats.games(conn, code, filters, limit=recent)

    games = ov.get("games") or 0
    rate = ov.get("win_rate")
    cur = st["current_streak"]
    unit = "sets" if by_sets else "games"

    tiles = [
        _tile("Challenge games" if challenge and challenge_mod.is_running(progress)
              else "Games", "{:,}".format(games), ov.get("filters") or ""),
        _tile("Record", "%d-%d" % (ov.get("wins") or 0, ov.get("losses") or 0),
              "wins - losses"),
        _tile("Win rate", _pct(rate), "across %s games" % "{:,}".format(games),
              "good" if (rate or 0) > 0.5 else ("bad" if games else "")),
        _tile("Days played", "{:,}".format(ov.get("days_played") or 0),
              "%s to %s" % (ov.get("first_date") or "?", ov.get("last_date") or "?")),
        _tile("Opponents", "{:,}".format(ov.get("opponents") or 0), "distinct connect codes"),
        _tile("Best streak", "%dW" % st["longest_win_streak"],
              "worst %dL \u00b7 in %s" % (st["longest_loss_streak"], unit)),
        _tile("Current streak", ("%dW" % cur) if cur > 0 else ("%dL" % abs(cur)),
              "most recent %s" % unit,
              "good" if cur > 0 else ("bad" if cur < 0 else "")),
        _tile("First game cold", _pct(cold["win_rate"]) if cold else "--",
              "game 1 of a session (%d)" % cold["games"] if cold else "",
              # A colour is a verdict; on a challenge page it waits for a sample.
              "" if not cold or (thin and cold["games"] < thin) else
              ("good" if (cold["win_rate"] or 0) > (rate or 0) else "bad")),
    ]

    where = str((decoration or {}).get("where", "off")).lower()
    tiles_html = '<div class="tiles">%s</div>' % "".join(tiles)
    lead = []
    if challenge:
        lead.append(_hero(challenge, progress, rank_data, ov))
    else:
        lead.append(_banner(banner))
    if where == "top":
        # Beside the tiles, filling the column their four-across grid leaves
        # over and matching their height.
        body = lead + ['<div class="stats-row">%s%s</div>'
                       % (tiles_html, _decor_card(280, 230))]
    else:
        body = lead + [tiles_html]
        if where == "stats":
            # Alice's second spot: directly under the main stats.
            body.append(_decor_card(460, 240))

    if not challenge:
        body.append(
            '<section class="card feature"><h2>Free ranked days</h2>'
            '<p class="hint">%s</p>'
            '<div class="split">'
            '<div>%s<details class="tv"><summary>view</summary>%s</details></div>'
            '<div><h3>Your last ranked days</h3>%s</div>'
            '</div></section>'
            % (escape("Ranked days run %s." % filters.rd.describe()),
               charts.win_rate_bars(rday, "window", width=520, label_w=120),
               charts.table(rday, _rate_cols("Window", "window")),
               charts.table(
                   rday_list,
                   [("ranked_date", "Ranked day", False, None),
                    ("weekday_name", "", False, lambda r: r["weekday_name"][:3]),
                    ("games", "Games", True, None),
                    ("wins", "W", True, None),
                    ("losses", "L", True, None),
                    ("win_rate", "Win %", True, lambda r: _pct(r["win_rate"]))],
                   empty="No games on a ranked day yet.")))

    # One hidden copy of every icon the page needs, drawn from by <use>.
    # Every source, not just the charts: the tables are not filtered by
    # min_games, so they can name a character the charts left out.
    named = [r["character"] for r in usage]
    named += [r["character"] for r in theirs]
    named += [r["character"] for r in grid]
    named += [r["opponent_character"] for r in grid]
    named += [r.get("main_character") for r in sess]
    named += [r["my_character"] for r in recent_games]
    named += [r["opponent_character"] for r in recent_games]
    named += [r.get("main_character") for r in rating_rows]
    body.append(icons.sprite([n for n in named if n]))

    if rating_rows:
        if challenge:
            tier_lines, _unused = _rank_lines(None)
            goal_line = (progress["goal"], progress["goal_name"])
            rating_hint = ("Readings from the start of the challenge%s. Placement "
                           "readings after a season reset are left out."
                           % (" to the one that crossed %s" % progress["goal_name"]
                              if progress["status"] == "complete" else ""))
            if not challenge_mod.is_running(progress):
                rating_hint = _goal_note(goal_line, rating_rows).strip()
        else:
            tier_lines, goal_line = _rank_lines(goal_rank)
            rating_hint = _goal_note(goal_line, rating_rows).strip()
        shown = list(reversed(rating_rows))
        if challenge and len(shown) > RATING_TABLE_ROWS:
            # The chart keeps the whole climb; the table is for "what happened
            # lately", and unbounded it was most of the page's weight.
            shown = shown[:RATING_TABLE_ROWS]
            rating_hint += " The table lists the last %d sessions." % RATING_TABLE_ROWS
        rating_cols = [
                 ("taken_at", "When", False,
                  lambda r: r["taken_at"].replace("T", "  ")),
                 ("rating", "Rating", True, lambda r: "%.1f" % r["rating"]),
                 ("delta", "Change", True,
                  lambda r: "" if r["delta"] is None else "%+.1f" % r["delta"]),
                 ("session_change", "This session", True,
                  lambda r: "" if r.get("session_change") is None
                  else "%+.1f" % r["session_change"]),
                 ("main_character", "Mostly played", False,
                  lambda r: charts.icon_name(r["main_character"],
                                             r["main_games"] or None,
                                             r.get("main_tied", 0))),
                 ("games", "Games", True,
                  lambda r: "{:,}".format(r["games"]) if r["games"] else ""),
                 ("win_rate", "Win %", True,
                  lambda r: _pct(r["win_rate"]) if r["games"] else "")]
        if challenge:
            # One character, or a random draw: "mostly played" says nothing.
            rating_cols = [c for c in rating_cols if c[0] != "main_character"]
        body.append(_card(
            "Rating over time",
            rating_hint,
            charts.rating_line(rating_rows, width=900, icon=not challenge,
                               tiers=tier_lines, goal=goal_line,
                               seasons=seasons),
            charts.table(
                shown,
                rating_cols,
                empty="No readings yet.")))

    picked_total = sum(r["games"] for r in usage) or 1
    if not focus:
        body.append(_card(
            "Pick Rate", "",
            charts.count_bars(usage, "character", width=900, label_w=None, icon=True),
            charts.table(
                usage,
                [("character", "Character", False, None),
                 ("games", "Games", True, None),
                 ("share", "Share", True,
                  lambda r: charts.share_text(r["games"], picked_total)),
                 ("wins", "W", True, None),
                 ("losses", "L", True, None),
                 ("win_rate", "Win %", True, lambda r: _pct(r["win_rate"]))],
                empty="No games matched these filters.")))

    noise_hint = ("Faded: under %d games. The line through each bar is its likely "
                  "range (95%%)." % THIN_GAMES) if challenge else ""
    if focus:
        # One character all the way: the questions are which matchups, and
        # where to take them. Their bars link to each matchup's line below.
        opp_running = stats.running_by_opponent_character(
            conn, code, filters, min_games=MATCHUP_MIN)
        body.append(_character_card(
            theirs, opp_running, title="Matchups", card_id="matchups",
            prefix="o-", table_title="Opponent picks", thin=thin, ci=ci,
            width=900, extra_hint=noise_hint))
        body.append(_character_detail(
            theirs, opp_running, ov.get("win_rate"),
            title="Matchup win rate over time", prefix="o-", back="matchups",
            card_id="matchup-detail"))
    else:
        # Who you play, then who you play against, then where -- each card
        # answers the question the one before it raises.
        body.append('<div class="cols">')
        body.append(_character_card(mine, running, thin=thin, ci=ci))
        body.append(_card(
            "VS Character Win Rate", noise_hint,
            charts.win_rate_bars(theirs, "character", width=520, label_w=None,
                                 icon=True, thin=thin, ci=ci),
            charts.table(theirs, _rate_cols("Opponent picks", "character"),
                         row_class=_thin_row(thin))))
        body.append('</div>')

        # The drill-down sits below the row it is driven from, full width.
        body.append(_character_detail(mine, running, ov.get("win_rate")))

    body.append(_card(
        "Win rate by stage", noise_hint if focus else "",
        charts.win_rate_bars(stage, "stage", width=900, label_w=170,
                             thin=thin, ci=ci),
        charts.table(stage, _rate_cols("Stage", "stage"),
                     row_class=_thin_row(thin))))

    if focus:
        stage_order = [r["stage"] for r in sorted(
            stats.by_stage(conn, code, filters), key=lambda r: -r["games"])][:6]
        body.append(
            '<section class="card"><h2>Counterpicks: matchup by stage</h2>'
            '<p class="hint">%s</p>%s</section>'
            % (escape("Opponents with %d+ games, by stage. Green and red: clearly "
                      "above or below %s's overall %s. Faded: under %d games."
                      % (MATCHUP_MIN, focus, _pct(ov.get("win_rate")),
                         COUNTERPICK_CELL_MIN)),
               _counterpick(stats.stage_by_opponent(conn, code, filters),
                            stage_order, ov.get("win_rate"))))

    # The two session views sit together: games played, then hours elapsed.
    # They are the same sitting measured two ways, so they belong side by side.
    body.append('<div class="cols">')
    body.append(_card(
        "Win rate over the length of a session", "",
        charts.win_rate_columns(elapsed, "label", width=520, label_chars=None,
                                thin=thin, ci=ci),
        charts.table(elapsed, _rate_cols("Time into session", "label"),
                     row_class=_thin_row(thin))))
    body.append(_card(
        "Win rate as a session goes on",
        "Game 1 of a sitting, game 2, and so on. A new session starts after a "
        "90 minute gap.",
        charts.win_rate_columns(position, "label", width=520, label_chars=None,
                                thin=thin, ci=ci),
        charts.table(position, _rate_cols("Game in session", "label"),
                     row_class=_thin_row(thin))))
    body.append('</div>')

    body.append(_card(
        "Win rate by day of week", "",
        charts.win_rate_columns(weekday, "weekday_name", width=900),
        charts.table(weekday, _rate_cols("Day", "weekday_name"))))

    body.append(
        '<section class="card"><h2>Win rate by match length</h2>%s%s'
        '<details class="tv"><summary>view</summary>%s</details></section>'
        % (charts.win_rate_columns(length, "label", width=900, label_chars=None),
           charts.bands(band_rows),
           charts.table(length, _rate_cols("Match length", "label"))))

    body.append(_card(
        "Weekly Win Rate",
        "The last %d weeks, dated from each Monday." % WEEKS_SHOWN,
        charts.win_rate_line(week, "week", width=900, label_fmt=_short_date),
        charts.table(week, _rate_cols("Week of", "week"),
                     empty="Not enough weeks yet.")))

    if not focus:
        body.append('<section class="card"><h2>Toughest and easiest matchups</h2>'
                    '<p class="hint">%d games minimum.</p>%s'
                    '</section>' % (grid_min, charts.table(
                        sorted(grid, key=lambda r: (r["win_rate"] or 0)),
                        [("character", "You play", False,
                          lambda r: charts.icon_name(r["character"])),
                         ("opponent_character", "They play", False,
                          lambda r: charts.icon_name(r["opponent_character"])),
                         ("games", "Games", True, None),
                         ("wins", "W", True, None),
                         ("losses", "L", True, None),
                         ("win_rate", "Win %", True, lambda r: _pct(r["win_rate"]))],
                        empty="No matchup has enough games yet.")))

    body.append('<section class="card"><h2>Most-played opponents</h2>'
                '%s'
                '</section>' % charts.table(
                    opponents,
                    [("opponent", "Code", False, None),
                     ("display_name", "Name", False, None),
                     ("sets", "Sets", True, None) if by_sets else
                     ("games", "Games", True, None),
                     ("wins", "W", True, None),
                     ("losses", "L", True, None),
                     ("win_rate", "Win %", True, lambda r: _pct(r["win_rate"]))],
                    empty="No repeat opponents."))

    session_cols = [("local_date", "Date", False, None),
                     ("main_character", "Mostly played", False,
                      lambda r: charts.icon_name(
                          r["main_character"], r.get("main_character_games"),
                          r.get("main_character_tied", 0))),
                     ("games", "Games", True, None),
                     ("wins", "W", True, None),
                     ("losses", "L", True, None),
                     ("win_rate", "Win %", True, lambda r: _pct(r["win_rate"])),
                     ("duration_minutes", "Length", True,
                      lambda r: "%d min" % round(r["duration_minutes"]))]
    if challenge:
        session_cols = [c for c in session_cols if c[0] != "main_character"]
    body.append('<section class="card"><h2>Recent sessions</h2>'
                '%s'
                '</section>' % charts.table(
                    list(reversed(sess))[:25], session_cols,
                    empty="No sessions."))

    body.append('<section class="card"><h2>Last %d games</h2>'
                '%s</section>'
                % (recent, charts.table(
                    recent_games,
                    [("start_local", "When", False,
                      lambda r: (r["start_local"] or "")[:16].replace("T", "  ")),
                     ("result", "", False,
                      lambda r: "W" if r["won"] == 1 else ("L" if r["won"] == 0 else "-")),
                     ("my_character", "You", False,
                      lambda r: charts.icon_name(r["my_character"])),
                     ("opponent_character", "Them", False,
                      lambda r: charts.icon_name(r["opponent_character"])),
                     ("opponent", "Opponent", False,
                      lambda r: "%s (%s)" % (r["opponent_name"] or "?", r["opponent"] or "?")),
                     ("stage", "Stage", False, None),
                     ("mode", "Mode", False, None),
                     ("duration_seconds", "Length", True,
                      lambda r: "%d:%02d" % (int((r["duration_seconds"] or 0) // 60),
                                             int((r["duration_seconds"] or 0) % 60)))],
                    empty="No games matched these filters.")))

    generated = datetime.now().strftime("%Y-%m-%d %H:%M")
    html = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>%(page_title)s</title>
<meta name="description" content="%(page_title)s -- %(games)s games from Slippi replays.">
<meta property="og:title" content="%(page_title)s">
<meta property="og:description" content="%(games)s games. %(filters)s.">
<meta name="theme-color" content="#191325">
<style>%(css)s</style>
</head>
<body class="viz-root">
<div class="wrap">
<header class="top">
  <h1>%(heading)s <span class="name">%(name)s</span></h1>
  %(rank)s
  <button class="theme" id="theme" type="button">Toggle theme</button>
</header>
<p class="sub">%(games)s games &middot; <code>%(filters)s</code> &middot; generated %(gen)s%(ranknote)s</p>
%(nav)s
%(body)s
<footer>Built from .slp replay headers. Quit-outs count as losses; games under
30 seconds and undecided games are excluded.</footer>
</div>
<div id="tip" role="status" aria-live="polite"></div>
<script>%(js)s</script>
</body>
</html>
""" % {
        # A challenge page is titled by the challenge, not by an in-game tag
        # that changed ten times during the last one.
        "heading": escape(challenge["name"] if challenge else (ov.get("code") or code)),
        "name": escape((ov.get("code") or code) if challenge
                       else (_display_name(conn, code) or "")),
        "page_title": escape(
            ("%s -- %s" % (challenge["name"], site_title or (ov.get("code") or code)))
            if challenge else
            (site_title or ("Slippi stats -- %s" % (ov.get("code") or code)))),
        "games": "{:,}".format(games),
        "filters": escape(ov.get("filters") or "all games"),
        "gen": generated,
        "css": _CSS,
        "js": _JS,
        "nav": _nav_html(nav),
        "rank": _rank_chip(rank_data, ov.get("code") or code),
        "ranknote": _rank_note(rank_data),
        "body": "".join(body),
    }
    return html


def _display_name(conn, code):
    from .parser import normalize_code
    row = conn.execute(
        "SELECT display_name FROM players WHERE code = ? AND display_name IS NOT NULL"
        " ORDER BY rowid DESC LIMIT 1", (normalize_code(code),)).fetchone()
    return row[0] if row else None


def write_report(conn, code, filters, out_path, **kwargs):
    html = render(conn, code, filters, **kwargs)
    directory = os.path.dirname(os.path.abspath(out_path))
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write(html)
    return out_path
