"""Tests: run with `python -m unittest discover -s tests` from the project root.

The parser tests build a .slp byte-for-byte in memory, so they pin the exact
field offsets without needing a replay on disk. A second set runs over real
replays if you point SLIPPI_TEST_ROOT at your Slippi folder.
"""

import contextlib
import shutil
import io
import os
import re
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from slippi_stats import (  # noqa: E402
    ids, index, overlay, ratings, stats, ubjson)
from slippi_stats.parser import (  # noqa: E402
    Game, normalize_code, parse_file, SlpParseError)

GAME_START_SIZE = 760
GAME_END_SIZE = 6
POST_FRAME_SIZE = 84


def _sjis(text, width):
    raw = text.replace("#", "＃").encode("shift_jis")
    return raw + b"\x00" * (width - len(raw))


def build_slp(stage=31, chars=(9, 2), codes=("AAAA#111", "BBBB#222"),
              names=("alpha", "beta"), match_id="mode.ranked-2026-01-01T00:00:00Z-0",
              placements=(0, 1), end_method=2, lras=-1, last_frame=3600,
              version=(3, 19, 1), game_number=1, truncate_raw_len=False):
    """Assemble a minimal but structurally faithful .slp file."""
    payload_sizes = [(0x36, GAME_START_SIZE), (0x37, 66), (0x38, POST_FRAME_SIZE),
                     (0x39, GAME_END_SIZE), (0x3A, 12), (0x3C, 8)]
    ev = bytearray([0x35, 1 + 3 * len(payload_sizes)])
    for cmd, size in payload_sizes:
        ev += bytes([cmd]) + struct.pack(">H", size)

    gs = bytearray(GAME_START_SIZE)
    gs[0:3] = bytes(version)
    struct.pack_into(">H", gs, 0x13 - 1, stage)
    for i in range(4):
        base = 0x65 - 1 + i * 0x24
        if i < len(chars):
            gs[base] = chars[i]
            gs[base + 1] = 0          # human
            gs[base + 2] = 4          # stocks
        else:
            gs[base] = 21
            gs[base + 1] = 3          # empty slot
    for i, name in enumerate(names):
        off = 0x1A5 - 1 + i * 31
        gs[off:off + 31] = _sjis(name, 31)
    for i, code in enumerate(codes):
        off = 0x221 - 1 + i * 10
        gs[off:off + 10] = _sjis(code, 10)
    mid = match_id.encode("ascii")
    gs[0x2BE - 1:0x2BE - 1 + len(mid)] = mid
    struct.pack_into(">I", gs, 0x2F1 - 1, game_number)

    ge = bytearray(GAME_END_SIZE)
    ge[0] = end_method
    ge[1] = lras & 0xFF
    for i in range(4):
        ge[2 + i] = (placements[i] if i < len(placements) else -1) & 0xFF

    bookend = bytes([0x3C]) + struct.pack(">ii", last_frame, last_frame)

    raw = bytes(ev) + bytes([0x36]) + bytes(gs) + bookend + bytes([0x39]) + bytes(ge)

    players = {}
    for i, code in enumerate(codes):
        players[str(i)] = {
            "names": {"netplay": names[i], "code": code},
            "characters": {"1": last_frame},
        }
    meta = {"startAt": "2026-01-01T05:30:00Z", "lastFrame": last_frame,
            "players": players, "playedOn": "dolphin"}

    body = b"{U\x03raw[$U#l" + struct.pack(">i", 0 if truncate_raw_len else len(raw))
    return body + raw + b"U\x08metadata" + _ubjson_dump(meta) + b"}"


def _ubjson_dump(value):
    if isinstance(value, dict):
        out = b"{"
        for k, v in value.items():
            kb = k.encode("utf-8")
            out += b"U" + bytes([len(kb)]) + kb + _ubjson_dump(v)
        return out + b"}"
    if isinstance(value, str):
        sb = value.encode("utf-8")
        return b"SU" + bytes([len(sb)]) + sb
    if isinstance(value, bool):
        return b"T" if value else b"F"
    if isinstance(value, int):
        return b"l" + struct.pack(">i", value)
    raise TypeError(type(value))


@contextlib.contextmanager
def _quiet():
    """Swallow CLI chatter so test output stays readable.

    Redirects at the file-descriptor level as well as in Python: git runs as a
    subprocess with inherited handles, so redirect_stdout alone would not catch
    it.
    """
    buf = io.StringIO()
    saved = [os.dup(1), os.dup(2)]
    devnull = os.open(os.devnull, os.O_WRONLY)
    try:
        os.dup2(devnull, 1)
        os.dup2(devnull, 2)
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            yield buf
    finally:
        os.dup2(saved[0], 1)
        os.dup2(saved[1], 2)
        for fd in saved + [devnull]:
            os.close(fd)


class TempSlp:
    def __init__(self, **kwargs):
        self.kwargs = kwargs

    def __enter__(self):
        fd, self.path = tempfile.mkstemp(suffix=".slp")
        with os.fdopen(fd, "wb") as fh:
            fh.write(build_slp(**self.kwargs))
        return self.path

    def __exit__(self, *exc):
        os.unlink(self.path)


class TestUbjson(unittest.TestCase):
    def test_roundtrip_nested(self):
        payload = {"a": "x", "n": 7, "deep": {"k": "v"}}
        self.assertEqual(ubjson.loads(_ubjson_dump(payload)), payload)

    def test_optimised_byte_array(self):
        buf = b"[$U#U\x03\x01\x02\x03"
        self.assertEqual(ubjson.loads(buf), [1, 2, 3])


class TestCodes(unittest.TestCase):
    def test_normalisation(self):
        for raw in ("crow#423", " CROW#423 ", "CROW423", "crow423"):
            self.assertEqual(normalize_code(raw), "CROW#423")
        self.assertIsNone(normalize_code(""))
        self.assertIsNone(normalize_code(None))

    def test_fullwidth_hash_from_shift_jis(self):
        # Slippi stores '#' as the fullwidth form; NFKC has to fold it back.
        self.assertEqual(normalize_code("CROW＃423"), "CROW#423")


class TestParser(unittest.TestCase):
    def test_reads_every_header_field(self):
        with TempSlp() as path:
            g = parse_file(path)
        self.assertIsNone(g.parse_error)
        self.assertEqual(g.slippi_version, (3, 19, 1))
        self.assertEqual(g.stage_id, 31)
        self.assertEqual(g.stage, "Battlefield")
        self.assertEqual(g.mode, "ranked")
        self.assertTrue(g.is_ranked)
        self.assertEqual(g.game_number, 1)
        self.assertEqual([p.character for p in g.humans], ["Marth", "Fox"])
        self.assertEqual([p.connect_code for p in g.humans], ["AAAA#111", "BBBB#222"])
        self.assertEqual([p.display_name for p in g.humans], ["alpha", "beta"])
        self.assertEqual(len(g.humans), 2)
        self.assertEqual(g.last_frame, 3600)
        self.assertEqual(g.end_method, 2)

    def test_winner_and_result(self):
        with TempSlp(placements=(0, 1)) as path:
            g = parse_file(path)
        self.assertEqual(g.winner_port, 0)
        self.assertTrue(g.has_result)
        with TempSlp(placements=(1, 0)) as path:
            g = parse_file(path)
        self.assertEqual(g.winner_port, 1)

    def test_quit_out_loses_even_when_placements_disagree(self):
        # A first-frame LRAS still writes placements 0 and 1; the quitter is
        # nonetheless the loser.
        with TempSlp(end_method=7, lras=0, placements=(0, 1)) as path:
            g = parse_file(path)
        self.assertEqual(g.winner_port, 1)

    def test_short_games_have_no_result(self):
        with TempSlp(last_frame=30) as path:
            g = parse_file(path)
        self.assertEqual(g.winner_port, 0)
        self.assertFalse(g.has_result)

    def test_duration_accounts_for_the_countdown(self):
        with TempSlp(last_frame=3600) as path:
            g = parse_file(path)
        self.assertEqual(g.duration_frames, 3724)
        self.assertAlmostEqual(g.duration_seconds, 3724 / 60.0, places=5)

    def test_modes(self):
        for mid, expected in [("mode.ranked-x-0", "ranked"),
                              ("mode.unranked-x-0", "unranked"),
                              ("mode.direct-x-0", "direct")]:
            with TempSlp(match_id=mid) as path:
                self.assertEqual(parse_file(path).mode, expected)

    def test_missing_match_id_falls_back_to_netplay_or_local(self):
        with TempSlp(match_id="") as path:
            self.assertEqual(parse_file(path).mode, "netplay")
        with TempSlp(match_id="", codes=("", "")) as path:
            self.assertEqual(parse_file(path).mode, "local")

    def test_recovers_when_raw_length_was_never_written(self):
        with TempSlp(truncate_raw_len=True) as path:
            g = parse_file(path)
        self.assertIsNone(g.parse_error)
        self.assertEqual(g.stage, "Battlefield")
        self.assertEqual(g.winner_port, 0)

    def test_garbage_is_reported_not_raised(self):
        fd, path = tempfile.mkstemp(suffix=".slp")
        with os.fdopen(fd, "wb") as fh:
            fh.write(b"this is not a replay" * 10)
        try:
            g = parse_file(path)
        finally:
            os.unlink(path)
        self.assertIsNotNone(g.parse_error)
        self.assertFalse(g.has_result)


