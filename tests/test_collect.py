import datetime
import io
import json
import os
import shutil
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout

from _load import load, FIX

binder = load("card-collect", "binder")
FX = os.path.join(FIX, "card-collect")
D = datetime.date
TODAY = D(2026, 12, 2)


def fixture(name):
    with open(os.path.join(FX, name), encoding="utf-8") as fh:
        return json.load(fh)


def collection():
    return binder.read_csv(os.path.join(FX, "collection.csv"))


def prices():
    return binder.read_prices(os.path.join(FX, "prices.csv"))


class FakeTCGdex(object):
    """Stands in for binder.http_get: serves the real responses saved in the fixtures."""

    def __init__(self):
        self.calls = []

    def __call__(self, url, headers=None):
        self.calls.append(url)
        tail = url.split("/v2/en/")[1]
        kind, key = tail.split("/", 1)
        name = "tcgdex-%s-%s.json" % ("card" if kind == "cards" else "set", key)
        path = os.path.join(FX, name)
        if not os.path.exists(path):
            raise binder.CollectError("not found on TCGdex: %s" % url)
        with open(path, "rb") as fh:
            return fh.read()


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = binder.main(args)
    return code, out.getvalue(), err.getvalue()


class Lookup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.d = os.path.join(self.tmp, "cards")
        self.fake = FakeTCGdex()
        self._get = binder.http_get
        binder.http_get = self.fake

    def tearDown(self):
        binder.http_get = self._get
        shutil.rmtree(self.tmp)

    def test_card_fields_from_a_real_tcgdex_card(self):
        f = binder.card_fields(fixture("tcgdex-card-sv08.5-161.json"))
        self.assertEqual((f["name"], f["set"], f["rarity"], f["variant"]),
                         ("Umbreon ex", "Prismatic Evolutions", "Special illustration rare", "holofoil"))

    def test_add_looks_the_card_up_once_then_uses_the_cache(self):
        code, out, _ = run(["--dir", self.d, "--today", "2026-12-02", "add", "sv08.5-161", "--cost", "760",
                            "--bought-on", "2026-04-18", "--store", "eBay"])
        self.assertEqual(code, 0)
        self.assertIn("Added 1 x Umbreon ex (Prismatic Evolutions, sv08.5-161", out)
        rows = binder.read_csv(os.path.join(self.d, "collection.csv"))
        self.assertEqual(rows[0]["variant"], "holofoil")
        self.assertEqual(rows[0]["cost_each"], "760.00")
        self.assertTrue(os.path.exists(os.path.join(self.d, "cache", "collect-card-sv08.5-161.json")))
        self.assertEqual(self.fake.calls, ["https://api.tcgdex.net/v2/en/cards/sv08.5-161"])
        run(["--dir", self.d, "add", "sv08.5-161", "--cost", "800"])
        self.assertEqual(len(self.fake.calls), 1)
        self.assertEqual(len(binder.read_csv(os.path.join(self.d, "collection.csv"))), 2)

    def test_sealed_and_offline_adds_need_a_name(self):
        code, _, err = run(["--dir", self.d, "add", "sealed/delta-reign-etb", "--cost", "53.99"])
        self.assertEqual(code, 1)
        self.assertIn("pass --name", err)
        code, _, _ = run(["--dir", self.d, "add", "sealed/delta-reign-etb", "--cost", "53.99", "--qty", "2",
                          "--name", "Delta Reign Elite Trainer Box"])
        self.assertEqual(code, 0)
        self.assertEqual(self.fake.calls, [])
        code, _, err = run(["--dir", self.d, "add", "sv08.5-161", "--cost", "1", "--offline"])
        self.assertEqual(code, 1)
        self.assertEqual(self.fake.calls, [])

    def test_a_stale_cache_beats_a_failed_fetch(self):
        run(["--dir", self.d, "add", "sv08.5-161", "--cost", "760"])
        path = os.path.join(self.d, "cache", "collect-card-sv08.5-161.json")
        os.utime(path, (0, 0))

        def down(url, headers=None):
            raise binder.CollectError("could not reach api.tcgdex.net")
        binder.http_get = down
        self.assertEqual(binder.card_info(self.d, "sv08.5-161")["name"], "Umbreon ex")
        with self.assertRaises(binder.CollectError):
            binder.card_info(self.d, "sv08.5-167")

    def test_set_completion_against_the_real_set_list(self):
        p = binder.set_progress(binder.set_info(self.d, "sv08.5"), collection())
        self.assertEqual((p["name"], p["total"], p["official"]), ("Prismatic Evolutions", 180, 131))
        self.assertEqual([c["id"] for c in p["owned"]], ["sv08.5-161", "sv08.5-167"])
        self.assertEqual((len(p["missing"]), p["owned_main"]), (178, 0))
        self.assertEqual(p["pct"], 1.1)
        code, out, _ = run(["--dir", self.d, "set", "sv08.5"])
        self.assertIn("you own 0 of 180 cards", out)


