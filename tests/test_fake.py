import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

from _load import load, ROOT, FIX

fake = load("card-fake", "fakecheck")

F = os.path.join(FIX, "card-fake")


def fixture(name):
    with open(os.path.join(F, name), encoding="utf-8") as fh:
        return json.load(fh)


SET = fixture("set-sv08.5.json")
CARD = fixture("card-sv08.5-161.json")
SETS = fixture("sets.json")
ROUTES = {
    "https://api.tcgdex.net/v2/en/sets/sv08.5": SET,
    "https://api.tcgdex.net/v2/en/sets": SETS,
    "https://api.tcgdex.net/v2/en/cards/sv08.5-161": CARD,
}


class FakeNet(object):
    """Stands in for fakecheck.http_get: serves the fixtures, counts calls."""

    def __init__(self, routes=None, status=None):
        self.routes = routes if routes is not None else ROUTES
        self.status = status
        self.calls = []

    def __call__(self, url, headers=None):
        self.calls.append(url)
        if self.status in (403, 429):
            raise fake.Blocked("api.tcgdex.net answered %d" % self.status)
        if url not in self.routes:
            raise fake.NotFound("not found: %s" % url)
        return json.dumps(self.routes[url]).encode("utf-8")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.dir = os.path.join(self.tmp, "cards")
        self.real = fake.http_get
        self.net = FakeNet()
        fake.http_get = self.net

    def tearDown(self):
        fake.http_get = self.real
        shutil.rmtree(self.tmp)

    def codes(self, res):
        return [f["code"] for f in res["flags"]]


class Numbers(unittest.TestCase):
    def test_parse(self):
        p = fake.parse_number("161/131")
        self.assertEqual((p["prefix"], p["n"], p["d"]), ("", 161, 131))
        self.assertEqual(fake.parse_number("#161")["n"], 161)
        self.assertEqual(fake.parse_number("161 / 131")["d"], 131)
        tg = fake.parse_number("TG05/TG30")
        self.assertEqual((tg["prefix"], tg["n"], tg["dprefix"], tg["d"]), ("TG", 5, "TG", 30))
        self.assertEqual(fake.parse_number("009/131")["n"], 9)
        with self.assertRaises(fake.FakeError):
            fake.parse_number("umbreon")

    def test_find_number_in_a_title(self):
        self.assertEqual(fake.find_number("Umbreon ex 161/131 Prismatic Evolutions"), "161/131")
        self.assertEqual(fake.find_number("Charizard GG70/GG70 Crown Zenith"), "GG70/GG70")
        self.assertIsNone(fake.find_number("Umbreon ex Prismatic 2025"))

    def test_umbreon_is_a_valid_secret_rare(self):
        res = fake.judge_number(fake.parse_number("161/131"), SET, "Umbreon ex")
        self.assertEqual(res["status"], "valid")
        self.assertTrue(res["secret"])
        self.assertEqual(res["card"]["name"], "Umbreon ex")
        self.assertIs(res["name_match"], True)
        self.assertEqual(res["flags"], [])
        self.assertEqual((res["official"], res["total"]), (131, 180))

    def test_regular_number_is_not_secret(self):
        res = fake.judge_number(fake.parse_number("001/131"), SET, "Exeggcute")
        self.assertEqual(res["status"], "valid")
        self.assertFalse(res["secret"])

    def test_above_the_total_is_impossible(self):
        res = fake.judge_number(fake.parse_number("181/131"), SET)
        self.assertEqual(res["status"], "impossible")
        self.assertEqual(res["flags"][0]["weight"], 40)
        self.assertIn("cannot exist", res["flags"][0]["reason"])
        self.assertEqual(fake.judge_number(fake.parse_number("000/131"), SET)["status"], "impossible")

    def test_wrong_printed_total(self):
        res = fake.judge_number(fake.parse_number("161/130"), SET, "Umbreon ex")
        self.assertEqual(res["status"], "valid")
        self.assertEqual([f["code"] for f in res["flags"]], ["printed total"])
        self.assertIn("/131", res["flags"][0]["reason"])

    def test_wrong_name_at_that_number(self):
        res = fake.judge_number(fake.parse_number("161/131"), SET, "Sylveon ex")
        self.assertIs(res["name_match"], False)
        self.assertIn("is Umbreon ex, not Sylveon ex", res["flags"][0]["reason"])
        for ok in ("UMBREON EX", "Umbreon-ex", "Umbreon ex SIR"):
            self.assertIs(fake.judge_number(fake.parse_number("161/131"), SET, ok)["name_match"], True, ok)

    def test_gallery_numbers_live_in_their_own_set(self):
        res = fake.judge_number(fake.parse_number("TG05/TG30"), SET)
        self.assertEqual(res["status"], "not-in-set")
        self.assertIn("swsh9tg", res["flags"][0]["reason"])