class TestStats(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.db = os.path.join(self.dir, "t.db")
        specs = [
            # (stage, my char, their char, my placement)
            (31, 9, 2, 0), (31, 9, 2, 1), (2, 9, 20, 0),
            (2, 15, 2, 1), (3, 15, 2, 1),
        ]
        for i, (stage, mine, theirs, place) in enumerate(specs):
            path = os.path.join(self.dir, "Game_%02d.slp" % i)
            with open(path, "wb") as fh:
                fh.write(build_slp(
                    stage=stage, chars=(mine, theirs),
                    codes=("CROW#423", "OPP#%d" % (i % 2)),
                    names=("me", "them"),
                    placements=(place, 1 - place)))
        index.build_index(self.dir, self.db, prune=True)
        self.conn = index.connect(self.db)

    def tearDown(self):
        self.conn.close()

    def test_overview(self):
        ov = stats.overview(self.conn, "crow423", stats.Filters())
        self.assertEqual(ov["games"], 5)
        self.assertEqual((ov["wins"], ov["losses"]), (2, 3))
        self.assertAlmostEqual(ov["win_rate"], 0.4)

    def test_by_character(self):
        rows = {r["character"]: r for r in
                stats.by_character(self.conn, "CROW#423", stats.Filters())}
        self.assertEqual(rows["Marth"]["games"], 3)
        self.assertEqual(rows["Marth"]["wins"], 2)
        self.assertEqual(rows["Jigglypuff"]["wins"], 0)

    def test_by_stage(self):
        rows = {r["stage"]: r for r in
                stats.by_stage(self.conn, "CROW#423", stats.Filters())}
        self.assertEqual(rows["Battlefield"]["games"], 2)
        self.assertAlmostEqual(rows["Battlefield"]["win_rate"], 0.5)

    def test_opponent_character_filter(self):
        f = stats.Filters(opponent_character="Falco")
        self.assertEqual(stats.overview(self.conn, "CROW#423", f)["games"], 1)

    def test_reindex_is_incremental(self):
        again = index.build_index(self.dir, self.db)
        self.assertEqual(again.skipped, 5)
        self.assertEqual(again.parsed, 0)

    def test_paths_are_stored_relative(self):
        row = self.conn.execute("SELECT path FROM games LIMIT 1").fetchone()
        self.assertFalse(os.path.isabs(row["path"]))

    def test_report_renders(self):
        from slippi_stats import report
        html = report.render(self.conn, "CROW#423", stats.Filters())
        self.assertIn("CROW#423", html)
        self.assertIn("<svg", html)
        self.assertIn("Battlefield", html)

    def test_the_cards_read_in_the_order_alice_asked_for(self):
        """Character, then matchup, then stage; sessions before the calendar."""
        from slippi_stats import report
        html = report.render(self.conn, "CROW#423", stats.Filters())
        order = [
            "Character Win Rate",
            "VS Character Win Rate",
            "Win rate by stage",
            "Win rate over the length of a session",
            "Win rate as a session goes on",
            "Win rate by day of week",
            "Win rate by match length",
            "Weekly Win Rate",
        ]
        found = [html.index(title) for title in order]
        self.assertEqual(found, sorted(found),
                         "cards are out of order: %s" % order)

    def test_pick_counts_are_charted_before_the_win_rates(self):
        from slippi_stats import report
        html = report.render(self.conn, "CROW#423", stats.Filters())
        self.assertIn("Pick Rate", html)
        self.assertLess(html.index("Pick Rate"),
                        html.index("Character Win Rate"))

    def test_usage_bars_are_ordered_by_count_not_win_rate(self):
        from slippi_stats import report
        # The high win rate has the small sample, so a count sort must not
        # simply agree with a rate sort.
        rows = [{"character": "Marth", "games": 3, "win_rate": 0.67},
                {"character": "Fox", "games": 9, "win_rate": 0.1}]
        self.assertEqual(
            [r["character"] for r in report._sorted(rows, "character", "games")],
            ["Fox", "Marth"])
        self.assertEqual(
            [r["character"] for r in report._sorted(rows, "character", "rate")],
            ["Marth", "Fox"])
        html = report.render(self.conn, "CROW#423", stats.Filters())
        order = self._bar_order(html, "Pick Rate")
        self.assertEqual(order, ["Marth", "Jigglypuff"])

    def test_usage_follows_an_alphabetical_sort(self):
        from slippi_stats import report
        html = report.render(self.conn, "CROW#423", stats.Filters(), sort="name")
        self.assertEqual(self._bar_order(html, "Pick Rate"),
                         ["Jigglypuff", "Marth"])

    def test_a_tiny_share_is_not_rounded_away_to_zero(self):
        from slippi_stats import charts
        # 3 games out of 7,440 is 0.04% -- real, and "0.0%" would deny it.
        self.assertEqual(charts.share_text(3, 7440), "<0.1%")
        self.assertEqual(charts.share_text(0, 7440), "0.0%")
        self.assertEqual(charts.share_text(46, 842), "5.5%")
        self.assertEqual(charts.share_text(5, 0), "--")

    def test_usage_shares_add_up(self):
        from slippi_stats import report
        html = report.render(self.conn, "CROW#423", stats.Filters())
        start = html.index("Pick Rate")
        card = html[start:html.index("</section>", start)]
        # 3 of 5 and 2 of 5.
        self.assertIn("60.0%", card)
        self.assertIn("40.0%", card)

    def _bar_order(self, html, heading):
        """The character labels of one card's chart, top to bottom."""
        import re
        start = html.index(heading)
        end = html.index("</section>", start)
        card = html[start:end]
        chart = card[:card.index("<details")]
        return re.findall(r'class="cat"[^>]*>([^<]+)</text>', chart)

    def test_bars_are_ranked_by_win_rate_by_default(self):
        from slippi_stats import report
        html = report.render(self.conn, "CROW#423", stats.Filters())
        order = self._bar_order(html, "Character Win Rate")
        # Marth 2-1, Jigglypuff 0-2.
        self.assertEqual(order, ["Marth", "Jigglypuff"])

    def test_alphabetical_is_available_for_looking_a_character_up(self):
        from slippi_stats import report
        html = report.render(self.conn, "CROW#423", stats.Filters(), sort="name")
        self.assertEqual(self._bar_order(html, "Character Win Rate"),
                         ["Jigglypuff", "Marth"])

    def test_games_sort_keeps_the_biggest_sample_first(self):
        from slippi_stats import report
        html = report.render(self.conn, "CROW#423", stats.Filters(), sort="games")
        self.assertEqual(self._bar_order(html, "Character Win Rate"),
                         ["Marth", "Jigglypuff"])

    def test_a_bad_sort_says_so_instead_of_rendering_something_odd(self):
        from slippi_stats import report
        with self.assertRaises(ValueError) as caught:
            report.render(self.conn, "CROW#423", stats.Filters(), sort="sideways")
        self.assertIn("sideways", str(caught.exception))

    def test_a_tie_on_rate_puts_the_bigger_sample_first(self):
        from slippi_stats import report
        rows = [{"character": "Zelda", "win_rate": 0.5, "games": 2},
                {"character": "Fox", "win_rate": 0.5, "games": 200},
                {"character": "Ness", "win_rate": 0.9, "games": 10}]
        self.assertEqual([r["character"] for r in report._sorted(rows, "character", "rate")],
                         ["Ness", "Fox", "Zelda"])

    def test_side_by_side_cards_end_level(self):
        from slippi_stats import report
        html = report.render(self.conn, "CROW#423", stats.Filters())
        rule = html[html.index(".cols {"):]
        rule = rule[:rule.index("}")]
        self.assertIn("align-items: stretch", rule)

    def test_icons_ride_along_with_the_names_in_the_report(self):
        from slippi_stats import report
        html = report.render(self.conn, "CROW#423", stats.Filters())
        self.assertIn('<svg class="sprite"', html)
        self.assertIn('href="#ic-marth"', html)
        self.assertIn("Marth", html)      # the name stays

    def test_each_icon_is_embedded_once_however_many_charts_use_it(self):
        from slippi_stats import report
        html = report.render(self.conn, "CROW#423", stats.Filters())
        drawn = set(re.findall(r'href="#ic-([a-z0-9-]+)"', html))
        # However many charts draw them, each icon is embedded exactly once.
        self.assertEqual(html.count("data:image/png;base64,"), len(drawn))
        # ...and Marth really is drawn from more than one chart.
        self.assertGreater(html.count('href="#ic-marth"'), 1)

    def test_mostly_played_carries_its_game_count(self):
        rows = stats.sessions(self.conn, "CROW#423", stats.Filters())
        self.assertTrue(rows)
        session = rows[0]
        # Three Marth games and two Jigglypuff in the one sitting.
        self.assertEqual(session["main_character"], "Marth")
        self.assertEqual(session["main_character_games"], 3)
        self.assertEqual(session["games"], 5)

    def test_the_tables_carry_icons_too(self):
        from slippi_stats import report
        html = report.render(self.conn, "CROW#423", stats.Filters())
        # The matchups table needs 3 games in one pairing, which this fixture
        # does not have -- TestRankedDayQueries covers that one.
        for heading in ("Recent sessions", "Last 40 games"):
            start = html.index(heading)
            card = html[start:html.index("</section>", start)]
            self.assertIn('class="who"', card, "no icon cells under %s" % heading)
            self.assertIn("#ic-marth", card, "Marth has no icon under %s" % heading)

    def test_mostly_played_shows_the_count_on_the_page(self):
        from slippi_stats import report
        html = report.render(self.conn, "CROW#423", stats.Filters())
        start = html.index("Recent sessions")
        card = html[start:html.index("</section>", start)]
        self.assertIn('<span class="n">(3)</span>', card)

    def test_a_cell_that_is_not_markup_is_still_escaped(self):
        """Display names come out of replay files -- they are not trusted."""
        from slippi_stats import charts
        rows = [{"who": '<script>alert(1)</script>', "games": 1}]
        html = charts.table(rows, [("who", "Who", False, None)])
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_an_icon_cell_survives_a_hostile_name(self):
        from slippi_stats import charts
        cell = charts.icon_name('<script>alert(1)</script>')
        self.assertNotIn("<script>", cell)
        html = charts.table([{"who": cell}], [("who", "Who", False, None)])
        self.assertNotIn("<script>", html)

    def test_the_page_stays_self_contained(self):
        from slippi_stats import report
        import re
        html = report.render(self.conn, "CROW#423", stats.Filters())
        remote = [u for u in re.findall(r'(?:src|href)="(https?://[^"]+)"', html)
                  if not u.startswith("https://slippi.gg/")]
        self.assertEqual(remote, [], "page reaches out to %s" % remote)

    def test_a_card_with_no_hint_leaves_no_empty_line(self):
        from slippi_stats import report
        html = report.render(self.conn, "CROW#423", stats.Filters())
        self.assertNotIn('<p class="hint"></p>', html)
        start = html.index("Pick Rate")
        self.assertNotIn('class="hint"',
                         html[start:html.index("</section>", start)])

    def test_average_game_length_is_not_a_tile(self):
        from slippi_stats import report
        html = report.render(self.conn, "CROW#423", stats.Filters())
        self.assertNotIn("Avg game", html)


class TestRankedDaySchedule(unittest.TestCase):
    def setUp(self):
        self.rd = stats.RankedDay(anchor="2026-08-19", period_days=4,
                                  start_hour=4, length_hours=24)

    def test_anchor_and_cycle(self):
        import datetime as dt
        self.assertTrue(self.rd.contains(dt.date(2026, 8, 19)))
        self.assertTrue(self.rd.contains(dt.date(2026, 8, 23)))
        self.assertTrue(self.rd.contains(dt.date(2026, 8, 15)))   # backwards too
        for offset in (1, 2, 3):
            self.assertFalse(self.rd.contains(dt.date(2026, 8, 19 + offset)))

    def test_upcoming_is_ordered_and_on_cycle(self):
        import datetime as dt
        days = self.rd.upcoming(dt.date(2026, 8, 20), before=1, after=1)
        self.assertEqual(days, [dt.date(2026, 8, 15), dt.date(2026, 8, 19),
                                dt.date(2026, 8, 23)])

    def test_length_days_rounds_up(self):
        self.assertEqual(stats.RankedDay(length_hours=24).length_days, 1)
        self.assertEqual(stats.RankedDay(length_hours=48).length_days, 2)
        self.assertEqual(stats.RankedDay(length_hours=30).length_days, 2)


class TestRankedDayQueries(unittest.TestCase):
    """The 4 AM boundary is the part worth pinning down with real rows."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.db = os.path.join(self.dir, "t.db")
        # (start time UTC in the metadata, my placement)
        # The index localises with tz=UTC here so the wall clock is predictable.
        self.games = [
            ("2026-08-19T12:00:00Z", 0),   # ranked day, midday    -> win
            ("2026-08-19T23:00:00Z", 0),   # ranked day, late      -> win
            ("2026-08-20T02:00:00Z", 0),   # 2 AM: still the 19th  -> win
            ("2026-08-20T05:00:00Z", 1),   # 5 AM: now the 20th    -> loss
            ("2026-08-21T12:00:00Z", 1),   # off day               -> loss
            ("2026-08-23T12:00:00Z", 1),   # next ranked day       -> loss
        ]
        for i, (start, place) in enumerate(self.games):
            path = os.path.join(self.dir, "Game_%02d.slp" % i)
            data = build_slp(codes=("CROW#423", "OPP#1"), names=("me", "them"),
                             placements=(place, 1 - place))
            data = data.replace(b"2026-01-01T05:30:00Z", start.encode())
            with open(path, "wb") as fh:
                fh.write(data)
        from datetime import timezone
        index.build_index(self.dir, self.db, tz=timezone.utc)
        self.conn = index.connect(self.db)
        self.rd = stats.RankedDay(anchor="2026-08-19", period_days=4,
                                  start_hour=4, length_hours=24)

    def tearDown(self):
        self.conn.close()

    def _filters(self, ranked_day=None):
        return stats.Filters(ranked_day=ranked_day, ranked_day_config=self.rd)

    def test_late_night_games_belong_to_the_day_you_started(self):
        ov = stats.overview(self.conn, "CROW#423", self._filters(True))
        self.assertEqual(ov["games"], 4)      # three on the 19th + one on the 23rd
        self.assertEqual((ov["wins"], ov["losses"]), (3, 1))

    def test_off_days_are_the_complement(self):
        ov = stats.overview(self.conn, "CROW#423", self._filters(False))
        self.assertEqual(ov["games"], 2)
        self.assertEqual(ov["wins"], 0)

    def test_unfiltered_still_counts_everything(self):
        self.assertEqual(stats.overview(self.conn, "CROW#423",
                                        self._filters())["games"], 6)

    def test_by_ranked_day_splits_in_two(self):
        rows = {r["window"]: r for r in
                stats.by_ranked_day(self.conn, "CROW#423", self._filters())}
        self.assertEqual(rows["Ranked day"]["games"], 4)
        self.assertEqual(rows["Other days"]["games"], 2)

    def test_ranked_days_listing(self):
        rows = stats.ranked_days(self.conn, "CROW#423", self._filters())
        self.assertEqual([r["ranked_date"] for r in rows],
                         ["2026-08-23", "2026-08-19"])
        self.assertEqual(rows[1]["games"], 3)
        self.assertEqual(rows[1]["weekday_name"], "Wednesday")

    def test_config_round_trips_through_the_database(self):
        index.save_ranked_day(self.conn, stats.RankedDay(
            anchor="2026-01-02", period_days=7, start_hour=6, length_hours=48))
        again = index.load_ranked_day(self.conn)
        self.assertEqual(again.anchor, "2026-01-02")
        self.assertEqual((again.period_days, again.start_hour, again.length_hours),
                         (7, 6, 48))

    def test_default_config_when_nothing_saved(self):
        self.assertEqual(index.load_ranked_day(self.conn).period_days, 4)

    def test_the_matchups_table_carries_icons(self):
        """This fixture's six games are all one pairing, so the table fills."""
        from slippi_stats import report
        html = report.render(self.conn, "CROW#423", self._filters())
        start = html.index("Toughest and easiest matchups")
        card = html[start:html.index("</section>", start)]
        self.assertNotIn('class="empty"', card)
        # Both columns get one: the character you played and the one you faced.
        self.assertEqual(card.count('class="who"'), 2)
        self.assertIn("#ic-", card)

    def test_report_includes_the_ranked_day_section(self):
        from slippi_stats import report
        html = report.render(self.conn, "CROW#423", self._filters())
        self.assertIn("Free ranked days", html)
        self.assertIn("2026-08-19", html)


class TestRatingHistory(unittest.TestCase):
    """The rating log: Slippi has no history, so this is the only copy."""

    def setUp(self):
        from slippi_stats import ratings
        self.ratings = ratings
        self.dir = tempfile.mkdtemp()
        self.db = os.path.join(self.dir, "t.db")
        # Marth on the 10th, mostly Jigglypuff on the 12th.
        plan = [("2026-08-10T18:00:00Z", 9, 0), ("2026-08-10T18:05:00Z", 9, 0),
                ("2026-08-10T18:10:00Z", 15, 1),
                ("2026-08-12T19:00:00Z", 15, 0), ("2026-08-12T19:05:00Z", 15, 1),
                ("2026-08-12T19:10:00Z", 15, 1), ("2026-08-12T19:15:00Z", 9, 0)]
        for i, (start, character, place) in enumerate(plan):
            data = build_slp(chars=(character, 2), codes=("WITCH#0", "OPP#1"),
                             names=("alice", "them"),
                             placements=(place, 1 - place))
            data = data.replace(b"2026-01-01T05:30:00Z", start.encode())
            with open(os.path.join(self.dir, "Game_%02d.slp" % i), "wb") as fh:
                fh.write(data)
        from datetime import timezone
        index.build_index(self.dir, self.db, tz=timezone.utc)
        self.conn = index.connect(self.db)

    def tearDown(self):
        self.conn.close()

    def _seed(self):
        """Readings the way Alice writes them: one at the start of each session."""
        for when, rating in (("2026-08-10", 1518.5), ("2026-08-12", 1482.7)):
            self.ratings.record(self.conn, "WITCH#0", rating, when=when,
                                source="manual")

    # -- one point per sitting

    def _stream(self):
        """A stream on the 12th: the overlay logs a reading after every set."""
        self.ratings.record(self.conn, "WITCH#0", 1500.0,
                            when="2026-08-11T22:00:00", source="api")
        for minute, rating in ((0, 1508.0), (5, 1496.0), (10, 1523.0),
                               (14, 1517.0)):
            self.ratings.record(self.conn, "WITCH#0", rating,
                                when="2026-08-12T19:%02d:00" % (minute + 1),
                                source="api")

    def test_a_stream_of_readings_becomes_one_point(self):
        """Thirty readings inside one evening piled onto a single pixel and
        made an unreadable stack of icons -- the sitting is the unit."""
        self._stream()
        per_reading = self.ratings.timeline(self.conn, "WITCH#0")
        per_session = self.ratings.by_session(self.conn, "WITCH#0")
        self.assertEqual(len(per_reading), 5)
        self.assertEqual(len(per_session), 2)      # the 11th, then the 12th
        self.assertEqual(per_session[-1]["readings"], 4)

    def test_the_point_is_where_the_sitting_ended(self):
        self._stream()
        last = self.ratings.by_session(self.conn, "WITCH#0")[-1]
        self.assertEqual(last["taken_at"], "2026-08-12T19:15:00")
        self.assertAlmostEqual(last["rating"], 1517.0)

    def test_the_sitting_carries_what_it_did_to_the_rating(self):
        self._stream()
        last = self.ratings.by_session(self.conn, "WITCH#0")[-1]
        self.assertAlmostEqual(last["session_change"], 9.0)   # 1508 -> 1517
        # ...and `delta` still measures against the previous point.
        self.assertAlmostEqual(last["delta"], 17.0)           # 1500 -> 1517

    def test_a_sitting_covered_by_one_reading_has_no_session_change(self):
        """Alice's hand-typed readings are one per session, so there is no
        movement within them to report -- and no fake zero either."""
        self._seed()
        for point in self.ratings.by_session(self.conn, "WITCH#0"):
            self.assertIsNone(point["session_change"])
            self.assertEqual(point["readings"], 1)

    def test_readings_with_no_sitting_stay_apart(self):
        """Nothing joins them, so nothing may merge them."""
        for stamp, rating in (("2026-06-01T10:00:00", 1400.0),
                              ("2026-06-02T10:00:00", 1410.0)):
            self.ratings.record(self.conn, "WITCH#0", rating, when=stamp,
                                source="api")
        points = self.ratings.by_session(self.conn, "WITCH#0")
        self.assertEqual(len(points), 2)
        self.assertEqual([p["readings"] for p in points], [1, 1])

    def test_the_chart_plots_sittings_not_readings(self):
        from slippi_stats import report
        self._stream()
        html = report.render(self.conn, "WITCH#0", stats.Filters())
        self.assertIn("This session", html)
        # Four readings on the 12th, one row for them. (The table prints the
        # stamp with the T swapped for spaces.)
        self.assertEqual(html.count("2026-08-12  19:15:00"), 1)
        self.assertNotIn("2026-08-12  19:06:00", html)

    def test_a_bare_date_means_midnight(self):
        self.assertEqual(self.ratings.normalise_when("2026-07-23"),
                         "2026-07-23T00:00:00")

    def test_a_zone_offset_is_dropped_not_applied(self):
        """Readings live in the same local wall clock as the games."""
        for stamp in ("2026-08-24T16:45:34-04:00", "2026-08-24T16:45:34+05:30",
                      "2026-08-24T16:45:34Z", "2026-08-24 16:45:34"):
            self.assertEqual(self.ratings.normalise_when(stamp),
                             "2026-08-24T16:45:34")

    def test_nonsense_is_refused(self):
        with self.assertRaises(ValueError):
            self.ratings.normalise_when("last tuesday")

    def test_importing_the_same_readings_twice_changes_nothing(self):
        self._seed()
        before = self.ratings.history(self.conn, "WITCH#0")
        stored = [self.ratings.record(self.conn, "WITCH#0", r["rating"],
                                      when=r["taken_at"], source="manual")
                  for r in before]
        self.assertEqual(stored, [False] * len(before))
        self.assertEqual(len(self.ratings.history(self.conn, "WITCH#0")),
                         len(before))

    def test_backfilling_an_older_reading_is_not_judged_against_the_newest(self):
        """The bug this catches: comparing to the latest row, not the previous."""
        self._seed()
        self.assertTrue(self.ratings.record(self.conn, "WITCH#0", 1500.0,
                                            when="2026-08-10", source="manual"))
        stamps = [r["taken_at"] for r in self.ratings.history(self.conn, "WITCH#0")]
        self.assertEqual(stamps, sorted(stamps))
        self.assertIn("2026-08-10T00:00:00", stamps)

    def test_an_api_poll_that_finds_nothing_new_is_dropped(self):
        self._seed()
        # The last seeded reading is 1482.7; polling that same number is news
        # to nobody.
        rank = {"rating": 1482.7, "sets_played": 40, "wins": 20, "losses": 20}
        self.assertFalse(self.ratings.record_from_rank(
            self.conn, "WITCH#0", rank, when="2026-08-12T22:00:00"))
        moved = dict(rank, rating=1551.0, sets_played=44)
        self.assertTrue(self.ratings.record_from_rank(
            self.conn, "WITCH#0", moved, when="2026-08-14T22:00:00"))

    def test_a_reading_someone_typed_in_is_kept_even_if_it_repeats(self):
        """They are asserting a session started there; that is a real point."""
        self._seed()
        self.assertTrue(self.ratings.record(self.conn, "WITCH#0", 1482.7,
                                            when="2026-08-14", source="manual"))

    def test_a_typed_reading_takes_the_session_it_starts(self):
        """Alice writes the number down before sitting down, so look forward."""
        self._seed()
        rows = self.ratings.timeline(self.conn, "WITCH#0")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["session_date"], "2026-08-10")
        self.assertEqual(rows[0]["games"], 3)
        self.assertEqual(rows[0]["main_character"], "Marth")
        self.assertEqual(rows[1]["session_date"], "2026-08-12")
        self.assertEqual(rows[1]["games"], 4)
        self.assertEqual(rows[1]["main_character"], "Jigglypuff")
        self.assertEqual(rows[1]["main_games"], 3)

    def test_a_recorded_reading_takes_the_session_it_follows(self):
        """The report runs after playing, so that reading looks backward."""
        self.ratings.record(self.conn, "WITCH#0", 1500.0,
                            when="2026-08-12T23:30:00", source="api")
        row = self.ratings.timeline(self.conn, "WITCH#0")[0]
        self.assertEqual(row["session_date"], "2026-08-12")
        self.assertEqual(row["main_character"], "Jigglypuff")

    def test_the_two_directions_do_not_cross(self):
        """A typed reading must not grab the session that already finished."""
        self.ratings.record(self.conn, "WITCH#0", 1500.0,
                            when="2026-08-12T00:00:00", source="manual")
        self.ratings.record(self.conn, "WITCH#0", 1510.0,
                            when="2026-08-12T23:30:00", source="api")
        rows = self.ratings.timeline(self.conn, "WITCH#0")
        # Both land on the same sitting, from opposite sides.
        self.assertEqual([r["session_date"] for r in rows],
                         ["2026-08-12", "2026-08-12"])

    def test_a_reading_with_no_session_nearby_gets_no_character(self):
        self.ratings.record(self.conn, "WITCH#0", 1490.0, when="2026-09-30",
                            source="manual")
        row = self.ratings.timeline(self.conn, "WITCH#0")[0]
        self.assertIsNone(row["main_character"])
        self.assertEqual(row["games"], 0)

    def test_the_change_still_spans_readings_not_sessions(self):
        self._seed()
        rows = self.ratings.timeline(self.conn, "WITCH#0")
        self.assertIsNone(rows[0]["delta"])
        self.assertAlmostEqual(rows[1]["delta"], 1482.7 - 1518.5, places=1)

    def test_forgetting_clears_the_log(self):
        self._seed()
        self.assertEqual(self.ratings.forget(self.conn, "WITCH#0"), 2)
        self.assertEqual(self.ratings.history(self.conn, "WITCH#0"), [])

    def test_one_reading_says_so_rather_than_looking_empty(self):
        from slippi_stats import charts
        one = [{"taken_at": "2026-08-26T12:00:00", "rating": 1604.6}]
        svg = charts.rating_line(one)
        self.assertIn("Only one reading", svg)
        self.assertIn("1604.6", svg)
        self.assertNotIn("No rating readings yet", svg)

    def test_the_chart_needs_two_readings_to_be_a_line(self):
        from slippi_stats import charts
        self.assertIn("empty", charts.rating_line([]))
        self._seed()
        rows = self.ratings.timeline(self.conn, "WITCH#0")
        svg = charts.rating_line(rows)
        self.assertIn("<polyline", svg)
        self.assertIn("#ic-marth", svg)
        self.assertIn("#ic-jigglypuff", svg)

    def test_rank_cutoffs_and_a_goal_are_drawn(self):
        from slippi_stats import charts, report
        self._seed()
        rows = self.ratings.timeline(self.conn, "WITCH#0")
        tiers, goal = report._rank_lines("Platinum 1")
        svg = charts.rating_line(rows, tiers=tiers, goal=goal)
        self.assertIn("Platinum 1", svg)
        self.assertIn('class="goal"', svg)
        # Cutoffs far outside the plotted range are not drawn.
        self.assertNotIn("Bronze 2", svg)
        self.assertNotIn("Master 3", svg)

    def test_the_axis_stretches_to_show_an_unreached_goal(self):
        """A target you cannot see on the chart is not a target."""
        from slippi_stats import charts
        rows = [{"taken_at": "2026-08-10T00:00:00", "rating": 1500.0},
                {"taken_at": "2026-08-12T00:00:00", "rating": 1520.0}]
        near = charts.rating_line(rows)
        far = charts.rating_line(rows, goal=(1751.83, "Platinum 1"))
        self.assertNotIn("Platinum 1", near)
        self.assertIn("Platinum 1", far)

    def test_the_goal_line_replaces_the_plain_cutoff_at_the_same_rating(self):
        from slippi_stats import charts, report
        rows = [{"taken_at": "2026-08-10T00:00:00", "rating": 1700.0},
                {"taken_at": "2026-08-12T00:00:00", "rating": 1760.0}]
        tiers, goal = report._rank_lines("Platinum 1")
        svg = charts.rating_line(rows, tiers=tiers, goal=goal)
        self.assertEqual(svg.count("Platinum 1"), 1)

    def test_a_goal_rank_that_does_not_exist_says_so(self):
        from slippi_stats import report
        with self.assertRaises(ValueError) as caught:
            report._rank_lines("Diamond 9")
        self.assertIn("Diamond 9", str(caught.exception))
        self.assertIn("Platinum 1", str(caught.exception))

    def test_goal_names_are_forgiving_about_spelling(self):
        from slippi_stats import report
        for spelling in ("Platinum 1", "platinum 1", "PLATINUM 1", "plat1"):
            _tiers, goal = report._rank_lines(spelling)
            self.assertEqual(goal[1], "Platinum 1")

    def test_the_distance_to_the_goal_is_stated(self):
        from slippi_stats import report
        _tiers, goal = report._rank_lines("Platinum 1")
        self.assertIn("213 to go", report._goal_note(goal, [{"rating": 1539.3}]))
        self.assertIn("reached", report._goal_note(goal, [{"rating": 1800.0}]))

    def test_the_report_shows_the_history_once_there_is_one(self):
        from slippi_stats import report
        html = report.render(self.conn, "WITCH#0", stats.Filters())
        self.assertNotIn("Rating over time", html)
        self._seed()
        html = report.render(self.conn, "WITCH#0", stats.Filters())
        self.assertIn("Rating over time", html)
        self.assertIn("1,482.7".replace(",", ""), html)


