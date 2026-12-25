import csv
import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

from _load import load, ROOT, FIX

budget = load("card-budget", "budget")

EXAMPLE = os.path.join(ROOT, "card-budget", "config.example.json")
LEDGER = os.path.join(FIX, "card-budget", "ledger.csv")
DAY = {"name": "Pokémon Day 2027 Collection", "item_id": "sealed/pokemon-day-2027-collection", "qty": 2,
       "price_each": 14.99, "store": "Pokémon Center", "preorder": False}


def cfg(**budget_over):
    with open(EXAMPLE, encoding="utf-8") as fh:
        c = json.load(fh)
    c["budget"].update(budget_over)
    return c


def item(**over):
    i = dict(DAY)
    i.update(over)
    return i


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = budget.main(argv)
    return code, out.getvalue(), err.getvalue()


class Config(unittest.TestCase):
    def test_missing_file_gives_the_defaults(self):
        with tempfile.TemporaryDirectory() as d:
            c = budget.load_config(d)
        self.assertEqual(c["budget"]["monthly_limit"], 300)
        self.assertEqual(c["snipe"]["refresh_seconds"], 15)
        self.assertIn("budget.reserve", c["_defaults_used"])
        self.assertEqual(c["_path"], "")

    def test_the_example_config_needs_no_defaults(self):
        with tempfile.TemporaryDirectory() as d:
            shutil.copy(EXAMPLE, os.path.join(d, "config.json"))
            c = budget.load_config(d)
        self.assertEqual(c["_defaults_used"], [])
        self.assertEqual(c["budget"]["sales_tax_pct"], 8.0)

    def test_a_partial_config_is_merged_over_the_defaults(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "config.json"), "w") as fh:
                json.dump({"budget": {"monthly_limit": 150}, "mine": {"x": 1}}, fh)
            c = budget.load_config(d)
        self.assertEqual(c["budget"]["monthly_limit"], 150)
        self.assertEqual(c["budget"]["per_item_max"], 200)
        self.assertEqual(c["mine"], {"x": 1})
        self.assertIn("budget.per_item_max", c["_defaults_used"])
        self.assertNotIn("budget.monthly_limit", c["_defaults_used"])

    def test_bad_json_is_an_error(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "config.json"), "w") as fh:
                fh.write("{nope")
            with self.assertRaises(budget.BudgetError):
                budget.load_config(d)


class Ledger(unittest.TestCase):
    def test_missing_ledger_is_empty(self):
        self.assertEqual(budget.read_ledger("/nonexistent/ledger.csv"), [])

    def test_reads_numbers_and_accepts_the_folder(self):
        rows = budget.read_ledger(LEDGER)
        self.assertEqual(len(rows), 6)
        self.assertEqual(rows[0]["amount"], 107.98)
        self.assertEqual(rows[0]["qty"], 2)
        self.assertEqual(rows[3]["type"], "ship")
        self.assertEqual(len(budget.read_ledger(os.path.dirname(LEDGER))), 6)

    def test_month_spend_is_buys_minus_refunds(self):
        rows = budget.read_ledger(LEDGER)
        self.assertEqual(budget.month_spend(rows, "2026-11-30"), 107.98)
        self.assertEqual(budget.month_spend(rows, "2026-12-02"), 23.75)
        self.assertEqual(budget.month_spend(rows, "2027-01-29"), 0)