class NetworkDoor(unittest.TestCase):
    def test_it_stops_on_429_and_says_so(self):
        real = binder.urllib.request.urlopen

        def blocked(req, timeout=None):
            self.assertIn("card-skill/1.0", req.get_header("User-agent"))
            self.assertEqual(timeout, 20)
            raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {}, None)
        binder.urllib.request.urlopen = blocked
        try:
            with self.assertRaises(binder.CollectError) as cm:
                binder.http_get("https://api.tcgdex.net/v2/en/cards/sv08.5-161")
        finally:
            binder.urllib.request.urlopen = real
        self.assertIn("429", str(cm.exception))
        self.assertIn("no retries", str(cm.exception))


class Rows(unittest.TestCase):
    def test_ids_and_values_are_checked(self):
        ok = binder.new_row("sv08.5-161", 1, 760, TODAY, name="Umbreon ex")
        self.assertEqual((ok["kind"], ok["status"], ok["bought_on"]), ("card", "held", "2026-12-02"))
        self.assertEqual(binder.new_row("sealed/delta-reign-etb", 2, 53.99, TODAY, name="x")["kind"], "sealed")
        for bad in (("Umbreon", 1, 1), ("sealed/Delta Reign", 1, 1), ("sv08.5-161", 0, 1), ("sv08.5-161", 1, -5)):
            with self.assertRaises(binder.CollectError, msg=str(bad)):
                binder.new_row(bad[0], bad[1], bad[2], TODAY, name="x")
        with self.assertRaises(binder.CollectError):
            binder.new_row("sv08.5-161", 1, 1, TODAY, name="x", status="sold")

    def test_set_ids_can_hold_hyphens(self):
        # TCGdex set ids like 30th-c (30th Celebration: Classic Collection) and tk-dp-m (a trainer kit)
        for iid in ("30th-c-006", "tk-dp-m-2", "sv08.5-161"):
            self.assertEqual(binder.new_row(iid, 1, 0, TODAY, name="x")["item_id"], iid)
        for bad in ("-006", "30th-c-", "30th c-006"):
            with self.assertRaises(binder.CollectError, msg=bad):
                binder.new_row(bad, 1, 0, TODAY, name="x")