class TestCharacterDrillDown(unittest.TestCase):
    """Per-character win rate over games, opened from the bar chart."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.db = os.path.join(self.dir, "t.db")
        # Marth: loses the first two, then wins six -- a running rate that
        # climbs. Falco: three games, alternating.
        plan = [(9, 0), (9, 0), (9, 1), (9, 1), (9, 1), (9, 1), (9, 1), (9, 1),
                (2, 1), (2, 0), (2, 1)]
        for i, (character, won) in enumerate(plan):
            data = build_slp(chars=(character, 1), codes=("WITCH#0", "OPP#1"),
                             names=("alice", "them"),
                             placements=(0, 1) if won else (1, 0))
            data = data.replace(
                b"2026-01-01T05:30:00Z",
                ("2026-08-10T19:%02d:00Z" % i).encode())
            with open(os.path.join(self.dir, "G%02d.slp" % i), "wb") as fh:
                fh.write(data)
        from datetime import timezone
        index.build_index(self.dir, self.db, tz=timezone.utc)
        self.conn = index.connect(self.db)

    def tearDown(self):
        self.conn.close()

    def _series(self):
        return {r["character"]: r for r in
                stats.running_by_character(self.conn, "WITCH#0", stats.Filters())}

    def test_the_running_rate_is_cumulative_not_per_game(self):
        marth = self._series()["Marth"]
        rates = [round(p["win_rate"], 3) for p in marth["points"]]
        # 0/1, 0/2, 1/3, 2/4, 3/5, 4/6, 5/7, 6/8
        self.assertEqual(rates[:4], [0.0, 0.0, 0.333, 0.5])
        self.assertAlmostEqual(rates[-1], 0.75)
        self.assertEqual(marth["games"], 8)
        self.assertEqual((marth["wins"], marth["losses"]), (6, 2))

    def test_the_last_point_matches_the_bar_chart(self):
        running = self._series()
        bars = {r["character"]: r for r in
                stats.by_character(self.conn, "WITCH#0", stats.Filters())}
        for name, row in running.items():
            self.assertAlmostEqual(row["points"][-1]["win_rate"],
                                   bars[name]["win_rate"], places=6,
                                   msg="%s disagrees with its bar" % name)

    def test_every_bar_links_to_a_panel_that_exists(self):
        from slippi_stats import report
        html = report.render(self.conn, "WITCH#0", stats.Filters())
        panels = set(re.findall(r'class="drill-panel" id="([^"]+)"', html))
        links = set(re.findall(r'<a href="#(c-[^"]+)" class="row-link">', html))
        self.assertTrue(links, "no bars were made clickable")
        self.assertEqual(links - panels, set(), "a bar links nowhere")

    def test_panels_are_closed_until_one_is_asked_for(self):
        """No script runs to hide them -- CSS does it, so check the CSS."""
        from slippi_stats import report
        html = report.render(self.conn, "WITCH#0", stats.Filters())
        self.assertIn(".drill-panel { display: none;", html)
        self.assertIn(".drill-panel:target { display: block; }", html)
        # The default panel gives way to a picked one, without :has().
        self.assertIn(".drill-panel:target ~ .drill-default { display: none; }",
                      html)

    def test_the_card_opens_on_the_most_played_character(self):
        """An empty tile waiting to be clicked was the thing being fixed."""
        from slippi_stats import report
        html = report.render(self.conn, "WITCH#0", stats.Filters())
        start = html.index('class="drill-default"')
        head = html[start:html.index("</div>", html.index("drill-head", start))]
        self.assertIn("Marth", head)        # 8 games, against Falco's 3
        self.assertNotIn("Falco", head)
        self.assertIn("most played", head)

    def test_the_panels_live_outside_the_two_column_row(self):
        """A panel opening inside .cols stretched its neighbour into a void."""
        from slippi_stats import report
        html = report.render(self.conn, "WITCH#0", stats.Filters())
        before_detail = html[html.index('id="characters"'):
                             html.index('<section class="card detail"')]
        self.assertIn("row-link", before_detail, "the bars stayed put")
        self.assertNotIn("drill-panel", before_detail,
                         "a panel is still inside the character card")
        self.assertIn("VS Character Win Rate", before_detail,
                      "the detail card broke into the two-column row")

    def test_a_character_with_one_game_gets_no_panel(self):
        """A single game is a dot, and 0% or 100% off one game is not a trend."""
        from slippi_stats import report
        data = build_slp(chars=(15, 1), codes=("WITCH#0", "OPP#1"),
                         names=("alice", "them"), placements=(0, 1))
        data = data.replace(b"2026-01-01T05:30:00Z", b"2026-08-11T19:00:00Z")
        with open(os.path.join(self.dir, "solo.slp"), "wb") as fh:
            fh.write(data)
        from datetime import timezone
        index.build_index(self.dir, self.db, tz=timezone.utc)
        conn = index.connect(self.db)
        html = report.render(conn, "WITCH#0", stats.Filters())
        self.assertIn("Jigglypuff", html)                 # still on the bars
        self.assertNotIn('id="c-jigglypuff"', html)       # but no panel
        conn.close()

    def test_the_drill_down_needs_no_javascript(self):
        from slippi_stats import report
        html = report.render(self.conn, "WITCH#0", stats.Filters())
        start = html.index('<section class="card detail"')
        card = html[start:html.index("</section>", start)]
        for attribute in ("onclick", "onchange", "addEventListener"):
            self.assertNotIn(attribute, card)


class TestTies(unittest.TestCase):
    """Ties are the normal case on random select, not a rare edge."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.db = os.path.join(self.dir, "t.db")
        # One sitting, three characters, two of them level on two games each.
        # 15=Jigglypuff, 9=Marth, 2=Falco -- Jigglypuff and Marth tie.
        plan = [(0, 15), (1, 15), (2, 9), (3, 9), (4, 2)]
        for i, (minute, character) in enumerate(plan):
            data = build_slp(chars=(character, 1), codes=("WITCH#0", "OPP#1"),
                             names=("alice", "them"), placements=(0, 1))
            data = data.replace(
                b"2026-01-01T05:30:00Z",
                ("2026-08-10T19:%02d:00Z" % minute).encode())
            with open(os.path.join(self.dir, "G%02d.slp" % i), "wb") as fh:
                fh.write(data)
        from datetime import timezone
        index.build_index(self.dir, self.db, tz=timezone.utc)
        self.conn = index.connect(self.db)

    def tearDown(self):
        self.conn.close()

    def _session(self):
        return stats.sessions(self.conn, "WITCH#0", stats.Filters(),
                              min_games=1)[0]

    def test_a_tied_top_is_reported_as_tied(self):
        s = self._session()
        self.assertEqual(s["main_character_games"], 2)
        self.assertEqual(s["main_character_tied"], 2)
        self.assertEqual(sorted(s["characters_tied"]), ["Jigglypuff", "Marth"])

    def test_the_pick_is_stable_not_whichever_was_played_first(self):
        """Jigglypuff went first; alphabetical order says Jigglypuff too, so
        check the rule rather than the coincidence."""
        s = self._session()
        self.assertEqual(s["main_character"], "Jigglypuff")
        # Same answer every time, however often it is asked.
        for _ in range(5):
            self.assertEqual(self._session()["main_character"], "Jigglypuff")

    def test_an_outright_winner_is_not_flagged_as_tied(self):
        rows = stats.by_character(self.conn, "WITCH#0", stats.Filters())
        self.assertEqual(rows[0]["games"], 2)
        s = self._session()
        # Falco has one game, so it is not part of the tie.
        self.assertNotIn("Falco", s["characters_tied"])

    def test_the_page_admits_the_tie(self):
        from slippi_stats import charts, report, ratings
        self.assertEqual(charts.tie_note(3), " (3-way tie)")
        self.assertEqual(charts.tie_note(1), "")
        self.assertEqual(charts.tie_note(0), "")
        ratings.record(self.conn, "WITCH#0", 1500.0, when="2026-08-10",
                       source="manual")
        ratings.record(self.conn, "WITCH#0", 1512.0, when="2026-08-11",
                       source="manual")
        html = report.render(self.conn, "WITCH#0", stats.Filters())
        self.assertIn("2-way tie", html)
        self.assertIn("level with", html)      # in the chart tooltip

    def test_breakdowns_break_ties_by_name_so_the_order_never_drifts(self):
        rows = stats.by_character(self.conn, "WITCH#0", stats.Filters())
        tied = [r["character"] for r in rows if r["games"] == 2]
        self.assertEqual(tied, sorted(tied))


