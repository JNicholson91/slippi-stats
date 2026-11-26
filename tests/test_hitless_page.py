"""The hitless page and its place in `publish`."""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from slippi_stats import hitless, index, publish  # noqa: E402

from test_slippi_stats import build_slp, _quiet  # noqa: E402

SPLITS = ["Old Dragonslayer", "The Last Giant", "The Pursuer"]
T0 = 1795700000000  # some evening in Nov 2026, UTC ms


def attempt(n, end, hit=True, t=None, profile="Ds2 Hitless", trivial=False, splits=SPLITS):
    """An attempt record shaped exactly like hitless-recorder writes (v2)."""
    t = T0 + n * 600000 if t is None else t
    total = len(splits)
    completed = end >= total
    cleared = total if completed else end
    first = None if (completed and not hit) or not hit else {
        "split": min(end, total - 1), "name": splits[min(end, total - 1)],
        "at": "2026-11-25T20:00:00-05:00", "igt_ms": 100000, "into_split_ms": 45000}
    upto = total if completed else end + 1
    return {
        "v": 2, "game": "Dark Souls 2", "profile": profile, "attempt": n,
        "outcome": "completed" if completed else "reset",
        "started_at": "2026-11-25T20:%02d:00-05:00" % (n % 60),
        "ended_at": "2026-11-25T20:%02d:30-05:00" % (n % 60),
        "started_ms": t - 300000, "ended_ms": t, "splits_total": total,
        "splits_cleared": cleared, "end_split": None if completed else end,
        "end_split_name": None if completed else splits[end],
        "first_hit": first, "hitless_through": first["split"] if first else cleared,
        "hitless": completed and not hit, "hits_total": 1 if first else 0,
        "run_ms": 120000 * upto,
        "splits": [{"name": splits[i], "hits": 1 if first and i == first["split"] else 0,
                    "duration_ms": 120000} for i in range(upto)],
        "trivial": trivial, "flags": [],
    }


def write_log(folder, records, junk_tail=False):
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "attempts.jsonl"), "w", encoding="utf-8") as fh:
        for r in records:
            fh.write(json.dumps(r) + "\n")
        if junk_tail:
            fh.write('{"v":2,"profile":"Ds2 Hit')   # a crash mid-line