class Value(unittest.TestCase):
    def test_the_example_binder(self):
        v = binder.valuation(collection(), prices(), TODAY)
        t = v["totals"]
        self.assertEqual((t["items"], t["cost"], t["value"], t["gain"]), (4, 1242.98, 1675.9, 432.92))
        umb = [x for x in v["rows"] if x["item_id"] == "sv08.5-161"][0]
        self.assertEqual((umb["price"], umb["price_date"], umb["source"]), (1077.81, "2026-12-02", "tcgplayer-market"))
        self.assertEqual(umb["gain"], 317.81)
        etb = [x for x in v["rows"] if x["item_id"] == "sealed/delta-reign-etb"][0]
        self.assertEqual((etb["qty"], etb["value"]), (2, 155.04))

    def test_unpriced_items_are_listed_not_guessed(self):
        coll = collection() + [{"item_id": "sv08.5-028", "name": "Pikachu ex", "kind": "card", "qty": "1",
                                "cost_each": "2.00", "status": "held"}]
        v = binder.valuation(coll, prices(), TODAY)
        self.assertEqual([x["item_id"] for x in v["unpriced"]], ["sv08.5-028"])
        self.assertEqual(v["totals"]["value"], 1675.9)
        self.assertIn("Unpriced", binder.value_report(v, TODAY))

    def test_newest_price_and_source_order(self):
        rows = prices() + [
            {"date": D(2026, 12, 2), "item_id": "sv08.5-161", "variant": "", "source": "user", "price": 999.0},
            {"date": D(2026, 12, 3), "item_id": "sv08.5-167", "variant": "", "source": "ebay-sold", "price": 150.0}]
        self.assertEqual(binder.latest_price(rows, "sv08.5-161")[:3], (1077.81, D(2026, 12, 2), "tcgplayer-market"))
        self.assertEqual(binder.latest_price(rows, "sv08.5-167")[:3], (150.0, D(2026, 12, 3), "ebay-sold"))

    def test_graded_cards_use_their_grade(self):
        rows = prices() + [{"date": D(2026, 11, 30), "item_id": "sv08.5-161", "variant": "PSA 10",
                            "source": "ebay-sold", "price": 2100.0}]
        self.assertEqual(binder.latest_price(rows, "sv08.5-161", grade="PSA 10")[0], 2100.0)
        self.assertEqual(binder.latest_price(rows, "sv08.5-161")[0], 1077.81)
        p = binder.latest_price(prices(), "sv08.5-161", grade="PSA 10")
        self.assertTrue(p[3])

    def test_sold_rows_count_as_realized(self):
        coll = collection() + [{"item_id": "me06-138", "name": "Mega Rayquaza ex", "qty": "1", "cost_each": "280",
                                "status": "sold", "sold_on": "2026-12-01", "sold_price": "320"}]
        v = binder.valuation(coll, prices(), TODAY)
        self.assertEqual((v["totals"]["realized"], v["totals"]["sold_rows"]), (40.0, 1))

    def test_stale_prices_are_noted(self):
        v = binder.valuation(collection(), prices(), D(2027, 1, 10))
        self.assertTrue(all(x["stale_days"] == 39 for x in v["rows"]))


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.d = os.path.join(self.tmp, "cards")
        os.makedirs(self.d)
        for f in ("collection.csv", "prices.csv"):
            shutil.copy(os.path.join(FX, f), os.path.join(self.d, f))

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_value_top_list_export(self):
        code, out, _ = run(["--dir", self.d, "--today", "2026-12-02", "value"])
        self.assertEqual(code, 0)
        self.assertIn("cost $1,242.98, value $1,675.90, gain +$432.92 (+34.8%)", out)
        self.assertIn("Not financial advice", out)
        code, out, _ = run(["--dir", self.d, "--json", "top", "2"])
        self.assertEqual([x["item_id"] for x in json.loads(out)], ["sv08.5-161", "me06-138"])
        code, out, _ = run(["--dir", self.d, "--json", "top", "1", "--by", "gain"])
        self.assertEqual(json.loads(out)[0]["item_id"], "sv08.5-161")
        code, out, _ = run(["--dir", self.d, "list", "--status", "held"])
        self.assertIn("4 rows.", out)
        dest = os.path.join(self.tmp, "binder.csv")
        code, out, _ = run(["--dir", self.d, "--today", "2026-12-02", "export", "--csv", dest])
        rows = binder.read_csv(dest)
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[0]["value"], "1077.81")