class TestStockIcons(unittest.TestCase):
    def setUp(self):
        from slippi_stats import icons
        self.icons = icons

    def test_names_map_onto_the_packs_file_names(self):
        self.assertEqual(self.icons.slug("Fox"), "fox")
        self.assertEqual(self.icons.slug("Mr. Game & Watch"), "mr-game-watch")
        self.assertEqual(self.icons.slug("Young Link"), "young-link")
        # The pack calls him Doctor Mario; we call him Dr. Mario.
        self.assertEqual(self.icons.slug("Dr. Mario"), "doctor-mario")

    def test_every_character_we_can_report_has_an_icon(self):
        from slippi_stats import ids
        names = sorted(set(ids.CHARACTERS.values()))
        missing = [n for n in names if not self.icons.has(n)]
        self.assertEqual(missing, [], "no icon for %s" % missing)

    def test_a_character_without_an_icon_draws_nothing(self):
        # The fallback still matters: an icon file can be removed or renamed.
        self.assertEqual(self.icons.use("Nobody At All", 0, 0), "")
        self.assertIn("#ic-fox", self.icons.use("Fox", 0, 0))

    def test_a_missing_icon_leaves_the_name_and_the_row_intact(self):
        from slippi_stats import charts
        rows = [{"character": "Fox", "games": 5, "win_rate": 0.6,
                 "wins": 3, "losses": 2},
                {"character": "Nobody At All", "games": 5, "win_rate": 0.4,
                 "wins": 2, "losses": 3}]
        svg = charts.win_rate_bars(rows, "character", icon=True)
        self.assertIn("Nobody At All", svg)
        self.assertEqual(svg.count('class="cat"'), 2)
        self.assertEqual(svg.count("<use "), 1)

    def test_the_sprite_holds_one_copy_of_each_icon(self):
        sprite = self.icons.sprite(["Fox", "Falco", "Fox", "Nobody At All"])
        self.assertEqual(sprite.count("data:image/png;base64,"), 2)
        self.assertIn('id="ic-fox"', sprite)
        self.assertIn('id="ic-falco"', sprite)

    def test_icons_are_symbols_so_they_scale_instead_of_cropping(self):
        """<use width/height> is ignored on a bare <image> -- the icon would
        draw at its natural 24px and get clipped by any smaller box."""
        sprite = self.icons.sprite(["Fox"])
        self.assertIn("<symbol ", sprite)
        self.assertIn('viewBox="0 0 24 24"', sprite)
        self.assertNotIn('<image id=', sprite)

    def test_a_table_cell_asks_for_the_symbols_own_coordinates(self):
        from slippi_stats import charts
        cell = charts.icon_name("Fox")
        self.assertIn('viewBox="0 0 %d %d"' % (self.icons.BOX, self.icons.BOX),
                      cell)
        # No width/height on the <use>: the wrapper's viewBox does the scaling.
        self.assertIn('<use href="#ic-fox"/>', cell)

    def test_no_sprite_at_all_when_nothing_has_an_icon(self):
        self.assertEqual(self.icons.sprite(["Nobody At All"]), "")
        self.assertEqual(self.icons.sprite([]), "")

    def test_label_column_fits_the_longest_name(self):
        from slippi_stats import charts
        short = [{"character": "Fox", "games": 1}]
        long_ = [{"character": "Mr. Game & Watch", "games": 1}]
        self.assertLess(charts.auto_label_w(short, "character", icon=True),
                        charts.auto_label_w(long_, "character", icon=True))
        # Wide enough for the name, the icon and the gap between them.
        self.assertGreaterEqual(charts.auto_label_w(long_, "character", icon=True),
                                len("Mr. Game & Watch") * charts.CHAR_PX
                                + charts.ICON_PX + charts.ICON_GAP)
        # ...and an icon always costs more room than no icon.
        self.assertGreater(charts.auto_label_w(long_, "character", icon=True),
                           charts.auto_label_w(long_, "character", icon=False))


class TestLineLabels(unittest.TestCase):
    """Axis labels on the weekly line used to print on top of each other."""

    def _rows(self, n):
        import datetime as dt
        monday = dt.date(2024, 1, 1)
        return [{"week": (monday + dt.timedelta(weeks=i)).isoformat(),
                 "games": 10, "wins": 5, "losses": 5, "win_rate": 0.5}
                for i in range(n)]

    def _label_positions(self, svg):
        import re
        return [float(x) for x in
                re.findall(r'<text x="([\d.]+)"[^>]*class="cat mid tiny"', svg)]

    def test_labels_never_overlap_however_many_points(self):
        from slippi_stats import charts
        for n in (2, 5, 13, 26, 27, 53, 110):
            svg = charts.win_rate_line(self._rows(n), "week", width=900,
                                       min_label_gap=72)
            xs = self._label_positions(svg)
            gaps = [b - a for a, b in zip(xs, xs[1:])]
            self.assertTrue(all(gap >= 71.9 for gap in gaps),
                            "labels collide at n=%d: %s" % (n, gaps))

    def test_the_newest_point_is_always_labelled(self):
        from slippi_stats import charts
        rows = self._rows(27)
        svg = charts.win_rate_line(rows, "week", width=900)
        last = '>%s</text>' % rows[-1]["week"]
        self.assertIn(last, svg)

    def test_short_dates_shorten_only_the_axis(self):
        from slippi_stats import report
        self.assertEqual(report._short_date("2026-08-24"), "Aug 24")
        self.assertEqual(report._short_date("2026-01-05"), "Jan 5")
        # Anything unexpected passes through rather than raising.
        self.assertEqual(report._short_date("whenever"), "whenever")


class TestWeeklyBuckets(unittest.TestCase):
    """Weeks run Monday to Sunday, which is the part easy to get wrong."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.db = os.path.join(self.dir, "t.db")
        # Aug 17 2026 is a Monday, Aug 23 the Sunday that closes the same week,
        # and Aug 24 opens the next one.
        self.days = ["2026-08-17", "2026-08-19", "2026-08-23", "2026-08-24"]
        for i, day in enumerate(self.days):
            path = os.path.join(self.dir, "Game_%02d.slp" % i)
            data = build_slp(codes=("CROW#423", "OPP#1"), names=("me", "them"),
                             placements=(0, 1))
            data = data.replace(b"2026-01-01T05:30:00Z",
                                ("%sT12:00:00Z" % day).encode())
            with open(path, "wb") as fh:
                fh.write(data)
        from datetime import timezone
        index.build_index(self.dir, self.db, tz=timezone.utc)
        self.conn = index.connect(self.db)

    def tearDown(self):
        self.conn.close()

    def test_a_week_is_keyed_by_its_monday(self):
        rows = {r["week"]: r["games"] for r in
                stats.by_week(self.conn, "CROW#423", stats.Filters())}
        # Monday, Wednesday and the closing Sunday are one week; the next
        # Monday starts a fresh one.
        self.assertEqual(rows, {"2026-08-17": 3, "2026-08-24": 1})

    def test_weeks_come_back_in_order(self):
        rows = stats.by_week(self.conn, "CROW#423", stats.Filters())
        self.assertEqual([r["week"] for r in rows], sorted(r["week"] for r in rows))

    def test_limit_keeps_the_most_recent_weeks(self):
        rows = stats.by_week(self.conn, "CROW#423", stats.Filters(), limit=1)
        self.assertEqual([r["week"] for r in rows], ["2026-08-24"])

    def test_the_report_charts_weeks_not_months(self):
        from slippi_stats import report
        html = report.render(self.conn, "CROW#423", stats.Filters())
        self.assertIn("Weekly Win Rate", html)
        self.assertNotIn("Win rate by month", html)
        self.assertIn("2026-08-17", html)


class TestSessionPosition(unittest.TestCase):
    """Two sittings, split by a long gap, so positions must restart at 1."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.db = os.path.join(self.dir, "t.db")
        # (start UTC, my placement). Session A: 3 games 10 minutes apart.
        # Session B, four hours later: 2 games.
        self.plan = [
            ("2026-08-19T18:00:00Z", 1),   # A game 1 -> loss
            ("2026-08-19T18:10:00Z", 0),   # A game 2 -> win
            ("2026-08-19T18:20:00Z", 0),   # A game 3 -> win
            ("2026-08-19T22:00:00Z", 1),   # B game 1 -> loss
            ("2026-08-19T22:10:00Z", 0),   # B game 2 -> win
        ]
        for i, (start, place) in enumerate(self.plan):
            data = build_slp(codes=("CROW#423", "OPP#1"), names=("me", "them"),
                             placements=(place, 1 - place))
            data = data.replace(b"2026-01-01T05:30:00Z", start.encode())
            with open(os.path.join(self.dir, "Game_%02d.slp" % i), "wb") as fh:
                fh.write(data)
        from datetime import timezone
        index.build_index(self.dir, self.db, tz=timezone.utc)
        self.conn = index.connect(self.db)

    def tearDown(self):
        self.conn.close()

    def test_position_restarts_each_session(self):
        rows = {r["position"]: r for r in
                stats.by_session_position(self.conn, "CROW#423", stats.Filters())}
        self.assertEqual(rows[1]["games"], 2)     # one per session
        self.assertEqual(rows[1]["wins"], 0)      # cold both times
        self.assertEqual(rows[2]["games"], 2)
        self.assertEqual(rows[2]["wins"], 2)
        self.assertEqual(rows[3]["games"], 1)

    def test_gap_length_changes_the_grouping(self):
        # A gap wide enough to swallow the 4 hour break makes it all one session.
        rows = {r["position"]: r for r in stats.by_session_position(
            self.conn, "CROW#423", stats.Filters(), gap_minutes=600)}
        self.assertEqual(rows[1]["games"], 1)
        self.assertEqual(rows[5]["games"], 1)

    def test_tail_collapses_into_one_bucket(self):
        rows = stats.by_session_position(self.conn, "CROW#423", stats.Filters(),
                                         gap_minutes=600, max_position=2)
        labels = [r["label"] for r in rows]
        self.assertEqual(labels, ["1", "2", "3+"])
        self.assertEqual(rows[-1]["games"], 3)

    def test_elapsed_buckets_measure_time_not_game_count(self):
        # Session A spans 20 minutes, session B spans 10, so with 30 minute
        # buckets every game lands in bucket 0 -- flat in time, even though
        # by_session_position sees five distinct positions.
        rows = stats.by_session_minutes(self.conn, "CROW#423", stats.Filters(),
                                        min_bucket_games=1)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["games"], 5)
        self.assertEqual(rows[0]["label"], "0:00+")

    def test_elapsed_buckets_split_a_long_session(self):
        rows = {r["label"]: r for r in stats.by_session_minutes(
            self.conn, "CROW#423", stats.Filters(), gap_minutes=600,
            bucket_minutes=10, min_bucket_games=1)}
        # One session now: games at +0, +10, +20 min, then +4h and +4h10.
        self.assertEqual(rows["0:00"]["games"], 1)
        self.assertEqual(rows["0:10"]["games"], 1)
        self.assertEqual(rows["0:20"]["games"], 1)
        self.assertEqual(rows["4:00"]["games"], 1)
        self.assertEqual(rows["4:10+"]["games"], 1)

    def test_thin_tail_is_merged_until_it_carries_weight(self):
        rows = stats.by_session_minutes(
            self.conn, "CROW#423", stats.Filters(), gap_minutes=600,
            bucket_minutes=10, min_bucket_games=3)
        # The tail keeps absorbing buckets until it holds 3 games.
        self.assertTrue(rows[-1]["label"].endswith("+"))
        self.assertGreaterEqual(rows[-1]["games"], 3)
        self.assertEqual(sum(r["games"] for r in rows), 5)

    def test_cold_start_helper(self):
        cold = stats.first_game_of_session(self.conn, "CROW#423", stats.Filters())
        self.assertEqual(cold["position"], 1)
        self.assertEqual(cold["win_rate"], 0.0)

    def test_report_features_the_session_chart(self):
        from slippi_stats import report
        html = report.render(self.conn, "CROW#423", stats.Filters())
        self.assertIn("Win rate as a session goes on", html)
        self.assertIn("First game cold", html)
        self.assertNotIn("hour of day", html)


