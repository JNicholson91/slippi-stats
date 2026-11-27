"""Command line front end.

    python -m slippi_stats index "C:\\Users\\jnich\\Documents\\Slippi" --tz America/New_York
    python -m slippi_stats who
    python -m slippi_stats stats CROW#423 --ranked
    python -m slippi_stats stats CROW#423 --ranked --by stage
    python -m slippi_stats report CROW#423 --ranked -o ranked.html
"""

import argparse
import csv
import os
import sys
import webbrowser
from datetime import datetime

from . import challenge as challenge_mod
from . import index as index_mod
from . import overlay as overlay_mod
from . import report as report_mod
from . import publish as publish_mod
from . import rank as rank_mod
from . import ratings as ratings_mod
from . import stats as stats_mod
from .parser import normalize_code

DEFAULT_DB = os.environ.get("SLIPPI_DB", "slippi.db")


# --- output helpers -----------------------------------------------------

def _pct(v):
    return "  --  " if v is None else "%5.1f%%" % (v * 100)


def _table(rows, columns, title=None, note=None):
    if title:
        print("\n" + title)
        print("-" * max(len(title), 40))
    if not rows:
        print("  (nothing to show)")
        return
    widths = []
    for key, head, _fmt in columns:
        widths.append(len(head))
    cells = []
    for r in rows:
        row = []
        for i, (key, head, fmt) in enumerate(columns):
            text = fmt(r) if fmt else ("" if r.get(key) is None else str(r.get(key)))
            row.append(text)
            widths[i] = max(widths[i], len(text))
        cells.append(row)
    print("  " + "  ".join(h.ljust(widths[i]) for i, (_k, h, _f) in enumerate(columns)))
    print("  " + "  ".join("-" * widths[i] for i in range(len(columns))))
    for row in cells:
        print("  " + "  ".join(row[i].ljust(widths[i]) for i in range(len(columns))))
    if note:
        print("  " + note)


_RATE_COLS = [
    ("games", "GAMES", lambda r: str(r["games"])),
    ("record", "W-L", lambda r: "%d-%d" % (r["wins"], r["losses"])),
    ("win_rate", "WIN%", lambda r: _pct(r["win_rate"]).strip()),
]


def _rate_table(rows, label_key, label_head, title):
    cols = [(label_key, label_head,
             lambda r, k=label_key: str(r.get(k) if r.get(k) is not None else "?"))] + _RATE_COLS
    _table(rows, cols, title)


# --- filters ------------------------------------------------------------

def _add_filter_args(p):
    g = p.add_argument_group("filters")
    g.add_argument("--mode", help="ranked, unranked, direct or local")
    g.add_argument("--ranked", action="store_true", help="shorthand for --mode ranked")
    g.add_argument("--since", metavar="YYYY-MM-DD")
    g.add_argument("--until", metavar="YYYY-MM-DD")
    g.add_argument("--character", "--char", dest="character",
                   help="only games where you picked this character")
    g.add_argument("--vs", dest="opponent_character",
                   help="only games against this character")
    g.add_argument("--vs-code", dest="opponent_code",
                   help="only games against this connect code")
    g.add_argument("--stage")
    g.add_argument("--weekday", type=int, metavar="0-6", help="0 = Monday")
    g.add_argument("--ranked-day", dest="ranked_day", action="store_true",
                   default=None, help="only games played on a free ranked day")
    g.add_argument("--off-day", dest="ranked_day", action="store_false",
                   help="only games played between ranked days")
    g.add_argument("--include-unfinished", action="store_true",
                   help="also count aborted and undecided games")


def _add_length_args(p):
    g = p.add_argument_group("match length bands")
    g.add_argument("--short-under", metavar="M:SS",
                   help="what counts as a short match (default: your 25th percentile)")
    g.add_argument("--long-over", metavar="M:SS",
                   help="what counts as a long match (default: your 75th percentile)")


def _filters_from(args, conn=None):
    mode = "ranked" if getattr(args, "ranked", False) else getattr(args, "mode", None)
    return stats_mod.Filters(
        ranked_day=getattr(args, "ranked_day", None),
        ranked_day_config=index_mod.load_ranked_day(conn) if conn else None,
        mode=mode,
        since=getattr(args, "since", None),
        until=getattr(args, "until", None),
        character=getattr(args, "character", None),
        opponent_character=getattr(args, "opponent_character", None),
        opponent_code=getattr(args, "opponent_code", None),
        stage=getattr(args, "stage", None),
        weekday=getattr(args, "weekday", None),
        include_unfinished=getattr(args, "include_unfinished", False),
    )


def _open_db(args):
    if not os.path.exists(args.db):
        sys.exit("No index at %s. Run `index <replay folder>` first." % args.db)
    return index_mod.connect(args.db)


# --- commands -----------------------------------------------------------