class Network(Base):
    def test_check_number_fetches_once_then_uses_the_cache(self):
        res = fake.check_number("161/131", "sv08.5", "Umbreon ex", self.dir)
        self.assertEqual(res["card"]["rarity"], "Special illustration rare")
        self.assertEqual(res["card"]["market"]["price"], 1077.81)
        self.assertEqual(len(self.net.calls), 2)
        self.assertTrue(os.path.exists(os.path.join(self.dir, "cache", "tcgdex", "en_sets_sv08.5.json")))
        fake.check_number("161/131", "sv08.5", "Umbreon ex", self.dir)
        self.assertEqual(len(self.net.calls), 2)

    def test_set_by_name(self):
        res = fake.check_number("161", "Prismatic Evolutions", None, self.dir, with_card=False)
        self.assertEqual(res["set_id"], "sv08.5")
        self.assertIn("https://api.tcgdex.net/v2/en/sets", self.net.calls)
        with self.assertRaises(fake.FakeError) as ctx:
            fake.resolve_set("Gallery", self.dir)
        self.assertIn("swsh9tg", str(ctx.exception))
        with self.assertRaises(fake.FakeError):
            fake.resolve_set("Not A Real Set", self.dir)

    def test_a_block_stops_the_run_without_retrying(self):
        fake.http_get = net = FakeNet(status=429)
        with self.assertRaises(fake.Blocked):
            fake.check_number("161/131", "sv08.5", None, self.dir)
        self.assertEqual(len(net.calls), 1)

    def test_user_agent_and_timeout(self):
        self.assertIn("card-skill/1.0", fake.UA)
        self.assertEqual(fake.TIMEOUT, 20)


class Listings(Base):
    def test_the_scam_listing_scores_high(self):
        res = fake.run_listing(fixture("listing-scam.json"), self.dir)
        self.assertEqual(res["score"], 100)
        self.assertEqual(res["band"], "high")
        for code in ("price", "payment", "contact", "seller", "new account", "new seller, big item"):
            self.assertIn(code, self.codes(res))
        price = [f for f in res["flags"] if f["code"] == "price"][0]
        self.assertEqual(price["weight"], 45)
        self.assertIn("18% of the $1,077.81 market", price["reason"])
        pay = [f for f in res["flags"] if f["code"] == "payment"][0]
        self.assertIn('"zelle", "friends and family"', pay["reason"])
        self.assertEqual(res["number_check"]["card"]["name"], "Umbreon ex")

    def test_the_clean_listing_scores_low_but_promises_nothing(self):
        res = fake.run_listing(fixture("listing-clean.json"), self.dir, offline=True)
        self.assertEqual(res["score"], 0)
        self.assertEqual(res["band"], "low")
        self.assertEqual(self.net.calls, [])
        text = fake.listing_report(res)
        self.assertIn("not a guarantee", text)
        self.assertIn("never Friends & Family", text)

    def test_price_thresholds(self):
        def w(price):
            res = fake.score_listing({"title": "x", "price": price, "market": 100, "seller_feedback": 500})
            return sum(f["weight"] for f in res["flags"] if f["code"] == "price")
        self.assertEqual([w(25), w(45), w(60), w(80), w(90)], [45, 35, 20, 8, 0])
        res = fake.score_listing({"title": "x", "price": 50})
        self.assertTrue(any("no market price" in n for n in res["notes"]))

    def test_fake_words_and_negation(self):
        res = fake.score_listing({"title": "Charizard proxy orica custom gold metal card", "seller_feedback": 500})
        for code in ("proxy", "orica", "custom", "metal/gold"):
            self.assertIn(code, self.codes(res))
        res = fake.score_listing({"title": "Umbreon ex", "text": "100% authentic, not a proxy, no fakes",
                                  "seller_feedback": 500})
        self.assertNotIn("proxy", self.codes(res))
        self.assertNotIn("fake word", self.codes(res))
        self.assertTrue(any("proxy" in n for n in res["notes"]))
        res = fake.score_listing({"title": "Umbreon ex (not original)", "seller_feedback": 500})
        self.assertIn("not official", self.codes(res))

    def test_sealed_signs_and_overseas(self):
        res = fake.score_listing(fixture("listing-sealed.json"))
        for code in ("no shrink", "overseas", "unsearched", "price"):
            self.assertIn(code, self.codes(res))
        jp = dict(fixture("listing-sealed.json"), title="Terastal Festival booster box Japanese", ships_from="Japan")
        self.assertNotIn("overseas", self.codes(fake.score_listing(jp)))
        home = dict(fixture("listing-sealed.json"), ships_from="United States")
        self.assertNotIn("overseas", self.codes(fake.score_listing(home)))
        res = fake.score_listing({"title": "Booster box resealed, weighed packs", "seller_feedback": 500})
        self.assertIn("resealed", self.codes(res))
        self.assertIn("weighed", self.codes(res))

    def test_home_country_comes_from_config(self):
        os.makedirs(self.dir)
        with open(os.path.join(self.dir, "config.json"), "w") as fh:
            json.dump({"fake": {"home_country": "Hong Kong"}}, fh)
        res = fake.run_listing(fixture("listing-sealed.json"), self.dir, offline=True)
        self.assertNotIn("overseas", self.codes(res))

    def test_stock_photos_and_graded_without_cert(self):
        res = fake.score_listing({"title": "Umbreon ex", "stock_photo": True, "seller_feedback": 500})
        self.assertIn("photos", self.codes(res))
        res = fake.score_listing({"title": "Umbreon ex PSA 10", "seller_feedback": 500})
        self.assertIn("graded", self.codes(res))
        res = fake.score_listing({"title": "Umbreon ex PSA 10", "cert": "123456789", "seller_feedback": 500})
        self.assertNotIn("graded", self.codes(res))
        res = fake.score_listing({"title": "Umbreon ex raw, not graded", "seller_feedback": 500})
        self.assertNotIn("graded", self.codes(res))

    def test_seller_age_from_a_join_date(self):
        res = fake.score_listing({"title": "x", "seller_feedback": 500, "seller_since": "2026-11-20"},
                                 today="2026-12-02")
        self.assertIn("12 days old", " ".join(f["reason"] for f in res["flags"]))

    def test_impossible_number_feeds_the_score(self):
        L = {"title": "Umbreon ex 191/131 Prismatic Evolutions", "set": "sv08.5", "seller_feedback": 500}
        res = fake.run_listing(L, self.dir)
        self.assertIn("number", self.codes(res))
        self.assertEqual(res["number_check"]["status"], "impossible")

    def test_market_from_card_price_csv_first(self):
        os.makedirs(self.dir)
        with open(os.path.join(self.dir, "prices.csv"), "w") as fh:
            fh.write("date,item_id,name,kind,variant,source,price_usd,price_eur\n"
                     "2026-11-30,sv08.5-161,Umbreon ex,card,holofoil,tcgplayer-market,1050.00,\n"
                     "2026-12-01,sv08.5-161,Umbreon ex,card,holofoil,tcgplayer-market,1060.00,\n")
        res = fake.run_listing(fixture("listing-scam.json"), self.dir)
        self.assertEqual(res["market"], 1060.0)