class TestGameLength(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.db = os.path.join(self.dir, "t.db")
        # 120 games spread evenly from 1:00 to 4:58, the shorter half all won
        # and the longer half all lost, so length and result are tied together.
        self.count = 120
        for i in range(self.count):
            seconds = 60 + i * 2
            last_frame = seconds * 60 - 124      # duration_frames adds 124 back
            place = 0 if i < self.count // 2 else 1
            with open(os.path.join(self.dir, "Game_%03d.slp" % i), "wb") as fh:
                fh.write(build_slp(codes=("CROW#423", "OPP#1"),
                                   placements=(place, 1 - place),
                                   last_frame=last_frame))
        index.build_index(self.dir, self.db)
        self.conn = index.connect(self.db)

    def tearDown(self):
        self.conn.close()

    def test_duration_helpers(self):
        self.assertEqual(stats.mmss(139), "2:19")
        self.assertEqual(stats.mmss(60), "1:00")
        self.assertEqual(stats.parse_duration("2:19"), 139)
        self.assertEqual(stats.parse_duration("2m"), 120)
        self.assertEqual(stats.parse_duration("90"), 90)
        self.assertIsNone(stats.parse_duration(None))

    def test_quartile_bands_split_into_roughly_even_quarters(self):
        rows = {r["key"]: r for r in
                stats.game_length_bands(self.conn, "CROW#423", stats.Filters())}
        self.assertEqual(sum(r["games"] for r in rows.values()), self.count)
        # A quarter each side, half in the middle, give or take a game.
        self.assertAlmostEqual(rows["short"]["games"], self.count / 4, delta=2)
        self.assertAlmostEqual(rows["long"]["games"], self.count / 4, delta=2)
        # Short games were the won ones, long games the lost ones.
        self.assertEqual(rows["short"]["win_rate"], 1.0)
        self.assertEqual(rows["long"]["win_rate"], 0.0)

    def test_explicit_thresholds_override_the_quartiles(self):
        rows = {r["key"]: r for r in stats.game_length_bands(
            self.conn, "CROW#423", stats.Filters(),
            short_under="2:00", long_over="4:00")}
        self.assertEqual(rows["short"]["games"], 30)     # 1:00 to 1:58
        self.assertEqual(rows["long"]["games"], 30)      # 4:00 to 4:58
        self.assertEqual(rows["average"]["games"], 60)
        self.assertIn("under 2:00", rows["short"]["range"])
        self.assertIn("4:00 and up", rows["long"]["range"])

    def test_percentile_thresholds(self):
        rows = {r["key"]: r for r in stats.game_length_bands(
            self.conn, "CROW#423", stats.Filters(),
            short_under="p10", long_over="p90", min_band_games=5)}
        # A tenth each side, by construction, whatever the distribution does.
        self.assertAlmostEqual(rows["short"]["share"], 0.10, delta=0.03)
        self.assertAlmostEqual(rows["long"]["share"], 0.10, delta=0.03)
        self.assertFalse(rows["long"]["thin"])

    def test_percentiles_and_times_are_both_accepted(self):
        durations = [60.0 * i for i in range(1, 101)]     # 1:00 .. 100:00
        self.assertEqual(stats.resolve_threshold("p90", durations, 0.75), 5400.0)
        self.assertEqual(stats.resolve_threshold("5:00", durations, 0.75), 300)
        # index = round(0.75 * (n - 1)) = 74, so the 75th of 100 values.
        self.assertEqual(stats.resolve_threshold(None, durations, 0.75), 4500.0)
        for bad in ("pninety", "p200", "p-5"):
            with self.assertRaises(ValueError):
                stats.resolve_threshold(bad, durations, 0.75)

    def test_a_threshold_that_selects_almost_nothing_is_flagged(self):
        # The real trap: a plausible-sounding fixed time that almost no game
        # reaches. It must not present a confident percentage.
        rows = {r["key"]: r for r in stats.game_length_bands(
            self.conn, "CROW#423", stats.Filters(), long_over="4:50",
            min_band_games=20)}
        self.assertTrue(rows["long"]["thin"])
        self.assertLess(rows["long"]["games"], 20)
        self.assertRegex(rows["long"]["suggestion"], r"^\d+:\d\d$")
        self.assertFalse(rows["average"]["thin"])

    def test_thin_bands_say_so_on_the_page(self):
        from slippi_stats import charts
        rows = stats.game_length_bands(self.conn, "CROW#423", stats.Filters(),
                                       long_over="4:50", min_band_games=20)
        html = charts.bands(rows)
        self.assertIn("too few games to read", html)
        self.assertIn("band thin", html)
        # And a healthy set says nothing of the sort.
        healthy = charts.bands(stats.game_length_bands(
            self.conn, "CROW#423", stats.Filters()))
        self.assertNotIn("too few games to read", healthy)

    def test_bands_report_their_own_average_length(self):
        rows = {r["key"]: r for r in
                stats.game_length_bands(self.conn, "CROW#423", stats.Filters())}
        self.assertLess(rows["short"]["avg_seconds"], rows["average"]["avg_seconds"])
        self.assertLess(rows["average"]["avg_seconds"], rows["long"]["avg_seconds"])
        self.assertRegex(rows["short"]["avg_length"], r"^\d+:\d\d$")

    def test_thin_ends_merge_inward(self):
        rows = stats.by_game_length(self.conn, "CROW#423", stats.Filters(),
                                    bucket_seconds=30, min_bucket_games=30)
        self.assertEqual(sum(r["games"] for r in rows), self.count)
        # Only the ends are merged -- the middle keeps its 30 second resolution.
        self.assertGreaterEqual(rows[0]["games"], 30)
        self.assertGreaterEqual(rows[-1]["games"], 30)
        self.assertTrue(rows[0]["label"].startswith("<"))
        self.assertTrue(rows[-1]["label"].endswith("+"))

    def test_no_merging_needed_leaves_plain_labels(self):
        rows = stats.by_game_length(self.conn, "CROW#423", stats.Filters(),
                                    bucket_seconds=30, min_bucket_games=1)
        self.assertNotIn("<", rows[0]["label"])
        self.assertNotIn("+", rows[-1]["label"])

    def test_report_includes_the_length_card(self):
        from slippi_stats import report
        html = report.render(self.conn, "CROW#423", stats.Filters())
        self.assertIn("Win rate by match length", html)
        self.assertIn("Shorter games", html)
        self.assertIn("Longer games", html)


class TestTimezoneResolution(unittest.TestCase):
    def test_local_is_a_valid_answer_not_a_failure(self):
        for name in (None, "", "local", "Local", "system", "machine"):
            self.assertIsNone(index.resolve_tz(name))
            self.assertTrue(index.is_local_tz(name))

    def test_unknown_zone_raises_a_typed_error(self):
        with self.assertRaises(index.UnknownTimezone) as caught:
            index.resolve_tz("Mars/Olympus_Mons")
        self.assertIn("tzdata", str(caught.exception))
        self.assertEqual(caught.exception.name, "Mars/Olympus_Mons")

    def test_a_remembered_zone_this_machine_lacks_does_not_stop_indexing(self):
        """The Windows case: the stored zone can't resolve, so fall back."""
        directory = tempfile.mkdtemp()
        db = os.path.join(directory, "t.db")
        with open(os.path.join(directory, "Game_00.slp"), "wb") as fh:
            fh.write(build_slp(codes=("CROW#423", "OPP#1")))
        conn = index.connect(db)
        index.set_meta(conn, "tz", "Mars/Olympus_Mons")
        conn.close()

        from slippi_stats import cli
        with _quiet():
            cli.main(["--db", db, "index", directory, "--quiet"])

        conn = index.connect(db)
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM games").fetchone()[0], 1)
            self.assertIsNotNone(
                conn.execute("SELECT local_date FROM games").fetchone()[0])
        finally:
            conn.close()

    def test_an_explicitly_requested_zone_still_fails_loudly(self):
        directory = tempfile.mkdtemp()
        db = os.path.join(directory, "t.db")
        from slippi_stats import cli
        with _quiet(), self.assertRaises(SystemExit):
            cli.main(["--db", db, "index", directory, "--tz", "Mars/Olympus_Mons"])


class TestRootChangeGuard(unittest.TestCase):
    """Indexing a subfolder must not quietly delete the rest of the archive."""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.sub = os.path.join(self.root, "2026-08")
        os.makedirs(self.sub)
        for i in range(3):
            where = self.sub if i == 0 else self.root
            with open(os.path.join(where, "Game_%02d.slp" % i), "wb") as fh:
                fh.write(build_slp(codes=("CROW#423", "OPP#1")))
        self.db = os.path.join(tempfile.mkdtemp(), "t.db")
        index.build_index(self.root, self.db)

    def _count(self):
        conn = index.connect(self.db)
        try:
            return conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
        finally:
            conn.close()

    def test_indexing_a_subfolder_is_refused(self):
        from slippi_stats import cli
        self.assertEqual(self._count(), 3)
        with _quiet(), self.assertRaises(SystemExit):
            cli.main(["--db", self.db, "index", self.sub, "--quiet"])
        self.assertEqual(self._count(), 3)   # nothing lost

    def test_new_root_re_roots_on_purpose(self):
        from slippi_stats import cli
        with _quiet():
            cli.main(["--db", self.db, "index", self.sub, "--new-root", "--quiet"])
        self.assertEqual(self._count(), 1)
        conn = index.connect(self.db)
        try:
            self.assertEqual(index.get_meta(conn, "root"), os.path.abspath(self.sub))
        finally:
            conn.close()

    def test_reindexing_the_same_root_is_unaffected(self):
        from slippi_stats import cli
        with _quiet():
            cli.main(["--db", self.db, "index", self.root, "--quiet"])
        self.assertEqual(self._count(), 3)


class TestRank(unittest.TestCase):
    """The tier is computed here, not returned by the API, so pin the table."""

    def setUp(self):
        from slippi_stats import rank
        self.rank = rank
        self.dir = tempfile.mkdtemp()
        self.db = os.path.join(self.dir, "t.db")
        with open(os.path.join(self.dir, "Game_00.slp"), "wb") as fh:
            fh.write(build_slp(codes=("WITCH#0", "OPP#1")))
        index.build_index(self.dir, self.db)
        self.conn = index.connect(self.db)

    def tearDown(self):
        self.conn.close()

    def test_the_rank_from_the_screenshot(self):
        # 1602.8 rating is Gold 2 on slippi.gg.
        key, name, _colour = self.rank.calculate_rank(1602.8, False, 40)
        self.assertEqual(key, "gold2")
        self.assertEqual(name, "Gold 2")

    def test_every_tier_boundary(self):
        # Lower bound of each tier, straight from Slippi's calculate_rank.ts.
        boundaries = [
            (765.43, "bronze2"), (913.72, "bronze3"), (1054.87, "silver1"),
            (1188.88, "silver2"), (1315.75, "silver3"), (1435.48, "gold1"),
            (1548.07, "gold2"), (1653.52, "gold3"), (1751.83, "plat1"),
            (1843.00, "plat2"), (1927.03, "plat3"), (2003.92, "diamond1"),
            (2073.67, "diamond2"), (2136.28, "diamond3"), (2191.75, "master1"),
            (2275.00, "master2"), (2350.00, "master3"),
        ]
        for rating, expected in boundaries:
            self.assertEqual(self.rank.calculate_rank(rating, False, 40)[0],
                             expected, "at %s" % rating)
            # A hair below must fall to the tier beneath.
            self.assertNotEqual(self.rank.calculate_rank(rating - 0.01, False, 40)[0],
                                expected, "just under %s" % rating)
        self.assertEqual(self.rank.calculate_rank(0, False, 40)[0], "bronze1")

    def test_placement_promotes_master_to_grandmaster(self):
        self.assertEqual(self.rank.calculate_rank(2200, True, 40)[0], "grandmaster")
        self.assertEqual(self.rank.calculate_rank(2200, False, 40)[0], "master1")
        # Below master, a placement changes nothing.
        self.assertEqual(self.rank.calculate_rank(1602.8, True, 40)[0], "gold2")

    def test_unranked_and_pending(self):
        self.assertEqual(self.rank.calculate_rank(1600, False, 0)[0], "none")
        self.assertEqual(self.rank.calculate_rank(1600, False, 4)[0], "pending")
        self.assertEqual(self.rank.calculate_rank(1600, False, 5)[0], "gold2")

    # -- parsing a real-shaped reply ------------------------------------
    def _fake_opener(self, payload, status=200):
        import io as _io
        import json as _json

        class Fake(_io.BytesIO):
            def __enter__(self_inner):
                return self_inner

            def __exit__(self_inner, *exc):
                return False

        def opener(request, timeout=None):
            self.sent = _json.loads(request.data.decode("utf-8"))
            self.url = request.full_url
            return Fake(_json.dumps(payload).encode("utf-8"))
        return opener

    def _profile_payload(self):
        return {"data": {"getUser": {
            "displayName": "witchbloom_",
            "connectCode": {"code": "WITCH#0"},
            "rankedNetplayProfile": {
                "ratingOrdinal": 1602.8, "ratingUpdateCount": 41,
                "wins": 70, "losses": 53,
                "dailyGlobalPlacement": None, "dailyRegionalPlacement": None,
                "continent": "NORTH_AMERICA",
                "characters": [{"character": "PEACH", "gameCount": 200}]}}}}

    def test_parses_a_profile_reply(self):
        data = self.rank.fetch("witch0", opener=self._fake_opener(self._profile_payload()))
        self.assertEqual(data["code"], "WITCH#0")
        self.assertEqual(data["display_name"], "witchbloom_")
        self.assertEqual(data["tier_name"], "Gold 2")
        self.assertEqual(data["rating"], 1602.8)
        self.assertEqual((data["wins"], data["losses"]), (70, 53))
        self.assertTrue(data["fetched_at"])
        # The connect code goes out uppercased, in both variables.
        self.assertEqual(self.sent["variables"], {"cc": "WITCH#0", "uid": "WITCH#0"})
        self.assertEqual(self.sent["operationName"], "UserProfilePageQuery")

    def test_graphql_errors_become_rank_errors(self):
        opener = self._fake_opener({"errors": [{"message": "nope"}]})
        with self.assertRaises(self.rank.RankError) as caught:
            self.rank.fetch("WITCH#0", opener=opener)
        self.assertIn("nope", str(caught.exception))

    def test_unknown_user_is_a_rank_error(self):
        opener = self._fake_opener({"data": {"getUser": None}})
        with self.assertRaises(self.rank.RankError):
            self.rank.fetch("WITCH#0", opener=opener)

    def test_offline_falls_back_to_the_cache(self):
        good = self._fake_opener(self._profile_payload())
        data, error = self.rank.refresh(self.conn, "WITCH#0", opener=good)
        self.assertIsNone(error)
        self.assertEqual(data["tier_name"], "Gold 2")

        def broken(request, timeout=None):
            import urllib.error
            raise urllib.error.URLError("no network")

        again, error = self.rank.refresh(self.conn, "WITCH#0", opener=broken)
        self.assertIsNotNone(error)             # reported...
        self.assertEqual(again["tier_name"], "Gold 2")   # ...but still usable

    def test_offline_with_no_cache_yields_nothing_but_does_not_raise(self):
        def broken(request, timeout=None):
            import urllib.error
            raise urllib.error.URLError("no network")

        data, error = self.rank.refresh(self.conn, "NEVER#1", opener=broken)
        self.assertIsNone(data)
        self.assertIn("could not reach", error)

    # -- badge -----------------------------------------------------------
    def test_badge_is_inline_svg_with_the_tier_colour(self):
        data = self.rank.fetch("WITCH#0",
                               opener=self._fake_opener(self._profile_payload()))
        svg = self.rank.badge_svg(data)
        self.assertTrue(svg.startswith("<svg"))
        self.assertIn("#F6A51E", svg)      # Slippi's gold
        self.assertIn(">II<", svg)         # the sub-tier numeral
        self.assertNotIn("http", svg)      # nothing fetched from outside
        self.assertEqual(self.rank.badge_svg(None), "")

    def test_report_shows_the_rank(self):
        from slippi_stats import report
        data = self.rank.fetch("WITCH#0",
                               opener=self._fake_opener(self._profile_payload()))
        html = report.render(self.conn, "WITCH#0", stats.Filters(), rank_data=data)
        self.assertIn("Gold 2", html)
        self.assertIn("1602.8", html)
        self.assertIn("70-53", html)
        self.assertIn("slippi.gg/user/witch-0", html)

    def test_the_rank_sits_in_the_header_beside_the_code(self):
        """Alice wants it read as part of who the page is about."""
        from slippi_stats import report
        data = self.rank.fetch("WITCH#0",
                               opener=self._fake_opener(self._profile_payload()))
        html = report.render(self.conn, "WITCH#0", stats.Filters(), rank_data=data)
        opened = html.index('<header class="top">')
        closed = html.index("</header>", opened)
        chip = html.index('<a class="rank"')
        self.assertGreater(chip, opened)
        self.assertLess(chip, closed)
        # ...and after the code, not before it.
        self.assertLess(html.index("WITCH#0", opened), chip)

    def test_decoration_placements(self):
        from slippi_stats import report
        top = report.render(self.conn, "WITCH#0", stats.Filters(),
                            decoration={"where": "top"})
        stat = report.render(self.conn, "WITCH#0", stats.Filters(),
                             decoration={"where": "stats"})
        off = report.render(self.conn, "WITCH#0", stats.Filters(),
                            decoration={"where": "off"})
        # Match the markup, not the stylesheet -- the class names appear in
        # the CSS on every page.
        card = '<section class="card decor-card">'
        row = '<div class="stats-row">'
        self.assertIn(card, top)
        self.assertIn(card, stat)
        self.assertNotIn(card, off)
        # "top" shares a row with the tiles; "stats" sits under them on its own.
        self.assertIn(row, top)
        self.assertLess(top.index(row), top.index('<div class="tiles">'))
        self.assertLess(top.index('<div class="tiles">'), top.index(card))
        self.assertNotIn(row, stat)
        self.assertLess(stat.index('<div class="tiles">'), stat.index(card))
        self.assertNotIn(row, off)

    def test_decoration_is_off_unless_asked_for(self):
        from slippi_stats import report
        html = report.render(self.conn, "WITCH#0", stats.Filters())
        self.assertNotIn('<section class="card decor-card">', html)

    def test_the_hat_carries_no_numbers_and_makes_no_claim(self):
        from slippi_stats import charts
        svg = charts.witch_hat(520, 200)
        self.assertIn("<svg", svg)
        self.assertIn("var(--witch)", svg)
        self.assertIn("Witch hat", svg)          # labelled for screen readers
        self.assertNotIn("<text", svg)           # no numbers, no axis labels
        self.assertNotIn("stroke-dasharray", svg)  # no reference line
        self.assertNotIn("http", svg)            # nothing fetched from outside

    def test_report_without_a_rank_just_omits_it(self):
        from slippi_stats import report
        html = report.render(self.conn, "WITCH#0", stats.Filters(), rank_data=None)
        self.assertNotIn('class="rank"', html)


class TestPublish(unittest.TestCase):
    def setUp(self):
        from slippi_stats import publish
        self.publish = publish
        self.dir = tempfile.mkdtemp()
        self.db = os.path.join(self.dir, "slippi.db")
        for i in range(4):
            with open(os.path.join(self.dir, "Game_%02d.slp" % i), "wb") as fh:
                fh.write(build_slp(codes=("CROW#423", "OPP#1"),
                                   placements=(i % 2, 1 - i % 2)))
        index.build_index(self.dir, self.db)
        self.conn = index.connect(self.db)
        self.out = os.path.join(self.dir, "public")

    def tearDown(self):
        self.conn.close()

    def _bare_remote(self):
        remote = os.path.join(self.dir, "origin.git")
        # --initial-branch, or HEAD points at master and a clone checks out
        # nothing -- which quietly sends test commits to the wrong branch.
        subprocess.run(["git", "init", "-q", "--bare",
                        "--initial-branch=main", remote], check=True)
        return remote

    def _config(self, remote):
        cfg = self.publish.default_config("CROW#423")
        cfg["remote"] = remote
        return cfg

    def test_publishing_from_a_fresh_folder_onto_a_published_site(self):
        """Unzipping the tool somewhere new gives `public/` a brand new git
        history. Rebasing that onto the live site conflicted on every file --
        which meant every update Alice was sent failed to publish."""
        remote = self._bare_remote()
        cfg = self._config(remote)

        with _quiet():
            first = os.path.join(self.dir, "a", "public")
            self.publish.build_site(self.conn, cfg, first, fetch_rank=False)
            self.publish.publish(self.db, cfg, first)

        # Someone put a README in the repo by hand; it is not generated.
        clone = os.path.join(self.dir, "clone")
        subprocess.run(["git", "clone", "-q", remote, clone], check=True)
        with open(os.path.join(clone, "README.md"), "w") as fh:
            fh.write("# WitchStats\n")
        for args in (["add", "-A"], ["-c", "user.email=a@b", "-c", "user.name=a",
                                     "commit", "-qm", "readme"], ["push", "-q"]):
            subprocess.run(["git"] + args, cwd=clone, check=True)

        # Now publish again from a completely separate folder, with something
        # genuinely new to say.
        cfg["title"] = "Random to Platinum"
        second = os.path.join(self.dir, "b", "public")
        with _quiet():
            self.publish.build_site(self.conn, cfg, second, fetch_rank=False)
            subject = self.publish.publish(self.db, cfg, second)
        self.assertTrue(subject, "the rebuilt site never reached the remote")

        subprocess.run(["git", "-C", clone, "pull", "-q"], check=True)
        names = sorted(os.listdir(clone))
        self.assertIn("index.html", names)
        self.assertIn("README.md", names, "publishing deleted someone's file")
        with open(os.path.join(clone, "index.html"), encoding="utf-8") as fh:
            self.assertIn("Random to Platinum", fh.read())

    def test_a_second_publish_from_the_same_folder_still_works(self):
        remote = self._bare_remote()
        cfg = self._config(remote)
        out = os.path.join(self.dir, "public")
        with _quiet():
            self.publish.build_site(self.conn, cfg, out, fetch_rank=False)
            self.assertTrue(self.publish.publish(self.db, cfg, out))
            # Same second, same bytes, so there is nothing to say.
            self.assertIsNone(self.publish.publish(self.db, cfg, out))

    def test_pages_url_from_a_remote(self):
        cases = {
            "https://github.com/alice/melee-stats.git":
                "https://alice.github.io/melee-stats/",
            "git@github.com:Alice/Melee-Stats.git":
                "https://alice.github.io/Melee-Stats/",
            "https://github.com/alice/alice.github.io":
                "https://alice.github.io/",
        }
        for remote, expected in cases.items():
            self.assertEqual(self.publish.pages_url(remote), expected, remote)
        self.assertIsNone(self.publish.pages_url("https://gitlab.com/a/b.git"))
        self.assertIsNone(self.publish.pages_url(""))

    def test_build_site_writes_every_page_with_cross_links(self):
        config = self.publish.default_config("CROW#423")
        written = self.publish.build_site(self.conn, config, self.out, fetch_rank=False)
        self.assertEqual([p["file"] for p in written],
                         ["index.html", "all.html", "ranked-days.html"])
        for page in written:
            self.assertTrue(os.path.exists(os.path.join(self.out, page["file"])))
        # Game counts come back so an empty page can be flagged.
        self.assertEqual(written[1]["games"], 4)      # "all games"
        self.assertEqual(written[1]["code"], "CROW#423")
        with open(os.path.join(self.out, "index.html"), encoding="utf-8") as fh:
            index_html = fh.read()
        self.assertIn('href="all.html"', index_html)
        self.assertIn('aria-current="page"', index_html)   # marks the current view
        self.assertIn(config["title"], index_html)

    def test_an_unknown_code_builds_but_reports_zero(self):
        config = self.publish.default_config("WITCH#0")
        config["pages"] = [{"file": "index.html", "code": "WITCH#0", "filters": {}}]
        written = self.publish.build_site(self.conn, config, self.out, fetch_rank=False)
        self.assertEqual(written[0]["games"], 0)
        self.assertTrue(os.path.exists(os.path.join(self.out, "index.html")))

    def test_a_page_filter_typo_is_refused_not_ignored(self):
        config = self.publish.default_config("CROW#423")
        config["pages"] = [{"file": "index.html", "code": "CROW#423",
                            "filters": {"moed": "ranked"}}]
        with self.assertRaises(self.publish.PublishError) as caught:
            self.publish.build_site(self.conn, config, self.out, fetch_rank=False)
        self.assertIn("moed", str(caught.exception))

    def test_pages_need_a_file_and_a_code(self):
        config = self.publish.default_config("CROW#423")
        config["pages"] = [{"title": "oops"}]
        with self.assertRaises(self.publish.PublishError):
            self.publish.build_site(self.conn, config, self.out, fetch_rank=False)

    def test_missing_config_explains_setup(self):
        with self.assertRaises(self.publish.PublishError) as caught:
            self.publish.load_config(os.path.join(self.dir, "nope.json"))
        self.assertIn("--setup", str(caught.exception))

    def test_config_round_trip(self):
        path = self.publish.config_path(self.db)
        config = self.publish.default_config("CROW#423")
        self.publish.save_config(path, config)
        self.assertEqual(self.publish.load_config(path), config)

    @unittest.skipUnless(shutil.which("git"), "git not installed")
    def test_commit_flow_against_a_real_repo(self):
        config = self.publish.default_config("CROW#423")
        config["remote"] = ""          # nothing to push to in a test
        self.publish.build_site(self.conn, config, self.out, fetch_rank=False)

        subject = self.publish.publish(self.db, config, self.out, push=False,
                                       message="first")
        self.assertEqual(subject, "first")
        self.assertTrue(os.path.exists(os.path.join(self.out, ".nojekyll")))

        # Nothing changed, so a second publish is a no-op rather than an
        # empty commit.
        again = self.publish.publish(self.db, config, self.out, push=False)
        self.assertIsNone(again)

        with open(os.path.join(self.out, "index.html"), "a",
                  encoding="utf-8") as fh:
            fh.write("<!-- changed -->")
        third = self.publish.publish(self.db, config, self.out, push=False,
                                     message="second")
        self.assertEqual(third, "second")

    def test_setup_again_keeps_custom_pages_and_just_moves_the_remote(self):
        from slippi_stats import cli
        path = self.publish.config_path(self.db)
        config = self.publish.default_config("CROW#423")
        config["pages"] = [{"file": "index.html", "title": "Mine",
                            "code": "CROW#423", "filters": {}}]
        config["title"] = "hand edited"
        self.publish.save_config(path, config)

        with _quiet():
            cli.main(["--db", self.db, "publish", "--setup",
                      "https://github.com/alice/melee-stats.git"])

        after = self.publish.load_config(path)
        self.assertEqual(after["remote"], "https://github.com/alice/melee-stats.git")
        self.assertEqual(after["title"], "hand edited")     # not clobbered
        self.assertEqual(len(after["pages"]), 1)

    def test_force_setup_starts_over(self):
        from slippi_stats import cli
        path = self.publish.config_path(self.db)
        config = self.publish.default_config("CROW#423")
        config["pages"] = []
        self.publish.save_config(path, config)
        with _quiet():
            cli.main(["--db", self.db, "publish", "--setup", "--force"])
        self.assertEqual(len(self.publish.load_config(path)["pages"]), 3)

    def test_doctor_reports_what_is_missing(self):
        config = self.publish.default_config("CROW#423")
        config["remote"] = ""
        rows = {label: (ok, detail)
                for ok, label, detail in self.publish.doctor(config, self.out)}
        self.assertFalse(rows["remote in publish.json"][0])
        self.assertIn("--setup", rows["remote in publish.json"][1])
        self.assertFalse(rows["site folder is a git repo"][0])

    @unittest.skipUnless(shutil.which("git"), "git not installed")
    def test_doctor_passes_once_things_are_in_place(self):
        config = self.publish.default_config("CROW#423")
        config["remote"] = "https://github.com/alice/melee-stats.git"
        self.publish.ensure_repo(self.out, config["remote"], "main")
        rows = {label: ok for ok, label, _d in self.publish.doctor(config, self.out)}
        self.assertTrue(rows["git installed"])
        self.assertTrue(rows["remote in publish.json"])
        self.assertTrue(rows["site folder is a git repo"])
        self.assertTrue(rows["origin matches publish.json"])

    def test_push_without_a_remote_says_so(self):
        config = self.publish.default_config("CROW#423")
        config["remote"] = ""
        self.publish.build_site(self.conn, config, self.out, fetch_rank=False)
        if not shutil.which("git"):
            self.skipTest("git not installed")
        with self.assertRaises(self.publish.PublishError) as caught:
            self.publish.publish(self.db, config, self.out, push=True)
        self.assertIn("--setup", str(caught.exception))

    @unittest.skipUnless(shutil.which("git"), "git not installed")
    def test_push_to_a_repo_that_already_has_a_readme(self):
        """The real first-publish case: GitHub made the repo with a README.

        That gives the remote its own root commit, unrelated to the one `git
        init` makes here, so a plain push is rejected as a non-fast-forward.
        """
        # A bare repo standing in for GitHub, with a commit already in it.
        remote = os.path.join(self.dir, "remote.git")
        seed = os.path.join(self.dir, "seed")
        os.makedirs(seed)
        self.publish.git(["init", "--bare", "--initial-branch=main", remote], self.dir)
        self.publish.git(["init", "--initial-branch=main"], seed)
        with open(os.path.join(seed, "README.md"), "w") as fh:
            fh.write("# WitchStats\n")
        self.publish.git(["add", "-A"], seed)
        self.publish.git(["commit", "-m", "Initial commit"], seed)
        self.publish.git(["remote", "add", "origin", remote], seed)
        self.publish.git(["push", "-u", "origin", "main"], seed)

        config = self.publish.default_config("CROW#423")
        config["remote"] = remote
        self.publish.build_site(self.conn, config, self.out, fetch_rank=False)

        with _quiet():
            subject = self.publish.publish(self.db, config, self.out, push=True,
                                           message="first publish")
        self.assertEqual(subject, "first publish")

        # The site landed AND the README that was already there survived.
        check = os.path.join(self.dir, "check")
        self.publish.git(["clone", remote, check], self.dir)
        self.assertTrue(os.path.exists(os.path.join(check, "index.html")))
        self.assertTrue(os.path.exists(os.path.join(check, "README.md")))

    @unittest.skipUnless(shutil.which("git"), "git not installed")
    def test_a_second_publish_after_that_still_works(self):
        remote = os.path.join(self.dir, "remote2.git")
        self.publish.git(["init", "--bare", "--initial-branch=main", remote], self.dir)
        config = self.publish.default_config("CROW#423")
        config["remote"] = remote

        self.publish.build_site(self.conn, config, self.out, fetch_rank=False)
        with _quiet():
            self.publish.publish(self.db, config, self.out, push=True, message="one")
        with open(os.path.join(self.out, "index.html"), "a", encoding="utf-8") as fh:
            fh.write("<!-- again -->")
        with _quiet():
            second = self.publish.publish(self.db, config, self.out, push=True,
                                          message="two")
        self.assertEqual(second, "two")

    @unittest.skipUnless(shutil.which("git"), "git not installed")
    def test_ensure_repo_is_idempotent_and_updates_the_remote(self):
        self.publish.ensure_repo(self.out, "https://github.com/a/b.git", "main")
        self.publish.ensure_repo(self.out, "https://github.com/a/c.git", "main")
        _, url, _ = self.publish.git(["remote", "get-url", "origin"], self.out)
        self.assertEqual(url, "https://github.com/a/c.git")


class TestWilson(unittest.TestCase):
    def test_small_samples_get_wide_intervals(self):
        lo, hi = stats.wilson(1, 1)
        self.assertLess(lo, 0.5)
        self.assertEqual(stats.wilson(0, 0), (None, None))
        lo, hi = stats.wilson(500, 1000)
        self.assertGreater(lo, 0.46)
        self.assertLess(hi, 0.54)


class TestIds(unittest.TestCase):
    def test_known_ids(self):
        self.assertEqual(ids.character_name(2), "Fox")
        self.assertEqual(ids.character_name(15), "Jigglypuff")
        self.assertEqual(ids.stage_name(2), "Fountain of Dreams")
        self.assertEqual(ids.stage_name(28), "Dream Land N64")
        self.assertEqual(ids.internal_character_name(22), "Falco")
        self.assertTrue(ids.LEGAL_STAGES.issubset(set(ids.STAGES)))


class TestOverlay(unittest.TestCase):
    """The OBS overlays: what counts as this session, and what a set is."""

    # Three sets in one sitting: a 2-0, a 1-2, and a third still being played.
    PLAN = [
        ("set-a", "19:00", 1), ("set-a", "19:04", 1),
        ("set-b", "19:20", 1), ("set-b", "19:24", 0), ("set-b", "19:28", 0),
        ("set-c", "19:50", 1),
    ]
    NOW = datetime(2026, 8, 10, 19, 56)

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.db = os.path.join(self.dir, "t.db")
        self._write(self.PLAN)
        self.conn = index.connect(self.db)

    def tearDown(self):
        self.conn.close()

    def _write(self, plan, day="2026-08-10", match_prefix="mode.ranked-"):
        from datetime import timezone
        for i, (match, hhmm, won) in enumerate(plan):
            # Name files by their clock time: a second call must add games,
            # not quietly overwrite the ones already there.
            data = build_slp(chars=(9, 2), codes=("WITCH#0", "OPP#1"),
                             names=("alice", "them"),
                             match_id=(match_prefix + match) if match else "",
                             placements=(0, 1) if won else (1, 0))
            data = data.replace(b"2026-01-01T05:30:00Z",
                                ("%sT%s:00Z" % (day, hhmm)).encode())
            name = "%s-%s-%d.slp" % (day, hhmm.replace(":", ""), i)
            with open(os.path.join(self.dir, name), "wb") as fh:
                fh.write(data)
        index.build_index(self.dir, self.db, tz=timezone.utc)

    def _rows(self, upto=None):
        rows = overlay.recent_games(self.conn, "WITCH#0", stats.Filters())
        if upto is None:
            return rows
        return [r for r in rows if overlay._parse(r["start_local"]) <= upto]

    # -- sets

    def test_two_games_takes_the_set(self):
        record = overlay.session_record(self._rows(), self.NOW)
        # set-a 2-0 won, set-b 1-2 lost, set-c is 1-0 and still going.
        self.assertEqual((record["set_wins"], record["set_losses"]), (1, 1))
        self.assertEqual(record["sets"], 2)

    def test_a_set_counts_the_moment_it_is_won_not_when_it_goes_quiet(self):
        """Ranked is best of three, so 2-0 is over -- the overlay must agree
        while the win screen is still up, not five minutes later."""
        just_after = datetime(2026, 8, 10, 19, 4, 30)
        record = overlay.session_record(self._rows(upto=just_after), just_after)
        self.assertEqual(record["sets"], 1)
        self.assertEqual((record["set_wins"], record["set_losses"]), (1, 0))
        self.assertFalse(record["set_open"])

    def test_a_set_still_short_of_two_is_the_one_in_progress(self):
        record = overlay.session_record(self._rows(), self.NOW)
        self.assertTrue(record["set_open"])
        self.assertEqual((record["open_wins"], record["open_losses"]), (1, 0))

    def test_a_set_abandoned_short_of_two_goes_to_whoever_was_ahead(self):
        """Someone left. One-nil is the likeliest reading of that."""
        later = self.NOW + timedelta(minutes=40)
        record = overlay.session_record(self._rows(), later)
        self.assertFalse(record["set_open"])
        self.assertEqual((record["set_wins"], record["set_losses"]), (2, 1))

    def test_an_abandoned_set_level_at_one_apiece_stays_undecided(self):
        self._write([("set-d", "20:10", 1), ("set-d", "20:14", 0)])
        conn = index.connect(self.db)
        much_later = datetime(2026, 8, 10, 21, 30)
        record = overlay.session_record(
            overlay.recent_games(conn, "WITCH#0", stats.Filters()), much_later)
        self.assertEqual(record["sets"], 3)      # a, b, c -- not d
        self.assertEqual((record["set_wins"], record["set_losses"]), (2, 1))
        conn.close()

    def test_games_are_counted_whether_or_not_the_set_has_finished(self):
        record = overlay.session_record(self._rows(), self.NOW)
        # 2-0, then 1-2, then 1-0 still running: four wins, two losses.
        self.assertEqual((record["game_wins"], record["game_losses"]), (4, 2))

    def test_games_without_a_match_id_have_no_sets_to_count(self):
        """Unranked play carries no set id, so the overlay must not invent one."""
        other = tempfile.mkdtemp()
        db = os.path.join(other, "t.db")
        self.dir, self.db = other, db
        self._write([("", "19:00", 1), ("", "19:05", 0)], match_prefix="")
        conn = index.connect(db)
        record = overlay.session_record(
            overlay.recent_games(conn, "WITCH#0", stats.Filters()), self.NOW)
        self.assertFalse(record["sets_known"])
        self.assertEqual((record["game_wins"], record["game_losses"]), (1, 1))
        conn.close()

    # -- windows

    def test_today_means_the_local_day_not_the_last_hour(self):
        rows = self._rows()
        late = datetime(2026, 8, 10, 23, 59)
        self.assertEqual(len(overlay.window_games(rows, "today", late)), 6)

    def test_yesterdays_games_are_not_todays(self):
        rows = self._rows()
        tomorrow = datetime(2026, 8, 11, 20, 0)
        self.assertEqual(overlay.window_games(rows, "today", tomorrow), [])

    def test_a_session_that_ended_hours_ago_reads_as_zero(self):
        """Otherwise a stream opens showing last night's record."""
        rows = self._rows()
        self.assertEqual(len(overlay.window_games(rows, "session", self.NOW)), 6)
        cold = datetime(2026, 8, 10, 23, 30)
        self.assertEqual(overlay.window_games(rows, "session", cold), [])

    def test_a_session_breaks_at_a_long_gap(self):
        self._write([("set-z", "10:00", 1)], day="2026-08-10")
        conn = index.connect(self.db)
        rows = overlay.recent_games(conn, "WITCH#0", stats.Filters())
        self.assertEqual(len(rows), 7)
        # The morning game is nine hours off the evening block, so it is not
        # part of it -- but it is still part of today.
        self.assertEqual(len(overlay.window_games(rows, "session", self.NOW)), 6)
        self.assertEqual(len(overlay.window_games(rows, "today", self.NOW)), 7)
        conn.close()

    def test_the_stream_window_starts_when_the_overlay_did(self):
        rows = self._rows()
        started = datetime(2026, 8, 10, 19, 10)   # after set-a, before set-b
        self.assertEqual(
            len(overlay.window_games(rows, "stream", self.NOW, started_at=started)), 4)

    # -- two streams in one day

    def _two_streams(self):
        """Stream 1 is the fixture's evening block (19:00-19:54). Readings as
        the overlay logs them; then stream 2 opens at 21:00 and takes a set."""
        for stamp, rating in (("2026-08-10T18:55:00", 1500.0),
                              ("2026-08-10T19:30:00", 1510.0),
                              ("2026-08-10T19:58:00", 1490.0)):
            ratings.record(self.conn, "WITCH#0", rating, when=stamp, source="api")
        return datetime(2026, 8, 10, 21, 0)          # overlay.bat, second time

    def test_a_second_stream_opens_at_zero(self):
        """What Alice hit: 6-11 sets and -36.5 carried into her second stream,
        because the default window is the whole calendar day."""
        started = self._two_streams()
        snap = overlay.snapshot(self.conn, "WITCH#0", stats.Filters(),
                                window="stream", started_at=started,
                                now=datetime(2026, 8, 10, 21, 5),
                                rank_data={"rating": 1490.0, "tier_key": "gold2"})
        s = snap["session"]
        self.assertEqual((s["set_wins"], s["set_losses"], s["set_open"]),
                         (0, 0, False))
        self.assertEqual(snap["delta"]["value"], 0.0)

    def test_a_second_stream_counts_only_its_own_sets(self):
        started = self._two_streams()
        self._write([("set-z", "21:10", 1), ("set-z", "21:14", 1)])
        conn = index.connect(self.db)
        snap = overlay.snapshot(conn, "WITCH#0", stats.Filters(),
                                window="stream", started_at=started,
                                now=datetime(2026, 8, 10, 21, 20),
                                rank_data={"rating": 1502.0, "tier_key": "gold2"})
        s = snap["session"]
        self.assertEqual((s["set_wins"], s["set_losses"]), (1, 0))
        # Measured from where stream 1 finished, not from the start of the day.
        self.assertAlmostEqual(snap["delta"]["baseline"], 1490.0)
        self.assertAlmostEqual(snap["delta"]["value"], 12.0)
        # ...whereas "today" would still be blending both streams together.
        today = overlay.snapshot(conn, "WITCH#0", stats.Filters(), window="today",
                                 now=datetime(2026, 8, 10, 21, 20),
                                 rank_data={"rating": 1502.0, "tier_key": "gold2"})
        # Stream 1's a, b, and c (left at 1-0, so hers), plus stream 2's z.
        self.assertEqual((today["session"]["set_wins"],
                          today["session"]["set_losses"]), (3, 1))
        self.assertAlmostEqual(today["delta"]["value"], 2.0)
        conn.close()

    # -- rating delta

    def test_the_delta_is_measured_from_the_reading_before_the_window(self):
        ratings.record(self.conn, "WITCH#0", 1500.0, when="2026-08-09T22:00:00")
        ratings.record(self.conn, "WITCH#0", 1512.5, when="2026-08-10T19:58:00")
        snap = overlay.snapshot(self.conn, "WITCH#0", stats.Filters(),
                                window="today", now=self.NOW,
                                rank_data={"rating": 1512.5, "tier_key": "gold1"})
        self.assertTrue(snap["delta"]["known"])
        self.assertAlmostEqual(snap["delta"]["value"], 12.5)
        self.assertAlmostEqual(snap["delta"]["baseline"], 1500.0)

    def test_no_games_yet_means_zero_not_drift_since_the_log_was_written(self):
        """The bug this exists to stop: the overlay opened at "+63.7 today"
        before a single game, because the newest reading was weeks old."""
        ratings.record(self.conn, "WITCH#0", 1539.3, when="2026-07-25T20:00:00")
        tomorrow = datetime(2026, 8, 11, 18, 0)          # nothing played yet
        snap = overlay.snapshot(self.conn, "WITCH#0", stats.Filters(),
                                window="today", now=tomorrow,
                                rank_data={"rating": 1603.0, "tier_key": "gold2"})
        self.assertEqual(snap["session"]["games"], 0)
        self.assertTrue(snap["delta"]["known"])
        self.assertEqual(snap["delta"]["value"], 0.0)

    def test_a_reading_with_games_after_it_is_too_stale_to_measure_from(self):
        """Those games moved the rating, and this window is not showing them."""
        ratings.record(self.conn, "WITCH#0", 1500.0, when="2026-08-09T12:00:00")
        # ...then she played all evening on the 9th, unwatched.
        self._write([("set-y", "19:00", 1), ("set-y", "19:04", 1)],
                    day="2026-08-09")
        # The overlay starts on the 10th and takes its own reading first.
        ratings.record(self.conn, "WITCH#0", 1560.0, when="2026-08-10T18:00:00")
        conn = index.connect(self.db)
        snap = overlay.snapshot(conn, "WITCH#0", stats.Filters(),
                                window="today", now=self.NOW,
                                rank_data={"rating": 1575.0, "tier_key": "gold2"})
        self.assertAlmostEqual(snap["delta"]["baseline"], 1560.0)
        self.assertAlmostEqual(snap["delta"]["value"], 15.0)
        conn.close()

    def test_no_earlier_reading_means_no_delta_rather_than_a_wrong_one(self):
        snap = overlay.snapshot(self.conn, "WITCH#0", stats.Filters(),
                                window="today", now=self.NOW,
                                rank_data={"rating": 1512.5, "tier_key": "gold1"})
        self.assertFalse(snap["delta"]["known"])
        self.assertIsNone(snap["delta"]["value"])

    # -- pages

    def test_the_overlays_talk_in_sets_not_games(self):
        """Sets are what the rating moves on, so they are what goes on screen."""
        for name in ("session", "bar"):
            html = overlay.PAGES[name]()
            self.assertIn("sets", html)
            self.assertNotIn("game_wins", html, "%s still counts games" % name)

    def test_a_superseded_page_reloads_itself(self):
        """OBS keeps the page it first loaded. That is how a removed game
        counter stayed on screen against new data until somebody refreshed."""
        snap = overlay.snapshot(self.conn, "WITCH#0", stats.Filters(),
                                window="today", now=self.NOW)
        self.assertEqual(snap["build"], overlay.BUILD)
        for name, page in overlay.PAGES.items():
            html = page()
            self.assertIn('var BUILD = "%s";' % overlay.BUILD, html,
                          "%s carries no build stamp" % name)
            self.assertIn("location.reload()", html)
            # window.name survives a reload, so a stamp that never matches
            # cannot leave the overlay reloading in a loop.
            self.assertIn("window.name", html)

    def test_the_build_stamp_changes_when_the_overlay_does(self):
        self.assertNotEqual(overlay.BUILD, "dev")
        self.assertEqual(len(overlay.BUILD), 8)
        self.assertEqual(overlay._build_stamp(), overlay.BUILD)

    def test_the_pages_ask_the_network_for_nothing(self):
        """A stream machine can be offline; an overlay must not care."""
        for name, page in overlay.PAGES.items():
            html = page()
            for pattern in ("http://", "https://", "//cdn", "<img"):
                self.assertNotIn(pattern, html, "%s reaches outside" % name)

    def test_the_pages_are_transparent_so_obs_can_composite_them(self):
        for name, page in overlay.PAGES.items():
            self.assertIn("background: transparent", page(),
                          "%s would paint over the scene" % name)

    def test_text_from_the_api_is_never_written_as_html(self):
        """The only innerHTML on any page is our own badge drawing."""
        for name, page in overlay.PAGES.items():
            for line in page().splitlines():
                if ".innerHTML =" in line:
                    self.assertIn("d.badge", line,
                                  "%s injects markup it did not make" % name)

    # -- colours off the URL

    def test_the_size_option_is_clamped_and_junk_is_ignored(self):
        self.assertEqual(overlay.resolve_style(size="48")["size"], 48)
        self.assertEqual(overlay.resolve_style(size="9000")["size"], 160)
        self.assertEqual(overlay.resolve_style(size="banana")["size"], 34)
        self.assertEqual(overlay.resolve_style(ink="dark")["ink"], "#14101c")
        self.assertEqual(overlay.resolve_style(ink="chartreuse")["ink"], "#ffffff")

    def test_hex_is_taken_with_or_without_the_hash(self):
        """A '#' starts the fragment, so it never reaches the server from OBS.
        The bare form is the one that actually works."""
        for written in ("ffcc00", "#ffcc00", "%23ffcc00".replace("%23", "#"),
                        "FFCC00", " ffcc00 "):
            self.assertEqual(overlay.colour(written), "#ffcc00", written)
        self.assertEqual(overlay.colour("fc0"), "#fc0")
        self.assertEqual(overlay.colour("000000cc"), "#000000cc")

    def test_anything_that_is_not_hex_is_refused(self):
        """The value lands in a stylesheet, so a colour that closes the
        declaration would be writing rules of its own."""
        for bad in ("red", "red;}body{display:none}", "rgb(1,2,3)", "",
                    "12345", "javascript:alert(1)", "../../etc/passwd", None):
            self.assertEqual(overlay.colour(bad, "#ffffff"), "#ffffff", repr(bad))
        css = overlay.resolve_style(ink="red;}body{display:none}")
        self.assertNotIn("display:none", overlay.BASE_CSS % css)

    def test_every_colour_can_be_set_on_its_own(self):
        css = overlay.resolve_style(ink="fdf6e3", dim="93a1a1", up="859900",
                                    down="dc322f", bg="002b36f2")
        self.assertEqual(css["ink"], "#fdf6e3")
        self.assertEqual(css["dim"], "#93a1a1")
        self.assertEqual(css["up"], "#859900")
        self.assertEqual(css["down"], "#dc322f")
        self.assertEqual(css["bg"], "#002b36f2")

    def test_secondary_text_follows_the_text_colour_unless_told_otherwise(self):
        css = overlay.resolve_style(ink="ffcc00")
        self.assertTrue(css["dim"].startswith("#ffcc00"))
        self.assertLess(overlay.alpha_of(css["dim"]), 1.0)

    def test_the_halo_steps_aside_for_a_solid_background(self):
        """The halo exists to keep text legible on moving footage. Behind an
        opaque box it only muddies the letters -- which was the complaint."""
        self.assertNotEqual(overlay.resolve_style()["shadow"], "none")
        self.assertEqual(overlay.resolve_style(bg="1a1425")["shadow"], "none")
        self.assertEqual(overlay.resolve_style(bg="1a1425e6")["shadow"], "none")
        # A background you can see through is not doing the job on its own.
        self.assertNotEqual(overlay.resolve_style(bg="1a142533")["shadow"], "none")

    def test_the_halo_can_be_forced_either_way(self):
        self.assertEqual(overlay.resolve_style(shadow="off")["shadow"], "none")
        self.assertNotEqual(
            overlay.resolve_style(bg="1a1425", shadow="on")["shadow"], "none")
        # ...or given a colour of its own.
        lit = overlay.resolve_style(shadow="ffcc00")["shadow"]
        self.assertIn("#ffcc00", lit)

    def test_a_background_gets_room_and_bare_text_does_not(self):
        self.assertEqual(overlay.resolve_style()["padv"], 4)
        self.assertGreater(overlay.resolve_style(bg="000000ff")["padv"], 4)
        self.assertEqual(overlay.resolve_style(bg="000000ff", pad="0")["padv"], 0)

    def test_the_colours_reach_the_page(self):
        html = overlay.bar_page(ink="fdf6e3", bg="002b36f2", up="859900")
        self.assertIn("#fdf6e3", html)
        self.assertIn("#002b36f2", html)
        self.assertIn("#859900", html)

    def test_the_live_set_has_a_source_of_its_own(self):
        """Attached to the set counter it changed that line's width every
        game, so it could not be cropped out into its own spot."""
        self.assertIn("live", overlay.PAGES)
        page = overlay.PAGES["live"]()
        self.assertIn('id="live"', page)
        # Nothing else rides along on it.
        for other in ('id="sets"', 'id="tier"', 'id="delta"', 'id="rating"'):
            self.assertNotIn(other, page, "%s leaked onto the live strip" % other)

    def test_the_decider_is_named_rather_than_scored(self):
        """One apiece in a best of three *is* game three, so say so."""
        page = overlay.PAGES["live"]()
        self.assertIn('"Game 3"', page)
        self.assertIn("w === 1 && l === 1", page)
        # ...and the two numbers come from the same constant as the set rules,
        # so a change to SET_WINS_NEEDED cannot leave the label behind.
        self.assertEqual(overlay.SET_WINS_NEEDED, 2)

    def test_a_finished_set_is_held_then_dropped(self):
        page = overlay.PAGES["live"]()
        self.assertIn("last.age <= 6", page)            # the default hold
        self.assertIn("last.age <= 25", overlay.PAGES["live"](hold="25"))
        self.assertIn("last.age <= 0", overlay.PAGES["live"](hold="0"))

    def test_the_held_result_says_which_way_it_went(self):
        self.assertIn('last.won ? "up" : "down"', overlay.PAGES["live"]())

    def test_the_newest_set_travels_with_the_snapshot(self):
        record = overlay.session_record(self._rows(), self.NOW)
        last = record["last_set"]
        self.assertIsNotNone(last)
        self.assertEqual(last["id"], "mode.ranked-set-c")
        self.assertFalse(last["complete"])        # still being played
        self.assertIsNone(last["age"])            # only the Feed knows that

    def test_a_set_already_over_at_startup_is_not_held(self):
        """Launching mid-session must not pop a stale result onto the scene."""
        cold = overlay.Feed(self.db, "WITCH#0", stats.Filters(), root=None,
                            offline=True, clock=lambda: 1000.0)
        after_a = datetime(2026, 8, 10, 19, 5)      # set-a just went 2-0
        record = overlay.session_record(self._rows(upto=after_a), after_a)
        self.assertTrue(record["last_set"]["complete"])
        snap = {"session": record}
        cold._age_last_set(snap)
        self.assertGreater(snap["session"]["last_set"]["age"], 1000)

    def test_an_abandoned_set_is_never_held(self):
        """It is only called after a quarter of an hour of silence; holding
        it then would flash a stale score long after anyone cared."""
        later = self.NOW + timedelta(minutes=40)    # set-c stranded at 1-0
        record = overlay.session_record(self._rows(), later)
        self.assertEqual(record["last_set"]["id"], "mode.ranked-set-c")
        self.assertFalse(record["last_set"]["complete"])

    def test_a_set_that_just_ended_is_aged_from_when_it_was_noticed(self):
        """Not from the last replay's timestamp -- that is when its game
        *started*, several minutes before the set was over."""
        clock = [1000.0]
        feed = overlay.Feed(self.db, "WITCH#0", stats.Filters(), root=None,
                            offline=True, clock=lambda: clock[0])
        feed._cold = False                       # already running
        snap = {"session": {"last_set": {"id": "s1", "complete": True,
                                         "age": None}}}
        feed._age_last_set(snap)
        self.assertEqual(snap["session"]["last_set"]["age"], 0.0)
        clock[0] += 4
        feed._age_last_set(snap)
        self.assertEqual(snap["session"]["last_set"]["age"], 4.0)

    def test_the_live_strip_hides_its_box_between_sets(self):
        """Blanking the text alone would leave an opaque background sitting
        on the scene with nothing in it."""
        page = overlay.PAGES["live"]()
        self.assertIn('show("ov"', page)

    def test_the_sample_score_is_off_unless_asked_for(self):
        """It exists for the picker. On a stream it would be a lie."""
        self.assertIn("if (false && !open)", overlay.PAGES["live"]())
        self.assertIn("if (true && !open)", overlay.PAGES["live"](demo="1"))

    def test_the_picker_previews_live_but_never_copies_the_sample(self):
        page = overlay.style_page()
        self.assertIn('id="f-live"', page)
        self.assertIn('n === "live" ? "&demo=1"', page)
        urls = page.split('el("urls").innerHTML')[1][:400]
        self.assertNotIn("demo", urls, "the copied URL carries the sample flag")

    def test_the_delta_shows_just_the_number_by_default(self):
        """Alice asked for "this stream" to go: her layout already says what
        the box is."""
        page = overlay.PAGES["delta"]()
        self.assertNotIn('id="label"', page)
        self.assertIn('id="delta"', page)
        # paint() still names it, and has to cope with it not being there.
        self.assertIn('txt("label"', page)
        self.assertIn("if (!el) return;", page)

    def test_the_delta_label_can_be_asked_for(self):
        self.assertIn('id="label"', overlay.PAGES["delta"](label="1"))

    def test_the_in_progress_marker_can_be_left_off(self):
        """It is the one thing that appears and disappears mid-set, so some
        layouts would rather it never moved."""
        for name in ("session", "bar"):
            page = overlay.PAGES[name]
            self.assertIn('id="live"', page(), "%s lost its marker" % name)
            self.assertNotIn('id="live"', page(live="0"),
                             "%s still shows the live set" % name)
            # The finished-set record is untouched either way.
            self.assertIn('id="sets"', page(live="0"))

    def test_leaving_the_marker_off_does_not_break_the_paint(self):
        """paint() still calls txt("live", ...) -- it has to cope with the
        element simply not being there."""
        page = overlay.PAGES["bar"](live="0")
        self.assertIn('txt("live"', page)
        self.assertIn("if (!el) return;", page)

    # -- the launcher

    def test_the_launcher_is_written_next_to_the_database(self):
        from pathlib import Path
        url = overlay.write_launcher(self.dir, 8777)
        self.assertTrue(url.startswith("file:///"))
        path = Path(self.dir) / overlay.LAUNCHER_NAME
        self.assertTrue(path.exists())
        self.assertEqual(url, path.resolve().as_uri())

    def test_the_launcher_waits_then_hands_over(self):
        """It probes, and only navigates once something answers. Pointing OBS
        at the server directly left a dead error page whenever OBS opened
        first, and nothing on that page could ever retry."""
        html = overlay.launcher_html(8801)
        self.assertIn("http://127.0.0.1:8801/", html)
        self.assertIn("ping.js", html)
        self.assertIn("s.onload = function () { location.replace(target); }", html)
        self.assertIn("setTimeout(probe, 2000)", html)

    def test_the_launcher_only_goes_to_pages_that_exist(self):
        html = overlay.launcher_html(8777)
        for name in overlay.PAGES:
            self.assertIn('"%s"' % name, html)
        self.assertIn('if (PAGES.indexOf(page) < 0) page = "bar";', html)

    def test_the_launcher_is_not_rewritten_when_nothing_changed(self):
        """Its timestamp should mean something."""
        from pathlib import Path
        overlay.write_launcher(self.dir, 8777)
        path = Path(self.dir) / overlay.LAUNCHER_NAME
        os.utime(path, (1000000000, 1000000000))
        overlay.write_launcher(self.dir, 8777)
        self.assertEqual(path.stat().st_mtime, 1000000000)
        overlay.write_launcher(self.dir, 8802)          # a new port is a change
        self.assertNotEqual(path.stat().st_mtime, 1000000000)

    def test_an_unwritable_folder_falls_back_rather_than_failing(self):
        self.assertIsNone(overlay.write_launcher(
            os.path.join(self.dir, "no", "such", "folder"), 8777))

    def test_urls_handed_out_go_through_the_launcher(self):
        launcher = "file:///C:/Users/Alice/slippi-stats/obs-overlay.html"
        self.assertEqual(overlay.overlay_url("bar", 8777, launcher, "ink=fff"),
                         launcher + "?page=bar&ink=fff")
        self.assertIn(launcher + "?page=live", overlay.index_page(8777, "today", launcher))
        self.assertIn('var LAUNCHER = "%s";' % launcher, overlay.style_page(launcher))

    def test_without_a_launcher_the_http_urls_still_work(self):
        self.assertEqual(overlay.overlay_url("bar", 8777, None, "ink=fff"),
                         "http://127.0.0.1:8777/bar?ink=fff")
        self.assertIn("var LAUNCHER = null;", overlay.style_page(None))

    # -- starting up

    def test_nothing_is_painted_from_the_startup_placeholder(self):
        """It printed "undefined-undefined sets" for the first second."""
        for name, page in overlay.PAGES.items():
            self.assertIn("!d.starting) paint(d)", page(), name)

    def test_the_first_pass_shows_the_cache_before_asking_slippi(self):
        """slippi.gg can take its whole timeout. The overlay should not sit
        blank for it at the start of a stream."""
        seen = []
        original = overlay.rank_mod.refresh
        feed = overlay.Feed(self.db, "WITCH#0", stats.Filters(), root=None,
                            clock=lambda: 1000.0)
        overlay.rank_mod.refresh = lambda conn, code, **kw: (
            seen.append(feed.current().get("starting")), ({}, None))[1]
        try:
            feed.tick(self.conn)
        finally:
            overlay.rank_mod.refresh = original
        self.assertEqual(seen, [None], "the network call came before any snapshot")

    def test_the_picker_previews_the_real_pages(self):
        """A mock-up of the overlay would be a different thing from the
        overlay, and the point is to judge the real one."""
        page = overlay.style_page()
        for name in overlay.PAGES:
            self.assertIn('id="f-%s"' % name, page)
        self.assertIn("iframe", page)
        self.assertIn("navigator.clipboard", page)

    # -- server

    def test_every_route_answers_and_nothing_is_cached(self):
        import json as json_mod
        from urllib.error import HTTPError
        from urllib.request import urlopen

        feed = overlay.Feed(self.db, "WITCH#0", stats.Filters(),
                            root=None, window="today", offline=True)
        conn = index.connect(self.db)
        feed.rebuild(conn)          # one snapshot, without starting the thread
        conn.close()
        httpd = overlay.serve(feed, port=0)
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever)
        thread.daemon = True
        thread.start()
        try:
            for route in ("", "style", "ping.js", "rank", "session",
                          "delta", "live", "bar"):
                page = urlopen("http://127.0.0.1:%d/%s" % (port, route))
                self.assertEqual(page.status, 200, route)
                self.assertEqual(page.headers["Cache-Control"], "no-store")
            data = json_mod.loads(
                urlopen("http://127.0.0.1:%d/data.json" % port).read().decode())
            self.assertEqual(data["code"], "WITCH#0")
            self.assertIn("session", data)
            with self.assertRaises(HTTPError):
                urlopen("http://127.0.0.1:%d/nope" % port)
        finally:
            httpd.shutdown()
            feed.stop()

    def test_a_finished_game_brings_the_next_rating_lookup_forward(self):
        """Polling on a timer alone would show a stale number after a set."""
        calls = []
        clock = [1000.0]
        original = overlay.rank_mod.refresh
        overlay.rank_mod.refresh = lambda conn, code, **kw: (
            calls.append(clock[0]), ({"rating": 1500.0}, None))[1]
        try:
            feed = overlay.Feed(self.db, "WITCH#0", stats.Filters(),
                                root=self.dir, window="today",
                                scan_seconds=5.0, poll_seconds=600.0,
                                settle_seconds=8.0, clock=lambda: clock[0])
            feed.tick(self.conn)                 # first pass: one poll
            self.assertEqual(len(calls), 1)
            clock[0] += 6
            feed.tick(self.conn)                 # nothing new, no poll
            self.assertEqual(len(calls), 1)

            self._write([("set-d", "19:55", 1)])  # a game lands
            clock[0] += 6
            feed.tick(self.conn)                 # noticed, poll scheduled
            self.assertEqual(len(calls), 1, "polled before the rating settled")
            clock[0] += 9
            feed.tick(self.conn)
            self.assertEqual(len(calls), 2, "never polled after the game")
        finally:
            overlay.rank_mod.refresh = original

