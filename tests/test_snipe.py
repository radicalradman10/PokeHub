import csv
import datetime
import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

from _load import load, ROOT, FIX

snipe = load("card-snipe", "snipe")

EXAMPLE = os.path.join(ROOT, "card-budget", "config.example.json")
SNF = os.path.join(FIX, "card-snipe")
URL = "https://www.pokemoncenter.com/"
AT = "2027-01-29T09:00:00-05:00"
TODAY_NOW = "2026-12-02T21:30:00-05:00"
DROP_NOW = "2027-01-29T09:01:40-05:00"
PLAN = ["plan", "--drop", "pokemon-day-2027-collection", "--store", "Pokémon Center", "--url", URL,
        "--qty", "2", "--at", AT, "--now", TODAY_NOW]
ID = "o-2027-01-29-1"


def plan_args(qty="2", at=AT, now=TODAY_NOW, extra=()):
    return PLAN[:7] + ["--qty", qty, "--at", at, "--now", now] + list(extra)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        shutil.copy(EXAMPLE, os.path.join(self.d, "config.json"))
        shutil.copy(os.path.join(SNF, "drops.json"), os.path.join(self.d, "drops.json"))

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = snipe.main(argv + ["--dir", self.d])
        return code, out.getvalue(), err.getvalue()

    def orders(self):
        with open(os.path.join(self.d, "orders.json"), encoding="utf-8") as fh:
            return json.load(fh)["orders"]

    def order(self, oid=ID):
        return next(o for o in self.orders() if o["id"] == oid)

    def confirm(self, text, total="32.38", oid=ID, now=DROP_NOW, extra=()):
        return self.run_cli(["confirm", oid, "--total", total, "--yes", text, "--now", now] + list(extra))


