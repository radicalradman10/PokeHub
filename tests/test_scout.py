import datetime
import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

from _load import load, ROOT, FIX

scout = load("card-scout", "scout")
scout.PAUSE = 0
scout.RETRY_WAIT = 0

HERE = os.path.join(FIX, "card-scout")
EXAMPLE = os.path.join(ROOT, "card-scout", "drops.example.json")
TODAY = datetime.date(2026, 12, 2)


def fixture_get(calls):
    def get(url, headers=None):
        calls.append(url)
        path = os.path.join(HERE, scout.cache_key(url))
        if not os.path.isfile(path):
            raise scout.HttpError(404, url)
        with open(path, "rb") as fh:
            return fh.read()
    return get


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = scout.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def example_drop(drop_id):
    with open(EXAMPLE, encoding="utf-8") as fh:
        return [d for d in json.load(fh)["drops"] if d["id"] == drop_id][0]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.dir = os.path.join(self.tmp, "cards")
        self.calls = []
        self._get = scout.http_get
        scout.http_get = fixture_get(self.calls)

    def tearDown(self):
        scout.http_get = self._get
        shutil.rmtree(self.tmp)


class Sets(Base):
    def test_cache_key_matches_the_fixture_names(self):
        self.assertEqual(scout.cache_key("https://api.tcgdex.net/v2/en/sets/me06"), "en_sets_me06.json")
        self.assertEqual(scout.cache_key("https://api.tcgdex.net/v2/en/series/tcgp"), "en_series_tcgp.json")

    def test_newest_sets_leave_out_tcg_pocket(self):
        sets = scout.recent_sets(os.path.join(self.dir, "cache"), newest=8)
        self.assertEqual([s["id"] for s in sets],
                         ["me06", "30th-c", "30th", "me05", "me04", "me03", "me02.5", "me02"])
        self.assertEqual(sets[0]["name"], "Delta Reign")
        self.assertEqual(sets[0]["release"], "2026-11-06")
        self.assertEqual((sets[0]["official"], sets[0]["total"]), (103, 141))
        self.assertFalse(any(u.endswith("/sets/B2a") for u in self.calls))

    def test_since_stops_at_the_first_older_sets(self):
        sets = scout.recent_sets(os.path.join(self.dir, "cache"),
                                 since=datetime.date(2026, 3, 1))
        self.assertEqual([s["id"] for s in sets], ["me06", "30th-c", "30th", "me05", "me04", "me03"])

    def test_first_run_flags_everything_then_only_new_sets(self):
        code, out, _ = run("sets", "--dir", self.dir, "--today", "2026-12-02")
        self.assertEqual(code, 0)
        self.assertIn("First run", out)
        self.assertEqual(out.count("NEW"), 8)
        state_path = os.path.join(self.dir, "state", "seen-sets.json")
        with open(state_path) as fh:
            state = json.load(fh)
        self.assertEqual(state["seen"]["me06"], "2026-12-02")
        code, out, _ = run("sets", "--dir", self.dir, "--today", "2026-12-09")
        self.assertIn("No new sets", out)
        self.assertNotIn("NEW ", out)
        del state["seen"]["me06"]
        with open(state_path, "w") as fh:
            json.dump(state, fh)
        code, out, _ = run("sets", "--dir", self.dir, "--today", "2026-12-09", "--json")
        res = json.loads(out)
        self.assertEqual(res["new"], ["me06"])
        self.assertEqual(res["sets"][0]["days"], -33)

    def test_the_cache_saves_the_second_call(self):
        cache = os.path.join(self.dir, "cache")
        scout.recent_sets(cache, newest=3)
        n = len(self.calls)
        self.assertGreater(n, 0)
        scout.recent_sets(cache, newest=3)
        self.assertEqual(len(self.calls), n)
        self.assertTrue(os.path.isfile(os.path.join(cache, "tcgdex", "en_sets_me06.json")))

    def test_stops_on_429_and_403_without_retrying(self):
        for code in (429, 403):
            calls = []

            def blocked(url, headers=None):
                calls.append(url)
                raise scout.HttpError(code, url)
            scout.http_get = blocked
            with self.assertRaises(scout.ScoutError) as ctx:
                scout.fetch_json(scout.API + "/sets", os.path.join(self.dir, "cache"))
            self.assertIn("Stopping", str(ctx.exception))
            self.assertEqual(len(calls), 1)

    def test_a_503_gets_one_more_try_then_the_stale_cache(self):
        cache = os.path.join(self.dir, "cache")
        url = scout.API + "/sets/me06"
        scout.fetch_json(url, cache)
        path = os.path.join(cache, "tcgdex", "en_sets_me06.json")
        old = os.path.getmtime(path) - 8 * scout.DAY
        os.utime(path, (old, old))
        calls = []

        def down(u, headers=None):
            calls.append(u)
            raise scout.HttpError(503, u)
        scout.http_get = down
        err = io.StringIO()
        with redirect_stderr(err):
            data = scout.fetch_json(url, cache)
        self.assertEqual(data["name"], "Delta Reign")
        self.assertEqual(len(calls), 2)
        self.assertIn("cached copy", err.getvalue())
        with self.assertRaises(scout.ScoutError):
            scout.fetch_json(scout.API + "/sets/me05", cache)