class TestSets(unittest.TestCase):
    """Ranked sets: the unit a streak and a rivalry are really counted in."""

    # (set, opponent, name, [results]) in the order they were played.
    # Set results: W W W L L W W, then one abandoned level at 1-1.
    PLAN = [
        ("r0", "BBB#2", "bee",  [1, 1]),          # W 2-0
        ("r1", "AAA#1", "old",  [1, 1]),          # W 2-0
        ("r2", "AAA#1", "old",  [0, 1, 1]),       # W 2-1
        ("r3", "BBB#2", "bee",  [0, 0]),          # L 0-2
        ("r4", "AAA#1", "new",  [1, 0, 0]),       # L 1-2
        ("r5", "CCC#3", "sea",  [1, 1]),          # W 2-0
        ("r6", "CCC#3", "sea",  [1]),             # W -- left at 1-0
        ("r7", "DDD#4", "dee",  [1, 0]),          # undecided -- left at 1-1
    ]

    def setUp(self):
        from datetime import timezone
        self.dir = tempfile.mkdtemp()
        self.db = os.path.join(self.dir, "t.db")
        minute = 0
        n = 0
        for key, opp, name, results in self.PLAN:
            for number, won in enumerate(results, 1):
                self._game(n, minute, opp, name,
                           "mode.ranked-2026-08-10T%s" % key, number, won)
                n += 1
                minute += 4
            minute += 6
        # A friendlies lobby: one direct id across five games. Not a set.
        for i in range(5):
            self._game(n, minute, "FFF#9", "pal",
                       "mode.direct-2026-08-10T20:00:00.00-0", i + 1, i % 2)
            n += 1
            minute += 4
        index.build_index(self.dir, self.db, tz=timezone.utc)
        self.conn = index.connect(self.db)

    def _game(self, n, minute, opp, name, match_id, number, won):
        data = build_slp(chars=(9, 2), codes=("WITCH#0", opp),
                         names=("alice", name), match_id=match_id,
                         game_number=number, placements=(0, 1) if won else (1, 0))
        stamp = "2026-08-10T%02d:%02d:00Z" % (18 + minute // 60, minute % 60)
        data = data.replace(b"2026-01-01T05:30:00Z", stamp.encode())
        with open(os.path.join(self.dir, "g%03d.slp" % n), "wb") as fh:
            fh.write(data)

    def tearDown(self):
        self.conn.close()

    def _all(self):
        return stats.Filters()

    # -- what a set is

    def test_only_ranked_ids_make_sets(self):
        """Direct and unranked games carry match ids too. In a real archive one
        direct id covered a 93-game lobby -- scored first to two, that would
        have been one very strange set."""
        sets = stats.ranked_sets(self.conn, "WITCH#0", self._all())
        self.assertEqual(len(sets), 8)
        self.assertTrue(all(s["match_id"].startswith("mode.ranked-") for s in sets))
        self.assertNotIn("FFF#9", {s["opponent"] for s in sets})

    def test_two_games_take_a_set(self):
        sets = stats.ranked_sets(self.conn, "WITCH#0", self._all())
        scores = [(s["wins"], s["losses"], s["won"]) for s in sets]
        self.assertEqual(scores[:5], [(2, 0, True), (2, 0, True), (2, 1, True),
                                      (0, 2, False), (1, 2, False)])

    def test_a_set_left_early_goes_to_whoever_was_ahead(self):
        sets = stats.ranked_sets(self.conn, "WITCH#0", self._all())
        self.assertEqual((sets[6]["wins"], sets[6]["losses"], sets[6]["won"]),
                         (1, 0, True))
        self.assertIsNone(sets[7]["won"], "a set left at 1-1 was given a winner")

    # -- streaks in sets

    def test_streaks_count_sets_not_games(self):
        st = stats.set_streaks(self.conn, "WITCH#0", self._all())
        self.assertEqual(st["longest_win_streak"], 3)       # r0 r1 r2
        self.assertEqual(st["longest_loss_streak"], 2)      # r3 r4
        self.assertEqual(st["sets"], 7)                     # r7 has no result

    def test_an_undecided_set_neither_breaks_nor_extends_a_run(self):
        """r5 and r6 are wins, r7 was abandoned level: still 2W, not reset."""
        st = stats.set_streaks(self.conn, "WITCH#0", self._all())
        self.assertEqual(st["current_streak"], 2)

    def test_the_game_streak_really_is_different(self):
        """If these matched, the change would be doing nothing."""
        games = stats.streaks(self.conn, "WITCH#0", stats.Filters(mode="ranked"))
        sets = stats.set_streaks(self.conn, "WITCH#0", stats.Filters(mode="ranked"))
        self.assertNotEqual(games["longest_win_streak"], sets["longest_win_streak"])

    # -- opponents in sets

    def test_opponents_are_counted_in_sets(self):
        rows = stats.by_opponent_sets(self.conn, "WITCH#0", self._all(), min_sets=1)
        table = {r["opponent"]: (r["sets"], r["wins"], r["losses"]) for r in rows}
        self.assertEqual(table["AAA#1"], (3, 2, 1))
        self.assertEqual(table["BBB#2"], (2, 1, 1))
        self.assertEqual(table["CCC#3"], (2, 2, 0))
        self.assertNotIn("DDD#4", table)     # only an undecided set
        self.assertNotIn("FFF#9", table)     # only a direct lobby

    def test_opponents_sort_by_sets_then_code(self):
        rows = stats.by_opponent_sets(self.conn, "WITCH#0", self._all(), min_sets=1)
        self.assertEqual([r["opponent"] for r in rows], ["AAA#1", "BBB#2", "CCC#3"])

    def test_an_opponent_goes_by_their_latest_name(self):
        rows = stats.by_opponent_sets(self.conn, "WITCH#0", self._all(), min_sets=1)
        self.assertEqual({r["opponent"]: r["display_name"] for r in rows}["AAA#1"],
                         "new")

    def test_a_one_off_opponent_is_not_most_played(self):
        rows = stats.by_opponent_sets(self.conn, "WITCH#0", self._all())
        self.assertTrue(all(r["sets"] >= 2 for r in rows))

    # -- the page

    def test_a_ranked_page_talks_in_sets(self):
        from slippi_stats import report
        html = report.render(self.conn, "WITCH#0", stats.Filters(mode="ranked"))
        self.assertIn("in sets", html)
        self.assertIn("most recent sets", html)
        opponents = html[html.index("Most-played opponents"):]
        opponents = opponents[:opponents.index("</section>")]
        self.assertIn(">Sets<", opponents)
        self.assertNotIn(">Games<", opponents)

    def test_a_mixed_page_keeps_counting_games(self):
        """Direct and unranked play have no sets. Counting sets there would
        silently drop them while every other tile still included them."""
        from slippi_stats import report
        html = report.render(self.conn, "WITCH#0", stats.Filters())
        self.assertIn("in games", html)
        self.assertIn("most recent games", html)
        opponents = html[html.index("Most-played opponents"):]
        opponents = opponents[:opponents.index("</section>")]
        self.assertIn(">Games<", opponents)

    def test_the_overlay_scores_sets_exactly_as_the_page_does(self):
        """One definition of a set, used by both, so they cannot disagree."""
        self.assertIs(overlay.SET_WINS_NEEDED, stats.SET_WINS_NEEDED)
        rows = overlay.recent_games(self.conn, "WITCH#0", self._all())
        record = overlay.session_record(rows, datetime(2026, 8, 12))
        self.assertEqual((record["set_wins"], record["set_losses"]), (5, 2))


@unittest.skipUnless(os.environ.get("SLIPPI_TEST_ROOT"),
                     "set SLIPPI_TEST_ROOT to a replay folder to run these")
class TestRealReplays(unittest.TestCase):
    def test_sample_parses_cleanly(self):
        root = os.environ["SLIPPI_TEST_ROOT"]
        found = 0
        for path in index.find_replays(root):
            g = parse_file(path)
            self.assertIsNone(g.parse_error, path)
            self.assertIsNotNone(g.stage_id)
            self.assertGreaterEqual(len(g.players), 2)
            found += 1
            if found >= 200:
                break
        self.assertGreater(found, 0)


if __name__ == "__main__":
    unittest.main()