class Plan(Base):
    def test_a_plan_from_the_drop_is_ready(self):
        code, out, _ = self.run_cli(PLAN)
        self.assertEqual(code, 0)
        o = self.order()
        self.assertEqual(o["status"], "ready")
        self.assertEqual(o["budget"], "PASS")
        self.assertEqual(o["total"], 32.38)
        self.assertEqual(o["price_each"], 14.99)
        self.assertEqual(o["name"], "Pokémon Day 2027 Collection")
        self.assertEqual(o["item_id"], "sealed/pokemon-day-2027-collection")
        self.assertEqual(o["budget_month"], "2027-01")
        for key in ("id", "drop_id", "item_id", "name", "store", "url", "qty", "price_each", "release_at", "from",
                    "status", "budget", "yes_text", "yes_at", "total", "note"):
            self.assertIn(key, o)
        self.assertIn("PASS: $32.38 incl. 8% tax, $267.62 left of $300.00 in January 2027", out)

    def test_over_the_quantity_rule_stays_proposed(self):
        code, out, _ = self.run_cli(plan_args(qty="3"))
        self.assertEqual(code, 1)
        o = self.order()
        self.assertEqual((o["status"], o["budget"]), ("proposed", "BLOCK"))
        self.assertIn("over your max of 2 per product", out)

    def test_the_release_time_needs_an_offset(self):
        code, _, err = self.run_cli(plan_args(at="2027-01-29T09:00:00"))
        self.assertEqual(code, 1)
        self.assertIn("timezone offset", err)
        code, _, err = self.run_cli(["plan", "--drop", "pokemon-day-2027-collection", "--store", "X", "--url", URL,
                                     "--now", TODAY_NOW])
        self.assertIn("--at", err)

    def test_a_drop_with_a_time_and_a_store_limit(self):
        code, out, _ = self.run_cli(["plan", "--drop", "30th-celebration-binder-collection", "--store", "Best Buy",
                                     "--url", "https://www.bestbuy.com/", "--qty", "3", "--now", TODAY_NOW])
        o = self.order("o-2026-12-04-1")
        self.assertEqual(o["release_at"], "2026-12-04T09:00:00-05:00")
        self.assertEqual(o["status"], "proposed")
        self.assertIn("store limit: Best Buy allows 2 per customer, the plan says 3", o["problems"])

    def test_a_pages_old_max_is_not_a_limit(self):
        # your price rules decide (Settings); a max_price left in watch.json from before counts for nothing
        with open(os.path.join(self.d, "watch.json"), "w") as fh:
            json.dump({"items": [{"drop_id": "pokemon-day-2027-collection", "name": "x", "store": "Pokémon Center",
                                  "url": URL, "max_price": 14.0}]}, fh)
        self.assertEqual(self.run_cli(PLAN)[0], 0)
        self.assertEqual(self.order()["problems"], [])
        self.assertEqual(self.order()["status"], "ready")

    def test_plan_blocks_over_the_type_rule(self):
        with open(os.path.join(self.d, "drops.json"), "w", encoding="utf-8") as fh:
            json.dump({"drops": [{"id": "ff-special", "name": "Flowing Fists Special Box", "product": "etb",
                                  "msrp": 59.99, "release": "2027-01-29", "signals": {}}]}, fh)
        with open(os.path.join(self.d, "config.json"), encoding="utf-8") as fh:
            c = json.load(fh)
        c["budget"]["max_price_by_type"] = {"etb": 55}
        with open(os.path.join(self.d, "config.json"), "w", encoding="utf-8") as fh:
            json.dump(c, fh)
        code, out, _ = self.run_cli(["plan", "--drop", "ff-special", "--store", "A", "--url", "https://a.example/",
                                     "--qty", "1", "--at", AT, "--now", TODAY_NOW])
        self.assertEqual(code, 1)
        self.assertEqual(self.order()["product"], "etb")
        self.assertIn("price rule: $59.99 each is over your ETB max of $55.00", out)

    def test_other_planned_orders_count_against_the_month(self):
        self.run_cli(["plan", "--name", "Booster Box", "--store", "A", "--url", "https://a.example/", "--qty", "1",
                      "--price", "250", "--at", AT, "--now", TODAY_NOW])
        self.assertEqual(self.order()["status"], "proposed")  # 250 is over the 200 per-item max
        self.run_cli(["plan", "--name", "Booster Box", "--store", "A", "--url", "https://a.example/", "--qty", "1",
                      "--price", "199", "--at", AT, "--now", TODAY_NOW])
        self.assertEqual(self.order("o-2027-01-29-2")["status"], "ready")  # 214.92 of 300
        code, out, _ = self.run_cli(plan_args(extra=["--price", "40"]))
        self.assertEqual(code, 1)
        self.assertIn("monthly limit: $214.92 spent in January 2027", out)

    def test_replanning_updates_the_same_order_and_clears_a_yes(self):
        self.run_cli(PLAN)
        self.assertEqual(self.confirm("yes")[0], 0)
        code, out, _ = self.run_cli(plan_args(qty="1"))
        self.assertEqual(len(self.orders()), 1)
        o = self.order()
        self.assertEqual((o["qty"], o["status"], o["yes_text"], o["total"]), (1, "ready", "", 16.19))
        self.assertIn("earlier yes no longer counts", out)

    def test_from_a_card_resale_proposal(self):
        shutil.copy(os.path.join(SNF, "orders-resale-proposal.json"), os.path.join(self.d, "orders.json"))
        code, out, _ = self.run_cli(["plan", "--from-order", ID, "--now", TODAY_NOW])
        self.assertEqual(code, 0)
        o = self.order()
        self.assertEqual((o["status"], o["from"], o["store"], o["total"]), ("ready", "card-resale", "Target", 32.38))

    def test_card_budget_must_be_installed(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "card-snipe"))
            shutil.copy(os.path.join(ROOT, "card-snipe", "snipe.py"), os.path.join(d, "card-snipe", "snipe.py"))
            import importlib.util
            spec = importlib.util.spec_from_file_location("lonely_snipe", os.path.join(d, "card-snipe", "snipe.py"))
            lonely = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(lonely)
            with self.assertRaises(lonely.SnipeError) as ctx:
                lonely.load_budget()
            self.assertIn("run /card-budget", str(ctx.exception))


