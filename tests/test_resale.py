import datetime
import io
import json
import os
import shlex
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from _load import load, ROOT, FIX

resale = load("card-resale", "resale")
FX = os.path.join(FIX, "card-resale")
CFG_PATH = os.path.join(ROOT, "card-budget", "config.example.json")
BUDGET_PY = os.path.join(ROOT, "card-budget", "budget.py")
D = datetime.date


class StubBudget(object):
    """A minimal stand-in with card-budget's API (load_config, read_ledger, check_purchase).

    Used when card-budget/budget.py is not there; when it is, every planning test runs on both."""

    @staticmethod
    def load_config(data_dir):
        with open(os.path.join(data_dir, "config.json")) as fh:
            return json.load(fh)

    @staticmethod
    def read_ledger(path):
        rows = []
        for r in resale.read_csv(path):
            r = dict(r)
            r["amount"] = resale.num(r.get("amount"))
            rows.append(r)
        return rows

    @staticmethod
    def check_purchase(config, ledger, item, today):
        b = config.get("budget", {})
        limit, tax = float(b.get("monthly_limit", 300)), float(b.get("sales_tax_pct", 8))
        total = round(item["qty"] * item["price_each"] * (1 + tax / 100.0), 2)
        spent = sum(resale.num(r.get("amount")) for r in ledger
                    if r.get("type") == "buy" and str(r.get("date"))[:7] == str(today)[:7])
        reasons = []
        if item["price_each"] > float(b.get("per_item_max", 200)):
            reasons.append("per item: over your max")
        if item["qty"] > int(b.get("max_qty_per_product", 2)):
            reasons.append("quantity: over your max")
        if spent + total > limit + 0.005:
            reasons.append("monthly limit: over your limit")
        return {"verdict": "BLOCK" if reasons else "PASS", "reasons": reasons, "total": total,
                "spent_this_month": spent, "remaining_after": round(limit - spent - total, 2)}


BUDGETS = [StubBudget] + ([load("card-budget", "budget")] if os.path.exists(BUDGET_PY) else [])


def cfg(**budget):
    with open(CFG_PATH) as fh:
        c = json.load(fh)
    c["budget"].update(budget)
    return c


def drops():
    with open(os.path.join(FX, "drops.json"), encoding="utf-8") as fh:
        return json.load(fh)


def collection():
    return resale.read_csv(os.path.join(FX, "collection.csv"))


def prices():
    return resale.read_prices(os.path.join(FX, "prices.csv"))


def umbreon_points(until=None):
    _, pts, _ = resale.history(prices(), "sv08.5-161")
    return [(d, p) for d, p in pts if until is None or d <= until]


S = resale.settings(cfg())