class Check(unittest.TestCase):
    def test_the_example_passes(self):
        res = budget.check_purchase(cfg(), [], item(), "2027-01-29")
        self.assertEqual(res["verdict"], "PASS")
        self.assertEqual(res["total"], 32.38)
        self.assertEqual(res["remaining_after"], 267.62)
        self.assertEqual(res["spent_this_month"], 0)
        self.assertEqual(res["reasons"], [])

    def test_monthly_limit_counts_this_month_only(self):
        rows = budget.read_ledger(LEDGER)
        big = item(price_each=130.0, qty=2)                      # 280.80 with tax
        self.assertEqual(budget.check_purchase(cfg(), rows, big, "2027-01-29")["verdict"], "PASS")
        res = budget.check_purchase(cfg(), rows, big, "2026-12-02")  # 23.75 already spent
        self.assertEqual(res["verdict"], "BLOCK")
        self.assertIn("monthly limit", res["reasons"][0])
        self.assertEqual(res["spent_this_month"], 23.75)

    def test_reserve(self):
        res = budget.check_purchase(cfg(reserve=270), [], item(), "2027-01-29")
        self.assertEqual(res["verdict"], "BLOCK")
        self.assertIn("reserve", res["reasons"][0])
        self.assertEqual(budget.check_purchase(cfg(reserve=270), [], item(qty=1), "2027-01-29")["verdict"], "PASS")

    def test_per_item_max_is_before_tax(self):
        self.assertEqual(budget.check_purchase(cfg(per_item_max=14.99), [], item(), "2027-01-29")["verdict"], "PASS")
        res = budget.check_purchase(cfg(per_item_max=14.0), [], item(), "2027-01-29")
        self.assertIn("per-item max", res["reasons"][0])

    def test_quantity_counts_this_months_buys_of_the_same_product(self):
        rows = budget.read_ledger(LEDGER)
        tin = {"name": "30th Celebration ex Tin", "item_id": "sealed/30th-celebration-ex-tin", "qty": 2,
               "price_each": 21.99}
        res = budget.check_purchase(cfg(), rows, tin, "2026-12-02")   # 2 bought, 1 refunded
        self.assertEqual(res["verdict"], "BLOCK")
        self.assertIn("already bought this month", res["reasons"][0])
        self.assertEqual(budget.check_purchase(cfg(), rows, dict(tin, qty=1), "2026-12-02")["verdict"], "PASS")
        self.assertEqual(budget.check_purchase(cfg(), rows, tin, "2027-01-02")["verdict"], "PASS")
        self.assertIn("over your max of 2", budget.check_purchase(cfg(), [], item(qty=3), "2027-01-29")["reasons"][0])

    def test_preorders(self):
        self.assertEqual(budget.check_purchase(cfg(), [], item(preorder=True), "2027-01-29")["verdict"], "PASS")
        res = budget.check_purchase(cfg(allow_preorders=False), [], item(preorder=True), "2027-01-29")
        self.assertIn("pre-orders are off", res["reasons"][0])

    def test_blocked_ids_and_names(self):
        by_id = budget.check_purchase(cfg(blocked=["SEALED/pokemon-day-2027-collection"]), [], item(), "2027-01-29")
        self.assertEqual(by_id["verdict"], "BLOCK")
        by_name = budget.check_purchase(cfg(blocked=["pokémon day"]), [], item(), "2027-01-29")
        self.assertIn("blocked list", by_name["reasons"][0])
        other = budget.check_purchase(cfg(blocked=["Prismatic"]), [], item(), "2027-01-29")
        self.assertEqual(other["verdict"], "PASS")

    def test_bad_items_are_blocked(self):
        for bad in (item(qty=0), item(qty="two"), item(price_each=-1), item(price_each=None), item(name="", item_id="")):
            self.assertEqual(budget.check_purchase(cfg(), [], bad, "2027-01-29")["verdict"], "BLOCK", bad)

    def test_shipping_and_the_real_total(self):
        self.assertEqual(budget.check_purchase(cfg(), [], item(shipping=5.99), "2027-01-29")["total"], 38.37)
        res = budget.check_purchase(cfg(), [], item(total=301), "2027-01-29")
        self.assertEqual(res["total"], 301)
        self.assertEqual(res["estimate"], 32.38)
        self.assertEqual(res["verdict"], "BLOCK")