def cmd_index(args):
    conn = index_mod.connect(args.db)
    stored_root = index_mod.get_meta(conn, "root")
    indexed = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
    root = args.root or stored_root
    explicit_tz = args.tz is not None
    tz_name = args.tz if explicit_tz else index_mod.get_meta(conn, "tz")

    if not root:
        conn.close()
        sys.exit("Give the replay folder once: `index \"C:\\path\\to\\Slippi\"`.")
    if not os.path.isdir(root):
        conn.close()
        sys.exit("Not a folder: %s" % root)

    # Indexing a different folder into an existing database would re-key every
    # path relative to the new root and then prune everything else away. That is
    # almost never what someone means, so make it an explicit choice.
    if args.root and stored_root and indexed and \
            os.path.abspath(args.root) != stored_root:
        if not args.new_root:
            conn.close()
            sys.exit(
                "This database holds %d replays from:\n"
                "  %s\n"
                "Indexing a different folder would drop all of them:\n"
                "  %s\n\n"
                "If you want a separate index of just that folder, point it at "
                "its own database:\n"
                "  python -m slippi_stats --db 2026-08.db index \"%s\"\n"
                "If you really mean to re-root this one, add --new-root."
                % (indexed, stored_root, os.path.abspath(args.root), args.root))
        print("Clearing %d replays indexed from %s" % (indexed, stored_root))
        index_mod.reset_index(conn)

    # A timezone this machine can't resolve is a reason to warn, not to stop --
    # unless the user asked for that specific zone on this run, in which case
    # quietly using a different one would be worse than failing.
    conn.close()
    try:
        tz = index_mod.resolve_tz(tz_name)
    except index_mod.UnknownTimezone as exc:
        if explicit_tz:
            sys.exit("%s\nOr use --tz local to go by this machine's clock." % exc)
        print("Note: %s" % exc)
        print("      Using this machine's local time instead. Run "
              "`index --tz local` to stop asking for it.")
        tz, tz_name = None, None
    if index_mod.is_local_tz(tz_name):
        tz_name = None

    print("Indexing %s" % root)
    print("  database: %s" % os.path.abspath(args.db))
    print("  timezone: %s" % (tz_name or "this machine's local time"))
    result = index_mod.build_index(
        root, args.db, tz=tz, tz_name=tz_name, workers=args.workers,
        force=args.force, prune=not args.no_prune,
        progress=None if args.quiet else index_mod.default_progress)
    print("  %d replays found, %d parsed, %d unchanged, %d failed, %d removed"
          % (result.scanned, result.parsed, result.skipped, result.failed,
             result.pruned))
    if result.errors:
        print("  first few problems:")
        for path, err in result.errors[:5]:
            print("    %s: %s" % (os.path.basename(path), err))
        if len(result.errors) > 5:
            print("    ... and %d more (see `info --errors`)" % (len(result.errors) - 5))


def cmd_info(args):
    conn = _open_db(args)
    s = stats_mod.index_summary(conn)
    print("Index: %s" % os.path.abspath(args.db))
    print("  replay folder: %s" % (index_mod.get_meta(conn, "root") or "?"))
    print("  timezone:      %s" % (index_mod.get_meta(conn, "tz") or "machine local"))
    print("  files indexed: %s (%s unreadable)" % (s["files"], s["failed"]))
    print("  games:         %s (%s with a decided result)" % (s["games"], s["decided"]))
    print("  date range:    %s to %s" % (s["first_date"], s["last_date"]))
    _table(s["modes"], [("mode", "MODE", lambda r: str(r["mode"])),
                        ("games", "GAMES", lambda r: str(r["games"]))], "By mode")
    if args.errors:
        rows = [dict(r) for r in conn.execute(
            "SELECT path, parse_error FROM files WHERE parse_error IS NOT NULL")]
        _table(rows, [("path", "FILE", lambda r: os.path.basename(r["path"])),
                      ("parse_error", "PROBLEM", lambda r: r["parse_error"])],
               "Files that would not parse")


def cmd_who(args):
    conn = _open_db(args)
    rows = stats_mod.list_codes(conn, args.search, limit=args.limit)
    _table(rows, [("code", "CODE", lambda r: r["code"]),
                  ("display_name", "NAME", lambda r: r["display_name"] or ""),
                  ("games", "GAMES", lambda r: str(r["games"])),
                  ("first_seen", "FIRST", lambda r: (r["first_seen"] or "")[:10]),
                  ("last_seen", "LAST", lambda r: (r["last_seen"] or "")[:10])],
           "Connect codes in the index")