class RunSheet(Base):
    def test_the_sheet(self):
        self.run_cli(PLAN)
        code, out, _ = self.run_cli(["ready", ID, "--now", TODAY_NOW])
        self.assertEqual(code, 0)
        self.assertIn("RELEASE RUN SHEET  o-2027-01-29-1  READY", out)
        self.assertIn("T-minus    57d 11h 30m 00s", out)
        self.assertIn("your time, 10 min early; refresh no faster than every 15 s", out)
        self.assertIn("Place order: 2 x Pokémon Day 2027 Collection at Pokémon Center, $32.38 total. Yes?", out)
        self.assertIn("  yes, buy 2 for $32.38", out)
        self.assertIn("[ ] your shipping address and payment are saved at Pokémon Center, by you", out)

    def test_local_time_and_the_pure_function(self):
        o = {"id": ID, "name": "X", "store": "S", "url": URL, "qty": 2, "price_each": 14.99, "release_at": AT,
             "status": "ready", "limit_per_customer": 2}
        res = {"verdict": "PASS", "total": 32.38, "reasons": [], "sales_tax_pct": 8.0, "remaining_after": 267.62,
               "monthly_limit": 300.0, "month": "2027-01"}
        pst = datetime.timezone(datetime.timedelta(hours=-8), "PST")
        now = snipe.parse_time("2027-01-29T08:59:30-05:00")
        text, ok = snipe.run_sheet(o, {}, res, now, local_tz=pst)
        self.assertTrue(ok)
        self.assertIn("Fri 29 Jan 2027 06:00 PST (your time)", text)
        self.assertIn("T-minus    0m 30s", text)
        self.assertIn("[x] per-customer limit 2: you plan 2", text)

    def test_a_blocked_plan_has_no_yes_line(self):
        self.run_cli(plan_args(qty="3"))
        code, out, _ = self.run_cli(["ready", ID, "--now", TODAY_NOW])
        self.assertEqual(code, 1)
        self.assertIn("NOT READY", out)
        self.assertNotIn("yes, buy", out)

    def test_countdown_and_wait(self):
        self.run_cli(PLAN)
        code, out, _ = self.run_cli(["countdown", ID, "--now", TODAY_NOW, "--json"])
        self.assertEqual(json.loads(out)["seconds"], 4966200)
        slept = []
        real = snipe._sleep
        snipe._sleep = slept.append
        try:
            code, out, _ = self.run_cli(["countdown", ID, "--wait", "--now", "2027-01-29T08:45:00-05:00"])
        finally:
            snipe._sleep = real
        self.assertEqual(code, 0)
        self.assertEqual(sum(slept), 300)
        self.assertTrue(all(s <= 30 for s in slept))
        self.assertIn("Time to open Pokémon Day 2027 Collection at Pokémon Center: " + URL, out)


class Yes(unittest.TestCase):
    ORDER = {"qty": 2, "name": "Pokémon Day 2027 Collection", "store": "Pokémon Center", "price_each": 14.99,
             "planned_total": 32.38}

    def test_what_counts(self):
        good = ["yes", "Yes!", "yes, buy 2 for $32.38", "yes please", "yes buy 2"]
        bad = ["", "ok", "sure", "go for it", "do it", "yes?", "yes but only 1", "yes to all", "yes, buy 3",
               "yes, buy 2 for $30", "no", "y", "yes 14.99", "yes right", "yes wait", "yes if it is under 30"]
        for r in good:
            self.assertTrue(snipe.parse_yes(r, self.ORDER, 32.38)[0], r)
        for r in bad:
            self.assertFalse(snipe.parse_yes(r, self.ORDER, 32.38)[0], r)

    def test_a_higher_total_must_be_named(self):
        ok, why = snipe.parse_yes("yes", self.ORDER, 38.37)
        self.assertFalse(ok)
        self.assertIn("above the planned $32.38", why)
        self.assertTrue(snipe.parse_yes("yes, $38.37", self.ORDER, 38.37)[0])
        self.assertTrue(snipe.parse_yes("yes", self.ORDER, 30.00)[0])


class Confirm(Base):
    def test_not_ready_is_refused(self):
        self.run_cli(plan_args(qty="3"))
        code, _, err = self.confirm("yes")
        self.assertEqual(code, 1)
        self.assertIn("not ready", err)
        self.assertEqual(self.order()["yes_text"], "")

    def test_an_unclear_yes_is_refused_and_a_clear_one_recorded_word_for_word(self):
        self.run_cli(PLAN)
        code, out, _ = self.confirm("sure, go for it")
        self.assertEqual(code, 1)
        self.assertIn("Ask again: Place order: 2 x", out)
        self.assertEqual(self.order()["status"], "ready")
        code, out, _ = self.confirm("yes, buy 2 for $32.38")
        self.assertEqual(code, 0)
        o = self.order()
        self.assertEqual((o["status"], o["yes_text"], o["yes_at"], o["total"]),
                         ("confirmed", "yes, buy 2 for $32.38", DROP_NOW, 32.38))
        self.assertEqual(len(o["yes_log"]), 1)

    def test_a_checkout_total_over_the_budget_is_refused(self):
        self.run_cli(PLAN)
        code, out, _ = self.confirm("yes, $320.00", total="320", extra=["--price", "148.15"])
        self.assertEqual(code, 1)
        self.assertIn("budget check BLOCKs", out)
        self.assertEqual(self.order()["status"], "ready")

    def test_a_higher_total_needs_a_yes_that_names_it(self):
        self.run_cli(PLAN)
        price = ["--price", "14.99"]                                     # the same price, plus shipping
        code, out, _ = self.confirm("yes", total="38.37", extra=price)
        self.assertEqual((code, "a yes that names it" in out), (1, True))
        self.assertEqual(self.confirm("yes, $38.37", total="38.37", extra=price)[0], 0)
        self.assertEqual(self.order()["total"], 38.37)