class PeakRule(unittest.TestCase):
    def test_umbreon_sells_on_the_way_down(self):
        res = resale.peak_item(collection(), prices(), "sv08.5-161", S, D(2026, 12, 7))
        self.assertEqual(res["action"], "SELL")
        self.assertEqual((res["high"], res["high_date"]), (1214.5, "2026-10-20"))
        self.assertEqual((res["last"], res["last_date"]), (1077.81, "2026-12-02"))
        self.assertEqual(res["trigger"], 1117.34)
        self.assertEqual(res["floor"], 988.0)
        self.assertAlmostEqual(res["gain_pct"], 41.82, places=2)
        self.assertEqual(res["first_signal"], "2026-12-02")
        self.assertEqual(res["source"], "tcgplayer-market")
        self.assertIn("on the way down", " ".join(res["reasons"]))

    def test_before_the_fall_it_holds_and_shows_the_trigger(self):
        res = resale.peak_check(umbreon_points(D(2026, 11, 17)), 760, S, D(2026, 11, 17), D(2026, 4, 18))
        self.assertEqual(res["action"], "HOLD")
        self.assertLess(res["fall_pct"], 8)
        self.assertIn("$1,117.34", " ".join(res["reasons"]))

    def test_it_never_sells_under_the_floor(self):
        res = resale.peak_check(umbreon_points(), 1000, S, D(2026, 12, 7), D(2026, 4, 18))
        self.assertEqual(res["action"], "HOLD")
        self.assertEqual(res["floor"], 1300)
        self.assertIn("under your floor", " ".join(res["reasons"]))

    def test_a_zero_cost_pack_pull_can_sell_without_a_percentage(self):
        # a card pulled from a pack costs $0: the floor is $0 and there is no gain percentage to print
        res = resale.peak_check(umbreon_points(), 0.0, S, D(2026, 12, 7), D(2026, 4, 18))
        self.assertEqual(res["action"], "SELL")
        self.assertIsNone(res["gain_pct"])
        self.assertIn("no floor", " ".join(res["reasons"]))
        self.assertEqual(resale.pct(None), "n/a")

    def test_it_needs_min_points(self):
        pts = umbreon_points()[-3:]
        res = resale.peak_check(pts, 500, S, D(2026, 12, 7))
        self.assertEqual(res["action"], "HOLD")
        self.assertIn("only 3 price points", res["reasons"][0])

    def test_only_prices_since_you_bought_it_count(self):
        res = resale.peak_check(umbreon_points(), 760, S, D(2026, 12, 7), D(2026, 10, 25))
        self.assertEqual(res["high"], 1166.1)
        self.assertEqual(res["points"], 3)
        self.assertEqual(res["action"], "HOLD")

    def test_a_trail_under_the_floor_says_how_high_it_must_go(self):
        _, pts, _ = resale.history(prices(), "sealed/delta-reign-etb")
        res = resale.peak_check(pts, 60, S, D(2026, 12, 7), D(2026, 11, 6))
        self.assertEqual(res["action"], "HOLD")
        self.assertEqual(res["floor"], 78)
        self.assertIn("has to reach $84.78", " ".join(res["reasons"]))
        ok = resale.peak_check(pts, 53.99, S, D(2026, 12, 7), D(2026, 11, 6))
        self.assertEqual(ok["trigger"], 71.32)
        self.assertIn("falls to $71.32", " ".join(ok["reasons"]))

    def test_max_hold_days_and_stale_prices_are_flagged(self):
        res = resale.peak_item(collection(), prices(), "sv08.5-167", S, D(2026, 12, 7))
        self.assertTrue(res["over_max_hold"])
        self.assertIn("max_hold_days", " ".join(res["warnings"]))
        res = resale.peak_item(collection(), prices(), "sv08.5-161", S, D(2027, 1, 5))
        self.assertEqual(res["stale_days"], 34)

    def test_one_source_at_a_time(self):
        rows = prices() + [{"date": D(2026, 11, 25), "item_id": "sv08.5-161", "variant": "", "source": "ebay-sold",
                            "price": 1500.0, "name": "Umbreon ex"}]
        src, pts, _ = resale.history(rows, "sv08.5-161")
        self.assertEqual(src, "tcgplayer-market")
        self.assertEqual(max(p for _, p in pts), 1214.5)
        src, pts, _ = resale.history(rows, "sv08.5-161", source="ebay-sold")
        self.assertEqual(pts, [(D(2026, 11, 25), 1500.0)])

    def test_graded_cards_use_graded_prices(self):
        coll = [dict(collection()[0], grade="PSA 10")]
        res = resale.peak_item(coll, prices(), "sv08.5-161", S, D(2026, 12, 7))
        self.assertIn("prices are for ungraded copies", " ".join(res["warnings"]))
        rows = prices() + [{"date": D(2026, 12, 1), "item_id": "sv08.5-161", "variant": "PSA 10",
                            "source": "ebay-sold", "price": 2100.0, "name": "Umbreon ex"}]
        res = resale.peak_item(coll, rows, "sv08.5-161", S, D(2026, 12, 7))
        self.assertEqual(res["last"], 2100.0)
        self.assertEqual(res["warnings"], [])

    def test_config_keys_default_when_missing(self):
        s = resale.settings({})
        self.assertEqual((s["min_gain_pct"], s["trail_pct"], s["min_points"], s["max_hold_days"]), (30, 8, 4, 365))
        self.assertEqual((s["horizon_days"], s["max_qty_per_product"], s["handling_days"]), (90, 2, 2))
        self.assertEqual(resale.settings({"resale": {"trail_pct": 12}})["trail_pct"], 12)


class Fees(unittest.TestCase):
    def test_ebay_on_1250(self):
        r = resale.fee_calc(1250, "ebay")
        self.assertEqual([l["usd"] for l in r["lines"]], [165.63, 0.40])
        self.assertEqual((r["fees"], r["net"]), (166.03, 1083.97))
        small = resale.fee_calc(8, "ebay")
        self.assertEqual(small["fees"], 1.36)

    def test_ebay_over_7500_drops_to_2_35(self):
        r = resale.fee_calc(10000, "ebay")
        self.assertEqual(r["fees"], 1052.90)

    def test_ebay_charges_on_shipping_and_tax(self):
        r = resale.fee_calc(100, "ebay", shipping=5, tax_pct=8)
        self.assertEqual(r["fee_base"], 113.4)
        self.assertEqual((r["fees"], r["net"]), (15.43, 89.57))

    def test_tcgplayer_commission_cap(self):
        r = resale.fee_calc(1250, "tcgplayer")
        self.assertEqual([l["usd"] for l in r["lines"]], [75.0, 31.55])
        self.assertEqual((r["fees"], r["net"]), (106.55, 1143.45))
        self.assertEqual(resale.fee_calc(100, "tcgplayer")["fees"], 13.55)
        self.assertEqual(resale.fee_calc(1000, "tcgplayer", qty=2)["lines"][0]["usd"], 150.0)

    def test_fees_file_cites_its_sources(self):
        t = resale.load_fees()
        self.assertEqual(t["checked"], "2026-12-02")
        for m in ("ebay", "tcgplayer"):
            self.assertTrue(t[m]["source"].startswith("https://"), m)
            self.assertEqual(t[m]["check"], "check current")

    def test_bad_input(self):
        with self.assertRaises(resale.ResaleError):
            resale.fee_calc(0, "ebay")
        with self.assertRaises(resale.ResaleError):
            resale.fee_calc(10, "amazon")


