import datetime
import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from _load import load, ROOT, FIX

ship = load("card-ship", "ship")
FX = os.path.join(FIX, "card-ship")
D = datetime.date
RULES = ship.load_rules()


def choose(value, **kw):
    return ship.choose(value, rules=RULES, **kw)


def log_rows():
    return ship.read_csv(os.path.join(FX, "shipments.csv"))


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = ship.main(args)
    return code, out.getvalue(), err.getvalue()


class Rules(unittest.TestCase):
    def test_rules_cite_their_sources(self):
        self.assertEqual(RULES["checked"], "2026-12-02")
        env = RULES["ebay"]["standard_envelope"]
        self.assertEqual((env["max_item_price"], env["max_weight_oz"], env["max_toploader_cards"]), (20, 3, 2))
        self.assertFalse(env["graded_allowed"])
        self.assertEqual(RULES["ebay"]["signature_from"], 750)
        self.assertEqual((RULES["tcgplayer"]["tracking_required_over"], RULES["tcgplayer"]["signature_from"]),
                         (49.99, 250))
        for src in (env["source"], RULES["ebay"]["signature_source"], RULES["tcgplayer"]["source"]):
            self.assertTrue(src.startswith("https://"), src)
        self.assertEqual(RULES["ebay"]["check"], "check current")


class Method(unittest.TestCase):
    def test_cheap_raw_card_goes_in_the_ebay_standard_envelope(self):
        r = choose(1.60)
        self.assertTrue(r["envelope"])
        self.assertTrue(r["tracking"])
        self.assertFalse(r["signature"])
        self.assertEqual(r["label_weight"], "1 oz")
        self.assertIn("$0.82", " ".join(r["notes"]))

    def test_the_20_dollar_line(self):
        self.assertTrue(choose(20)["envelope"])
        r = choose(20.01)
        self.assertFalse(r["envelope"])
        self.assertIn("bubble mailer", r["method"])
        self.assertIn("over the $20 item price limit", " ".join(r["notes"]))

    def test_graded_and_three_cards_never_use_the_envelope(self):
        self.assertFalse(choose(15, graded=True)["envelope"])
        self.assertIn("graded cards are not eligible", " ".join(choose(15, graded=True)["notes"]))
        self.assertFalse(choose(15, cards=3)["envelope"])

    def test_ebay_signature_from_750_total(self):
        self.assertFalse(choose(749.99)["signature"])
        r = choose(750)
        self.assertTrue(r["signature"])
        self.assertIn("signature confirmation added to the label", r["checklist"])
        r = choose(1250)
        self.assertEqual(r["method"], "bubble mailer, tracked package service (for example USPS Ground Advantage), "
                                      "signature confirmation")
        for step in ("penny sleeve", "toploader", "cardboard on both sides", "bubble mailer"):
            self.assertTrue(any(step in c for c in r["checklist"]), step)
        self.assertEqual(r["label_weight"], "2 oz")

    def test_tcgplayer_thresholds(self):
        self.assertFalse(choose(20, marketplace="tcgplayer")["tracking"])
        r = choose(30, marketplace="tcgplayer")
        self.assertIn("recommends", " ".join(r["why"]))
        self.assertIn("tracked packing slip", r["method"])
        r = choose(60, marketplace="tcgplayer")
        self.assertIn("requires it over $49.99", " ".join(r["why"]))
        self.assertIn("bubble mailer", r["method"])
        self.assertFalse(r["signature"])
        self.assertTrue(choose(250, marketplace="tcgplayer")["signature"])
        self.assertFalse(choose(249.99, marketplace="tcgplayer")["signature"])

    def test_sealed_product_is_boxed(self):
        r = choose(77.52, kind="sealed", product="etb")
        self.assertIn("box with padding", r["method"])
        self.assertEqual(r["label_weight"], "2 lb")
        self.assertIn("leave the factory seal on; never tape onto the product", r["checklist"])
        bb = choose(250, kind="sealed", product="booster-box")
        self.assertTrue(any("double box" in c for c in bb["checklist"]))
        with self.assertRaises(ship.ShipError):
            choose(10, kind="sealed", product="crate")