class Bought(Base):
    def test_bought_needs_the_yes_first(self):
        self.run_cli(PLAN)
        code, _, err = self.run_cli(["bought", ID, "--total", "32.38", "--order-no", "X1", "--now", DROP_NOW])
        self.assertEqual(code, 1)
        self.assertIn("no yes recorded", err)
        self.assertFalse(os.path.exists(os.path.join(self.d, "ledger.csv")))

    def test_bought_writes_the_ledger_and_the_collection(self):
        self.run_cli(PLAN)
        self.confirm("yes, buy 2 for $32.38")
        code, out, _ = self.run_cli(["bought", ID, "--total", "32.38", "--order-no", "X1", "--now", DROP_NOW])
        self.assertEqual(code, 0)
        with open(os.path.join(self.d, "ledger.csv"), encoding="utf-8", newline="") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual(rows[0]["type"], "buy")
        self.assertEqual(rows[0]["amount"], "32.38")
        self.assertEqual(rows[0]["date"], "2027-01-29")
        self.assertIn("order X1", rows[0]["note"])
        with open(os.path.join(self.d, "collection.csv"), encoding="utf-8", newline="") as fh:
            col = list(csv.DictReader(fh))
        self.assertEqual(list(col[0].keys()), snipe.COLLECTION_HEADER)
        self.assertEqual((col[0]["status"], col[0]["kind"], col[0]["cost_each"], col[0]["set"]),
                         ("incoming", "sealed", "16.19", "Pokémon Day 2027"))
        self.assertEqual(self.order()["status"], "bought")
        code, _, err = self.run_cli(["cancel", ID])
        self.assertIn("already bought", err)

    def test_a_different_charged_total_is_recorded_with_a_warning(self):
        self.run_cli(PLAN)
        self.confirm("yes")
        code, out, _ = self.run_cli(["bought", ID, "--total", "33.00", "--now", DROP_NOW])
        self.assertIn("WARNING: the charged total $33.00 differs from the $32.38", out)

    def test_missed_and_cancel(self):
        self.run_cli(PLAN)
        code, out, _ = self.run_cli(["missed", ID, "--note", "sold out in 40 s"])
        self.assertEqual(code, 0)
        self.assertEqual(self.order()["status"], "missed")
        self.assertIn("sold out in 40 s", self.order()["note"])
        self.assertEqual(self.confirm("yes")[0], 1)


if __name__ == "__main__":
    unittest.main()


class AuditFixes(Base):
    def test_bought_twice_logs_once(self):
        self.run_cli(PLAN)
        self.confirm("yes")
        self.run_cli(["bought", ID, "--total", "32.38", "--order-no", "X1", "--now", DROP_NOW])
        o = self.orders()
        for x in o:
            x["status"] = "confirmed"  # as if the first run crashed before saving orders.json
        snipe.write_json(os.path.join(self.d, "orders.json"), {"orders": o})
        self.run_cli(["bought", ID, "--total", "32.38", "--order-no", "X1", "--now", DROP_NOW])
        for f in ("ledger.csv", "collection.csv"):
            with open(os.path.join(self.d, f), encoding="utf-8", newline="") as fh:
                self.assertEqual(len(list(csv.DictReader(fh))), 1, f)

    def test_a_preorder_is_budgeted_on_the_day_it_is_placed(self):
        self.run_cli(plan_args(extra=["--preorder"]))
        o = self.order()
        self.assertEqual((o["budget_month"], o["budget_day"]), ("2026-12", "2026-12-02"))
        code, out, _ = self.confirm("yes")
        self.assertEqual(code, 0, out)
        self.assertIn("January 2027", out)


class ReplaceRetry(unittest.TestCase):
    def test_os_replace_is_retried_on_permission_error_with_a_pid_temp_name(self):
        import unittest.mock
        real, srcs = os.replace, []

        def flaky(src, dst):
            srcs.append(src)
            if len(srcs) < 3:
                raise PermissionError("in use")
            return real(src, dst)
        with tempfile.TemporaryDirectory() as d, unittest.mock.patch.object(snipe.os, "replace", flaky), \
                unittest.mock.patch.object(snipe.time, "sleep", lambda s: None):
            path = os.path.join(d, "f")
            snipe.write_json(path, {})
            self.assertTrue(os.path.exists(path))
            self.assertEqual(len(srcs), 3)
            self.assertTrue(srcs[0].endswith(".%d.tmp" % os.getpid()))