class Status(unittest.TestCase):
    def test_profit_and_net_cash(self):
        s = budget.summary(cfg(), budget.read_ledger(LEDGER), "2026-12-02")
        self.assertEqual(s["spent_this_month"], 23.75)
        self.assertEqual(s["remaining"], 276.25)
        self.assertEqual(s["bought"], 155.48)
        self.assertEqual(s["sales"], 85.0)
        self.assertEqual(s["cost_of_sold"], 53.99)
        self.assertEqual(s["profit_on_sold"], 14.52)
        self.assertEqual(s["net_cash"], -63.22)


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        shutil.copy(EXAMPLE, os.path.join(self.d, "config.json"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_check_exit_codes(self):
        code, out, _ = run(["check", "--dir", self.d, "--name", DAY["name"], "--qty", "2", "--price", "14.99",
                            "--today", "2027-01-29"])
        self.assertEqual(code, 0)
        self.assertIn("PASS  2 x Pokémon Day 2027 Collection", out)
        self.assertIn("$32.38 incl. 8% sales tax", out)
        code, out, _ = run(["check", "--dir", self.d, "--name", DAY["name"], "--qty", "3", "--price", "14.99",
                            "--today", "2027-01-29", "--json"])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["verdict"], "BLOCK")

    def test_log_appends_and_warns_over_the_limit(self):
        code, out, _ = run(["log", "buy", "--dir", self.d, "--name", "Booster Box", "--qty", "1", "--price", "161.64",
                            "--store", "Example", "--date", "2026-12-02"])
        self.assertEqual(code, 0)
        self.assertIn("estimated 8% sales tax", out)
        code, out, _ = run(["log", "buy", "--dir", self.d, "--name", "Booster Box", "--amount", "174.57",
                            "--store", "Example", "--date", "2026-12-03"])
        self.assertIn("WARNING: this month is now over your $300.00 limit", out)
        rows = budget.read_ledger(os.path.join(self.d, "ledger.csv"))
        self.assertEqual([r["amount"] for r in rows], [174.57, 174.57])
        with open(os.path.join(self.d, "ledger.csv"), encoding="utf-8") as fh:
            self.assertEqual(fh.readline().strip(), ",".join(budget.LEDGER_HEADER))

    def test_log_needs_an_amount_or_a_price(self):
        code, _, err = run(["log", "fee", "--dir", self.d, "--name", "eBay fees"])
        self.assertEqual(code, 1)
        self.assertIn("--amount", err)

    def test_status(self):
        shutil.copy(LEDGER, os.path.join(self.d, "ledger.csv"))
        code, out, _ = run(["status", "--dir", self.d, "--today", "2026-12-02"])
        self.assertEqual(code, 0)
        self.assertIn("spent this month   $23.75 of $300.00", out)
        self.assertIn("profit on sold     $14.52", out)
        self.assertIn("Not financial advice", out)


if __name__ == "__main__":
    unittest.main()


ETB = {"name": "Mega Evolution: Flowing Fists Elite Trainer Box", "item_id": "sealed/flowing-fists-etb", "qty": 1,
       "price_each": 64.99, "store": "GameStop", "preorder": False}


class PriceRules(unittest.TestCase):
    def check(self, price, product=None, **budget_over):
        it = dict(ETB, price_each=price)
        if product:
            it["product"] = product
        return budget.check_purchase(cfg(**budget_over), [], it, "2027-02-06")

    def test_etb_over_its_rule_is_blocked(self):
        res = self.check(64.99, max_price_by_type={"etb": 55})
        self.assertEqual(res["verdict"], "BLOCK")
        self.assertTrue(res["reasons"][0].startswith("price rule: $64.99 each is over your ETB max of $55.00"),
                        res["reasons"])
        self.assertEqual(res["product"], "etb")
        self.assertEqual(res["price_rule"], 55)

    def test_at_the_rule_passes(self):
        self.assertEqual(self.check(55.00, max_price_by_type={"etb": 55})["verdict"], "PASS")

    def test_a_type_rule_replaces_the_per_item_max(self):
        res = self.check(250.0, max_price_by_type={"etb": 300}, per_item_max=200, monthly_limit=1000)
        self.assertEqual(res["verdict"], "PASS", res["reasons"])

    def test_type_without_a_rule_uses_per_item_max(self):
        res = self.check(25.0, product="tin", per_item_max=20, max_price_by_type={"etb": 55})
        self.assertEqual(res["verdict"], "BLOCK")
        self.assertIn("per-item max", res["reasons"][0])

    def test_everything_else_is_per_item_max(self):
        res = self.check(60.0, product="collection", per_item_max=50, max_price_by_type={"etb": 500})
        self.assertEqual(res["verdict"], "BLOCK")
        self.assertEqual(res["product"], "other")

    def test_product_type_from_slug_and_name(self):
        pt = budget.product_type
        self.assertEqual(pt({"item_id": "sealed/pitch-black-etb", "name": "x"}), "etb")
        self.assertEqual(pt({"name": "Mega Evolution: Flowing Fists Booster Box (36 packs)"}), "booster-box")
        self.assertEqual(pt({"name": "Wonderful Waters Mini Tin (5 designs)"}), "mini-tin")
        self.assertEqual(pt({"name": "Mega Lucario ex Tin"}), "tin")
        self.assertEqual(pt({"name": "Prismatic Evolutions Booster Bundle"}), "bundle")
        self.assertEqual(pt({"name": "Destined Rivals 3-Pack Blister"}), "blister")
        self.assertEqual(pt({"name": "Pokémon Day 2027 Collection"}), "other")
        self.assertEqual(pt({"name": "Tinkaton ex"}), "other")
        self.assertEqual(pt({"product": "pack", "name": "Elite Trainer Box"}), "other")
        self.assertEqual(pt({"product": "etb", "name": "anything"}), "etb")

    def test_the_newer_types_from_names(self):
        pt = budget.product_type
        self.assertEqual(pt({"name": "Mega Charizard X ex Ultra-Premium Collection"}), "ultra-premium-collection")
        self.assertEqual(pt({"name": "Prismatic Evolutions Super-Premium Collection"}), "super-premium-collection")
        self.assertEqual(pt({"name": "Destined Rivals Poster Collection"}), "poster-collection")
        self.assertEqual(pt({"name": "Black Bolt Tech Sticker Collection"}), "tech-sticker-collection")
        self.assertEqual(pt({"name": "Paldean Fates Mini Tins"}), "mini-tin")
        self.assertEqual(pt({"name": "Pokemon 151 UPC"}), "ultra-premium-collection")
        self.assertEqual(pt({"name": "Mega Rayquaza ex Premium Tournament Collection"}), "other")
        self.assertEqual(pt({"name": "Premium Collection"}), "other")

    def test_card_scout_types_are_narrowed_by_name(self):
        # card-scout files these under "collection" and "tin": the name says which rule applies
        pt = budget.product_type
        self.assertEqual(pt({"product": "collection", "name": "Mega Charizard X ex Ultra-Premium Collection"}),
                         "ultra-premium-collection")
        self.assertEqual(pt({"product": "collection", "name": "Black Bolt Tech Sticker Collection"}),
                         "tech-sticker-collection")
        self.assertEqual(pt({"product": "tin", "name": "Wonderful Waters Mini Tin (5 designs)"}), "mini-tin")
        self.assertEqual(pt({"product": "collection", "name": "Pokémon Day 2027 Collection"}), "other")
        self.assertEqual(pt({"product": "etb", "name": "Pokemon Center ETB plus Mini Tin"}), "etb")   # never across types
        self.assertEqual(pt({"product": "super-premium-collection", "name": "x"}), "super-premium-collection")

    def test_slug_picks_the_longest_type(self):
        pt = budget.product_type
        self.assertEqual(pt({"item_id": "sealed/paldean-fates-mini-tin", "name": "x"}), "mini-tin")
        self.assertEqual(pt({"item_id": "sealed/prismatic-super-premium-collection", "name": "x"}), "super-premium-collection")
        self.assertEqual(pt({"item_id": "sealed/lucario-tin", "name": "x"}), "tin")

    def test_a_new_type_over_its_rule_is_blocked(self):
        it = {"name": "Mega Charizard X ex Ultra-Premium Collection", "product": "collection", "qty": 1,
              "price_each": 129.99, "store": "Target", "preorder": False}
        res = budget.check_purchase(cfg(max_price_by_type={"ultra-premium-collection": 120}, monthly_limit=1000),
                                    [], it, "2027-02-06")
        self.assertEqual(res["verdict"], "BLOCK")
        self.assertTrue(res["reasons"][0].startswith(
            "price rule: $129.99 each is over your Ultra-Premium Collection max of $120.00"), res["reasons"])
        it["product"], it["name"], it["price_each"] = "tin", "Some Mini Tin", 9.99
        res = budget.check_purchase(cfg(max_price_by_type={"mini-tin": 8, "tin": 30}), [], it, "2027-02-06")
        self.assertEqual((res["verdict"], res["product"]), ("BLOCK", "mini-tin"))

    def test_cli_product_flag(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "config.json"), "w") as fh:
                json.dump(cfg(max_price_by_type={"blister": 15}), fh)
            code, out, _ = run(["check", "--dir", d, "--name", "Something", "--price", "19.99",
                                "--product", "blister", "--today", "2027-01-10"])
        self.assertEqual(code, 1)
        self.assertIn("price rule: $19.99 each is over your blister max of $15.00", out)