class Drops(Base):
    def test_signals_parse(self):
        self.assertEqual(scout.parse_signal("chase_usd=$1,077.81"), ("chase_usd", 1077.81))
        self.assertEqual(scout.parse_signal("exclusive=yes"), ("exclusive", True))
        self.assertEqual(scout.parse_signal("preorders_sold_out=0"), ("preorders_sold_out", False))
        self.assertEqual(scout.parse_signal("limit_per_customer=2"), ("limit_per_customer", 2))
        self.assertEqual(scout.parse_signal("prior_premium_pct=55%"), ("prior_premium_pct", 55.0))
        self.assertEqual(scout.parse_signal("prior_premium_pct=unknown"), ("prior_premium_pct", None))
        for bad in ("hype=10", "exclusive=maybe", "chase_usd=lots", "chase_usd"):
            with self.assertRaises(scout.ScoutError):
                scout.parse_signal(bad)

    def test_every_drop_needs_a_source_url_and_a_real_product(self):
        with self.assertRaises(scout.ScoutError) as ctx:
            scout.make_drop("X", "etb", "2027-02-06", "")
        self.assertIn("--source", str(ctx.exception))
        with self.assertRaises(scout.ScoutError):
            scout.make_drop("X", "mystery-box", "2027-02-06", "https://example.com")
        with self.assertRaises(scout.ScoutError):
            scout.make_drop("X", "etb", "Feb 6", "https://example.com")
        d = scout.make_drop("Flowing Fists Pokémon Center ETB", "etb", "2027-02-06",
                            "https://example.com/p")
        self.assertEqual(d["id"], "flowing-fists-pokemon-center-etb")
        self.assertIs(d["confirmed"], False)
        self.assertEqual(sorted(d["signals"]), sorted(scout.SIGNALS))

    def test_add_writes_drops_json_and_refuses_duplicates(self):
        args = ["add", "--dir", self.dir, "--today", "2026-12-02", "--name", "Test ETB",
                "--product", "etb", "--release", "2027-01-30", "--source", "https://example.com/a",
                "--signal", "limit_per_customer=2", "--msrp", "49.99"]
        self.assertEqual(run(*args)[0], 0)
        code, _, err = run(*args)
        self.assertEqual(code, 1)
        self.assertIn("already", err)
        self.assertEqual(run(*(args + ["--replace", "--confirmed"]))[0], 0)
        with open(os.path.join(self.dir, "drops.json")) as fh:
            data = json.load(fh)
        self.assertEqual(data["updated"], "2026-12-02")
        self.assertEqual(len(data["drops"]), 1)
        d = data["drops"][0]
        self.assertEqual((d["id"], d["msrp"], d["confirmed"]), ("test-etb", 49.99, True))
        self.assertEqual(d["signals"]["limit_per_customer"], 2)


