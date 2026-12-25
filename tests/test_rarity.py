import io
import json
import os
import shutil
import tempfile
import time
import unittest
from contextlib import redirect_stdout, redirect_stderr

from _load import load, ROOT, FIX

chase = load("card-rarity", "chase")
chase.PAUSE = 0
chase.RETRY_WAIT = 0

HERE = os.path.join(FIX, "card-rarity")
RATES = os.path.join(ROOT, "card-rarity", "rates.example.json")
# the rarity names TCGdex used on 2026-12-02 (https://api.tcgdex.net/v2/en/rarities)
TCGDEX_RARITIES = {"ACE SPEC Rare", "Amazing Rare", "Black White Rare", "Classic Collection", "Common",
                   "Crown", "Double rare", "Full Art Trainer", "Hyper rare", "Illustration rare",
                   "Mega Attack Rare", "Mega Hyper Rare", "Radiant Rare", "Rare", "Secret Rare",
                   "Shiny Ultra Rare", "Shiny rare", "Special illustration rare", "Ultra Rare",
                   "Uncommon"}


def fixture(name):
    with open(os.path.join(HERE, name), encoding="utf-8") as fh:
        return json.load(fh)


def fixture_get(calls):
    def get(url, headers=None):
        calls.append(url)
        path = os.path.join(HERE, chase.cache_key(url))
        if not os.path.isfile(path):
            raise chase.HttpError(404, url)
        with open(path, "rb") as fh:
            return fh.read()
    return get


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = chase.main(list(argv))
    return code, out.getvalue(), err.getvalue()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.dir = os.path.join(self.tmp, "cards")
        self.cache = os.path.join(self.dir, "cache")
        self.calls = []
        self._get = chase.http_get
        chase.http_get = fixture_get(self.calls)

    def tearDown(self):
        chase.http_get = self._get
        shutil.rmtree(self.tmp)


class Logic(unittest.TestCase):
    def test_price_prefers_holofoil_and_matches_cardmarket_print(self):
        p = chase.pick_price(fixture("en_cards_sv08.5-161.json"))
        self.assertEqual((p["variant"], p["usd"], p["eur"]), ("holofoil", 1077.81, 1289.68))
        self.assertEqual(p["updated"], "2026-12-02")
        card = {"pricing": {"tcgplayer": {"reverse-holofoil": {"marketPrice": 0.22},
                                          "normal": {"marketPrice": 0.13}},
                            "cardmarket": {"trend": 0.03, "trend-holo": 0.05}}}
        self.assertEqual(chase.pick_price(card)["variant"], "normal")
        del card["pricing"]["tcgplayer"]["normal"]
        p = chase.pick_price(card)
        self.assertEqual((p["variant"], p["usd"], p["eur"]), ("reverse-holofoil", 0.22, 0.05))
        empty = chase.pick_price({"pricing": {"tcgplayer": None, "cardmarket": None}})
        self.assertEqual((empty["variant"], empty["usd"], empty["eur"]), ("", None, None))

    def test_secret_rares_are_numbered_above_the_official_count(self):
        self.assertTrue(chase.is_secret("161", 131))
        self.assertFalse(chase.is_secret("131", 131))
        self.assertFalse(chase.is_secret("006", 131))
        self.assertFalse(chase.is_secret("TG01", 30))
        self.assertFalse(chase.is_secret("161", None))

    def test_pull_rates_in_three_spellings(self):
        self.assertAlmostEqual(chase.chance_per_pack({"one_in": 45}), 1 / 45.0)
        self.assertAlmostEqual(chase.chance_per_pack({"per_pack": 0.022}), 0.022)
        self.assertAlmostEqual(chase.chance_per_pack(180), 1 / 180.0)
        self.assertAlmostEqual(chase.chance_per_pack(0.5), 0.5)
        self.assertIsNone(chase.chance_per_pack({"one_in": None}))
        self.assertIsNone(chase.chance_per_pack(None))

    def test_expected_value_is_chance_times_tier_average(self):
        tiers = {"A": [{"usd": 100.0}, {"usd": 50.0}, {"usd": None}],
                 "B": [{"usd": 2.0}, {"usd": 4.0}],
                 "C": [{"usd": None}]}
        res = chase.expected_value(tiers, {"A": {"one_in": 50}, "B": {"per_pack": 0.25},
                                           "C": {"one_in": 10}, "D": {"one_in": None}})
        self.assertAlmostEqual(res["ev"], 75.0 / 50 + 3.0 * 0.25)
        a = res["rows"][0]
        self.assertEqual((a["cards"], a["priced"], a["avg_usd"]), (3, 2, 75.0))
        self.assertEqual(res["left_out"], ["C (no cards with a price)", "D (no published rate)"])

    def test_ranking_puts_unpriced_cards_last(self):
        cards = [{"id": "a", "usd": None}, {"id": "b", "usd": 5.0}, {"id": "c", "usd": 50.0}]
        self.assertEqual([c["id"] for c in chase.rank_cards(cards)], ["c", "b", "a"])
        self.assertEqual([c["id"] for c in chase.rank_cards(cards, 1)], ["c"])

    def test_tier_urls_use_exact_match_and_match_the_cache(self):
        url = chase.tier_url("sv08.5", "Special illustration rare")
        self.assertIn("set.id=eq:sv08.5&rarity=eq:Special%20illustration%20rare", url)
        self.assertEqual(chase.cache_key(url),
                         "en_cards_set.id=eq_sv08.5_rarity=eq_Special_illustration_rare.json")