class AuditFixes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def ledger(self, body):
        p = os.path.join(self.d, "ledger.csv")
        with open(p, "w", encoding="utf-8-sig", newline="") as fh:
            fh.write("date,type,item_id,name,qty,unit_price,amount,store,note\r\n" + body)
        return p

    def test_the_data_lock_is_exclusive_and_clears_a_stale_one(self):
        with budget.data_lock(self.d):
            with self.assertRaises(budget.BudgetError):
                with budget.data_lock(self.d, wait=0.2):
                    pass
        lock = os.path.join(self.d, ".lock")
        open(lock, "w").close()
        os.utime(lock, (0, 0))
        with budget.data_lock(self.d, wait=0.2):
            pass
        self.assertFalse(os.path.exists(lock))

    def test_a_bad_date_or_amount_is_an_error_not_skipped(self):
        for row in ("24/12/2026,buy,,x,1,10,10,,\r\n", "2026-12-01,buy,,x,1,10,,,\r\n"):
            with self.assertRaises(budget.BudgetError) as e:
                budget.read_ledger(self.ledger(row))
            self.assertIn(row.split(",")[0], str(e.exception))

    def test_a_bom_ledger_reads_its_first_column(self):
        self.assertEqual(budget.read_ledger(self.ledger("2026-12-01,buy,,x,1,10,10,,\r\n"))[0]["date"], "2026-12-01")

    def test_a_refund_of_last_months_buy_makes_no_room(self):
        rows = [{"date": "2026-12-03", "type": "refund", "amount": 50.0}]
        self.assertEqual(budget.month_spend(rows, "2026-12-10"), 0)