class Weekly(unittest.TestCase):
    TODAY = D(2026, 12, 7)

    def plan(self, budget, c=None, orders=None, doc=None, ledger=None):
        c = c or cfg()
        return resale.plan_drops(doc or drops(), orders or [], ledger or [], {}, {}, c, resale.settings(c), budget,
                                 self.TODAY)

    def test_proposes_worth_it_drops_in_the_horizon(self):
        for b in BUDGETS:
            with self.subTest(budget=b.__name__):
                p = self.plan(b)
                got = [x["order"] for x in p["new"]]
                self.assertEqual([o["drop_id"] for o in got],
                                 ["pokemon-day-2027-collection", "mega-rayquaza-ex-premium-tournament-collection"])
                o = got[0]
                self.assertEqual((o["id"], o["qty"], o["price_each"], o["status"], o["from"]),
                                 ("o-2027-01-29-1", 2, 14.99, "proposed", "card-resale"))
                self.assertEqual(o["item_id"], "sealed/pokemon-day-2027-collection")
                self.assertEqual(o["budget"], "PASS")
                self.assertIsNone(o["total"])
                self.assertEqual(p["new"][0]["result"]["total"], 32.38)
                self.assertEqual(p["new"][1]["result"]["total"], 107.98)
                self.assertEqual([d["id"] for d in p["watching"]], ["flowing-fists-etb", "wonderful-waters-mini-tins"])
                ids = [x["order"]["drop_id"] for x in p["new"]]
                self.assertNotIn("delta-reign-pokemon-center-etb", ids)

    def test_weekly_skips_a_drop_over_its_type_rule(self):
        doc = drops()
        for d in doc["drops"]:
            if d["id"] == "flowing-fists-etb":
                d.update(worth_it=True, msrp=59.99, name="Flowing Fists Special Box")  # the type comes from "product"
        p = self.plan(BUDGETS[-1], c=cfg(max_price_by_type={"etb": 55}), doc=doc)
        self.assertNotIn("flowing-fists-etb", [x["order"]["drop_id"] for x in p["new"]])
        hit = [x for x in p["blocked"] if x["drop"]["id"] == "flowing-fists-etb"]
        self.assertEqual(len(hit), 1)
        self.assertTrue(hit[0]["result"]["reasons"][0].startswith("price rule: $59.99 each is over your ETB max"))
        new = self.plan(BUDGETS[-1], c=cfg(max_price_by_type={"etb": 60}), doc=doc)["new"]
        o = next(x["order"] for x in new if x["order"]["drop_id"] == "flowing-fists-etb")
        self.assertEqual(o["product"], "etb")

    def test_never_a_second_order_for_the_same_drop(self):
        for b in BUDGETS:
            with self.subTest(budget=b.__name__):
                first = self.plan(b)
                orders = [x["order"] for x in first["new"]]
                again = self.plan(b, orders=orders)
                self.assertEqual(again["new"], [])
                self.assertEqual(len(again["already"]), 2)

    def test_qty_steps_down_to_fit_the_month(self):
        for b in BUDGETS:
            with self.subTest(budget=b.__name__):
                p = self.plan(b, cfg(monthly_limit=60))
                self.assertEqual([x["order"]["qty"] for x in p["new"]], [2, 1])
                p = self.plan(b, cfg(monthly_limit=20))
                self.assertEqual([x["order"]["qty"] for x in p["new"]], [1])
                self.assertEqual(p["blocked"][0]["drop"]["id"], "mega-rayquaza-ex-premium-tournament-collection")
                self.assertIn("monthly limit", " ".join(p["blocked"][0]["result"]["reasons"]))

    def test_open_orders_count_as_spent_in_their_month(self):
        held = [{"id": "o-2027-02-01-1", "drop_id": "other", "item_id": "sealed/other", "name": "Other",
                 "qty": 1, "price_each": 250.0, "release_at": "2027-02-01", "status": "ready"}]
        for b in BUDGETS:
            with self.subTest(budget=b.__name__):
                p = self.plan(b, orders=held)
                self.assertEqual([x["order"]["drop_id"] for x in p["new"]], ["pokemon-day-2027-collection"])
                self.assertEqual(p["blocked"][0]["drop"]["id"], "mega-rayquaza-ex-premium-tournament-collection")

    def test_limit_per_customer_caps_the_qty(self):
        doc = drops()
        doc["drops"][0]["signals"]["limit_per_customer"] = 1
        for b in BUDGETS:
            with self.subTest(budget=b.__name__):
                self.assertEqual(self.plan(b, doc=doc)["new"][0]["order"]["qty"], 1)

    def test_store_price_from_card_stock_wins_over_msrp(self):
        stock = {"results": [{"drop_id": "pokemon-day-2027-collection", "store": "Example Store",
                              "url": "https://www.example.com/p", "status": "preorder", "price": 15.99},
                             {"drop_id": "pokemon-day-2027-collection", "store": "Sold Out Store",
                              "url": "https://www.example.com/q", "status": "out_of_stock", "price": 9.99}]}
        watch = {"items": [{"drop_id": r["drop_id"], "store": r["store"], "url": r["url"]} for r in stock["results"]]}
        store, url, price, pre = resale.where_to_buy(drops()["drops"][0], watch, stock)
        self.assertEqual((store, price, pre), ("Example Store", 15.99, True))
        self.assertEqual(resale.where_to_buy(drops()["drops"][2], watch, stock)[2], 49.99)
        del watch["items"][0]                                # you stopped watching that page: its old answer is not used
        self.assertEqual(resale.where_to_buy(drops()["drops"][0], watch, stock)[0], "Sold Out Store")