class AuditFixes3(Base):
    def test_a_yes_may_only_hold_the_words_of_a_yes_and_of_this_order(self):
        order = Yes.ORDER
        for r in ("yes, buy 2 Pokemon Day collections at Pokémon Center", "Yes, go ahead and place the order", "yes ok thanks",
                  "yes i want them for $32.38 total"):
            self.assertTrue(snipe.parse_yes(r, order, 32.38)[0], r)
        for r in ("yes once it drops under my limit", "yes buy one", "yes from Walmart", "yes don\u2019t", "yes tomorrow",
                  "yes to both", "yes when shipping is free", "yes\uff1f", "yes to each of them", "yes to these"):
            self.assertFalse(snipe.parse_yes(r, order, 32.38)[0], r)
        # a word of doubt stays one, even when the product is called that
        self.assertFalse(snipe.parse_yes("yes hold", dict(order, name="Hold Tight Box"), 32.38)[0])

    def test_a_higher_price_at_checkout_meets_the_price_rule(self):
        with open(os.path.join(self.d, "config.json"), encoding="utf-8") as fh:
            c = json.load(fh)
        c["budget"]["max_price_by_type"] = {"etb": 60}
        snipe.write_json(os.path.join(self.d, "config.json"), c)
        self.run_cli(["plan", "--name", "Pokemon Center ETB: Flowing Fists", "--store", "A", "--url", "https://a.example/",
                      "--qty", "1", "--price", "59.99", "--at", AT, "--now", TODAY_NOW])
        code, _, err = self.confirm("yes, $75.59", total="75.59")
        self.assertEqual((code, "--price" in err), (1, True))
        code, out, _ = self.confirm("yes, $75.59", total="75.59", extra=["--price", "69.99"])
        self.assertEqual((code, "$69.99 each is over your ETB max of $60.00" in out), (1, True))
        self.assertEqual((self.order()["status"], self.order()["price_each"]), ("ready", 59.99))
        self.assertEqual(self.confirm("yes, $70.79", total="70.79", extra=["--price", "59.99"])[0], 0)

    def test_an_open_preorder_counts_in_the_month_it_is_paid(self):
        self.run_cli(plan_args(extra=["--preorder"]))                      # $32.38, paid in December
        code, out, _ = self.run_cli(["plan", "--name", "Box", "--store", "A", "--url", "https://a.example/", "--price", "199",
                                     "--at", "now", "--now", TODAY_NOW])
        self.assertIn("$52.70 left of $300.00 in December 2026", out)      # 300 - 214.92 - 32.38
        code, out, _ = self.run_cli(["plan", "--name", "Tin", "--store", "A", "--url", "https://a.example/", "--price", "10",
                                     "--at", "now", "--now", "2027-01-05T12:00:00-05:00"])
        self.assertIn("$41.90 left of $300.00 in January 2027", out)       # both still open, so they would be paid now

    def test_a_preorder_can_become_a_buy_on_release_day(self):
        self.run_cli(plan_args(extra=["--preorder"]))
        again = ["plan", "--from-order", ID, "--now", TODAY_NOW]
        self.run_cli(again)                                                # still a pre-order
        self.assertEqual((self.order()["preorder"], self.order()["budget_day"]), (True, "2026-12-02"))
        self.run_cli(again + ["--no-preorder"])
        self.assertEqual((self.order()["preorder"], self.order()["budget_day"]), (False, "2027-01-29"))


class HandEdited(Base):
    def test_bought_adds_its_row_on_its_own_line(self):
        path = os.path.join(self.d, "collection.csv")
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write("qty,item_id,box\r\n1,sv08.5-161,A3")                         # no line end, as Notepad can leave it
        self.run_cli(PLAN)
        self.confirm("yes")
        self.assertEqual(self.run_cli(["bought", ID, "--total", "32.38", "--now", DROP_NOW])[0], 0)
        with open(path, encoding="utf-8", newline="") as fh:
            rows = [tuple(r.values()) for r in csv.DictReader(fh)]
        self.assertEqual(rows, [("1", "sv08.5-161", "A3"), ("2", "sealed/pokemon-day-2027-collection", "")])