class PrismaticEvolutions(Base):
    def test_scan_finds_the_rare_tiers(self):
        info, found = chase.scan_set("sv08.5", chase.CHASE_TIERS, self.cache)
        self.assertEqual(info["name"], "Prismatic Evolutions")
        self.assertEqual((info["official"], info["total"], info["release"]), (131, 180, "2025-01-17"))
        self.assertEqual(dict((t, len(c)) for t, c in found.items()),
                         {"Hyper rare": 5, "Special illustration rare": 6, "Ultra Rare": 3,
                          "ACE SPEC Rare": 2, "Double rare": 3})

    def test_umbreon_tops_the_chase_list(self):
        info, found = chase.scan_set("sv08.5", chase.CHASE_TIERS, self.cache)
        top = chase.rank_cards([c for cs in found.values() for c in cs], 3)
        self.assertEqual([(c["id"], c["name"], c["usd"]) for c in top],
                         [("sv08.5-161", "Umbreon ex", 1077.81), ("sv08.5-156", "Sylveon ex", 340.32),
                          ("sv08.5-144", "Leafeon ex", 236.42)])
        self.assertTrue(all(c["secret"] for c in top))
        self.assertEqual(top[0]["rarity"], "Special illustration rare")
        text = chase.render_set(info, found, 3)
        self.assertIn("Umbreon ex", text)
        self.assertIn("1,077.81", text)
        self.assertIn("SECRET", text)

    def test_set_command_json(self):
        code, out, _ = run("set", "sv08.5", "--dir", self.dir, "--top", "2", "--json")
        self.assertEqual(code, 0)
        res = json.loads(out)
        self.assertEqual([c["id"] for c in res["top"]], ["sv08.5-161", "sv08.5-156"])
        self.assertEqual(res["tiers"]["Hyper rare"], 5)

    def test_tiers_command_needs_no_prices(self):
        code, out, _ = run("tiers", "sv08.5", "--dir", self.dir)
        self.assertEqual(code, 0)
        self.assertIn("Special illustration rare", out)
        self.assertFalse(any("/cards/sv08.5-" in u for u in self.calls))

    def test_expected_value_per_pack_with_the_example_rates(self):
        code, out, _ = run("ev", "sv08.5", "--dir", self.dir, "--rates", RATES,
                           "--pack-price", "4.99", "--json")
        self.assertEqual(code, 0)
        res = json.loads(out)
        sir = [1077.81, 340.32, 236.42, 206.79, 206.0, 14.32]
        hyper = [4.39, 7.71, 6.89, 38.69, 7.79]
        rows = dict((r["tier"], r) for r in res["rows"])
        self.assertAlmostEqual(rows["Special illustration rare"]["avg_usd"], sum(sir) / 6)
        self.assertAlmostEqual(rows["Hyper rare"]["ev_usd"], sum(hyper) / 5 / 180)
        self.assertIsNone(rows["Double rare"]["ev_usd"])
        self.assertEqual(res["left_out"], ["Double rare (no published rate)"])
        total = sum(r["ev_usd"] for r in res["rows"] if r["ev_usd"] is not None)
        self.assertAlmostEqual(res["ev"], total)
        self.assertAlmostEqual(res["ev_pct_of_pack_price"], 100 * total / 4.99)
        code, text, _ = run("ev", "sv08.5", "--dir", self.dir, "--rates", RATES, "--pack-price", "4.99")
        self.assertIn("ESTIMATES", text)
        self.assertIn("Not financial advice", text)

    def test_ev_warns_when_the_rates_are_for_another_set(self):
        rates = os.path.join(self.tmp, "r.json")
        with open(rates, "w") as fh:
            json.dump({"set": "me06", "rates": {"Hyper rare": {"one_in": 100}}}, fh)
        code, _, err = run("ev", "sv08.5", "--dir", self.dir, "--rates", rates)
        self.assertEqual(code, 0)
        self.assertIn("rates for me06", err)