def cmd_stats(args):
    conn = _open_db(args)
    filters = _filters_from(args, conn)
    code = normalize_code(args.code)
    ov = stats_mod.overview(conn, code, filters)

    if not ov["games"]:
        print("No games for %s (%s)." % (code, filters.describe()))
        near = stats_mod.list_codes(conn, args.code.split("#")[0], limit=5)
        if near:
            print("Did you mean: %s" % ", ".join(r["code"] for r in near))
        return

    st = stats_mod.streaks(conn, code, filters)
    print("\n%s%s -- %s" % (code, " (%s)" % report_mod._display_name(conn, code)
                            if report_mod._display_name(conn, code) else "",
                            filters.describe()))
    print("=" * 60)
    print("  %d games, %d-%d, %s win rate"
          % (ov["games"], ov["wins"], ov["losses"], _pct(ov["win_rate"]).strip()))
    print("  %s to %s across %d days against %d opponents"
          % (ov["first_date"], ov["last_date"], ov["days_played"], ov["opponents"]))
    print("  best streak %dW, worst %dL, currently %s"
          % (st["longest_win_streak"], st["longest_loss_streak"],
             ("%dW" % st["current_streak"]) if st["current_streak"] > 0
             else "%dL" % abs(st["current_streak"])))

    want = args.by or ["character", "opponent-character", "stage", "weekday"]
    n = args.min_games

    for what in want:
        if what == "character":
            _rate_table(stats_mod.by_character(conn, code, filters, n),
                        "character", "YOU PLAY", "Win rate by your character")
        elif what in ("opponent-character", "vs"):
            _rate_table(stats_mod.by_opponent_character(conn, code, filters, n),
                        "character", "THEY PLAY", "Win rate against each character")
        elif what == "stage":
            _rate_table(stats_mod.by_stage(conn, code, filters, n),
                        "stage", "STAGE", "Win rate by stage")
        elif what == "weekday":
            _rate_table(stats_mod.by_weekday(conn, code, filters),
                        "weekday_name", "DAY", "Win rate by day of week")
        elif what == "ranked-day":
            _rate_table(stats_mod.by_ranked_day(conn, code, filters),
                        "window", "WINDOW", "Free ranked days vs the rest")
        elif what == "ranked-days":
            rows = stats_mod.ranked_days(conn, code, filters, limit=args.limit)
            _table(rows, [("ranked_date", "RANKED DAY",
                           lambda r: r["ranked_date"] or "?"),
                          ("weekday_name", "", lambda r: r["weekday_name"][:3])]
                   + _RATE_COLS, "Each free ranked day you played")
        elif what == "hour":
            _rate_table(stats_mod.by_hour(conn, code, filters),
                        "hour", "HOUR", "Win rate by hour of day (local)")
        elif what == "session-length":
            _rate_table(stats_mod.by_session_position(conn, code, filters),
                        "label", "GAME #", "Win rate as a session goes on")
        elif what == "session-time":
            _rate_table(stats_mod.by_session_minutes(conn, code, filters),
                        "label", "INTO IT",
                        "Win rate over the length of a session")
        elif what == "length":
            _rate_table(stats_mod.by_game_length(conn, code, filters),
                        "label", "LENGTH", "Win rate by match length")
            bands = stats_mod.game_length_bands(
                conn, code, filters, short_under=args.short_under,
                long_over=args.long_over)
            _table(bands, [("label", "BAND", lambda r: r["label"]),
                           ("range", "RANGE", lambda r: r["range"]),
                           ("avg_length", "AVG", lambda r: r["avg_length"]),
                           ("share", "SHARE",
                            lambda r: "%.0f%%" % (r["share"] * 100))]
                   + _RATE_COLS, "Short, average and long matches")
            for band in bands:
                if band.get("thin"):
                    print("  ! %s holds only %d games - too few to read a "
                          "percentage from." % (band["label"], band["games"]))
                    if band.get("suggestion"):
                        print("    For about a tenth of your games, try %s."
                              % band["suggestion"])
        elif what == "month":
            _rate_table(stats_mod.by_month(conn, code, filters),
                        "month", "MONTH", "Win rate by month")
        elif what == "week":
            _rate_table(stats_mod.by_week(conn, code, filters),
                        "week", "WEEK OF", "Win rate by week")
        elif what == "date":
            _rate_table(stats_mod.by_date(conn, code, filters, n),
                        "date", "DATE", "Win rate by date")
        elif what == "opponent":
            rows = stats_mod.by_opponent(conn, code, filters, min_games=max(1, n),
                                         limit=args.limit)
            _table(rows, [("opponent", "OPPONENT", lambda r: r["opponent"] or "?"),
                          ("display_name", "NAME", lambda r: r["display_name"] or "")]
                   + _RATE_COLS, "Most-played opponents")
        elif what == "matchup":
            rows = stats_mod.matchups(conn, code, filters, min_games=max(1, n))
            _table(rows, [("character", "YOU", lambda r: r["character"] or "?"),
                          ("opponent_character", "THEM",
                           lambda r: r["opponent_character"] or "?")] + _RATE_COLS,
                   "Character matchups")
        elif what == "session":
            rows = stats_mod.sessions(conn, code, filters)[-args.limit:]
            _table(rows, [("local_date", "DATE", lambda r: r["local_date"] or ""),
                          ("main_character", "MOSTLY", lambda r: r["main_character"] or "")]
                   + _RATE_COLS
                   + [("duration_minutes", "LENGTH",
                       lambda r: "%d min" % round(r["duration_minutes"]))],
                   "Sessions")
        else:
            print("  (unknown breakdown %r)" % what)
    print()


