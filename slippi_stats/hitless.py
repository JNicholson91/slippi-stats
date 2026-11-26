"""The hitless-run page: built from hitless-recorder's attempts.jsonl.

hitless-recorder (a separate tool) logs every AutoHitCounter attempt as one JSON
line. This module only reads that file and renders a page in the same look as
the Melee dashboard: same stylesheet, same theme toggle, same nav, same rule
that every chart has a table twin.

It never raises over the data. A missing folder or an empty log renders a page
that says so, and the caller prints a note: a DS2 hiccup must never stop the
Melee pages from publishing.

The page is deterministic given the log -- its "updated" stamp is the last
attempt's time, not the time of the build -- so publishing with no new
attempts changes nothing and makes no commit.
"""

import json
import os
from datetime import datetime
from html import escape

from . import charts, report

ATTEMPTS_FILE = "attempts.jsonl"
RECENT_RUNS = 40          # rows in the run history (and panels you can open)
PROGRESS_SHOWN = 200      # columns in the every-attempt chart
STREAM_GAP_MS = 2 * 3600 * 1000   # a 2 h gap between attempts starts a new stream


# --- data ----------------------------------------------------------------

def load(data_dir):
    """Read the attempt log. Returns (rows, problem). Never raises."""
    if not data_dir or not os.path.isdir(data_dir):
        return [], "can't find the hitless-recorder data folder at %s" % data_dir
    path = os.path.join(data_dir, ATTEMPTS_FILE)
    rows = []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue          # a half-written last line after a crash
                if isinstance(rec, dict) and rec.get("splits_total"):
                    rows.append(rec)
    except FileNotFoundError:
        return [], None               # recorder set up, nothing recorded yet
    except OSError as exc:
        return [], "can't read %s (%s)" % (path, exc)
    rows.sort(key=lambda r: r.get("ended_ms") or 0)
    return rows, None


def select(rows, profile=None):
    """The profile's real attempts (trivial resets dropped) and the profile used.

    With no profile configured, the newest attempt's profile wins, so a new
    route in a new AutoHitCounter profile takes over the page on its own.
    """
    if not rows:
        return [], profile
    if not profile:
        profile = rows[-1].get("profile")
    return ([r for r in rows if r.get("profile") == profile and not r.get("trivial")],
            profile)


def split_names(attempts):
    """Names from the furthest-reaching recent attempt; unreached ones padded."""
    if not attempts:
        return []
    total = max(a["splits_total"] for a in attempts)
    cands = [a for a in attempts if a["splits_total"] == total]
    longest = max(cands, key=lambda a: (len(a.get("splits") or []), a.get("ended_ms") or 0))
    names = [s.get("name") or "" for s in longest.get("splits") or []]
    return names + ["Split %d" % (i + 1) for i in range(len(names), total)]


def _through(a):
    return a.get("hitless_through") or 0


