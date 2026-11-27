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
TREND_SHOWN = 500         # attempts drawn in the progress-over-time chart
ROLLING = 10              # attempts in the rolling average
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
    """The route's split names: from the newest attempt's saved route, or else
    from the furthest-reaching attempt with unreached ones padded."""
    if not attempts:
        return []
    # Newer recorder versions save the whole route with every attempt; the
    # latest one is the current route even if no run has got far into it yet.
    routed = [a for a in attempts if a.get("route")]
    if routed:
        return distinct([str(x) for x in routed[-1]["route"]])
    total = max(a["splits_total"] for a in attempts)
    cands = [a for a in attempts if a["splits_total"] == total]
    longest = max(cands, key=lambda a: (len(a.get("splits") or []), a.get("ended_ms") or 0))
    names = [s.get("name") or "" for s in longest.get("splits") or []]
    names += ["Split %d" % (i + 1) for i in range(len(names), total)]
    return distinct(names)


def distinct(names):
    """Number repeats so each split reads apart: a route can fight the same boss
    twice ("The Rotten x2" ... "The Rotten x2 (2)")."""
    seen, out = {}, []
    for name in names:
        seen[name] = seen.get(name, 0) + 1
        out.append(name if seen[name] == 1 else "%s (%d)" % (name, seen[name]))
    return out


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
        # Runs that played this split at all -- hit or not. In a no-reset run
        # that is every split; in a reset run, up to the one it was reset in.
        played = [a for a in attempts if len(a.get("splits") or []) > k]
        hits = sum(a["splits"][k].get("hits") or 0 for a in played)
        clean = sum(1 for a in played if not a["splits"][k].get("hits"))
        rows.append({
            "split": k, "name": name, "reached": len(reached), "died": len(died),
            "rate": (len(died) / float(len(reached))) if reached else None,
            "median_clear_ms": clears[len(clears) // 2] if clears else None,
            "played": len(played), "hits": hits,
            "per_run": (hits / float(len(played))) if played else None,
            "clean": (clean / float(len(played))) if played else None,
        })
    return rows


def completed(attempts):
    """Runs played to the end: hitless finishes and no-reset runs with hits."""
    return [a for a in attempts if a.get("outcome") == "completed"]


def pb(attempts):
    """Fewest hits in a completed run; the faster run breaks a tie."""
    done = completed(attempts)
    if not done:
        return None
    return min(done, key=lambda a: (a.get("hits_total", 0), a.get("run_ms") or 10 ** 12,
                                    a.get("ended_ms") or 0))


def _start_ms(a):
    if a.get("started_ms"):
        return a["started_ms"]
    return (a.get("ended_ms") or 0) - (a.get("run_ms") or 0)


def new_stream(prev, a):
    """A break of two hours or more between one attempt ending and the next
    starting. Measured start-to-end, not end-to-end: a full DS2 run is longer
    than two hours on its own."""
    return prev is None or _start_ms(a) - (prev.get("ended_ms") or 0) >= STREAM_GAP_MS


def streams(attempts):
    out, prev = [], None
    for a in attempts:
        if new_stream(prev, a):
            out.append([])
        out[-1].append(a)
        prev = a
    return out


def fmt_hours(ms):
    """Total time: hours once it gets long ("7.2 h"), else m:ss."""
    if ms and ms >= 3600 * 1000:
        return "%.1f h" % (ms / 3600000.0)
    return fmt_ms(ms)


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
    k = a.get("end_split")
    if k is not None and k < len(names):
        return names[k]          # the route's name, with repeats told apart
    return a.get("end_split_name") or "?"


def _best(attempts):
    """Furthest hitless, then fewest hits, then fastest."""
    if not attempts:
        return None
    return max(attempts, key=lambda a: (_through(a), -a.get("hits_total", 0),
                                        -(a.get("run_ms") or 10 ** 12)))


# --- drawing --------------------------------------------------------------


def _norm(text):
    return "".join(ch for ch in (text or "").lower() if ch.isalnum())


def find_split(names, wanted):
    """Index of the split `wanted` names, forgiving spacing and capitals --
    "Twin Dragon Riders" finds AutoHitCounter's "Dragonriders". None if absent."""
    key = _norm(wanted)
    if not key:
        return None
    for i, name in enumerate(names):
        if _norm(name) == key:
            return i
    for i, name in enumerate(names):
        n = _norm(name)
        if n and (n in key or key in n):
            return i
    return None


# --- drawing --------------------------------------------------------------

def _ends_svg(rows, width=520):
    """One bar per split: how many runs took their first hit there."""
    ended = sum(r["died"] for r in rows)
    if not ended:
        return '<p class="empty">No run has ended on a hit yet.</p>'
    label_w = charts.auto_label_w(rows, "name")
    row_h, pad_r, top = 26, 70, 4
    plot_w = width - label_w - pad_r
    most = max(r["died"] for r in rows)
    height = top + row_h * len(rows) + 4
    out = [charts._open_svg(width, height)]
    for i, r in enumerate(rows):
        y = top + i * row_h
        bar_h = row_h - 9
        mid = y + bar_h / 2.0
        x1 = label_w + plot_w * (r["died"] / float(most))
        share = "%.0f%%" % (100.0 * r["died"] / ended)
        tip = "%s -- %d run%s ended here (%s of all runs that ended on a hit)" % (
            r["name"], r["died"], "" if r["died"] == 1 else "s", share)
        out.append('<g class="mark" tabindex="0" data-tip="%s">' % escape(tip))
        out.append('<rect x="0" y="%.1f" width="%d" height="%d" fill="transparent"/>'
                   % (y - 4, width, row_h))
        out.append('<text x="%d" y="%.1f" class="cat" text-anchor="end">%s</text>'
                   % (label_w - 10, mid + 4, escape(r["name"])))
        if r["died"]:
            out.append('<path d="%s" fill="%s"/>' % (
                charts._bar_h(label_w, y, x1, bar_h), charts.SERIES))
            out.append('<text x="%.1f" y="%.1f" class="val">%d <tspan class="n">(%s)</tspan>'
                       '</text>' % (x1 + 8, mid + 4, r["died"], share))
        out.append("</g>")
    out.append("</svg>")
    return "".join(out)


def _hits_svg(rows, width=520):
    """One bar per split: hits per run that played it."""
    played = [r for r in rows if r["played"]]
    if not played or not any(r["hits"] for r in played):
        return '<p class="empty">No hits yet.</p>'
    label_w = charts.auto_label_w(rows, "name")
    row_h, pad_r, top = 26, 140, 4
    plot_w = width - label_w - pad_r
    most = max(r["per_run"] or 0 for r in rows) or 1
    height = top + row_h * len(rows) + 4
    out = [charts._open_svg(width, height)]
    for i, r in enumerate(rows):
        y = top + i * row_h
        bar_h = row_h - 9
        mid = y + bar_h / 2.0
        out.append('<g class="mark" tabindex="0" data-tip="%s">' % escape(
            "%s -- %d hit%s in %d run%s that got here; clean %s of the time" % (
                r["name"], r["hits"], "" if r["hits"] == 1 else "s", r["played"],
                "" if r["played"] == 1 else "s",
                "--" if r["clean"] is None else "%.0f%%" % (r["clean"] * 100))))
        out.append('<rect x="0" y="%.1f" width="%d" height="%d" fill="transparent"/>'
                   % (y - 4, width, row_h))
        out.append('<text x="%d" y="%.1f" class="cat" text-anchor="end">%s</text>'
                   % (label_w - 10, mid + 4, escape(r["name"])))
        if r["played"]:
            x1 = label_w + plot_w * ((r["per_run"] or 0) / most)
            if r["hits"]:
                out.append('<path d="%s" fill="%s"/>' % (
                    charts._bar_h(label_w, y, x1, bar_h), charts.SERIES))
            out.append('<text x="%.1f" y="%.1f" class="val">%.1f <tspan class="n">per run '
                       '&#183; %d total</tspan></text>'
                       % (x1 + 8, mid + 4, r["per_run"] or 0, r["hits"]))
        out.append("</g>")
    out.append("</svg>")
    return "".join(out)


def _completed_svg(done, best, names):
    """Hits in each completed run, oldest to newest, with the PB line stepping down."""
    if not done:
        return '<p class="empty">No completed runs yet.</p>'
    width, height, left, top, bottom = 900, 220, 46, 22, 26
    plot_w, plot_h = width - left - 16, height - top - bottom
    base = top + plot_h
    most = max(a.get("hits_total", 0) for a in done)
    step = charts._nice_step(max(most, 1))
    axis_max = max(step, -(-most // step) * step)
    out = [charts._open_svg(width, height)]
    tick = 0
    while tick <= axis_max:
        y = base - plot_h * (tick / float(axis_max))
        out.append('<line x1="%d" y1="%.1f" x2="%d" y2="%.1f" stroke="%s" stroke-width="1"/>'
                   % (left, y, width, y, charts.GRID))
        out.append('<text x="%d" y="%.1f" class="tick" text-anchor="end">%d</text>'
                   % (left - 8, y + 4, tick))
        tick += step

    def xy(i, hits):
        x = left + 14 + (plot_w - 28) * (i / float(max(1, len(done) - 1))) if len(done) > 1 \
            else left + plot_w / 2.0
        return x, base - plot_h * (hits / float(axis_max))

    record, steps = None, []
    for i, a in enumerate(done):
        h = a.get("hits_total", 0)
        record = h if record is None else min(record, h)
        x, y = xy(i, record)
        steps.append(("M %.1f %.1f" if not steps else "H %.1f V %.1f") % (x, y))
    out.append('<path d="%s" fill="none" stroke="var(--witch)" stroke-width="1.6" '
               'pointer-events="none"/>' % " ".join(steps))
    pts = " ".join("%.1f,%.1f" % xy(i, a.get("hits_total", 0)) for i, a in enumerate(done))
    if len(done) > 1:
        out.append('<polyline points="%s" fill="none" stroke="%s" stroke-width="2" '
                   'stroke-linejoin="round" pointer-events="none"/>' % (pts, charts.SERIES))
    for i, a in enumerate(done):
        h = a.get("hits_total", 0)
        x, y = xy(i, h)
        tip = "Attempt %s, %s -- %d hit%s, %s%s" % (
            a.get("attempt"), _day(a), h, "" if h == 1 else "s", fmt_ms(a.get("run_ms")),
            " (PB)" if a is best else "")
        fh = a.get("first_hit") or {}
        if fh.get("split") is not None and fh["split"] < len(names):
            tip += " \u00b7 first hit at %s" % names[fh["split"]]
        out.append('<g class="mark" tabindex="0" data-tip="%s">'
                   '<circle cx="%.1f" cy="%.1f" r="11" fill="transparent"/><circle cx="%.1f" cy="%.1f" r="4.5" '
                   'fill="%s" stroke="var(--surface-1)" stroke-width="2"/>'
                   '<text x="%.1f" y="%.1f" class="val mid">%d</text></g>'
                   % (escape(tip), x, y, x, y, "var(--witch)" if a is best else charts.SERIES,
                      x, y - 10, h))
    out.append('<line x1="%d" y1="%.1f" x2="%d" y2="%.1f" stroke="var(--baseline)" '
               'stroke-width="1"/>' % (left, base, width, base))
    out.append("</svg>")
    return "".join(out)


def _trend_svg(attempts, names):
    """Progress over time: every attempt as a faint dot, a rolling average as
    the line, and the best so far as a stepped line -- the shape of the climb."""
    shown = attempts[-TREND_SHOWN:]
    n = len(names)
    if len(shown) < 2 or not n:
        return '<p class="empty">Needs a couple of attempts first.</p>'
    label_w = min(170, max(90, charts.auto_label_w([{"name": x} for x in names], "name")))
    width, height, top, bottom = 900, 260, 12, 26
    plot_x0, plot_w = label_w, width - label_w - 10
    plot_h = height - top - bottom
    base = top + plot_h

    def xy(i, through):
        x = plot_x0 + plot_w * (i / float(max(1, len(shown) - 1)))
        return x, base - plot_h * (min(through, n) / float(n))

    out = [charts._open_svg(width, height)]
    every = max(1, -(-n // 6))
    for k in range(n + 1):
        if k % every and k != n:
            continue
        y = base - plot_h * (k / float(n))
        out.append('<line x1="%d" y1="%.1f" x2="%d" y2="%.1f" stroke="%s" stroke-width="1"/>'
                   % (plot_x0, y, width, y, charts.GRID))
        label = "Finished" if k == n else ("Start" if k == 0 else names[k])
        out.append('<text x="%d" y="%.1f" class="tick" text-anchor="end">%s</text>'
                   % (plot_x0 - 8, y + 4, escape(label)))

    # Stream boundaries, labelled where there is room.
    prev = attempts[len(attempts) - len(shown) - 1] if len(attempts) > len(shown) else None
    last_label_x = -999
    for i, a in enumerate(shown):
        if new_stream(prev, a):
            x, _ = xy(i, 0)
            if i:
                out.append('<line x1="%.1f" y1="%d" x2="%.1f" y2="%.1f" stroke="%s" '
                           'stroke-width="1" stroke-dasharray="2 3"/>'
                           % (x, top, x, base, charts.MUTED))
            if x - last_label_x > 70:
                out.append('<text x="%.1f" y="%d" class="tick">%s</text>'
                           % (x + 3, height - 8, escape(_day(a))))
                last_label_x = x
        prev = a

    # Every attempt, faintly -- drawn last so the lines never sit on top of
    # them, each with an invisible 9px target so it is easy to hover.
    dots = []
    for i, a in enumerate(shown):
        x, y = xy(i, _through(a))
        dots.append('<g class="mark" tabindex="0" data-tip="%s">'
                    '<circle cx="%.1f" cy="%.1f" r="9" fill="transparent"/>'
                    '<circle cx="%.1f" cy="%.1f" r="3.6" fill="var(--muted)" fill-opacity="0.65"/></g>'
                    % (escape(_attempt_tip(a, names)), x, y, x, y))

    # Best so far, stepped (status colour: it is a record, not a series).
    best, pts = -1, []
    for i, a in enumerate(attempts[:len(attempts) - len(shown)]):
        best = max(best, _through(a))
    for i, a in enumerate(shown):
        best = max(best, _through(a))
        x, y = xy(i, best)
        if pts:
            pts.append("H %.1f V %.1f" % (x, y))
        else:
            pts.append("M %.1f %.1f" % (x, y))
    out.append('<path d="%s" fill="none" stroke="var(--witch)" stroke-width="1.6" '
               'pointer-events="none"/>' % " ".join(pts))

    # Rolling average.
    line = []
    for i in range(len(shown)):
        window = shown[max(0, i - ROLLING + 1):i + 1]
        avg = sum(min(_through(a), n) for a in window) / float(len(window))
        x, y = xy(i, avg)
        line.append("%.1f,%.1f" % (x, y))
    out.append('<polyline points="%s" fill="none" stroke="%s" stroke-width="2.4" '
               'stroke-linejoin="round" stroke-linecap="round" pointer-events="none"/>'
               % (" ".join(line), charts.SERIES))
    out.extend(dots)
    out.append('<line x1="%d" y1="%.1f" x2="%d" y2="%.1f" stroke="var(--baseline)" '
               'stroke-width="1"/>' % (plot_x0, base, width, base))
    out.append("</svg>")
    return "".join(out)


def _attempt_tip(a, names):
    """'Attempt 7, Nov 24 -- first hit at Dragonriders, 3:09 in · finished, 6 hits'."""
    head = "Attempt %s, %s -- " % (a.get("attempt"), _day(a))
    if a.get("hitless"):
        return head + "finished hitless, %s" % fmt_ms(a.get("run_ms"))
    fh = a.get("first_hit") or {}
    k = fh.get("split")
    where = names[k] if k is not None and k < len(names) else (fh.get("name") or "?")
    text = head + "first hit at %s" % where
    if fh.get("into_split_ms"):
        text += ", %s in" % fmt_ms(fh["into_split_ms"])
    if a.get("outcome") == "completed":
        text += " \u00b7 finished, %d hit%s" % (a.get("hits_total", 0),
                                                "" if a.get("hits_total") == 1 else "s")
    return text


def _reached(a, n):
    """Which split the run got to, 1-based: '9/15'. A finished run is n/n."""
    if a.get("outcome") == "completed":
        return n
    k = a.get("end_split")
    if k is None:
        k = _through(a)
    return min(k + 1, n)


def _progress_bar(a, n):
    """The whole run on one bar, like a speedrun overlay: solid up to the first
    hit, fainter after it, and a red mark on every split that took a hit."""
    width, height = 110, 8
    if not n:
        return ""
    seg = width / float(n)
    reached = _reached(a, n)
    through = min(_through(a), n)
    done = a.get("outcome") == "completed"
    span = width if done else seg * (reached - 0.5)   # half-way into the split it stopped in
    out = ['<span class="prog"><svg width="%d" height="%d" viewBox="0 0 %d %d" aria-hidden="true">'
           '<rect x="0" y="0" width="%d" height="%d" rx="4" fill="var(--gridline)"/>'
           % (width, height, width, height, width, height)]
    if span > seg * through:
        out.append('<rect x="0" y="0" width="%.1f" height="%d" rx="4" fill="var(--series-1)" '
                   'fill-opacity="0.4"/>' % (span, height))
    if through:
        out.append('<rect x="0" y="0" width="%.1f" height="%d" rx="4" fill="var(--series-1)"/>'
                   % (min(span, seg * through), height))
    for k, s in enumerate(a.get("splits") or []):
        if k < n and s.get("hits"):
            x = seg * (k + 0.5)
            out.append('<rect x="%.1f" y="0" width="3" height="%d" rx="1.5" fill="var(--critical)"/>'
                       % (x - 1.5, height))
    out.append('</svg><span class="frac">%d/%d</span></span>' % (reached, n))
    return charts.Html("".join(out))


def _run_id(a):
    return "run-%s-%s" % (a.get("attempt"), a.get("ended_ms") or 0)


def _panel(a, names, default=False):
    through = _through(a)
    splits = a.get("splits") or []
    items = []
    for k, name in enumerate(names):
        s = splits[k] if k < len(splits) else {}
        hits = s.get("hits") or 0
        hit_text = "%d hit%s" % (hits, "" if hits == 1 else "s")
        if k >= len(splits):
            cls, result = "no", "Not reached"
        elif k == through and a.get("first_hit"):
            into = a["first_hit"].get("into_split_ms")
            cls = "hit"
            result = "First hit%s" % (", %s in" % fmt_ms(into) if into else "")
            if hits > 1:
                result += " \u00b7 %s" % hit_text
        elif hits:
            cls, result = "hit", hit_text
        elif k < a.get("splits_cleared", 0) or a.get("outcome") == "completed":
            cls, result = "ok", "Clean"
        else:
            cls, result = "after", "Reset here"
        t = s.get("duration_ms")
        items.append('<li class="%s"><i></i><span class="nm">%s<small>%s</small></span>'
                     '<span class="t">%s</span></li>'
                     % (cls, escape(name), escape(result),
                        fmt_ms(t) if t else ""))
    if a.get("hitless"):
        head = "Finished hitless"
    elif a.get("outcome") == "completed":
        head = "Finished with %d hit%s" % (a.get("hits_total", 0),
                                           "" if a.get("hits_total") == 1 else "s")
    elif a.get("first_hit"):
        fh = a["first_hit"]
        where = names[fh["split"]] if fh.get("split") is not None and fh["split"] < len(names) \
            else fh.get("name")
        head = ("Hit %s into %s" % (fmt_ms(fh["into_split_ms"]), where)
                if fh.get("into_split_ms") else "Hit at %s" % where)
    else:
        head = _ended(a, names)
    return ('<div class="%s" id="%s" tabindex="-1">'
            '<div class="run-meta">Attempt %s &#183; %s</div><h3 class="run-head">%s</h3>'
            '<ol class="run-splits">%s</ol>'
            '<div class="run-total"><span>Hits</span><strong>%d</strong></div>'
            '<div class="run-total sub"><span>Run time</span><strong>%s</strong></div></div>'
            % ("drill-default" if default else "drill-panel", _run_id(a),
               escape(str(a.get("attempt"))), escape(_day(a)), escape(head),
               "".join(items), a.get("hits_total", 0), fmt_ms(a.get("run_ms"))))


_CSS = """
.tiles.six { grid-template-columns: repeat(6, minmax(0, 1fr)); }
.stats-row .tiles.six { grid-template-columns: repeat(3, minmax(0, 1fr)); }
@media (max-width: 1100px) { .tiles.six { grid-template-columns: repeat(3, minmax(0, 1fr)); } }
@media (max-width: 600px) { .tiles.six, .stats-row .tiles.six {
  grid-template-columns: repeat(2, minmax(0, 1fr)); } }
.legend { display: flex; gap: 14px; flex-wrap: wrap; color: var(--text-secondary);
  font-size: 12px; margin: 0 0 10px; align-items: center; }
.legend i { display: inline-block; width: 14px; height: 3px; border-radius: 2px;
  margin-right: 6px; vertical-align: middle; }
.legend i.dot { width: 7px; height: 7px; border-radius: 50%; }
.runs-split { display: grid; grid-template-columns: minmax(0, 1fr) 340px; gap: 18px;
  align-items: start; margin-bottom: 18px; }
.runs-split > section.card { margin-bottom: 0; }
.runs-split .detail { position: sticky; top: 14px; }
@media (max-width: 900px) { .runs-split { grid-template-columns: 1fr; }
  .runs-split .detail { position: static; } }
.runs-wrap { overflow-x: auto; }
table.grid td.idx a { color: var(--series-1); text-decoration: none; font-weight: 600; }
table.grid td.idx a:hover { text-decoration: underline; }
.prog { display: inline-flex; align-items: center; gap: 8px; white-space: nowrap; }
.prog svg { display: block; }
.prog .frac { color: var(--text-secondary); font-size: 12px; font-variant-numeric: tabular-nums; }
.run-meta { color: var(--muted); font-size: 11.5px; text-transform: uppercase;
  letter-spacing: 0.06em; }
h3.run-head { font-size: 17px; margin: 4px 0 10px; letter-spacing: -0.01em; }
ol.run-splits { list-style: none; margin: 0; padding: 0; }
ol.run-splits li { display: grid; grid-template-columns: 12px minmax(0, 1fr) auto;
  gap: 10px; align-items: center; padding: 7px 0; border-top: 1px solid var(--gridline); }
ol.run-splits li i { width: 10px; height: 10px; border-radius: 50%; box-sizing: border-box;
  border: 1.5px solid var(--baseline); }
ol.run-splits li.ok i { background: var(--series-1); border-color: var(--series-1); }
ol.run-splits li.hit i { background: var(--critical); border-color: var(--critical); }
ol.run-splits li.after i { border-color: var(--muted); }
ol.run-splits li.no .nm { color: var(--muted); }
ol.run-splits .nm { display: flex; flex-direction: column; font-size: 13.5px; }
ol.run-splits small { color: var(--muted); font-size: 11.5px; }
ol.run-splits .t { color: var(--text-secondary); font-variant-numeric: tabular-nums; font-size: 13px; }
.run-total { display: flex; justify-content: space-between; border-top: 1px solid var(--baseline);
  padding-top: 9px; margin-top: 2px; font-size: 13.5px; }
.run-total span { color: var(--muted); }
.run-total.sub { border-top: 0; padding-top: 2px; margin-top: 0; }
"""


# --- page ----------------------------------------------------------------

def render(rows, nav=None, site_title=None, title="Hitless runs", profile=None,
           decoration=None, problem=None, milestone=None):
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
        done = completed(attempts)
        record = pb(attempts)
        nemesis = max(fun, key=lambda r: r["died"])
        total_ms = sum(a.get("run_ms") or 0 for a in attempts)

        k = find_split(names, milestone) if milestone else None
        if k is None:
            k, label = n - 1, names[-1]
        else:
            label = milestone
        reached_k = sum(1 for a in attempts if _through(a) >= k)

        tiles = [
            report._tile("Attempts", "{:,}".format(len(attempts)),
                         "%d last stream" % len(groups[-1])),
            report._tile("Time in runs", fmt_hours(total_ms),
                         "in-game, %d stream%s" % (len(groups), "" if len(groups) == 1 else "s")),
            report._tile("Reached %s hitless" % label, reached_k,
                         "of %d attempts" % len(attempts)),
            report._tile("Nemesis", nemesis["name"] if nemesis["died"] else "--",
                         "first hit in %d run%s" % (nemesis["died"], "" if nemesis["died"] == 1 else "s")
                         if nemesis["died"] else "no hits yet"),
            report._tile("PB",
                         ("Hitless" if not record.get("hits_total") else
                          "%d hit%s" % (record["hits_total"], "" if record["hits_total"] == 1 else "s"))
                         if record else "--",
                         ("attempt %s, %s \u00b7 %s" % (record.get("attempt"), _day(record),
                                                        fmt_ms(record.get("run_ms"))))
                         if record else "fewest hits in a completed run"),
            report._tile("Hitless finishes", len(finished),
                         ("first: attempt %s, %s" % (finished[0].get("attempt"), _day(finished[0])))
                         if finished else "not yet"),
        ]
        where = str((decoration or {}).get("where", "off")).lower()
        tiles_html = '<div class="tiles six">%s</div>' % "".join(tiles)
        if where == "top":
            body.append('<div class="stats-row">%s%s</div>'
                        % (tiles_html, report._decor_card(280, 230)))
        else:
            body.append(tiles_html)
            if where == "stats":
                body.append(report._decor_card(460, 240))

        # Side by side: the same splits down both, so the eye can run across
        # from where runs end to where the hits pile up. .cols stacks them
        # again on a narrow screen.
        body.append('<div class="cols">')
        body.append(report._card(
            "Where the first hit lands",
            "How many runs took their first hit at each split. In a hitless attempt, "
            "that's where the run ends.",
            _ends_svg(fun),
            charts.table(fun, [
                ("name", "Split", False, None),
                ("died", "Ended here", True, None),
                ("reached", "Reached hitless", True, None),
                ("rate", "Rate", True, lambda r: "--" if r["rate"] is None
                 else "%.0f%%" % (r["rate"] * 100)),
                ("median_clear_ms", "Median clear", True,
                 lambda r: fmt_ms(r["median_clear_ms"]) if r["median_clear_ms"] else "--"),
            ])))

        body.append(report._card(
            "Hits per split",
            "Every hit, not just the first: hits per run at each split, counting the runs "
            "that played it. Runs that kept going after a hit count here in full.",
            _hits_svg(fun),
            charts.table(fun, [
                ("name", "Split", False, None),
                ("hits", "Hits", True, None),
                ("played", "Runs", True, None),
                ("per_run", "Per run", True, lambda r: "--" if r["per_run"] is None
                 else "%.1f" % r["per_run"]),
                ("clean", "Clean", True, lambda r: "--" if r["clean"] is None
                 else "%.0f%%" % (r["clean"] * 100)),
            ])))
        body.append('</div>')

        stream_rows = []
        for g in reversed(groups):
            far = _best(g)
            stream_rows.append({
                "day": _day(g[0]), "attempts": len(g),
                "best": "Finished" if _through(far) >= n else names[min(_through(far), n - 1)],
                "finishes": sum(1 for a in g if a.get("hitless")),
                "time": fmt_hours(sum(a.get("run_ms") or 0 for a in g)),
            })
        legend = ('<div class="legend"><span><i style="background:var(--series-1)"></i>'
                  'average of the last %d</span><span><i style="background:var(--witch)"></i>'
                  'best so far</span><span><i class="dot" style="background:var(--muted)"></i>'
                  'one attempt</span></div>' % ROLLING)
        body.append(report._card(
            "Progress over time",
            "How far attempts get before the first hit%s. Dashed lines separate streams."
            % (" (last %d)" % TREND_SHOWN if len(attempts) > TREND_SHOWN else ""),
            legend + _trend_svg(attempts, names),
            charts.table(stream_rows, [
                ("day", "Stream", False, None),
                ("attempts", "Attempts", True, None),
                ("best", "Furthest hitless", False, None),
                ("finishes", "Hitless finishes", True, None),
                ("time", "In-game time", True, None),
            ])))

        if done:
            done_rows = [{
                "idx": a.get("attempt"), "day": _day(a), "hits": a.get("hits_total", 0),
                "first": names[a["first_hit"]["split"]]
                if a.get("first_hit") and a["first_hit"].get("split", n) < n else "--",
                "time": fmt_ms(a.get("run_ms")), "pb": "PB" if a is record else "",
            } for a in reversed(done)]
            body.append(report._card(
                "Completed runs",
                "Hits in every run played to the end, oldest to newest. The green line is "
                "the PB: fewest hits so far.",
                _completed_svg(done, record, names),
                charts.table(done_rows, [
                    ("idx", "#", False, None),
                    ("day", "Date", False, None),
                    ("hits", "Hits", True, None),
                    ("first", "First hit", False, None),
                    ("time", "In-game", True, None),
                    ("pb", "", False, None),
                ])))

        recent = list(reversed(attempts[-RECENT_RUNS:]))
        run_rows = [{
            "idx": charts.Html('<a href="#%s">%s</a>' % (_run_id(a), escape(str(a.get("attempt"))))),
            "day": _day(a), "prog": _progress_bar(a, n), "ended": _ended(a, names),
            "hits": a.get("hits_total", 0), "time": fmt_ms(a.get("run_ms")),
        } for a in recent]
        table = charts.table(run_rows, [
            ("idx", "#", False, None),
            ("day", "Date", False, None),
            ("prog", "Progress", False, None),
            ("ended", "Ended at", False, None),
            ("hits", "Hits", True, None),
            ("time", "In-game", True, None),
        ]).replace("<td><a href=\"#run-", "<td class=\"idx\"><a href=\"#run-")
        # Opens on the PB (or the furthest hitless run, before any run is completed).
        shown = record or best
        panels = [_panel(a, names) for a in recent if a is not shown]
        panels.append(_panel(shown, names, default=True))
        body.append(
            '<div class="runs-split">'
            '<section class="card" id="runs"><h2>Run history</h2>'
            '<p class="hint">The last %d attempts, newest first. Pick an attempt number to see '
            'its splits.</p><div class="legend"><span><i style="background:var(--series-1)"></i>'
            'hitless</span><span><i style="background:var(--series-1);opacity:.4"></i>after the '
            'first hit</span><span><i style="background:var(--critical);width:3px;height:9px">'
            '</i>a split with hits</span></div><div class="runs-wrap">%s</div></section>'
            '<section class="card detail">%s</section></div>'
            % (len(recent), table, "".join(panels)))

        sub = "%s attempts &#183; profile <code>%s</code> &#183; updated %s" % (
            "{:,}".format(len(attempts)), escape(profile or ""), escape(_day(attempts[-1])))

    page_title = escape("%s -- %s" % (site_title, title) if site_title else title)
    return """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>%(page_title)s</title>
<meta name="description" content="%(page_title)s -- every attempt, every hit.">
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
<footer>Built from AutoHitCounter via hitless-recorder. Hitless progress counts up
to a run's first hit; runs that keep going after a hit count in full under hits
per split and completed runs. Times are in-game. Resets at the first split with
no hits and under 10 seconds are left out.</footer>
</div>
<div id="tip" role="status" aria-live="polite"></div>
<script>%(js)s</script>
</body>
</html>
""" % {"page_title": page_title, "css": report._CSS, "extra": _CSS, "js": report._JS,
       "title": escape(title), "sub": sub, "nav": report._nav_html(nav),
       "body": "".join(body)}