class Score(unittest.TestCase):
    def test_the_points_add_up_as_documented(self):
        s, w, why, days = scout.score_drop(example_drop("delta-reign-pokemon-center-etb"), TODAY)
        self.assertEqual(s, 15 + 10 + 10 + 15 + 8)
        self.assertFalse(w)
        self.assertEqual(days, -26)
        self.assertIn("+15 chase card $302.85", why)
        self.assertIn("released 26 days ago", why[-1])

    def test_capped_at_100_and_floored_at_0(self):
        best = {"product": "booster-box", "release": "2027-01-15", "confirmed": True,
                "signals": {"special_set": True, "chase_usd": 900, "exclusive": True,
                            "limit_per_customer": 1, "preorders_sold_out": True,
                            "prior_premium_pct": 180}}
        s, w, why, _ = scout.score_drop(best, TODAY)
        self.assertEqual(s, 100)
        self.assertTrue(w)
        worst = {"product": "pack", "release": "2027-01-15", "confirmed": False,
                 "signals": {"prior_premium_pct": -20}}
        s, w, why, _ = scout.score_drop(worst, TODAY)
        self.assertEqual(s, 0)
        self.assertEqual(why, ["-10 comparable product sells 20% under MSRP",
                               "-5 rumour: not confirmed", "under the 75-point bar"])

    def test_worth_it_needs_the_window_as_well_as_the_score(self):
        d = {"product": "etb", "confirmed": True,
             "signals": {"special_set": True, "chase_usd": 600, "preorders_sold_out": True,
                         "prior_premium_pct": 120}}
        for release, ok in (("2027-02-06", True), ("2026-12-02", True), ("2026-12-01", False),
                            ("2027-03-02", True), ("2027-03-03", False), ("", False)):
            d["release"] = release
            self.assertEqual(scout.score_drop(d, TODAY)[1], ok, release)
        self.assertEqual(scout.score_drop(d, TODAY, horizon_days=30)[1], False)

    def test_the_bar_comes_from_the_config(self):
        ff = example_drop("flowing-fists-etb")
        self.assertFalse(scout.score_drop(ff, TODAY)[1])
        self.assertTrue(scout.score_drop(ff, TODAY, worth_it_score=40)[1])

    def test_config_defaults_and_the_shared_example(self):
        tmp = tempfile.mkdtemp()
        try:
            self.assertEqual(scout.load_scout_config(tmp), {"worth_it_score": 75, "horizon_days": 90})
            shutil.copy(os.path.join(ROOT, "card-budget", "config.example.json"),
                        os.path.join(tmp, "config.json"))
            cfg = scout.load_scout_config(tmp)
            self.assertIn("worth_it_score", cfg)
            self.assertIn("horizon_days", cfg)
        finally:
            shutil.rmtree(tmp)

    def test_score_command_writes_back_and_ranks_upcoming_first(self):
        tmp = tempfile.mkdtemp()
        try:
            shutil.copy(EXAMPLE, os.path.join(tmp, "drops.json"))
            code, out, _ = run("score", "--dir", tmp, "--today", "2026-12-02", "--json")
            self.assertEqual(code, 0)
            res = json.loads(out)
            ids = [d["id"] for d in res["drops"]]
            self.assertEqual(ids[0], "flowing-fists-etb")
            self.assertEqual(ids[-2:], ["delta-reign-pokemon-center-etb", "delta-reign-etb"])
            with open(os.path.join(tmp, "drops.json")) as fh:
                saved = json.load(fh)
            self.assertEqual(saved["updated"], "2026-12-02")
            by_id = dict((d["id"], d) for d in saved["drops"])
            self.assertEqual(by_id["flowing-fists-etb"]["score"], 43)
            self.assertTrue(by_id["flowing-fists-etb"]["why"])
            code, text, _ = run("score", "--dir", tmp, "--today", "2026-12-02")
            self.assertIn("(rumour)", text)
            self.assertIn("not financial advice", text)
        finally:
            shutil.rmtree(tmp)


class Example(unittest.TestCase):
    def test_the_example_drops_are_complete_and_consistent(self):
        with open(EXAMPLE, encoding="utf-8") as fh:
            data = json.load(fh)
        self.assertGreaterEqual(len(data["drops"]), 4)
        upcoming = 0
        for d in data["drops"]:
            for key in ("id", "name", "set", "product", "release", "release_time", "msrp",
                        "confirmed", "source", "signals", "score", "worth_it", "why"):
                self.assertIn(key, d, d["id"])
            self.assertIn(d["product"], scout.PRODUCTS)
            self.assertTrue(d["source"].startswith("https://"), d["id"])
            self.assertEqual(sorted(d["signals"]), sorted(scout.SIGNALS), d["id"])
            s, w, why, days = scout.score_drop(d, TODAY)
            self.assertEqual((d["score"], d["worth_it"], d["why"]), (s, w, why), d["id"])
            upcoming += days >= 0
        self.assertGreaterEqual(upcoming, 3)
        rumours = [d["id"] for d in data["drops"] if not d["confirmed"]]
        self.assertEqual(rumours, ["wonderful-waters-mini-tins"])


if __name__ == "__main__":
    unittest.main()