def funnel(attempts, names):
    rows = []
    for k, name in enumerate(names):
        reached = [a for a in attempts if _through(a) >= k and a["splits_total"] > k]
        died = [a for a in reached
                if a.get("first_hit") and a["first_hit"].get("split") == k]
        clears = sorted(a["splits"][k]["duration_ms"] for a in attempts
                        if a.get("splits_cleared", 0) > k
                        and len(a.get("splits") or []) > k
                        and a["splits"][k].get("duration_ms"))
        rows.append({
            "split": k, "name": name, "reached": len(reached), "died": len(died),
            "rate": (len(died) / float(len(reached))) if reached else None,
            "median_clear_ms": clears[len(clears) // 2] if clears else None,
        })
    return rows


def streams(attempts):
    """Group attempts into streams: a gap of two hours or more starts a new one."""
    out, last = [], None
    for a in attempts:
        t = a.get("ended_ms") or 0
        if last is None or t - last >= STREAM_GAP_MS:
            out.append([])
        out[-1].append(a)
        last = t
    return out


def _local(rec):
    """The attempt's local time, from the ISO string the recorder wrote."""
    for key in ("started_at", "ended_at"):
        value = rec.get(key)
        if value:
            try:
                return datetime.fromisoformat(value)
            except ValueError:
                pass
    return None


def fmt_ms(ms):
    if ms is None:
        return "--"
    s = int(ms) // 1000
    if s >= 3600:
        return "%d:%02d:%02d" % (s // 3600, s // 60 % 60, s % 60)
    return "%d:%02d" % (s // 60, s % 60)


def _when(rec, with_day=True):
    dt = _local(rec)
    if not dt:
        return "?"
    clock = dt.strftime("%H:%M")
    return ("%s %d, %s" % (report._MONTHS[dt.month - 1], dt.day, clock)) if with_day else clock


def _day(rec):
    dt = _local(rec)
    return ("%s %d" % (report._MONTHS[dt.month - 1], dt.day)) if dt else "?"


def _ended(a, names):
    if a.get("outcome") == "completed":
        return "Finished hitless" if a.get("hitless") else "Finished (%d hit%s)" % (
            a.get("hits_total", 0), "" if a.get("hits_total") == 1 else "s")
    return a.get("end_split_name") or (names[a["end_split"]] if a.get("end_split") is not None
                                       and a["end_split"] < len(names) else "?")


def _first_hit_text(a):
    fh = a.get("first_hit")
    if not fh:
        return "--"
    into = fh.get("into_split_ms")
    return ("%s into %s" % (fmt_ms(into), fh.get("name"))) if into else (fh.get("name") or "?")


def _best(attempts):
    """Furthest hitless, then fewest hits, then fastest."""
    if not attempts:
        return None
    return max(attempts, key=lambda a: (_through(a), -a.get("hits_total", 0),
                                        -(a.get("run_ms") or 10 ** 12)))


# --- drawing --------------------------------------------------------------

def _funnel_svg(rows, total):
    if not rows or not total:
        return '<p class="empty">No attempts yet.</p>'
    label_w = charts.auto_label_w(rows, "name")
    width, row_h, pad_r, top = 900, 28, 230, 6
    plot_w = width - label_w - pad_r
    height = top + row_h * len(rows) + 8
    out = [charts._open_svg(width, height)]
    for i, r in enumerate(rows):
        y = top + i * row_h
        bar_h = row_h - 9
        mid = y + bar_h / 2.0
        x1 = label_w + plot_w * (r["reached"] / float(total))
        rate = "--" if r["rate"] is None else "%.0f%%" % (r["rate"] * 100)
        tip = "%s -- reached hitless %d time%s, %d ended here (%s)" % (
            r["name"], r["reached"], "" if r["reached"] == 1 else "s", r["died"], rate)
        if r["median_clear_ms"]:
            tip += ", median clear %s" % fmt_ms(r["median_clear_ms"])
        out.append('<g class="mark" tabindex="0" data-tip="%s">' % escape(tip))
        out.append('<rect x="0" y="%.1f" width="%d" height="%d" fill="transparent"/>'
                   % (y - 4, width, row_h))
        out.append('<text x="%d" y="%.1f" class="cat" text-anchor="end">%s</text>'
                   % (label_w - 10, mid + 4, escape(r["name"])))
        out.append('<path d="%s" fill="%s"/>' % (
            charts._bar_h(label_w, y, max(x1, label_w + 1), bar_h), charts.SERIES))
        out.append('<text x="%.1f" y="%.1f" class="val">%d <tspan class="n">reached'
                   ' &#183; %d ended here &#183; </tspan>%s</text>'
                   % (x1 + 8, mid + 4, r["reached"], r["died"], rate))
        out.append("</g>")
    out.append("</svg>")
    return "".join(out)


def _progress_svg(attempts, names):
    shown = attempts[-PROGRESS_SHOWN:]
    n = len(names)
    if not shown or not n:
        return '<p class="empty">No attempts yet.</p>'
    label_w = min(170, max(90, charts.auto_label_w([{"name": x} for x in names], "name")))
    width, height, top, bottom = 900, 230, 14, 22
    plot_w, plot_h = width - label_w - 8, height - top - bottom
    base = top + plot_h
    out = [charts._open_svg(width, height)]
    # Gridlines at split levels, labelled sparsely when the route is long.
    every = max(1, -(-n // 6))
    for k in range(0, n + 1):
        y = base - plot_h * (k / float(n))
        if k % every and k != n:
            continue
        out.append('<line x1="%d" y1="%.1f" x2="%d" y2="%.1f" stroke="%s" stroke-width="1"/>'
                   % (label_w, y, width, y, charts.GRID))
        label = "Finished" if k == n else ("Start" if k == 0 else names[k])
        out.append('<text x="%d" y="%.1f" class="tick" text-anchor="end">%s</text>'
                   % (label_w - 8, y + 4, escape(label)))
    step = plot_w / float(len(shown))
    col_w = max(1.0, step - (2 if step > 6 else 0.5))
    best_so_far = -1
    prior = attempts[:-PROGRESS_SHOWN] if len(attempts) > PROGRESS_SHOWN else []
    for a in prior:
        best_so_far = max(best_so_far, _through(a))
    prev_stream_end = prior[-1].get("ended_ms") if prior else None
    for i, a in enumerate(shown):
        x = label_w + i * step
        through = min(_through(a), n)
        y1 = base - plot_h * (through / float(n))
        new_best = through > best_so_far and through > 0
        best_so_far = max(best_so_far, through)
        t = a.get("ended_ms") or 0
        if prev_stream_end is not None and t - prev_stream_end >= STREAM_GAP_MS:
            out.append('<line x1="%.1f" y1="%d" x2="%.1f" y2="%.1f" stroke="%s" '
                       'stroke-width="1" stroke-dasharray="2 3"/>'
                       % (x - 1, top, x - 1, base, charts.MUTED))
        prev_stream_end = t
        tip = "#%s, %s -- %s" % (a.get("attempt"), _when(a),
                                 "finished hitless" if a.get("hitless")
                                 else "first hit at %s" % ((a.get("first_hit") or {}).get("name")
                                                           or _ended(a, names)))
        out.append('<g class="mark" tabindex="0" data-tip="%s">' % escape(tip))
        out.append('<rect x="%.1f" y="%d" width="%.1f" height="%d" fill="transparent"/>'
                   % (x, top, step, plot_h))
        out.append('<path d="%s" fill="%s"/>' % (
            charts._bar_v(x, base, min(y1, base - 2), col_w, r=2), charts.SERIES))
        if new_best:
            out.append('<circle cx="%.1f" cy="%.1f" r="4" fill="var(--witch)"/>'
                       % (x + col_w / 2.0, y1 - 8))
        out.append("</g>")
    out.append('<line x1="%d" y1="%.1f" x2="%d" y2="%.1f" stroke="var(--baseline)" '
               'stroke-width="1"/>' % (label_w, base, width, base))
    out.append("</svg>")
    return "".join(out)


def _dots(a, n):
    """One mark per split: cleared, where the first hit landed, or not reached."""
    size = 9 if n <= 16 else 6
    gap = size + 3
    width = gap * n
    through = min(_through(a), n)
    out = ['<svg class="dots" width="%d" height="%d" viewBox="0 0 %d %d" aria-hidden="true">'
           % (width, size + 2, width, size + 2)]
    for k in range(n):
        cx, cy, r = k * gap + size / 2.0 + 1, size / 2.0 + 1, size / 2.0
        if k < through:
            out.append('<circle cx="%.1f" cy="%.1f" r="%.1f" fill="var(--series-1)"/>' % (cx, cy, r))
        elif k == through and a.get("first_hit"):
            out.append('<circle cx="%.1f" cy="%.1f" r="%.1f" fill="var(--critical)"/>' % (cx, cy, r))
        else:
            out.append('<circle cx="%.1f" cy="%.1f" r="%.1f" fill="none" stroke="var(--baseline)"'
                       ' stroke-width="1.5"/>' % (cx, cy, r - 0.75))
    out.append("</svg>")
    return charts.Html("".join(out))


def _run_id(a):
    return "run-%s-%s" % (a.get("attempt"), a.get("ended_ms") or 0)


def _panel(a, names, default=False):
    n = len(names)
    through = _through(a)
    rows = []
    splits = a.get("splits") or []
    for k, name in enumerate(names):
        s = splits[k] if k < len(splits) else {}
        if k < through:
            result = "Cleared"
        elif k == through and a.get("first_hit"):
            fh = a["first_hit"]
            result = ("First hit, %s in" % fmt_ms(fh["into_split_ms"])
                      if fh.get("into_split_ms") else "First hit")
        elif k < len(splits):
            result = "Cleared after a hit" if k < a.get("splits_cleared", 0) else "Reset here"
        else:
            result = "Not reached"
        rows.append({"name": s.get("name") or name, "result": result,
                     "time": s.get("duration_ms"), "hits": s.get("hits") if s else None})
    head = ("Finished hitless" if a.get("hitless") else
            "First hit: %s" % _first_hit_text(a) if a.get("first_hit") else _ended(a, names))
    table = charts.table(rows, [
        ("name", "Split", False, None),
        ("result", "", False, None),
        ("time", "In-game", True, lambda r: fmt_ms(r["time"]) if r["time"] else ""),
        ("hits", "Hits", True, lambda r: "" if r["hits"] is None else r["hits"]),
    ])
    return ('<div class="%s" id="%s" tabindex="-1">'
            '<div class="drill-head"><strong>Attempt %s</strong>'
            '<span class="drill-record">%s &#183; %s &#183; run time %s</span>'
            '<a class="drill-close" href="#runs">close</a></div>%s</div>'
            % ("drill-default" if default else "drill-panel", _run_id(a), escape(str(a.get("attempt"))),
               escape(_when(a)), escape(head), fmt_ms(a.get("run_ms")), table))


_CSS = """
svg.dots { display: block; }
table.grid td.idx a { color: var(--series-1); text-decoration: none; font-weight: 600; }
table.grid td.idx a:hover { text-decoration: underline; }
.legend { display: flex; gap: 14px; flex-wrap: wrap; color: var(--text-secondary);
  font-size: 12px; margin: 0 0 10px; }
.legend i { display: inline-block; width: 9px; height: 9px; border-radius: 50%;
  margin-right: 5px; vertical-align: -1px; }
.runs-wrap { overflow-x: auto; }
"""


def _legend():
    return ('<div class="legend"><span><i style="background:var(--series-1)"></i>cleared hitless</span>'
            '<span><i style="background:var(--critical)"></i>first hit</span>'
            '<span><i style="border:1.5px solid var(--baseline)"></i>not reached</span></div>')


# --- page ----------------------------------------------------------------

def render(rows, nav=None, site_title=None, title="Hitless runs", profile=None,
           decoration=None, problem=None):
    attempts, profile = select(rows, profile)
    names = split_names(attempts)
    n = len(names)
    body = []

    if not attempts:
        why = problem or "No attempts recorded yet."
        body.append('<section class="card"><h2>Nothing to show yet</h2>'
                    '<p class="hint">%s Start <code>record.bat</code> with AutoHitCounter '
                    'open before a run, and attempts appear here after the next '
                    'publish.</p></section>' % escape(why))
        sub = "no attempts yet"
    else:
        fun = funnel(attempts, names)
        groups = streams(attempts)
        finished = [a for a in attempts if a.get("hitless")]
        best = _best(attempts)
        killers = {}
        for a in attempts:
            fh = a.get("first_hit")
            if fh:
                killers[fh.get("name")] = killers.get(fh.get("name"), 0) + 1
        nemesis = max(killers.items(), key=lambda kv: kv[1]) if killers else None
        total_ms = sum(a.get("run_ms") or 0 for a in attempts)
        runs_sorted = sorted(a.get("run_ms") for a in attempts if a.get("run_ms"))
        last = groups[-1]
        best_through = _through(best)
        best_label = ("Finished" if best_through >= n else names[best_through])

        tiles = [
            report._tile("Attempts", "{:,}".format(len(attempts)),
                         "%d last stream" % len(last)),
            report._tile("Hitless finishes", len(finished),
                         ("attempt %s, %s" % (finished[0].get("attempt"), _day(finished[0])))
                         if finished else "not yet"),
            report._tile("Best run", best_label,
                         "attempt %s, %s" % (best.get("attempt"), _day(best))),
            report._tile("Nemesis", nemesis[0] if nemesis else "--",
                         "%d run%s ended there" % (nemesis[1], "" if nemesis[1] == 1 else "s")
                         if nemesis else ""),
            report._tile("Reached %s" % names[-1] if n > 1 else "Reached the end",
                         sum(1 for a in attempts if _through(a) >= n - 1),
                         "hitless, of %d" % len(attempts)),
            report._tile("Streams", len(groups), "since %s" % _day(attempts[0])),
            report._tile("Time in runs", fmt_ms(total_ms), "in-game, all attempts"),
            report._tile("Median run", fmt_ms(runs_sorted[len(runs_sorted) // 2])
                         if runs_sorted else "--", "in-game, start to reset"),
        ]
        where = str((decoration or {}).get("where", "off")).lower()
        tiles_html = '<div class="tiles">%s</div>' % "".join(tiles)
        if where == "top":
            body.append('<div class="stats-row">%s%s</div>'
                        % (tiles_html, report._decor_card(280, 230)))
        else:
            body.append(tiles_html)
            if where == "stats":
                body.append(report._decor_card(460, 240))

        body.append(report._card(
            "Where runs end",
            "Bar: runs that reached the split with no hits. Rate: the share of those "
            "that took their first hit there.",
            _funnel_svg(fun, len(attempts)),
            charts.table(fun, [
                ("name", "Split", False, None),
                ("reached", "Reached hitless", True, None),
                ("died", "Ended here", True, None),
                ("rate", "Rate", True, lambda r: "--" if r["rate"] is None
                 else "%.0f%%" % (r["rate"] * 100)),
                ("median_clear_ms", "Median clear", True,
                 lambda r: fmt_ms(r["median_clear_ms"]) if r["median_clear_ms"] else "--"),
            ]),
            feature=True))

        stream_rows = []
        for g in reversed(groups):
            far = _best(g)
            stream_rows.append({
                "day": _day(g[0]), "attempts": len(g),
                "best": "Finished" if _through(far) >= n else names[min(_through(far), n - 1)],
                "finishes": sum(1 for a in g if a.get("hitless")),
                "time": fmt_ms(sum(a.get("run_ms") or 0 for a in g)),
            })
        body.append(report._card(
            "Hitless progress, every attempt",
            "How far each attempt got before its first hit, oldest to newest%s. "
            "Green marks a new best; dashed lines separate streams."
            % (" (last %d)" % PROGRESS_SHOWN if len(attempts) > PROGRESS_SHOWN else ""),
            _progress_svg(attempts, names),
            charts.table(stream_rows, [
                ("day", "Stream", False, None),
                ("attempts", "Attempts", True, None),
                ("best", "Furthest hitless", False, None),
                ("finishes", "Hitless finishes", True, None),
                ("time", "In-game time", True, None),
            ])))

        recent = list(reversed(attempts[-RECENT_RUNS:]))
        run_rows = [{
            "idx": charts.Html('<a href="#%s">%s</a>' % (_run_id(a), escape(str(a.get("attempt"))))),
            "when": _when(a), "dots": _dots(a, n), "ended": _ended(a, names),
            "hit": _first_hit_text(a), "time": fmt_ms(a.get("run_ms")),
        } for a in recent]
        table = charts.table(run_rows, [
            ("idx", "#", False, None),
            ("when", "When", False, None),
            ("dots", "Progress", False, None),
            ("ended", "Ended at", False, None),
            ("hit", "First hit", False, None),
            ("time", "In-game", True, None),
        ]).replace("<td><a href=\"#run-", "<td class=\"idx\"><a href=\"#run-")
        body.append('<section class="card" id="runs"><h2>Run history</h2>'
                    '<p class="hint">The last %d attempts, newest first. Click an attempt '
                    'number for its splits.</p>%s<div class="runs-wrap">%s</div></section>'
                    % (len(recent), _legend(), table))

        panels = [_panel(a, names) for a in recent if a is not best]
        panels.append(_panel(best, names, default=True))
        body.append('<section class="card detail"><h2>Attempt details</h2>'
                    '<p class="hint">Showing the best run until you pick another.</p>%s</section>'
                    % "".join(panels))

        sub = "%s attempts &#183; profile <code>%s</code> &#183; updated %s" % (
            "{:,}".format(len(attempts)), escape(profile or ""), escape(_when(attempts[-1])))

    page_title = escape("%s -- %s" % (site_title, title) if site_title else title)
    return """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>%(page_title)s</title>
<meta name="description" content="%(page_title)s -- every attempt, where runs end.">
<meta property="og:title" content="%(page_title)s">
<meta name="theme-color" content="#191325">
<style>%(css)s%(extra)s</style>
</head>
<body class="viz-root">
<div class="wrap">
<header class="top">
  <h1>%(title)s</h1>
  <button class="theme" id="theme" type="button">Toggle theme</button>
</header>
<p class="sub">%(sub)s</p>
%(nav)s
%(body)s
<footer>Built from AutoHitCounter via hitless-recorder. A run counts as over at its
first hit. Times are in-game. Resets at the first split with no hits and under
10 seconds are left out.</footer>
</div>
<div id="tip" role="status" aria-live="polite"></div>
<script>%(js)s</script>
</body>
</html>
""" % {"page_title": page_title, "css": report._CSS, "extra": _CSS, "js": report._JS,
       "title": escape(title), "sub": sub, "nav": report._nav_html(nav),
       "body": "".join(body)}