class AuditFixes(unittest.TestCase):
    def test_csv_with_excel_bom(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        p = os.path.join(d, "c.csv")
        with open(p, "w", encoding="utf-8-sig", newline="") as fh:
            fh.write("item_id,name\nx,Pikachu\n")
        self.assertEqual(binder.read_csv(p)[0]["item_id"], "x")

    def test_latest_price_averages_the_newest_day(self):
        rows = [{"date": "2026-12-02", "item_id": "a", "variant": "holofoil", "source": "ebay-sold", "price": p}
                for p in (10.0, 20.0)]
        rows.append({"date": "2026-12-01", "item_id": "a", "variant": "holofoil", "source": "user", "price": 99.0})
        self.assertEqual(binder.latest_price(rows, "a"), (15.0, "2026-12-02", "ebay-sold", False))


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
        with tempfile.TemporaryDirectory() as d, unittest.mock.patch.object(binder.os, "replace", flaky), \
                unittest.mock.patch.object(binder.time, "sleep", lambda s: None):
            path = os.path.join(d, "f")
            binder.write_csv(path, [{"a": "1"}], ["a"])
            self.assertTrue(os.path.exists(path))
            self.assertEqual(len(srcs), 3)
            self.assertTrue(srcs[0].endswith(".%d.tmp" % os.getpid()))


class AddLock(unittest.TestCase):
    def test_add_holds_the_data_lock_while_it_writes(self):
        import unittest.mock
        real, seen = binder.write_csv, []

        def spy(path, rows, fields):
            seen.append(os.path.exists(os.path.join(os.path.dirname(path), ".lock")))
            return real(path, rows, fields)
        with tempfile.TemporaryDirectory() as d, unittest.mock.patch.object(binder, "write_csv", spy):
            with redirect_stdout(io.StringIO()):
                code = binder.main(["--dir", d, "add", "sealed/x", "--cost", "5", "--name", "X", "--offline"])
            self.assertEqual((code, seen), (0, [True]))
            self.assertFalse(os.path.exists(os.path.join(d, ".lock")))


class Printings(unittest.TestCase):
    def row(self, variant, price, day=2, source="tcgplayer-market"):
        return {"date": D(2026, 12, day), "item_id": "x-1", "variant": variant, "source": source, "price": price}

    def test_a_raw_copy_is_never_priced_from_a_graded_sale(self):
        rows = [self.row("holofoil", 10.0, day=1), self.row("PSA 10", 900.0)]
        self.assertEqual(binder.latest_price(rows, "x-1", variant="holofoil")[0], 10.0)
        self.assertIsNone(binder.latest_price(rows[1:], "x-1", variant="holofoil"))

    def test_your_own_printing_decides_the_price(self):
        # yours has only an older Collectr price: another printing's fresh price is still not yours
        rows = [self.row("unlimited", 45.0, day=1, source="collectr"), self.row("1st-edition", 200.0)]
        self.assertEqual(binder.latest_price(rows, "x-1", variant="Unlimited")[:3], (45.0, D(2026, 12, 1), "collectr"))
        self.assertEqual(binder.latest_price(rows[1:], "x-1", variant="unlimited")[0], 200.0)

    def test_a_slab_with_no_graded_price_uses_its_own_printings_raw_price(self):
        rows = [self.row("unlimited", 45.0, day=1), self.row("1st-edition", 200.0, day=1), self.row("unlimited", 46.0)]
        self.assertEqual(binder.latest_price(rows, "x-1", grade="PSA 6", variant="1st-edition"),
                         (200.0, D(2026, 12, 1), "tcgplayer-market", True))


class Condition(unittest.TestCase):
    def price(self, note, source="tcgplayer-market", grade=""):
        rows = [{"date": D(2026, 12, 2), "item_id": "x-1", "variant": "holofoil", "source": source, "price": 40.0}]
        coll = [{"item_id": "x-1", "variant": "holofoil", "qty": "2", "cost_each": "0", "grade": grade, "note": note}]
        row = binder.valuation(coll, rows, TODAY)["rows"][0]
        return row["price"], row["value"], row["condition_pct"]

    def test_a_tagged_copy_is_a_share_of_the_near_mint_price(self):
        for note, pct in (("", 100), ("Condition: Near Mint", 100), ("condition: lp", 75),
                          ("Condition: Lightly Played", 75), ("Cosmos Holo; Condition: Moderately Played (Collectr)", 50),
                          ("Condition: Heavily Played (Collectr)", 30), ("Condition: Damaged", 15),
                          ("Condition: hpx", 100), ("bought from a damaged box", 100)):
            self.assertEqual(self.price(note), (40.0 * pct / 100, 80.0 * pct / 100, pct), note)

    def test_only_a_near_mint_price_is_reduced(self):
        for source in ("collectr", "ebay-sold", "user"):       # already the price of a copy like yours
            self.assertEqual(self.price("Condition: HP", source), (40.0, 80.0, 100), source)
        self.assertEqual(self.price("Condition: HP", grade="PSA 6"), (40.0, 80.0, 100))

    def test_value_says_so(self):
        rows = [{"date": D(2026, 12, 2), "item_id": "x-1", "variant": "", "source": "tcgplayer-market", "price": 40.0}]
        v = binder.valuation([{"item_id": "x-1", "name": "Dialga", "qty": "1", "note": "Condition: HP"}], rows, TODAY)
        self.assertIn("Note: x-1 is priced at 30% of near mint for its condition.", binder.value_report(v, TODAY))


class HandEdited(unittest.TestCase):
    def test_what_excel_and_you_changed_is_kept(self):
        self.assertEqual(binder.parse_date("1/5/2026"), D(2026, 1, 5))
        with self.assertRaises(binder.CollectError):
            binder.parse_date("24/12/2026")
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "collection.csv")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(",".join(binder.FIELDS) + ",box,\nsv08.5-161,Umbreon ex,card,,,1,760,4/18/2026,,,held,,,,A3,gift\n")
            with redirect_stdout(io.StringIO()):
                self.assertEqual(binder.main(["--dir", d, "add", "sealed/x-etb", "--cost", "50", "--name", "X"]), 0)
            self.assertEqual([(r.get("box"), r.get("")) for r in binder.read_csv(path)], [("A3", "gift"), ("", "")])

    def test_a_file_that_lost_its_column_names_is_left_alone(self):
        with tempfile.TemporaryDirectory() as d:
            path, row = os.path.join(d, "collection.csv"), "sv08.5-161,Umbreon ex,card,,,1,760,2026-04-18,,,held,,,\n"
            for hurt in ("\n" + ",".join(binder.FIELDS) + "\n" + row, "," * 13 + "\n" + row, row + row):
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(hurt)
                code, _, err = run(["--dir", d, "add", "sealed/x-etb", "--cost", "50", "--name", "X"])
                self.assertEqual((code, "column names" in err), (1, True), err)
                with open(path, encoding="utf-8") as fh:
                    self.assertEqual(fh.read(), hurt)

    def test_a_printing_is_named_the_way_its_prices_are(self):
        with tempfile.TemporaryDirectory() as d:
            for name in ("reverse", "Holo", "1st-edition"):
                self.assertEqual(run(["--dir", d, "add", "x-1", "--cost", "0", "--name", "X", "--variant", name, "--offline"])[0], 0)
            self.assertEqual([r["variant"] for r in binder.read_csv(os.path.join(d, "collection.csv"))],
                             ["reverse-holofoil", "holofoil", "1st-edition"])

    def test_a_cache_that_cannot_be_saved_does_not_stop_an_add(self):
        import unittest.mock
        with tempfile.TemporaryDirectory() as d, unittest.mock.patch.object(binder, "http_get", lambda url: b'{"id": "x-1"}'):
            open(os.path.join(d, "cache"), "w").close()                  # a file where the folder should be
            self.assertEqual(binder.card_info(d, "x-1")["id"], "x-1")