class TestHitlessData(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.data = os.path.join(self.dir, "data")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_missing_folder_is_a_problem_not_a_crash(self):
        rows, problem = hitless.load(os.path.join(self.dir, "nope"))
        self.assertEqual(rows, [])
        self.assertIn("can't find", problem)

    def test_folder_without_attempts_is_just_empty(self):
        os.makedirs(self.data)
        self.assertEqual(hitless.load(self.data), ([], None))

    def test_half_written_last_line_is_skipped(self):
        write_log(self.data, [attempt(1, 1), attempt(2, 0)], junk_tail=True)
        rows, problem = hitless.load(self.data)
        self.assertEqual([r["attempt"] for r in rows], [1, 2])
        self.assertIsNone(problem)

    def test_profile_defaults_to_the_newest_and_trivial_is_dropped(self):
        rows = [attempt(1, 1, profile="Old route"), attempt(2, 0, trivial=True),
                attempt(3, 2)]
        picked, profile = hitless.select(rows)
        self.assertEqual(profile, "Ds2 Hitless")
        self.assertEqual([a["attempt"] for a in picked], [3])
        picked, profile = hitless.select(rows, "Old route")
        self.assertEqual([a["attempt"] for a in picked], [1])

    def test_funnel(self):
        rows = [attempt(1, 0), attempt(2, 1), attempt(3, 1), attempt(4, 3, hit=False)]
        names = hitless.split_names(rows)
        fun = hitless.funnel(rows, names)
        self.assertEqual([r["reached"] for r in fun], [4, 3, 1])
        self.assertEqual([r["died"] for r in fun], [1, 2, 0])
        self.assertAlmostEqual(fun[1]["rate"], 2 / 3)
        self.assertEqual(fun[0]["median_clear_ms"], 120000)

    def test_streams_split_on_a_two_hour_gap(self):
        rows = [attempt(1, 0, t=T0), attempt(2, 0, t=T0 + 3600000),
                attempt(3, 0, t=T0 + 3600000 * 4)]
        self.assertEqual([len(g) for g in hitless.streams(rows)], [2, 1])


class TestHitlessRender(unittest.TestCase):
    def test_page_shows_the_route_and_is_deterministic(self):
        rows = [attempt(i, i % 3) for i in range(1, 10)] + [attempt(10, 3, hit=False)]
        html = hitless.render(rows, title="DS2 Hitless", site_title="WitchStats")
        for name in SPLITS:
            self.assertIn(name, html)
        self.assertIn("Where runs end", html)
        self.assertIn("Hitless finishes", html)
        self.assertIn('id="runs"', html)
        self.assertIn("drill-default", html)                 # best run's panel
        self.assertEqual(html, hitless.render(rows, title="DS2 Hitless",
                                              site_title="WitchStats"))

    def test_names_are_escaped(self):
        evil = ["<script>x</script>", "B", "C"]
        html = hitless.render([attempt(1, 1, splits=evil)])
        self.assertNotIn("<script>x</script>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_empty_page_explains(self):
        html = hitless.render([], problem="can't find the folder")
        self.assertIn("Nothing to show yet", html)
        self.assertIn("can&#x27;t find the folder", html)

    def test_long_route_still_renders(self):
        route = ["Boss %d" % i for i in range(41)]
        rows = [attempt(i, i % 41, splits=route) for i in range(1, 300)]
        html = hitless.render(rows)
        self.assertIn("Boss 40", html)
        self.assertIn("last 200", html)


class TestHitlessPublish(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.db = os.path.join(self.dir, "slippi.db")
        for i in range(4):
            with open(os.path.join(self.dir, "Game_%02d.slp" % i), "wb") as fh:
                fh.write(build_slp(codes=("CROW#423", "OPP#1"),
                                   placements=(i % 2, 1 - i % 2)))
        index.build_index(self.dir, self.db)
        self.conn = index.connect(self.db)
        self.out = os.path.join(self.dir, "public")
        self.data = os.path.join(self.dir, "hitless-recorder", "data")
        write_log(self.data, [attempt(1, 0), attempt(2, 1)])

    def tearDown(self):
        self.conn.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def _config(self):
        cfg = publish.default_config("CROW#423")
        cfg["remote"] = ""
        cfg["pages"].append({"file": "ds2-hitless.html", "title": "DS2 Hitless",
                             "type": "hitless", "data": "hitless-recorder/data"})
        return cfg

    def test_hitless_page_builds_beside_the_melee_pages(self):
        written = publish.build_site(self.conn, self._config(), self.out,
                                     fetch_rank=False, base_dir=self.dir)
        self.assertEqual([p["file"] for p in written],
                         ["index.html", "all.html", "ranked-days.html", "ds2-hitless.html"])
        ds2 = written[-1]
        self.assertEqual((ds2["kind"], ds2["attempts"], ds2["profile"]),
                         ("hitless", 2, "Ds2 Hitless"))
        self.assertEqual(written[1]["games"], 4)            # Melee unchanged
        with open(os.path.join(self.out, "index.html"), encoding="utf-8") as fh:
            self.assertIn('href="ds2-hitless.html"', fh.read())   # the new tab
        with open(os.path.join(self.out, "ds2-hitless.html"), encoding="utf-8") as fh:
            page = fh.read()
        self.assertIn('href="index.html"', page)
        self.assertIn('aria-current="page"', page)

    def test_relative_data_defaults_to_the_folder_above_the_site(self):
        written = publish.build_site(self.conn, self._config(), self.out, fetch_rank=False)
        self.assertEqual(written[-1]["attempts"], 2)

    def test_a_wrong_data_path_does_not_stop_the_melee_pages(self):
        cfg = self._config()
        cfg["pages"][-1]["data"] = "nowhere/data"
        written = publish.build_site(self.conn, cfg, self.out, fetch_rank=False,
                                     base_dir=self.dir)
        self.assertIn("can't find", written[-1]["problem"])
        self.assertTrue(os.path.exists(os.path.join(self.out, "index.html")))

    def test_hitless_page_needs_data_and_types_are_checked(self):
        cfg = self._config()
        del cfg["pages"][-1]["data"]
        with self.assertRaises(publish.PublishError):
            publish.build_site(self.conn, cfg, self.out, fetch_rank=False)
        cfg["pages"][-1]["data"] = "x"
        cfg["pages"][-1]["type"] = "hitles"
        with self.assertRaises(publish.PublishError) as caught:
            publish.build_site(self.conn, cfg, self.out, fetch_rank=False)
        self.assertIn("hitles", str(caught.exception))
        self.assertFalse(os.path.exists(os.path.join(self.out, "index.html")))  # nothing half-built

    @unittest.skipUnless(shutil.which("git"), "git not installed")
    def test_a_publish_with_nothing_new_makes_no_commit(self):
        cfg = self._config()
        publish.build_site(self.conn, cfg, self.out, fetch_rank=False, base_dir=self.dir)
        self.assertEqual(publish.publish(self.db, cfg, self.out, push=False,
                                         message="first"), "first")

        # A rebuild later: same games, same attempts, only the build time moved.
        publish.build_site(self.conn, cfg, self.out, fetch_rank=False, base_dir=self.dir)
        for name in ("index.html", "all.html", "ranked-days.html"):
            path = os.path.join(self.out, name)
            with open(path, encoding="utf-8") as fh:
                html = fh.read()
            html = re.sub(r"generated \d{4}-\d{2}-\d{2} \d{2}:\d{2}",
                          "generated 2099-01-01 00:00", html)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(html)
        self.assertIsNone(publish.publish(self.db, cfg, self.out, push=False))

        # A new attempt is news.
        write_log(self.data, [attempt(1, 0), attempt(2, 1), attempt(3, 2)])
        publish.build_site(self.conn, cfg, self.out, fetch_rank=False, base_dir=self.dir)
        self.assertEqual(publish.publish(self.db, cfg, self.out, push=False,
                                         message="ds2"), "ds2")
        log = subprocess.run(["git", "log", "--format=%s"], cwd=self.out,
                             capture_output=True, text=True).stdout.split()
        self.assertEqual(log, ["ds2", "first"])


if __name__ == "__main__":
    unittest.main()