class Cli(Base):
    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = fake.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_number_command(self):
        code, out, _ = self.run_cli(["--dir", self.dir, "number", "161/131", "--set", "sv08.5", "--name", "Umbreon ex"])
        self.assertEqual(code, 0)
        self.assertIn("161/131: VALID (secret rare)", out)
        self.assertIn("Umbreon ex (Special illustration rare, sv08.5-161)", out)
        code, out, _ = self.run_cli(["--dir", self.dir, "number", "181/131", "--set", "sv08.5"])
        self.assertEqual(code, 1)
        self.assertIn("IMPOSSIBLE", out)

    def test_listing_command_file_and_flags(self):
        code, out, _ = self.run_cli(["--dir", self.dir, "listing", os.path.join(F, "listing-scam.json")])
        self.assertEqual(code, 0)
        self.assertIn("Risk 100/100: HIGH", out)
        code, out, _ = self.run_cli(["--dir", self.dir, "--json", "listing", "--title", "Umbreon ex",
                                     "--price", "900", "--market", "1000", "--seller-feedback", "300", "--offline"])
        self.assertEqual(json.loads(out)["score"], 0)
        code, _, err = self.run_cli(["--dir", self.dir, "listing"])
        self.assertEqual(code, 1)
        self.assertIn("--title", err)


class AuditFixes2(Base):
    def test_broken_cache_file_is_a_miss_and_is_rewritten(self):
        path = os.path.join(self.dir, "cache", "tcgdex", "en_sets_sv08.5.json")
        os.makedirs(os.path.dirname(path))
        with open(path, "w") as fh:
            fh.write("{half")
        doc, _ = fake.get_json("https://api.tcgdex.net/v2/en/sets/sv08.5", os.path.join(self.dir, "cache"), 999)
        self.assertEqual(doc["id"], SET["id"])
        with open(path, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["id"], SET["id"])
        self.assertEqual(os.listdir(os.path.dirname(path)), ["en_sets_sv08.5.json"])

    def test_negation_stays_in_its_sentence(self):
        self.assertIn("proxy", self.codes(fake.score_listing({"title": "No returns. Proxy card"})))
        self.assertNotIn("proxy", self.codes(fake.score_listing({"title": "not a proxy"})))

    def test_full_us_address_is_home(self):
        self.assertEqual(fake.country("Los Angeles, California, United States"), "US")

    def test_sealed_must_be_true_not_a_string(self):
        res = fake.score_listing({"title": "ETB no shrink", "sealed": "false"})
        self.assertNotIn("no shrink", self.codes(res))

    def test_listing_that_is_not_an_object(self):
        with self.assertRaises(fake.FakeError):
            fake.run_listing([1, 2], self.dir, offline=True)


if __name__ == "__main__":
    unittest.main()