def cmd_games(args):
    conn = _open_db(args)
    filters = _filters_from(args, conn)
    rows = stats_mod.games(conn, normalize_code(args.code), filters, limit=args.limit)
    _table(rows, [
        ("start_local", "WHEN", lambda r: (r["start_local"] or "")[:16].replace("T", " ")),
        ("won", "", lambda r: "W" if r["won"] == 1 else ("L" if r["won"] == 0 else "-")),
        ("my_character", "YOU", lambda r: r["my_character"] or ""),
        ("opponent_character", "THEM", lambda r: r["opponent_character"] or ""),
        ("opponent", "OPPONENT", lambda r: "%s %s" % (r["opponent_name"] or "?",
                                                      r["opponent"] or "")),
        ("stage", "STAGE", lambda r: r["stage"] or ""),
        ("mode", "MODE", lambda r: r["mode"] or ""),
        ("duration_seconds", "LENGTH",
         lambda r: "%d:%02d" % (int((r["duration_seconds"] or 0) // 60),
                                int((r["duration_seconds"] or 0) % 60))),
    ], "Games for %s -- %s" % (normalize_code(args.code), filters.describe()))


def cmd_rankedday(args):
    """Show or change the free-ranked-day schedule.

    Nothing in a replay says whether a ranked day was on, so the schedule is
    arithmetic from one known day. If Slippi shifts the cycle, re-anchor here --
    no re-indexing needed, the dates are worked out at query time.
    """
    conn = _open_db(args)
    rd = index_mod.load_ranked_day(conn)
    changed = False
    for attr, value in (("anchor", args.anchor), ("period_days", args.period),
                        ("start_hour", args.start_hour),
                        ("length_hours", args.hours)):
        if value is not None:
            setattr(rd, attr, value)
            changed = True
    if changed:
        try:
            datetime.strptime(rd.anchor, "%Y-%m-%d")
        except ValueError:
            sys.exit("--anchor wants a date like 2026-08-19")
        index_mod.save_ranked_day(conn, rd)
        print("Saved.")

    print("Free ranked days: %s" % rd.describe())
    today = datetime.now().date()
    print("\n  Nearby ranked days")
    print("  " + "-" * 40)
    for day in rd.upcoming(today):
        mark = "  <- today" if rd.contains(today) and day == today else ""
        when = "past" if day < today else ("today" if day == today else "upcoming")
        print("  %s  %-9s  %s%s" % (day.isoformat(), day.strftime("%A"), when, mark))
    print("\n  Today %s a ranked day." % ("IS" if rd.contains(today) else "is NOT"))


def _print_checks(config, out_dir):
    """Print the publishing prerequisites, ticked or not."""
    rows = publish_mod.doctor(config, out_dir)
    print("Setup check")
    print("-" * 40)
    width = max(len(label) for _ok, label, _detail in rows)
    for ok, label, detail in rows:
        print("  %s %s  %s" % ("[ok]  " if ok else "[todo]",
                               label.ljust(width), detail))
    if not all(ok for ok, _l, _d in rows):
        missing = [label for ok, label, _d in rows if not ok]
        if "git identity" in missing:
            print()
            print(publish_mod.identity_help(out_dir))


def cmd_rating(args):
    """Show, add to, or import into the rating history.

    Readings you already have on paper are as real as the ones the API hands
    back, so they go in the same table with their source recorded.
    """
    conn = _open_db(args)
    code = normalize_code(args.code)
    stored = 0

    if args.csv:
        try:
            with open(args.csv, "r", encoding="utf-8-sig") as fh:
                rows = list(csv.reader(fh))
        except OSError as exc:
            conn.close()
            sys.exit("Cannot read %s (%s)" % (args.csv, exc))
        for line_no, row in enumerate(rows, 1):
            cells = [c.strip() for c in row if c.strip()]
            if not cells or cells[0].lower().startswith(("date", "#")):
                continue
            if len(cells) < 2:
                print("  ! line %d: need a date and a rating" % line_no)
                continue
            try:
                if ratings_mod.record(conn, code, float(cells[1]),
                                      when=cells[0], source="manual",
                                      note=cells[2] if len(cells) > 2 else None,
                                      force=args.force):
                    stored += 1
            except ValueError as exc:
                print("  ! line %d: %s" % (line_no, exc))

    for pair in args.add or []:
        when, _, value = pair.partition("=")
        if not value:
            conn.close()
            sys.exit("Write each reading as DATE=RATING, e.g. 2026-07-23=1533")
        try:
            if ratings_mod.record(conn, code, float(value), when=when,
                                  source="manual", force=args.force):
                stored += 1
        except ValueError as exc:
            conn.close()
            sys.exit(str(exc))

    if args.forget_all:
        removed = ratings_mod.forget(conn, code)
        print("Removed %d reading%s for %s."
              % (removed, "" if removed == 1 else "s", code))

    if stored:
        print("Stored %d reading%s for %s."
              % (stored, "" if stored == 1 else "s", code))

    rows = ratings_mod.timeline(conn, code, mode=args.mode)
    if not rows:
        print("No rating readings for %s yet. Add some with --add or --csv,\n"
              "or run `report %s` to start recording them automatically."
              % (code, code))
        conn.close()
        return

    _table(rows,
           [("taken_at", "WHEN", lambda r: r["taken_at"].replace("T", "  ")),
            ("rating", "RATING", lambda r: "%.1f" % r["rating"]),
            ("delta", "CHANGE",
             lambda r: "" if r["delta"] is None else "%+.1f" % r["delta"]),
            ("games", "GAMES", lambda r: str(r["games"] or "")),
            ("record", "W-L",
             lambda r: "%d-%d" % (r["wins"], r["losses"]) if r["games"] else ""),
            ("main_character", "MOSTLY",
             lambda r: "%s (%d)" % (r["main_character"], r["main_games"])
             if r["main_character"] else ""),
            ("source", "SOURCE", lambda r: r["source"])],
           "Rating history for %s" % code)
    conn.close()


def cmd_rank(args):
    """Look up the current ranked standing on slippi.gg."""
    conn = _open_db(args)
    code = normalize_code(args.code) if args.code else None
    if not code:
        top = stats_mod.list_codes(conn, limit=1)
        code = top[0]["code"] if top else None
    if not code:
        conn.close()
        sys.exit("Give a connect code, or index some replays first.")

    if args.cached:
        data, error = rank_mod.load_cached(conn, code), None
        if not data:
            conn.close()
            sys.exit("Nothing cached for %s yet — run `rank %s` to fetch it."
                     % (code, code))
    else:
        data, error = rank_mod.refresh(conn, code, timeout=args.timeout)
    conn.close()

    if error and not data:
        sys.exit("Could not get the rank: %s" % error)
    if error:
        print("Could not refresh (%s) — showing the last known rank." % error)

    print()
    print("  %s%s" % (code, "  %s" % data["display_name"]
                      if data.get("display_name") else ""))
    print("  %s" % data.get("tier_name"))
    if data.get("rating") is not None:
        print("  %.1f rating over %s rated sets"
              % (data["rating"], data.get("sets_played")))
    if data.get("wins") is not None:
        print("  %s-%s this season" % (data["wins"], data["losses"]))
    if data.get("global_placement"):
        print("  #%s globally today" % data["global_placement"])
    print("  as of %s" % data.get("fetched_at"))
    print()


def cmd_publish(args):
    """Rebuild the site and push it to GitHub Pages."""
    cfg_path = publish_mod.config_path(args.db)

    if args.setup is not None:
        existing = os.path.exists(cfg_path)

        # Re-running --setup to point at a repo is the common case, so update
        # the remote in place and keep whatever pages have been customised.
        # --force is only for throwing the whole config away and starting over.
        if existing and not args.force:
            config = publish_mod.load_config(cfg_path)
            if args.setup:
                config["remote"] = args.setup
                publish_mod.save_config(cfg_path, config)
                print("Remote set to %s" % args.setup)
            else:
                print("Keeping the existing %s (--force starts over)."
                      % os.path.basename(cfg_path))
        else:
            conn = _open_db(args)
            top = stats_mod.list_codes(conn, limit=1)
            conn.close()
            code = normalize_code(args.code) if args.code else (
                top[0]["code"] if top else None)
            if not code:
                sys.exit("Nothing indexed yet — run `index` first.")
            config = publish_mod.default_config(code)
            if args.setup:
                config["remote"] = args.setup
            publish_mod.save_config(cfg_path, config)
            print("Wrote %s" % cfg_path)

        out_dir = os.path.join(os.path.dirname(cfg_path),
                               config.get("output_dir", "public"))
        try:
            publish_mod.ensure_repo(out_dir, config.get("remote", ""),
                                    config.get("branch", "main"))
        except publish_mod.PublishError as exc:
            sys.exit(str(exc))
        print("Site folder: %s" % out_dir)
        print()
        _print_checks(config, out_dir)
        print()
        print("Still to do on GitHub's side:")
        print("  1. Create the repo (public, so Pages works on the free plan).")
        print("  2. Settings -> Pages -> Source: Deploy from a branch,")
        print("     branch %s, folder / (root)." % config.get("branch", "main"))
        print("  3. Run: python -m slippi_stats publish")
        return

    if args.check:
        try:
            config = publish_mod.load_config(cfg_path)
        except publish_mod.PublishError as exc:
            sys.exit(str(exc))
        out_dir = os.path.join(os.path.dirname(cfg_path),
                               config.get("output_dir", "public"))
        _print_checks(config, out_dir)
        try:
            found = publish_mod.load_challenges(os.path.dirname(cfg_path), config)
        except publish_mod.PublishError as exc:
            print()
            print("challenges.json has a problem: %s" % exc)
            return
        if found:
            print()
            print("Challenges: %s" % ", ".join(found))
        return

    try:
        config = publish_mod.load_config(cfg_path)
    except publish_mod.PublishError as exc:
        sys.exit(str(exc))

    if not args.no_index:
        root = None
        conn = index_mod.connect(args.db)
        root = index_mod.get_meta(conn, "root")
        tz_name = index_mod.get_meta(conn, "tz")
        conn.close()
        if root and os.path.isdir(root):
            try:
                tz = index_mod.resolve_tz(tz_name)
            except index_mod.UnknownTimezone:
                tz, tz_name = None, None
            print("Indexing %s" % root)
            result = index_mod.build_index(
                root, args.db, tz=tz, tz_name=tz_name,
                progress=None if args.quiet else index_mod.default_progress)
            print("  %d new, %d unchanged, %d failed"
                  % (result.parsed, result.skipped, result.failed))
        else:
            print("Skipping the re-index: %s"
                  % ("no replay folder recorded yet" if not root
                     else "can't reach %s" % root))

    def show_rank(code, data, error):
        if error and data:
            print("  rank: could not refresh (%s), using the cached one" % error)
        elif error:
            print("  rank: unavailable (%s)" % error)
        elif data:
            print("  rank: %s (%s)" % (data.get("tier_name"), code))

    conn = _open_db(args)
    out_dir = os.path.join(os.path.dirname(cfg_path), config.get("output_dir", "public"))
    retired = []
    try:
        written = publish_mod.build_site(conn, config, out_dir,
                                         fetch_rank=not args.no_rank,
                                         on_rank=show_rank,
                                         base_dir=os.path.dirname(cfg_path),
                                         retired=retired)
    except publish_mod.PublishError as exc:
        conn.close()
        sys.exit(str(exc))
    print("Built %d page%s in %s" % (len(written), "" if len(written) == 1 else "s",
                                     out_dir))
    for page in written:
        if page.get("kind") == "hitless":
            print("  %-22s %s attempts%s" % (page["file"], "{:,}".format(page["attempts"]),
                                             " (%s)" % page["profile"] if page.get("profile") else ""))
        else:
            print("  %-22s %s games" % (page["file"], "{:,}".format(page["games"])))
            if page.get("summary"):
                print("  %-22s %s" % ("", page["summary"]))
    if retired:
        print("Took down pages no longer in the menu: %s" % ", ".join(retired))
    for page in written:
        if page.get("kind") == "hitless" and page.get("note"):
            print()
            print("Heads up: %s: %s" % (page["file"], page["note"]))
    for page in written:
        if page.get("kind") == "hitless" and page.get("problem"):
            print()
            print("Heads up: %s: %s." % (page["file"], page["problem"]))
            print("Fix the \"data\" path for that page in publish.json -- it should be")
            print("the data folder inside hitless-recorder. The other pages published fine.")

    # A challenge page with no games yet is normal (not started, or a new
    # account); the heads-up is for a mistyped code on an ordinary page.
    empty = [p for p in written if p.get("kind") != "hitless" and not p["games"]
             and not p.get("challenge")]
    if empty:
        codes = stats_mod.list_codes(conn, limit=6)
        print()
        print("Heads up: %s came out empty — no games found for %s."
              % ("a page" if len(empty) == 1 else "%d pages" % len(empty),
                 ", ".join(sorted({p["code"] for p in empty}))))
        if codes:
            print("Connect codes that ARE in your replays:")
            for row in codes:
                print("  %-10s %s games  (%s)"
                      % (row["code"], row["games"], row["display_name"] or "?"))
            print("Fix the \"code\" in publish.json if one of those is you.")
        else:
            print("Nothing is indexed at all — check the replay folder with "
                  "`index \"path\\to\\Slippi\"`.")
    conn.close()

    try:
        subject = publish_mod.publish(args.db, config, out_dir,
                                      push=not args.no_push,
                                      message=args.message,
                                      force=args.force_push)
    except publish_mod.PublishError as exc:
        sys.exit(str(exc))

    if subject is None:
        print("Nothing changed since the last publish.")
        return
    print("Committed: %s" % subject)
    if args.no_push:
        print("Not pushed (--no-push).")
        return
    url = publish_mod.pages_url(config.get("remote", ""))
    print("Pushed. Live at %s" % (url or "your Pages URL")
          + (" (first deploy can take a minute)" if url else ""))


def cmd_challenge(args):
    """Where each challenge in challenges.json stands."""
    base = os.path.dirname(os.path.abspath(args.db))
    cfg_path = publish_mod.config_path(args.db)
    config = publish_mod.load_config(cfg_path) if os.path.exists(cfg_path) else {}
    try:
        challenges = publish_mod.load_challenges(base, config)
    except publish_mod.PublishError as exc:
        sys.exit(str(exc))
    if not challenges:
        print("No challenges yet. Add one to %s." % challenge_mod.FILE_NAME)
        return
    conn = _open_db(args)
    for cid, ch in challenges.items():
        prog = None if challenge_mod.is_hitless(ch) else challenge_mod.progress(conn, ch)
        print("%-16s %s" % (cid, challenge_mod.describe(ch, prog)))
        if ch.get("rules"):
            print("%-16s rules: %s" % ("", ch["rules"]))
    conn.close()


def cmd_report(args):
    conn = _open_db(args)
    filters = _filters_from(args, conn)
    code = normalize_code(args.code)
    out = args.output or ("slippi-%s.html" % code.replace("#", "-"))
    if args.no_rank:
        rank_data = rank_mod.load_cached(conn, code)
    else:
        rank_data, rank_error = rank_mod.refresh(conn, code)
        if rank_error:
            print("Rank unavailable (%s)%s"
                  % (rank_error, " — using the cached one" if rank_data else ""))
    path = report_mod.write_report(conn, code, filters, out,
                                   min_games=args.min_games,
                                   short_under=args.short_under,
                                   long_over=args.long_over,
                                   sort=args.sort,
                                   goal_rank=args.goal,
                                   rank_data=rank_data,
                                   decoration={"where": args.decor})
    print("Wrote %s" % os.path.abspath(path))
    if args.open:
        webbrowser.open("file://" + os.path.abspath(path))


def cmd_overlay(args):
    """Serve the OBS browser-source overlays until interrupted."""
    conn = _open_db(args)
    code = normalize_code(args.code) if args.code else None
    if not code:
        top = stats_mod.list_codes(conn, limit=1)
        code = top[0]["code"] if top else None
    if args.challenge and code:
        # Follow the live challenge onto whatever account it is played on.
        base = os.path.dirname(os.path.abspath(args.db))
        cfg_path = publish_mod.config_path(args.db)
        config = publish_mod.load_config(cfg_path) if os.path.exists(cfg_path) else {}
        try:
            followed = challenge_mod.live_code(
                conn, publish_mod.load_challenges(base, config), code)
        except publish_mod.PublishError as exc:
            print("  challenges.json: %s -- showing %s" % (exc, code))
            followed = None
        if followed and followed != code:
            print("  Following the current challenge: %s instead of %s" % (followed, code))
            code = followed
    root = args.root or index_mod.get_meta(conn, "root")
    conn.close()
    if not code:
        sys.exit("Give a connect code, or index some replays first.")

    filters = _filters_from(args)
    feed = overlay_mod.Feed(
        args.db, code, filters, root=root, window=args.window,
        scan_seconds=args.scan, poll_seconds=args.poll, offline=args.offline)

    try:
        httpd = overlay_mod.serve(feed, port=args.port)
    except OSError as exc:
        feed.stop()
        sys.exit("Could not start the overlay server on port %d: %s\n"
                 "Something else may be using that port — try --port %d."
                 % (args.port, exc, args.port + 1))

    url = "http://127.0.0.1:%d/" % args.port
    print()
    print("  Overlays for %s are live." % code)
    print("  In OBS add a Browser source pointing at one of these:")
    for name in ("rank", "session", "delta", "bar"):
        print("    %s%s" % (url, name))
    print()
    print("  %s lists them all with sizing options." % url)
    print("  Leave this window open while you stream. Ctrl+C to stop.")
    print()
    if args.open:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("Overlays stopped.")
    finally:
        httpd.shutdown()
        feed.stop()


# --- entry point --------------------------------------------------------

def build_parser():
    p = argparse.ArgumentParser(
        prog="slippi-stats",
        description="Search and summarise a folder of Slippi .slp replays.")
    p.add_argument("--db", default=DEFAULT_DB,
                   help="index database (default: %s)" % DEFAULT_DB)
    sub = p.add_subparsers(dest="command", required=True)

    q = sub.add_parser("index", help="scan a replay folder into the database")
    q.add_argument("root", nargs="?", help="replay folder (remembered after the first run)")
    q.add_argument("--tz", help="timezone for dates, e.g. America/New_York. "
                                "Use 'local' for this machine's clock (the default, "
                                "and the right answer if you play on this machine)")
    q.add_argument("--workers", type=int, default=8)
    q.add_argument("--force", action="store_true", help="re-parse files already indexed")
    q.add_argument("--new-root", action="store_true",
                   help="point this database at a different replay folder, "
                        "discarding what it already holds")
    q.add_argument("--no-prune", action="store_true",
                   help="keep rows for replays that have been deleted")
    q.add_argument("--quiet", action="store_true")
    q.set_defaults(func=cmd_index)

    q = sub.add_parser("info", help="what is in the index")
    q.add_argument("--errors", action="store_true", help="list files that failed to parse")
    q.set_defaults(func=cmd_info)

    q = sub.add_parser("who", help="list connect codes seen in the replays")
    q.add_argument("search", nargs="?", help="substring of a code or display name")
    q.add_argument("--limit", type=int, default=40)
    q.set_defaults(func=cmd_who)

    q = sub.add_parser("stats", help="win rates for a connect code")
    q.add_argument("code")
    q.add_argument("--by", action="append",
                   choices=["character", "opponent-character", "stage", "weekday",
                            "hour", "week", "month", "date", "opponent", "matchup",
                            "session",
                            "ranked-day", "ranked-days", "session-length",
                            "session-time", "length"],
                   help="which breakdowns to print (repeatable)")
    q.add_argument("--min-games", type=int, default=1,
                   help="hide rows with fewer games than this")
    q.add_argument("--limit", type=int, default=25)
    _add_length_args(q)
    _add_filter_args(q)
    q.set_defaults(func=cmd_stats)

    q = sub.add_parser("games", help="list individual games")
    q.add_argument("code")
    q.add_argument("--limit", "-n", type=int, default=40)
    _add_filter_args(q)
    q.set_defaults(func=cmd_games)

    q = sub.add_parser("rankedday", help="show or set the free-ranked-day schedule")
    q.add_argument("--anchor", metavar="YYYY-MM-DD",
                   help="a date you know was a ranked day")
    q.add_argument("--period", type=int, metavar="DAYS",
                   help="how often ranked days come around (default 4)")
    q.add_argument("--start-hour", type=int, metavar="0-23",
                   help="hour the window opens, local time (default 4)")
    q.add_argument("--hours", type=int, help="how long the window lasts (default 24)")
    q.set_defaults(func=cmd_rankedday)

    q = sub.add_parser("rank", help="current ranked standing from slippi.gg")
    q.add_argument("code", nargs="?", help="connect code (default: your most played)")
    q.add_argument("--cached", action="store_true",
                   help="show the last fetched rank without going online")
    q.add_argument("--timeout", type=float, default=10.0)
    q.set_defaults(func=cmd_rank)

    q = sub.add_parser("rating", help="the rating history behind the rank chart")
    q.add_argument("code")
    q.add_argument("--add", action="append", metavar="DATE=RATING",
                   help="add one reading, e.g. --add 2026-07-23=1533 "
                        "(repeatable)")
    q.add_argument("--csv", metavar="FILE",
                   help="import readings from a date,rating[,note] file")
    q.add_argument("--mode", help="only count games in this mode when working "
                                  "out what was played between readings")
    q.add_argument("--force", action="store_true",
                   help="store a reading even if it repeats the last one")
    q.add_argument("--forget-all", action="store_true",
                   help="delete every reading for this code and start over")
    q.set_defaults(func=cmd_rating)

    q = sub.add_parser("publish", help="build the site and push it to GitHub Pages")
    q.add_argument("--setup", nargs="?", const="", metavar="GIT_REMOTE_URL",
                   help="create publish.json and the site folder, then stop")
    q.add_argument("--code", help="whose stats to publish (default: the most "
                                  "played code in the index)")
    q.add_argument("--message", "-m", help="commit message")
    q.add_argument("--no-index", action="store_true",
                   help="skip the re-index and publish what is already indexed")
    q.add_argument("--no-push", action="store_true",
                   help="commit locally but do not push")
    q.add_argument("--no-rank", action="store_true",
                   help="skip the slippi.gg rank lookup")
    q.add_argument("--force-push", dest="force_push", action="store_true",
                   help="overwrite the repo with what is on this machine")
    q.add_argument("--check", action="store_true",
                   help="report what is still needed to publish, and stop")
    q.add_argument("--force", action="store_true",
                   help="with --setup, throw away publish.json and start over")
    q.add_argument("--quiet", action="store_true")
    q.set_defaults(func=cmd_publish)

    q = sub.add_parser("challenge", help="where each challenge in challenges.json stands")
    q.set_defaults(func=cmd_challenge)

    q = sub.add_parser("report", help="write an HTML dashboard")
    q.add_argument("code")
    q.add_argument("--output", "-o")
    q.add_argument("--min-games", type=int, default=1)
    q.add_argument("--open", action="store_true", help="open it in a browser when done")
    q.add_argument("--no-rank", action="store_true",
                   help="skip the slippi.gg rank lookup")
    q.add_argument("--decor", choices=["top", "stats", "off"], default="off",
                   help="add the decorative witch-hat panel, beside the stat "
                        "tiles or under them")
    q.add_argument("--sort", choices=list(report_mod.SORTS), default="rate",
                   help="order the character and stage bars: by win rate "
                        "(default), alphabetically, or by games played")
    # Named to match the publish.json key, with the shorter form kept working.
    q.add_argument("--goal-rank", "--goal", dest="goal", metavar="RANK",
                   help="mark a target rank on the rating chart, e.g. "
                        "--goal-rank \"Platinum 1\". Same as \"goal_rank\" "
                        "in publish.json")
    _add_length_args(q)
    _add_filter_args(q)
    q.set_defaults(func=cmd_report)

    q = sub.add_parser("overlay", help="serve live stream overlays for OBS")
    q.add_argument("code", nargs="?",
                   help="connect code (default: your most played)")
    q.add_argument("--port", type=int, default=8777)
    q.add_argument("--root", help="replay folder to watch (default: the one "
                                  "the index remembers)")
    q.add_argument("--window", choices=list(overlay_mod.WINDOWS),
                   default="today",
                   help="what the session numbers cover: today's games "
                        "(default), the current unbroken session, or "
                        "everything since the overlay started")
    q.add_argument("--scan", type=float, default=5.0, metavar="SECONDS",
                   help="how often to look for new replays (default: 5)")
    q.add_argument("--poll", type=float, default=90.0, metavar="SECONDS",
                   help="how often to ask slippi.gg for the rating when "
                        "nothing is happening (default: 90). A finished game "
                        "triggers a lookup regardless")
    q.add_argument("--offline", action="store_true",
                   help="never contact slippi.gg; show the last known rank")
    q.add_argument("--open", action="store_true",
                   help="open the overlay list in a browser")
    q.add_argument("--challenge", action="store_true",
                   help="show the account the current challenge for CODE's site is "
                        "played on (from challenges.json), if it is a different one")
    _add_filter_args(q)
    q.set_defaults(func=cmd_overlay)

    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        args.func(args)
    except KeyboardInterrupt:
        sys.exit(130)
    except BrokenPipeError:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