class StaleLock(unittest.TestCase):
    def test_a_two_minute_old_lock_is_not_stale(self):
        with tempfile.TemporaryDirectory() as d:
            lock = os.path.join(d, ".lock")
            open(lock, "w").close()
            old = os.path.getmtime(lock) - 120
            os.utime(lock, (old, old))
            with self.assertRaises(budget.BudgetError):
                with budget.data_lock(d, wait=0.2):
                    pass


class AuditFixes3(unittest.TestCase):
    def test_etb_in_a_name_is_an_etb(self):
        for name in ("Pokemon Center ETB: Flowing Fists", "Flowing Fists ETB", "2 ETBs (sealed)"):
            self.assertEqual(budget.product_type({"name": name}), "etb", name)
        self.assertEqual(budget.product_type({"name": "Letbox Collection"}), "other")
        self.assertEqual(budget.product_type({"name": "Mega Tin/Box"}), "tin")

    def test_blocked_typed_as_text_is_names_with_commas_between(self):
        for text in ("Delta Reign", "Blooming Waters, Delta Reign", "Delta Reign,"):
            self.assertIsNone(budget._blocked_hit({"name": "Flowing Fists ETB"}, text), text)
            self.assertIn("Delta Reign", budget._blocked_hit({"name": "Delta Reign ETB"}, text), text)


class HandEdited(unittest.TestCase):
    setUp, tearDown, ledger = AuditFixes.setUp, AuditFixes.tearDown, AuditFixes.ledger

    def test_excel_dates_count_in_their_month(self):
        rows = budget.read_ledger(self.ledger("12/1/2026,buy,,x,1,10,10,,\r\n1/5/2026,buy,,x,1,7,7,,\r\n"))
        self.assertEqual([r["date"] for r in rows], ["2026-12-01", "2026-01-05"])
        self.assertEqual(budget.month_spend(rows, "2026-12-24"), 10)

    def test_a_row_is_added_on_its_own_line_under_your_own_columns(self):
        path = os.path.join(self.d, "ledger.csv")
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write("amount,date,type,name,why\r\n10,2026-12-01,buy,x,gift")        # no line end, as Notepad can leave it
        budget.append_ledger(path, {"date": "2026-12-02", "type": "buy", "name": "y", "qty": 1, "amount": 5})
        with open(path, encoding="utf-8", newline="") as fh:
            rows = [tuple(r.values()) for r in csv.DictReader(fh)]
        self.assertEqual(rows, [("10", "2026-12-01", "buy", "x", "gift"), ("5.00", "2026-12-02", "buy", "y", "")])

    def test_a_ledger_that_lost_its_column_names_is_an_error_not_zero_spent(self):
        path = self.ledger("2026-12-01,buy,,x,1,10,10,,\r\n")
        with open(path, encoding="utf-8", newline="") as fh:
            text = fh.read()
        for hurt in ("\r\n" + text, "," * 8 + "\r\n" + text, text.split("\n", 1)[1] * 2):
            with open(path, "w", encoding="utf-8", newline="") as fh:
                fh.write(hurt)
            for touch in (lambda: budget.read_ledger(path), lambda: budget.append_ledger(path, {"type": "buy", "amount": 5})):
                with self.assertRaisesRegex(budget.BudgetError, "column names"):
                    touch()
            with open(path, encoding="utf-8", newline="") as fh:
                self.assertEqual(fh.read(), hurt)


class StuckLock(unittest.TestCase):
    """A lock file that can't be made or looked at (OneDrive holds it) is a busy one: wait, then say so."""

    def test_it_gives_up_in_time(self):
        import unittest.mock
        for where, name in ((os, "open"), (os.path, "getmtime")):
            tries = iter(range(50))

            def refuse(*a):
                if next(tries, None) is None:
                    raise AssertionError("it never gives up")
                raise PermissionError("in use")
            with self.subTest(name), tempfile.TemporaryDirectory() as d:
                open(os.path.join(d, ".lock"), "w").close()
                with unittest.mock.patch.object(where, name, refuse), self.assertRaises(budget.BudgetError):
                    with budget.data_lock(d, wait=0.2):
                        pass