class Log(unittest.TestCase):
    def test_log_refuses_the_same_order_twice(self):
        rows, row = ship.log_sale([], "sv08.5-161", 1077.81, "27-14052-88731", choose(1077.81), "Umbreon ex",
                                  sold_on="2026-12-02")
        self.assertEqual((row["signature"], row["status"], row["value"]), ("yes", "to_ship", "1077.81"))
        with self.assertRaises(ship.ShipError):
            ship.log_sale(rows, "sv08.5-161", 1077.81, "27-14052-88731", choose(1077.81))

    def test_shipped_needs_tracking_and_the_right_order(self):
        rows = log_rows()
        with self.assertRaises(ship.ShipError) as cm:
            ship.mark_shipped(rows, "sv08.5-161")
        self.assertIn("pass --tracking", str(cm.exception))
        rows, row = ship.mark_shipped(rows, "sv08.5-161", "EXAMPLE-TRACKING-2", on="2026-12-03")
        self.assertEqual((row["status"], row["shipped_on"]), ("shipped", "2026-12-03"))
        two = log_rows() + [dict(log_rows()[0], order_ref="27-99999-00001")]
        with self.assertRaises(ship.ShipError) as cm:
            ship.mark_shipped(two, "sv08.5-161", "T")
        self.assertIn("--order-ref", str(cm.exception))
        with self.assertRaises(ship.ShipError):
            ship.mark_shipped(log_rows(), "me06-138", "T")

    def test_business_days(self):
        self.assertEqual(ship.add_business_days(D(2026, 12, 4), 2), D(2026, 12, 8))
        self.assertEqual(ship.add_business_days(D(2026, 12, 5), 1), D(2026, 12, 7))
        self.assertEqual(ship.business_days_between(D(2026, 12, 4), D(2026, 12, 7)), 1)

    def test_due_and_overdue(self):
        items = ship.due_list(log_rows(), D(2026, 12, 7), 2)
        self.assertEqual([(i["item_id"], i["state"], i["ship_by"]) for i in items],
                         [("sv08.5-161", "OVERDUE", "2026-12-04"), ("sealed/delta-reign-etb", "due", "2026-12-08")])
        self.assertEqual(items[0]["late_days"], 1)
        items = ship.due_list(log_rows(), D(2026, 12, 8), 2)
        self.assertEqual(items[1]["state"], "DUE TODAY")


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.d = os.path.join(self.tmp, "cards")
        os.makedirs(self.d)
        shutil.copy(os.path.join(ROOT, "card-budget", "config.example.json"), os.path.join(self.d, "config.json"))
        shutil.copy(os.path.join(FIX, "card-collect", "collection.csv"), os.path.join(self.d, "collection.csv"))

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_pack_never_buys_postage(self):
        code, out, _ = run(["pack", "--value", "1250"])
        self.assertEqual(code, 0)
        self.assertIn("never buys postage", out)
        self.assertIn("check current", out)

    def test_log_due_shipped_with_postage(self):
        code, out, _ = run(["--dir", self.d, "--today", "2026-12-02", "log", "sv08.5-161", "--value", "1077.81",
                            "--order-ref", "27-14052-88731"])
        self.assertEqual(code, 0)
        self.assertIn("Umbreon ex", out)
        self.assertIn("Ship by 2026-12-04", out)
        code, out, _ = run(["--dir", self.d, "--today", "2026-12-07", "due"])
        self.assertIn("[OVERDUE, 1 business day late]", out)
        code, out, _ = run(["--dir", self.d, "--today", "2026-12-07", "shipped", "sv08.5-161",
                            "--tracking", "EXAMPLE-TRACKING-3", "--postage", "6.45"])
        self.assertEqual(code, 0)
        self.assertIn("needs signature confirmation", out)
        led = ship.read_csv(os.path.join(self.d, "ledger.csv"))
        self.assertEqual((led[0]["type"], led[0]["amount"]), ("ship", "6.45"))
        code, out, _ = run(["--dir", self.d, "--today", "2026-12-07", "due"])
        self.assertIn("Nothing to ship", out)

    def test_log_reads_kind_from_the_collection(self):
        code, out, _ = run(["--dir", self.d, "--json", "--today", "2026-12-02", "log", "sealed/delta-reign-etb",
                            "--value", "79.99", "--order-ref", "27-14090-10442"])
        row = json.loads(out)
        self.assertIn("box with padding", row["method"])
        self.assertEqual(row["name"], "Delta Reign Elite Trainer Box")


class AuditFixes(unittest.TestCase):
    def test_csv_with_excel_bom(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        p = os.path.join(d, "s.csv")
        with open(p, "w", encoding="utf-8-sig", newline="") as fh:
            fh.write("sale_id,name\n1,ETB\n")
        self.assertEqual(ship.read_csv(p)[0]["sale_id"], "1")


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
        with tempfile.TemporaryDirectory() as d, unittest.mock.patch.object(ship.os, "replace", flaky), \
                unittest.mock.patch.object(ship.time, "sleep", lambda s: None):
            path = os.path.join(d, "f")
            ship.write_csv(path, [{"a": "1"}], ["a"])
            self.assertTrue(os.path.exists(path))
            self.assertEqual(len(srcs), 3)
            self.assertTrue(srcs[0].endswith(".%d.tmp" % os.getpid()))


class AuditFixes(unittest.TestCase):
    def test_shipped_holds_the_data_lock_while_it_writes(self):
        import unittest.mock
        real, seen = ship.write_csv, []

        def spy(path, rows, fields):
            seen.append(os.path.exists(os.path.join(os.path.dirname(path), ".lock")))
            return real(path, rows, fields)
        with tempfile.TemporaryDirectory() as d:
            shutil.copy(os.path.join(FX, "shipments.csv"), d)
            with unittest.mock.patch.object(ship, "write_csv", spy):
                code, out, err = run(["--dir", d, "shipped", "sealed/delta-reign-etb", "--tracking", "T1",
                                      "--postage", "5"])
            self.assertEqual((code, seen), (0, [True, True]), err)
            self.assertFalse(os.path.exists(os.path.join(d, ".lock")))

    def test_item_price_decides_the_envelope_not_the_order_total(self):
        self.assertFalse(choose(24.0)["envelope"])
        self.assertTrue(choose(24.0, item_price=18.0)["envelope"])

    def test_a_bad_sold_on_is_listed_not_fatal(self):
        rows = [{"sold_on": "", "item_id": "a", "status": "to_ship"},
                {"sold_on": "2026-12-01", "item_id": "b", "status": "to_ship"}]
        items = ship.due_list(rows, D(2026, 12, 2), 2)
        self.assertEqual(sorted((i["item_id"], i["state"]) for i in items), [("a", "bad date"), ("b", "due")])

    def test_the_weekend_after_a_friday_ship_by_is_not_overdue(self):
        rows = [{"sold_on": "2026-12-02", "item_id": "a", "status": "to_ship"}]  # Wed + 2 = Fri 12-04
        self.assertEqual(ship.due_list(rows, D(2026, 12, 5), 2)[0]["state"], "DUE TODAY")
        self.assertEqual(ship.due_list(rows, D(2026, 12, 7), 2)[0]["state"], "OVERDUE")