def make_dir(tmp):
    d = os.path.join(tmp, "cards")
    os.makedirs(os.path.join(d, "cache"))
    for f in ("collection.csv", "prices.csv", "ledger.csv", "drops.json"):
        shutil.copy(os.path.join(FX, f), os.path.join(d, f))
    shutil.copy(CFG_PATH, os.path.join(d, "config.json"))
    shutil.copy(os.path.join(FIX, "card-collect", "tcgdex-card-sv08.5-161.json"),
                os.path.join(d, "cache", "collect-card-sv08.5-161.json"))
    return d


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = resale.main(args)
    return code, out.getvalue(), err.getvalue()


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.d = make_dir(self.tmp)
        self._lb = resale.load_budget
        resale.load_budget = lambda: BUDGETS[-1]

    def tearDown(self):
        resale.load_budget = self._lb
        shutil.rmtree(self.tmp)

    def test_weekly_writes_proposals_once_and_reports_hold_and_sell(self):
        code, out, _ = run(["--dir", self.d, "--today", "2026-12-07", "weekly"])
        self.assertEqual(code, 0)
        for s in ("WORTH BUYING: 2 new proposals", "SELL NOW", "sv08.5-161 Umbreon ex", "HOLD",
                  "WATCHING", "Not financial advice", "only known afterwards"):
            self.assertIn(s, out)
        with open(os.path.join(self.d, "orders.json")) as fh:
            self.assertEqual(len(json.load(fh)["orders"]), 2)
        code, out, _ = run(["--dir", self.d, "--today", "2026-12-07", "weekly"])
        self.assertIn("ALREADY IN cards/orders.json", out)
        with open(os.path.join(self.d, "orders.json")) as fh:
            self.assertEqual(len(json.load(fh)["orders"]), 2)

    def test_weekly_stops_without_card_budget(self):
        resale.load_budget = lambda: None
        code, _, err = run(["--dir", self.d, "--today", "2026-12-07", "weekly"])
        self.assertEqual(code, 1)
        self.assertIn("run /card-budget", err)
        self.assertFalse(os.path.exists(os.path.join(self.d, "orders.json")))

    def test_list_drafts_an_honest_listing(self):
        code, out, _ = run(["--dir", self.d, "--today", "2026-12-07", "list", "sv08.5-161"])
        self.assertEqual(code, 0)
        with open(os.path.join(self.d, "listings", "sv08-5-161.json"), encoding="utf-8") as fh:
            doc = json.load(fh)
        self.assertEqual(doc["status"], "draft")
        self.assertEqual(doc["price"], 1077.81)
        self.assertLessEqual(len(doc["title"]), 80)
        self.assertTrue(doc["title"].startswith("Umbreon ex 161/131 Prismatic Evolutions"))
        self.assertTrue(doc["condition"].startswith("Ungraded"))
        self.assertTrue(doc["shipping"]["signature"])
        self.assertEqual((doc["fees_estimate"], doc["net_estimate"]), (143.21, 934.6))
        self.assertIn("Nothing is listed yet", out)
        self.assertIn("Near mint or better", out)

    def test_posted_then_sold_updates_everything(self):
        run(["--dir", self.d, "--today", "2026-12-07", "list", "sealed/delta-reign-etb", "--price", "79.99"])
        self.assertEqual(run(["--dir", self.d, "--today", "2026-12-07", "posted", "sealed/delta-reign-etb"])[0], 0)
        code, out, _ = run(["--dir", self.d, "--today", "2026-12-09", "sold", "sealed/delta-reign-etb",
                            "--price", "79.99", "--order-ref", "27-14090-10442"])
        self.assertEqual(code, 0)
        rows = [r for r in resale.read_csv(os.path.join(self.d, "collection.csv"))
                if r["item_id"] == "sealed/delta-reign-etb"]
        self.assertEqual(sorted((r["status"], r["qty"]) for r in rows), [("listed", "1"), ("sold", "1")])
        sold = [r for r in rows if r["status"] == "sold"][0]
        self.assertEqual((sold["sold_on"], sold["sold_price"]), ("2026-12-09", "79.99"))
        led = resale.read_csv(os.path.join(self.d, "ledger.csv"))
        self.assertEqual([(r["type"], r["amount"]) for r in led[-2:]], [("sell", "79.99"), ("fee", "11.00")])
        with open(os.path.join(self.d, "listings", "sealed-delta-reign-etb.json")) as fh:
            self.assertEqual(json.load(fh)["status"], "sold")
        self.assertIn("ship.py log sealed/delta-reign-etb --value 79.99", out)

    def test_cannot_sell_what_you_do_not_hold(self):
        code, _, err = run(["--dir", self.d, "sold", "sv08.5-161", "--price", "1000", "--order-ref", "x", "--qty", "2"])
        self.assertEqual(code, 1)
        self.assertIn("you hold 1", err)

    def test_peak_and_fees_cli(self):
        code, out, _ = run(["--dir", self.d, "--today", "2026-12-07", "peak", "sv08.5-161"])
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("SELL  sv08.5-161 Umbreon ex"))
        code, out, _ = run(["--dir", self.d, "--json", "fees", "--price", "1250", "--cost", "760"])
        doc = json.loads(out)
        self.assertEqual((doc["fees"], doc["net"], doc["profit"]), (166.03, 1083.97, 323.97))
        self.assertEqual(doc["other"]["net"], 1143.45)