class ReplaceRetry(unittest.TestCase):
    def test_os_replace_is_retried_on_permission_error_with_a_pid_temp_name(self):
        import unittest.mock
        real, srcs = os.replace, []

        def flaky(src, dst):
            srcs.append(src)
            if len(srcs) < 3:
                raise PermissionError("in use")
            return real(src, dst)
        with tempfile.TemporaryDirectory() as d, unittest.mock.patch.object(scout.os, "replace", flaky), \
                unittest.mock.patch.object(scout.time, "sleep", lambda s: None):
            path = os.path.join(d, "f")
            scout.write_json(path, {})
            self.assertTrue(os.path.exists(path))
            self.assertEqual(len(srcs), 3)
            self.assertTrue(srcs[0].endswith(".%d.tmp" % os.getpid()))


class StuckCache(Base):
    def test_a_broken_or_stuck_cache_file_is_a_miss(self):
        cache = os.path.join(self.dir, "cache")
        path = os.path.join(cache, "tcgdex", "en_sets_me06.json")
        os.makedirs(os.path.dirname(path))
        with open(path, "w") as fh:
            fh.write("{half")
        self.assertEqual(scout.fetch_json(scout.API + "/sets/me06", cache)["id"], "me06")
        os.remove(path)
        os.makedirs(path)                                                # like a file OneDrive holds: it can't be opened
        self.assertEqual(scout.fetch_json(scout.API + "/sets/me06", cache)["id"], "me06")
        self.assertEqual(os.listdir(os.path.dirname(path)), ["en_sets_me06.json"])


class AuditFixes(Base):
    ADD = ["--name", "Test ETB", "--product", "etb", "--release", "2027-01-30", "--source", "https://example.com/a"]

    def add(self, *extra):
        code, _, err = run("add", "--dir", self.dir, "--today", "2026-12-02", *(self.ADD + list(extra)))
        self.assertEqual(code, 0, err)
        with open(os.path.join(self.dir, "drops.json"), encoding="utf-8") as fh:
            return json.load(fh)["drops"][0]

    def test_the_list_of_sets_is_read_again_after_12_hours(self):
        cache = os.path.join(self.dir, "cache")
        scout.recent_sets(cache, newest=3)
        for hours, asked in ((11, []), (13, [scout.API + "/sets"])):
            del self.calls[:]
            for name in os.listdir(os.path.join(cache, "tcgdex")):
                path = os.path.join(cache, "tcgdex", name)
                os.utime(path, (scout.time.time() - hours * 3600,) * 2)
            scout.recent_sets(cache, newest=3)
            self.assertEqual(self.calls, asked)

    def test_replace_keeps_what_is_not_given_again(self):
        old = self.add("--msrp", "49.99", "--set", "Test", "--release-time", "09:00", "--note", "two per person",
                       "--confirmed", "--signal", "limit_per_customer=2")
        new = self.add("--replace", "--signal", "chase_usd=420")
        self.assertEqual(new, dict(old, signals=dict(old["signals"], chase_usd=420)))
        moved = self.add("--replace", "--msrp", "59.99", "--release", "2027-02-06")
        self.assertEqual((moved["msrp"], moved["note"], moved["release_time"]), (59.99, "two per person", ""))

    def test_drops_are_read_and_written_under_the_lock(self):
        import unittest.mock
        seen, lock = [], os.path.join(self.dir, ".lock")

        def spy(what, real):
            def call(path, *a):
                if path.endswith("drops.json"):
                    seen.append((what, os.path.exists(lock)))
                return real(path, *a)
            return call
        with unittest.mock.patch.multiple(scout, read_json=spy("read", scout.read_json),
                                          write_json=spy("write", scout.write_json)):
            self.add()
            self.assertEqual(run("score", "--dir", self.dir)[0], 0)
        self.assertEqual(seen, [("read", True), ("write", True)] * 2)


class HeldCache(Base):
    def test_a_cache_file_another_program_holds_is_a_miss(self):
        import unittest.mock
        cache = os.path.join(self.dir, "cache")
        url = scout.API + "/sets/me06"
        self.assertEqual(scout.fetch_json(url, cache)["id"], "me06")
        real = open

        def held(path, mode="r", *a, **k):
            if str(path).startswith(cache) and mode == "rb":
                raise PermissionError("in use")
            return real(path, mode, *a, **k)
        del self.calls[:]
        with unittest.mock.patch("builtins.open", held):
            self.assertEqual(scout.fetch_json(url, cache)["id"], "me06")
        self.assertEqual(len(self.calls), 1)                             # asked again instead of stopping


class Unconfirm(Base):
    ADD, add = AuditFixes.ADD, AuditFixes.add

    def test_a_replace_can_make_a_drop_a_rumour_again(self):
        self.add("--confirmed")
        self.assertTrue(self.add("--replace")["confirmed"])
        self.assertFalse(self.add("--replace", "--rumour")["confirmed"])