class Politeness(Base):
    def test_prices_expire_after_a_day_set_lists_after_a_week(self):
        chase.scan_set("sv08.5", ["Hyper rare"], self.cache)
        n = len(self.calls)
        folder = os.path.join(self.cache, "tcgdex")
        two_days = time.time() - 2 * chase.DAY
        for name in os.listdir(folder):
            os.utime(os.path.join(folder, name), (two_days, two_days))
        self.calls[:] = []
        chase.scan_set("sv08.5", ["Hyper rare"], self.cache)
        self.assertEqual(len(self.calls), 5)          # the five cards, not the set or the tier
        self.assertTrue(all("/cards/sv08.5-" in u for u in self.calls))
        self.assertEqual(n, 7)

    def test_a_429_stops_the_scan(self):
        def blocked(url, headers=None):
            raise chase.HttpError(429, url)
        chase.http_get = blocked
        code, _, err = run("set", "sv08.5", "--dir", self.dir)
        self.assertEqual(code, 1)
        self.assertIn("429", err)
        self.assertIn("Stopping", err)


class Example(unittest.TestCase):
    def test_rates_example_is_labelled_and_sourced(self):
        with open(RATES, encoding="utf-8") as fh:
            doc = json.load(fh)
        self.assertIn("ESTIMATES", doc["label"])
        self.assertIn("ESTIMATES", doc["_note"])
        self.assertTrue(doc["source"].startswith("https://"))
        self.assertEqual(doc["set"], "sv08.5")
        self.assertTrue(set(doc["rates"]) <= TCGDEX_RARITIES)
        self.assertEqual(doc["rates"]["Special illustration rare"], {"one_in": 45})
        self.assertIsNone(doc["rates"]["Double rare"]["one_in"])


class AuditFixes2(Base):
    def test_broken_cache_file_is_a_miss(self):
        url = chase.set_url("sv08.5")
        path = os.path.join(self.cache, "tcgdex", chase.cache_key(url))
        os.makedirs(os.path.dirname(path))
        with open(path, "w") as fh:
            fh.write("{half")
        self.assertEqual(chase.fetch_json(url, self.cache)["id"], "sv08.5")
        self.assertEqual(os.listdir(os.path.dirname(path)), [chase.cache_key(url)])

    def test_bad_rates_are_refused(self):
        for rate in ({"per_pack": 0}, {"per_pack": 1.5}, {"one_in": 0.5}):
            with self.assertRaises(chase.ChaseError):
                chase.chance_per_pack(rate)
        self.assertEqual(chase.chance_per_pack({"per_pack": 1}), 1.0)

    def test_missing_rates_file_is_a_clear_error(self):
        code, _, err = run("ev", "sv08.5", "--dir", self.dir, "--rates", os.path.join(self.tmp, "nope.json"))
        self.assertNotEqual(code, 0)
        self.assertIn("no rates file", err)
        self.assertNotIn("Traceback", err)


class StuckCache(Base):
    def test_a_cache_that_cannot_be_saved_does_not_stop_the_scan(self):
        path = os.path.join(self.cache, "tcgdex", "en_sets_sv08.5.json")
        os.makedirs(path)                                                # like a file OneDrive holds: it can't be opened
        self.assertEqual(chase.fetch_json(chase.set_url("sv08.5"), self.cache)["id"], "sv08.5")
        self.assertEqual(os.listdir(os.path.dirname(path)), ["en_sets_sv08.5.json"])


class HeldCache(Base):
    def test_a_cache_file_another_program_holds_is_a_miss(self):
        import unittest.mock
        cache = os.path.join(self.dir, "cache")
        url = chase.set_url("sv08.5")
        self.assertEqual(chase.fetch_json(url, cache)["id"], "sv08.5")
        real = open

        def held(path, mode="r", *a, **k):
            if str(path).startswith(cache) and mode == "rb":
                raise PermissionError("in use")
            return real(path, mode, *a, **k)
        del self.calls[:]
        with unittest.mock.patch("builtins.open", held):
            self.assertEqual(chase.fetch_json(url, cache)["id"], "sv08.5")
        self.assertEqual(len(self.calls), 1)                             # asked again instead of stopping


if __name__ == "__main__":
    unittest.main()