class Titles(unittest.TestCase):
    def test_title_keeps_the_name_and_fits_80(self):
        t = resale.build_title([("Hearthflame Mask Ogerpon ex", 0), ("148/131", 2), ("Prismatic Evolutions", 3),
                                ("PSA 10", 1), ("Special Illustration Rare", 5), ("Pokemon", 4), ("TCG", 6)])
        self.assertLessEqual(len(t), 80)
        self.assertTrue(t.startswith("Hearthflame Mask Ogerpon ex 148/131"))
        self.assertIn("PSA 10", t)

    def test_sealed_title(self):
        h = resale.holding(collection(), "sealed/delta-reign-etb")
        doc = resale.draft_listing(h, None, 79.99, "ebay", D(2026, 12, 7))
        self.assertEqual(doc["title"], "Pokemon TCG Delta Reign Elite Trainer Box Factory Sealed New")
        self.assertEqual(doc["condition"], "New (factory sealed)")


class Condition(unittest.TestCase):
    def test_a_tagged_copy_is_checked_at_its_share_of_the_near_mint_price(self):
        rows = [{"date": datetime.date(2026, 12, n), "item_id": "x-1", "variant": "", "source": "tcgplayer-market",
                 "price": p} for n, p in ((1, 100.0), (2, 80.0))]
        coll = [{"item_id": "x-1", "name": "X", "qty": "1", "cost_each": "0", "bought_on": "2026-11-01",
                 "status": "held", "note": "Condition: Heavily Played (Collectr)"}]
        r = resale.peak_item(coll, rows, "x-1", resale.settings({}), datetime.date(2026, 12, 2))
        self.assertEqual((r["last"], r["high"], r["fall_pct"]), (24.0, 30.0, 20.0))

    def test_the_same_rule_as_the_binder(self):
        binder = load("card-collect", "binder")
        self.assertEqual(resale.CONDITIONS, binder.CONDITIONS)


if __name__ == "__main__":
    unittest.main()


class AuditFixes(unittest.TestCase):
    def test_history_drops_graded_rows_and_averages_a_day(self):
        r = lambda v, p: {"date": D(2026, 12, 1), "item_id": "x", "variant": v, "source": "s", "price": p, "name": ""}
        _, pts, _ = resale.history([r("", 10.0), r("", 20.0), r("PSA 10", 900.0)], "x")
        self.assertEqual(pts, [(D(2026, 12, 1), 15.0)])

    def test_read_csv_handles_an_excel_bom(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "c.csv")
            with open(p, "w", encoding="utf-8-sig", newline="") as fh:
                fh.write("item_id,qty\r\nx,1\r\n")
            self.assertEqual(resale.read_csv(p)[0]["item_id"], "x")


class ReplaceRetry(unittest.TestCase):
    def test_os_replace_is_retried_on_permission_error_with_a_pid_temp_name(self):
        import unittest.mock
        real, srcs = os.replace, []

        def flaky(src, dst):
            srcs.append(src)
            if len(srcs) < 3:
                raise PermissionError("in use")
            return real(src, dst)
        with tempfile.TemporaryDirectory() as d, unittest.mock.patch.object(resale.os, "replace", flaky), \
                unittest.mock.patch.object(resale.time, "sleep", lambda s: None):
            path = os.path.join(d, "f")
            resale.write_csv(path, [{"a": "1"}], ["a"])
            self.assertTrue(os.path.exists(path))
            self.assertEqual(len(srcs), 3)
            self.assertTrue(srcs[0].endswith(".%d.tmp" % os.getpid()))


