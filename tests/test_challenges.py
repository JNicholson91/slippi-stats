"""Challenges: config, progress toward a goal, and the pages built from them.

Random to Plat is the reference case throughout -- most of what is pinned
here is something that page got wrong.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from slippi_stats import challenge, index, publish, ratings, report, stats  # noqa: E402
from test_slippi_stats import build_slp  # noqa: E402

DK = {"id": "dk-to-diamond", "code": "WITCH#0", "name": "Donkey Kong to Diamond",
      "short": "DK to Diamond", "goal": "Diamond 1", "character": "Donkey Kong",
      "rules": "Donkey Kong only, ranked", "start": None}
RTP = {"id": "random-to-plat", "code": "WITCH#0", "name": "Random to Plat",
       "short": "Random to Plat", "goal": "Platinum 1", "character": "random",
       "rules": "Random character select, ranked", "start": "2026-07-12",
       "completed": "2026-11-17", "completed_rating": 1752.5}


def _game(folder, n, start, mine, theirs=2, won=True, stage=31, code="WITCH#0"):
    data = build_slp(stage=stage, chars=(mine, theirs), codes=(code, "OPP#%d" % (n % 3)),
                     names=("alice", "them"), placements=(0, 1) if won else (1, 0),
                     match_id="mode.ranked-%s-%d" % (start, n))
    data = data.replace(b"2026-01-01T05:30:00Z", start.encode())
    with open(os.path.join(folder, "Game_%03d.slp" % n), "wb") as fh:
        fh.write(data)


class TestConfig(unittest.TestCase):
    def test_goal_as_rank_or_rating(self):
        self.assertAlmostEqual(challenge.goal_line("Diamond 1")[0], 2003.92)
        self.assertEqual(challenge.goal_line("diamond1")[1], "Diamond 1")
        self.assertEqual(challenge.goal_line(1900)[0], 1900.0)

    def test_a_typo_names_the_fix(self):
        with self.assertRaises(challenge.ChallengeError) as caught:
            challenge.normalise(dict(DK, goal="Diamnod 1"))
        self.assertIn("Diamond 1", str(caught.exception))
        with self.assertRaises(challenge.ChallengeError) as caught:
            challenge.normalise(dict(DK, charcter="Donkey Kong"))
        self.assertIn("charcter", str(caught.exception))
        with self.assertRaises(challenge.ChallengeError):
            challenge.normalise(dict(DK, character="DK"))

    def test_publish_json_overrides_one_field(self):
        """One machine can set a start date without copying the challenge."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        with open(os.path.join(folder, challenge.FILE_NAME), "w") as fh:
            json.dump({"challenges": [DK, RTP]}, fh)
        got = challenge.load(folder, {"challenges": [{"id": "dk-to-diamond",
                                                      "start": "2026-12-01"}]})
        self.assertEqual(list(got), ["dk-to-diamond", "random-to-plat"])
        self.assertEqual(got["dk-to-diamond"]["start"], "2026-12-01")
        self.assertEqual(got["dk-to-diamond"]["character"], "Donkey Kong")

    def test_the_shipped_file_is_valid(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        got = challenge.load(here)
        self.assertIn("dk-to-diamond", got)
        self.assertEqual(challenge.focus(got["dk-to-diamond"]), "Donkey Kong")
        self.assertIsNone(challenge.focus(got["random-to-plat"]))


class _Climb(unittest.TestCase):
    """WITCH#0 with a rating log and a few games either side of a start date."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.db = os.path.join(self.dir, "slippi.db")
        plan = [("2026-11-10T20:00:00Z", 9, True), ("2026-11-10T20:05:00Z", 1, False),
                ("2026-12-02T20:00:00Z", 1, True), ("2026-12-02T20:05:00Z", 1, True),
                ("2026-12-02T20:10:00Z", 2, True), ("2026-12-03T20:00:00Z", 1, False)]
        for n, (start, mine, won) in enumerate(plan):
            _game(self.dir, n, start, mine, won=won)
        index.build_index(self.dir, self.db, tz=timezone.utc)
        self.conn = index.connect(self.db)
        self.addCleanup(self.conn.close)
        for when, rating, sets in (("2026-11-10T21:00:00", 1745.0, 140),
                                   ("2026-11-30T21:00:00", 1760.0, 150),
                                   ("2026-12-01T00:30:00", 1100.0, 0),   # season reset
                                   ("2026-12-01T01:00:00", 1100.0, 3),
                                   ("2026-12-02T21:00:00", 1950.0, 12),
                                   ("2026-12-03T21:00:00", 2010.0, 20),  # crossed
                                   ("2026-12-04T21:00:00", 1990.0, 24)):  # dropped back
            ratings.record(self.conn, "WITCH#0", rating, when=when, sets=sets,
                           source="api", force=True)

    def dk(self, **changes):
        return challenge.normalise(dict(DK, **changes))


class TestProgress(_Climb):
    def test_no_start_date_says_so(self):
        prog = challenge.progress(self.conn, self.dk(), today="2026-12-05")
        self.assertEqual(prog["status"], "unscheduled")
        self.assertAlmostEqual(prog["current"], 1990.0)

    def test_upcoming(self):
        prog = challenge.progress(self.conn, self.dk(start="2026-12-20"), today="2026-12-05")
        self.assertEqual(prog["status"], "upcoming")

    def test_first_crossing_is_stamped_and_stays(self):
        """She crossed, then dropped back: still complete, at the crossing."""
        prog = challenge.progress(self.conn, self.dk(start="2026-12-02"), today="2026-12-05")
        self.assertEqual(prog["status"], "complete")
        self.assertEqual(prog["completed"], "2026-12-03")
        self.assertAlmostEqual(prog["completed_rating"], 2010.0)
        self.assertAlmostEqual(prog["current"], 2010.0)
        self.assertEqual(prog["until"], "2026-12-03")

    def test_placeholders_are_not_a_baseline(self):
        """The 1100 placement rating is Slippi's placeholder, never a start."""
        prog = challenge.progress(self.conn, self.dk(start="2026-12-02"), today="2026-12-05")
        self.assertAlmostEqual(prog["start_reading"]["rating"], 1760.0)
        self.assertAlmostEqual(prog["change"], 250.0)

    def test_season_reset_is_found_from_the_raw_log(self):
        starts = challenge.season_starts(ratings.history(self.conn, "WITCH#0"))
        self.assertEqual(starts, ["2026-12-01T00:30:00"])

    def test_readings_kept_for_the_chart(self):
        prog = challenge.progress(self.conn, self.dk(start="2026-12-02"), today="2026-12-05")
        keep = challenge.reading_keep(prog)
        kept = [r["rating"] for r in ratings.history(self.conn, "WITCH#0") if keep(r)]
        self.assertEqual(kept, [1760.0, 1950.0, 2010.0])

    def test_filters_follow_the_rules_and_window(self):
        before = challenge.progress(self.conn, self.dk(), today="2026-12-05")
        self.assertEqual(challenge.filters_for(self.dk(), before),
                         {"mode": "ranked", "character": "Donkey Kong"})
        during = challenge.progress(self.conn, self.dk(start="2026-12-02"), today="2026-12-05")
        f = challenge.filters_for(self.dk(), during)
        self.assertEqual((f["since"], f["until"]), ("2026-12-02", "2026-12-03"))
        games = stats.overview(self.conn, "WITCH#0", stats.Filters(**f))["games"]
        self.assertEqual(games, 3)   # the Fox game on the 2nd is not a DK game


class TestSessionBuckets(unittest.TestCase):
    def test_short_sittings_keep_the_default(self):
        positions = [(p, 1) for s in range(40) for p in range(1, 9)]
        self.assertIsNone(stats.session_edges(positions))

    def test_long_sittings_get_buckets_that_fit(self):
        """Alice's ~54-game sittings put 82% of her games in "11+"."""
        positions = [(p, 1) for s in range(30) for p in range(1, 55)]
        edges = stats.session_edges(positions)
        self.assertEqual(edges[0], 1)
        self.assertGreater(edges[-1], 11)
        tail = sum(1 for p, _w in positions if p >= edges[-1])
        self.assertGreaterEqual(tail, 30)


class TestPlanPages(_Climb):
    def setUp(self):
        super().setUp()
        self.challenges = {"dk-to-diamond": self.dk(start="2026-12-20"),
                           "random-to-plat": challenge.normalise(RTP)}

    def config(self, code="WITCH#0", **extra):
        cfg = publish.default_config(code)
        cfg["pages"][0]["title"] = "Random to Platinum"
        cfg["pages"][0]["goal_rank"] = "Platinum 1"
        cfg.update(extra)
        return cfg

    def test_live_challenge_takes_the_front_page(self):
        pages, progs = publish.plan_pages(self.conn, self.config(), self.challenges,
                                          today="2026-12-05")
        files = [p["file"] for p in pages]
        self.assertEqual(files, ["index.html", "ranked.html", "all.html",
                                 "ranked-days.html", "random-to-plat.html"])
        self.assertEqual(pages[0]["challenge"], "dk-to-diamond")
        moved = pages[1]
        self.assertEqual(moved["title"], "All ranked")
        self.assertNotIn("goal_rank", moved)
        self.assertEqual(progs["random-to-plat"]["status"], "complete")

    def test_other_pages_point_at_the_live_challenge(self):
        pages, _ = publish.plan_pages(self.conn, self.config(), self.challenges,
                                      today="2026-12-05")
        by_file = {p["file"]: p for p in pages}
        self.assertEqual(by_file["all.html"]["banner"]["href"], "index.html")
        self.assertIn("starts 2026-12-20", by_file["all.html"]["banner"]["line"])
        self.assertNotIn("banner", by_file["index.html"])

    def test_home_can_be_kept(self):
        pages, _ = publish.plan_pages(self.conn, self.config(challenge_home=False),
                                      self.challenges, today="2026-12-05")
        self.assertEqual(pages[0]["file"], "dk-to-diamond.html")
        self.assertEqual(pages[1]["title"], "Random to Platinum")

    def test_switched_off(self):
        cfg = self.config(challenge_pages=False)
        pages, _ = publish.plan_pages(self.conn, cfg, self.challenges, today="2026-12-05")
        self.assertEqual([p["file"] for p in pages],
                         ["index.html", "all.html", "ranked-days.html"])

    def test_another_players_site_is_untouched(self):
        """John's site has no CROW#423 challenge, so nothing changes there."""
        pages, _ = publish.plan_pages(self.conn, self.config("CROW#423"),
                                      self.challenges, today="2026-12-05")
        self.assertEqual([p["file"] for p in pages],
                         ["index.html", "all.html", "ranked-days.html"])
        self.assertFalse(any("banner" in p for p in pages))

    def test_a_page_naming_an_unknown_challenge_stops(self):
        cfg = self.config()
        cfg["pages"].append({"file": "x.html", "challenge": "dk-to-diamnod"})
        with self.assertRaises(publish.PublishError) as caught:
            publish.plan_pages(self.conn, cfg, self.challenges, today="2026-12-05")
        self.assertIn("dk-to-diamond", str(caught.exception))


class TestChallengePages(_Climb):
    def render(self, ch, today="2026-12-05", rank_data=None):
        prog = challenge.progress(self.conn, ch, today=today)
        f = stats.Filters(**challenge.filters_for(ch, prog))
        seasons = challenge.season_starts(ratings.history(self.conn, ch["code"]))
        return report.render(self.conn, ch["code"], f, challenge=ch, progress=prog,
                             seasons=seasons, rank_data=rank_data)

    def test_a_one_character_page_is_about_matchups(self):
        html = self.render(self.dk(start="2026-12-02"))
        self.assertIn("<h1>Donkey Kong to Diamond", html)
        self.assertIn("Counterpicks", html)
        self.assertIn("Matchups", html)
        self.assertNotIn("Pick Rate", html)
        self.assertNotIn("Mostly played", html)
        self.assertNotIn("Free ranked days", html)

    def test_a_finished_challenge_is_stamped(self):
        html = self.render(self.dk(start="2026-12-02"))
        self.assertIn("Completed 2026-12-03 at 2010.0", html)
        self.assertIn('class="track-done"', html)
        # The chart stops at the crossing; the later drop is not on it.
        self.assertNotIn("1990.0", html)

    def test_the_placeholder_never_reaches_the_page(self):
        html = self.render(self.dk())
        self.assertNotIn(">1100.0<", html)
        self.assertIn("new season", html)
        self.assertIn("Start date to be announced", html)

    def test_records_say_what_they_count(self):
        rank = {"tier_name": "Platinum 3", "rating": 1950.0, "wins": 9, "losses": 3}
        html = self.render(self.dk(start="2026-12-02", goal="Diamond 3"),
                           rank_data=rank)
        self.assertIn("This season on Slippi: <b>9-3</b> sets", html)
        self.assertIn("Challenge games: <b>", html)

    def test_a_random_run_keeps_the_character_cards(self):
        html = self.render(challenge.normalise(dict(RTP, start="2026-11-01",
                                                    completed=None,
                                                    completed_rating=None,
                                                    goal="Diamond 3")))
        self.assertIn("Pick Rate", html)
        self.assertIn("Character Win Rate", html)
        self.assertNotIn("Counterpicks", html)
        self.assertNotIn("Mostly played", html)

    def test_publish_builds_them_from_challenges_json(self):
        with open(os.path.join(self.dir, challenge.FILE_NAME), "w") as fh:
            json.dump({"challenges": [dict(DK, start="2026-11-01"), RTP]}, fh)
        cfg = publish.default_config("WITCH#0")
        out = os.path.join(self.dir, "public")
        written = publish.build_site(self.conn, cfg, out, fetch_rank=False,
                                     base_dir=self.dir)
        files = [w["file"] for w in written]
        self.assertIn("dk-to-diamond.html", files)        # complete -> archive
        self.assertIn("random-to-plat.html", files)
        with open(os.path.join(out, "dk-to-diamond.html"), encoding="utf-8") as fh:
            self.assertIn("Completed 2026-12-03", fh.read())


DS2 = {"id": "ds2-hitless", "type": "hitless", "code": "WITCH#0",
       "name": "DS2 Any% Hitless", "short": "DS2 Any% Hitless"}


class TestChallengesOnly(_Climb):
    """Her site as only its challenges: Random to Plat, DK to Diamond, DS2."""

    def setUp(self):
        super().setUp()
        self.challenges = {"random-to-plat": challenge.normalise(RTP),
                           "dk-to-diamond": self.dk(start="2026-12-20"),
                           "ds2-hitless": challenge.normalise(DS2)}

    def alice_config(self, code="WITCH#0"):
        cfg = publish.default_config(code)
        cfg["pages"][0]["title"] = "Random to Platinum"
        cfg["pages"].append({"file": "ds2-hitless.html", "title": "DS2 Hitless",
                             "type": "hitless", "data": "D:/her/hitless-recorder/data",
                             "profile": "Ds2 Hitless"})
        return cfg

    def plan(self, cfg, only=True):
        return publish.plan_pages(self.conn, cfg, self.challenges, today="2026-12-05",
                                  opts={"challenges_only": only})[0]

    def test_the_menu_is_the_challenges_in_order(self):
        pages = self.plan(self.alice_config())
        self.assertEqual([(p["file"], p["title"]) for p in pages],
                         [("random-to-plat.html", "Random to Plat"),
                          ("index.html", "DK to Diamond"),
                          ("ds2-hitless.html", "DS2 Any% Hitless")])
        self.assertFalse(any("banner" in p for p in pages))

    def test_the_hitless_page_keeps_this_machines_settings(self):
        ds2 = self.plan(self.alice_config())[2]
        self.assertEqual(ds2["type"], "hitless")
        self.assertEqual(ds2["data"], "D:/her/hitless-recorder/data")
        self.assertEqual(ds2["profile"], "Ds2 Hitless")

    def test_without_a_configured_hitless_page_it_uses_the_usual_folder(self):
        ds2 = self.plan(publish.default_config("WITCH#0"))[2]
        self.assertEqual(ds2["data"], "../hitless-recorder/data")

    def test_off_keeps_the_old_menu_and_no_second_ds2_tab(self):
        files = [p["file"] for p in self.plan(self.alice_config(), only=False)]
        self.assertEqual(files.count("ds2-hitless.html"), 1)
        self.assertIn("all.html", files)

    def test_johns_site_is_untouched(self):
        pages = self.plan(publish.default_config("CROW#423"))
        self.assertEqual([p["file"] for p in pages],
                         ["index.html", "all.html", "ranked-days.html"])

    def test_options_file_then_publish_json(self):
        with open(os.path.join(self.dir, challenge.FILE_NAME), "w") as fh:
            json.dump({"challenges_only": True, "challenges": [RTP]}, fh)
        self.assertTrue(challenge.options(self.dir)["challenges_only"])
        self.assertFalse(challenge.options(self.dir, {"challenges_only": False})
                         ["challenges_only"])

    def test_a_hitless_challenge_rejects_melee_fields(self):
        with self.assertRaises(challenge.ChallengeError):
            challenge.normalise(dict(DS2, goal="Diamond 1"))

    def test_dropped_pages_come_off_the_site(self):
        """all.html, ranked-days.html and the old index must not stay reachable
        -- publish restores files the repo has that it did not build, so a
        dropped page would otherwise come straight back."""
        remote = os.path.join(self.dir, "origin.git")
        subprocess.run(["git", "init", "-q", "--bare", "--initial-branch=main", remote],
                       check=True)
        cfg = publish.default_config("WITCH#0")
        cfg["remote"] = remote
        env_out = os.path.join(self.dir, "first", "public")
        publish.build_site(self.conn, cfg, env_out, fetch_rank=False, base_dir=self.dir)
        with open(os.path.join(env_out, "README.md"), "w") as fh:
            fh.write("# WitchStats\n")
        publish.publish(self.db, cfg, env_out)

        with open(os.path.join(self.dir, challenge.FILE_NAME), "w") as fh:
            json.dump({"challenges_only": True,
                       "challenges": [RTP, dict(DK, start="2026-12-20")]}, fh)
        fresh = os.path.join(self.dir, "second", "public")      # a new machine
        retired = []
        publish.build_site(self.conn, cfg, fresh, fetch_rank=False, base_dir=self.dir,
                           retired=retired)
        publish.publish(self.db, cfg, fresh)

        clone = os.path.join(self.dir, "clone")
        subprocess.run(["git", "clone", "-q", remote, clone], check=True)
        on_site = sorted(os.listdir(clone))
        self.assertIn("README.md", on_site)
        self.assertIn("random-to-plat.html", on_site)
        self.assertIn("index.html", on_site)
        for gone in ("all.html", "ranked-days.html"):
            self.assertNotIn(gone, on_site)

    def test_retire_leaves_hand_made_files(self):
        out = os.path.join(self.dir, "site")
        os.makedirs(out)
        for name, text in (("old.html", "<body class=\"viz-root\">x"),
                           ("mine.html", "<body>hand made</body>"),
                           ("index.html", "<body class=\"viz-root\">y")):
            with open(os.path.join(out, name), "w") as fh:
                fh.write(text)
        self.assertEqual(publish.retire_pages(out, {"index.html"}), ["old.html"])
        self.assertEqual(sorted(os.listdir(out)), ["index.html", "mine.html"])


class TestSecondAccount(_Climb):
    """DK to Diamond is played on BUG#0 but belongs on WITCH#0's site."""

    def setUp(self):
        super().setUp()
        _game(self.dir, 50, "2026-12-02T22:00:00Z", 1, won=True, code="BUG#0")
        index.build_index(self.dir, self.db, tz=timezone.utc)
        self.challenges = {"random-to-plat": challenge.normalise(RTP),
                           "dk-to-diamond": challenge.normalise(
                               dict(DK, code="BUG#0", site="WITCH#0", start="2026-12-01")),
                           "ds2-hitless": challenge.normalise(DS2)}

    def test_site_defaults_to_code(self):
        self.assertEqual(challenge.normalise(DK)["site"], "WITCH#0")

    def test_the_page_lands_on_her_site_with_bugs_games(self):
        cfg = publish.default_config("WITCH#0")
        pages, _ = publish.plan_pages(self.conn, cfg, self.challenges, today="2026-12-05",
                                      opts={"challenges_only": True})
        dk = next(p for p in pages if p.get("challenge") == "dk-to-diamond")
        self.assertEqual((dk["file"], dk["code"]), ("index.html", "BUG#0"))
        prog = challenge.progress(self.conn, self.challenges["dk-to-diamond"],
                                  today="2026-12-05")
        f = stats.Filters(**challenge.filters_for(self.challenges["dk-to-diamond"], prog))
        self.assertEqual(stats.overview(self.conn, "BUG#0", f)["games"], 1)

    def test_the_overlay_follows_the_live_challenge(self):
        self.assertEqual(challenge.live_code(self.conn, self.challenges, "witch#0",
                                             today="2026-12-05"), "BUG#0")
        self.assertIsNone(challenge.live_code(self.conn, self.challenges, "CROW#423",
                                              today="2026-12-05"))

    def test_a_brand_new_account_still_builds(self):
        """No games and no rating yet on the new account: the page says so
        rather than failing the publish."""
        chs = dict(self.challenges)
        chs["dk-to-diamond"] = challenge.normalise(dict(DK, code="NEW#1", site="WITCH#0"))
        with open(os.path.join(self.dir, challenge.FILE_NAME), "w") as fh:
            json.dump({"challenges_only": True,
                       "challenges": [RTP, dict(DK, code="NEW#1", site="WITCH#0")]}, fh)
        out = os.path.join(self.dir, "public")
        written = publish.build_site(self.conn, publish.default_config("WITCH#0"), out,
                                     fetch_rank=False, base_dir=self.dir)
        dk = next(w for w in written if w.get("challenge") == "dk-to-diamond")
        self.assertEqual((dk["file"], dk["games"]), ("index.html", 0))


if __name__ == "__main__":
    unittest.main()