class Printings(unittest.TestCase):
    """Two kinds of one card (another printing, another grade) each have their own cost, price and signal."""

    COLL = [{"item_id": "x-1", "name": "X", "kind": "card", "variant": "holofoil", "qty": "1", "cost_each": "50",
             "bought_on": "2026-11-01", "grade": "", "status": "held"},
            {"item_id": "x-1", "name": "X", "kind": "card", "variant": "reverse-holofoil", "qty": "1", "cost_each": "2",
             "bought_on": "2026-11-01", "grade": "", "status": "held"}]

    def px(self, variant, *usd):
        return [{"date": D(2026, 12, 1 + i), "item_id": "x-1", "variant": variant, "source": "tcgplayer-market",
                 "price": p, "name": "X"} for i, p in enumerate(usd)]

    def test_each_printing_is_checked_on_its_own_cost_and_prices(self):
        rows = self.px("holofoil", 100, 110, 120, 100) + self.px("reverse-holofoil", 3, 3, 3, 3)
        got = resale.check_holdings(self.COLL, rows, S, D(2026, 12, 7))
        self.assertEqual([(r["variant"], r["cost"], r["last"], r["action"]) for r in got],
                         [("holofoil", 50.0, 100, "SELL"), ("reverse-holofoil", 2.0, 3, "HOLD")])

    def test_another_printings_price_counts_only_when_yours_has_none(self):
        rows = self.px("holofoil", 100) + self.px("reverse-holofoil", 3)
        self.assertEqual(resale.history(rows, "x-1", variant="Reverse-Holofoil")[1], [(D(2026, 12, 1), 3)])
        self.assertEqual(resale.history(rows[:1], "x-1", variant="reverse-holofoil")[1], [(D(2026, 12, 1), 100)])

    def test_a_graded_copy_is_never_priced_from_another_grade(self):
        rows = self.px("PSA 10", 900) + self.px("holofoil", 100)
        self.assertEqual(resale.history(rows, "x-1", grade="PSA 6")[1:], ([(D(2026, 12, 1), 100)], True))
        self.assertEqual(resale.history(rows[:1], "x-1", grade="PSA 6")[1:], ([], False))

    def test_peak_prints_one_check_per_printing(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = make_dir(tmp)
            resale.write_csv(os.path.join(d, "collection.csv"), self.COLL, resale.COLLECTION_FIELDS)
            with open(os.path.join(d, "prices.csv"), "w", encoding="utf-8") as fh:
                fh.write("date,item_id,name,kind,variant,source,price_usd,price_eur\n"
                         "2026-12-01,x-1,X,card,holofoil,tcgplayer-market,100,\n"
                         "2026-12-01,x-1,X,card,reverse-holofoil,tcgplayer-market,3,\n")
            code, out, _ = run(["--dir", d, "--today", "2026-12-07", "peak", "x-1"])
            self.assertEqual((code, out.count("HOLD  x-1 X")), (0, 2))
            self.assertIn("latest $100 ", out)
            self.assertIn("latest $3 ", out)
            self.assertEqual([r["variant"] for r in json.loads(run(["--dir", d, "--json", "peak", "x-1"])[1])],
                             ["holofoil", "reverse-holofoil"])


class Preorders(unittest.TestCase):
    """A pre-order is charged when it is placed, so it counts in that month."""

    def plan(self, budget, status, spent=290.0):
        stock = {"results": [{"drop_id": "pokemon-day-2027-collection", "store": "S", "url": "https://s.example/p",
                              "status": status, "price": 14.99}]}
        ledger = [{"date": "2026-12-02", "type": "buy", "item_id": "", "name": "other", "qty": 1, "amount": spent}]
        watch = {"items": stock["results"]}
        p = resale.plan_drops(drops(), [], ledger, watch, stock, cfg(), resale.settings(cfg()), budget, D(2026, 12, 7))
        return dict((x["order"]["drop_id"], x["order"]) for x in p["new"]), [x["drop"]["id"] for x in p["blocked"]]

    def test_a_proposed_preorder_is_checked_against_this_month(self):
        for b in BUDGETS:
            with self.subTest(budget=b.__name__):
                new, blocked = self.plan(b, "preorder")                # $290 of $300 is spent this month
                self.assertIn("pokemon-day-2027-collection", blocked)
                o = self.plan(b, "in_stock")[0]["pokemon-day-2027-collection"]    # paid on release, in January
                self.assertEqual((o["preorder"], o["budget_day"]), (False, "2027-01-29"))
                o = self.plan(b, "preorder", spent=0)[0]["pokemon-day-2027-collection"]           # paid when it is placed
                self.assertEqual((o["preorder"], o["budget_day"]), (True, "2026-12-07"))

    def test_an_open_preorder_counts_in_the_month_it_is_paid(self):
        o = {"id": "o-1", "status": "ready", "qty": 1, "price_each": 100, "release_at": "2027-01-29T09:00:00-05:00"}
        for today, days in ((D(2026, 12, 2), ["2027-01-29", "2026-12-02"]),
                            (D(2027, 1, 5), ["2027-01-29", "2027-01-05"])):        # not placed yet: it would be paid now
            rows = resale._pending_rows([o, dict(o, budget_day="2026-12-02")], 8, today)
            self.assertEqual([r["date"] for r in rows], days)


class Sales(unittest.TestCase):
    """Selling from a binder with two kinds of one card, and from files that are open or were edited by hand."""
    ETB = "sealed/delta-reign-etb"

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.d = make_dir(self.tmp)
        self.coll, self.led = os.path.join(self.d, "collection.csv"), os.path.join(self.d, "ledger.csv")
        with open(self.coll, "a", encoding="utf-8", newline="") as fh:
            fh.write("base5-55,Eevee,card,Team Rocket,unlimited,1,3.00,2026-11-01,,,held,,,\r\n"
                     "base5-55,Eevee,card,Team Rocket,1st-edition,1,40.00,2026-11-01,,PSA 6,held,,,\r\n"
                     "sv08.5-028,Pikachu ex,card,Prismatic Evolutions,holofoil,7,1.00,2026-11-01,,,held,,,\r\n")

    def go(self, *args):
        return run(["--dir", self.d, "--today", "2026-12-07"] + list(args))

    def eevees(self):
        return [r["status"] for r in resale.read_csv(self.coll) if r["item_id"] == "base5-55"]

    def listing(self, slug="base5-55"):
        return resale.read_json(os.path.join(self.d, "listings", slug + ".json"))

    def test_a_sale_is_never_half_recorded(self):
        import unittest.mock
        real, sell = resale.replace_file, ("sold", self.ETB, "--price", "80", "--order-ref", "A-1")
        for cmd in (("list", self.ETB, "--price", "80"), ("posted", self.ETB)):
            self.assertEqual(self.go(*cmd)[0], 0)

        def saved():
            return resale.read_csv(self.coll), resale.read_csv(self.led), self.listing("sealed-delta-reign-etb")
        before = saved()
        for stuck in (self.coll, self.led, resale.listing_path(self.d, self.ETB)):
            def replace(tmp, path):
                if path == stuck:
                    raise PermissionError(13, "in use", path)
                real(tmp, path)
            with self.subTest(stuck=os.path.basename(stuck)), unittest.mock.patch.object(resale, "replace_file", replace):
                code, _, err = self.go(*sell)
                self.assertEqual((code, "in use" in err), (1, True))
                self.assertEqual(saved(), before)
        self.assertEqual(self.go(*sell)[0], 0)
        self.assertEqual([r["type"] for r in resale.read_csv(self.led) if "A-1" in r["note"]], ["sell", "fee"])
        self.assertEqual(self.listing("sealed-delta-reign-etb")["status"], "sold")

    def test_the_same_order_is_never_recorded_twice(self):
        sell = ["sold", self.ETB, "--price", "80", "--order-ref", "A-1"]
        self.assertEqual(self.go(*sell)[0], 0)
        before = resale.read_csv(self.coll), resale.read_csv(self.led)
        code, _, err = self.go(*sell)                             # the same command again; the second box is still yours
        self.assertEqual((code, "A-1" in err and "already" in err), (1, True), err)
        self.assertEqual((resale.read_csv(self.coll), resale.read_csv(self.led)), before)
        self.assertEqual(self.go(*(sell[:-1] + ["A-2"]))[0], 0)

    def test_a_draft_takes_the_price_of_the_copy_you_hold(self):
        with open(os.path.join(self.d, "prices.csv"), "a", encoding="utf-8") as fh:
            fh.write("2026-12-02,base5-55,Eevee,card,unlimited,tcgplayer-market,3.73,\n"
                     "2026-12-02,base5-55,Eevee,card,1st-edition,tcgplayer-market,20.00,\n")
        self.assertEqual(self.go("list", "base5-55", "--grade", "raw")[0], 0)
        self.assertEqual(self.listing()["price"], 3.73)
        code, _, err = self.go("list", "base5-55", "--grade", "PSA 6")           # only ungraded prices: no guess
        self.assertEqual((code, "--price" in err, self.listing()["price"]), (1, True, 3.73), err)

    def test_two_kinds_of_one_card_take_a_choice(self):
        for cmd in (("list", "base5-55", "--price", "4"), ("sold", "base5-55", "--price", "4", "--order-ref", "B-1"),
                    ("list", "base5-55", "--price", "4", "--grade", "PSA 9")):
            code, _, err = self.go(*cmd)
            self.assertEqual((code, "unlimited, raw" in err, "1st-edition, psa 6" in err), (1, True, True), err)
        self.assertEqual(self.go("list", "base5-55", "--grade", "raw", "--price", "4")[0], 0)
        self.assertEqual((self.listing()["variant"], self.listing()["grade"]), ("unlimited", ""))
        self.go("posted", "base5-55")
        self.assertEqual(self.eevees(), ["listed", "held"])
        self.assertEqual(self.go("sold", "base5-55", "--grade", "PSA 6", "--price", "60", "--order-ref", "B-1")[0], 0)
        self.assertEqual((self.eevees(), self.listing()["status"]), (["listed", "sold"], "listed"))   # its own listing stays up
        self.assertIn("already listed", self.go("list", "base5-55", "--price", "4")[2])
        self.assertEqual(self.go("sold", "base5-55", "--price", "4", "--order-ref", "B-2")[0], 0)      # one kind left
        self.assertEqual((self.eevees(), self.listing()["status"]), (["sold", "sold"], "sold"))

    def test_after_a_sale_the_next_copy_can_be_listed(self):
        for cmd in (("list", self.ETB, "--price", "80"), ("posted", self.ETB),
                    ("sold", self.ETB, "--price", "80", "--order-ref", "C-1"), ("list", self.ETB, "--price", "82")):
            self.assertEqual(self.go(*cmd)[0], 0, cmd)
        self.assertNotIn("retail", self.listing("sealed-delta-reign-etb")["description"])       # the binder can't know that

    def test_the_printed_ship_commands_pack_what_you_sold(self):
        ship = load("card-ship", "ship")

        def command(text):
            return shlex.split(text.split("ship.py ", 1)[1].split(" (")[0].split(". ")[0])

        def packed(*sold, tax=0):
            """The method `sold` leads to, through the commands the tools print."""
            log, pack = io.StringIO(), io.StringIO()
            cmd = command(self.go("sold", *sold)[1])
            at = cmd.index("--value") + 1
            cmd[at] = str(float(cmd[at]) + tax)
            with redirect_stdout(log):
                self.assertEqual(ship.main(["--dir", self.d] + cmd), 0)
            with redirect_stdout(pack):
                self.assertEqual(ship.main(["--dir", self.d] + command(log.getvalue())), 0)
            method = [t.getvalue().split("Method: ")[1].split("\n")[0] for t in (log, pack)]
            self.assertEqual(method[0], method[1])
            return method[0]
        two = packed("sv08.5-028", "--qty", "2", "--price", "15", "--shipping", "1", "--order-ref", "D-1")
        self.assertIn("eBay standard envelope", two)                # $31 in all, but $15 a card
        self.assertIn("TCGplayer's tracked packing slip", packed("sv08.5-028", "--price", "15", "--order-ref", "D-2",
                                                                 "--market", "tcgplayer"))
        self.assertIn("eBay standard envelope", packed("base5-55", "--grade", "raw", "--price", "15", "--order-ref", "D-3"))
        self.assertIn("bubble mailer", packed("base5-55", "--price", "15", "--order-ref", "D-4"))      # the slab, same day
        self.assertIn("box with padding", packed(self.ETB, "--qty", "2", "--price", "80", "--order-ref", "D-5"))
        self.assertIn("bubble mailer", packed("sv08.5-028", "--qty", "3", "--price", "5", "--order-ref", "D-6"))
        taxed = packed("sv08.5-028", "--price", "19.50", "--order-ref", "D-7", tax=1.56)
        self.assertIn("eBay standard envelope", taxed)              # $21.06 with the buyer's tax, but a $19.50 card

    def test_what_excel_and_you_changed_is_kept(self):
        rows = [dict(r, bought_on="4/18/2026", box="A3", **{"": "gift"}) for r in resale.read_csv(self.coll)]
        resale.write_csv(self.coll, rows, resale.COLLECTION_FIELDS + ["box", ""])           # the last one has no title
        self.assertEqual(resale.holding(resale.read_csv(self.coll), "sv08.5-161")["bought_on"], D(2026, 4, 18))
        self.assertEqual(self.go("sold", "sv08.5-161", "--price", "1000", "--order-ref", "E-1")[0], 0)
        self.assertEqual([(r.get("box"), r.get("")) for r in resale.read_csv(self.coll)], [("A3", "gift")] * len(rows))
        with self.assertRaises(resale.ResaleError):
            resale.parse_date("24/12/2026")

    def test_a_file_that_lost_its_column_names_is_left_alone(self):
        with open(self.coll, encoding="utf-8", newline="") as fh:
            text = fh.read()
        for hurt in ("\r\n" + text, "," * 13 + "\r\n" + text, text.split("\n", 1)[1]):      # Enter, an Excel row, no header
            with open(self.coll, "w", encoding="utf-8", newline="") as fh:
                fh.write(hurt)
            code, _, err = self.go("sold", "sv08.5-161", "--price", "1000", "--order-ref", "F-1")
            self.assertEqual((code, "column names" in err), (1, True), err)
            with open(self.coll, encoding="utf-8", newline="") as fh:
                self.assertEqual(fh.read(), hurt)
