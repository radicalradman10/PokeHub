import io
import json
import os
import unittest
from contextlib import redirect_stdout, redirect_stderr

from _load import load, ROOT, FIX

grade = load("card-grade", "grade")

STD = grade.load_standards()
MINI = os.path.join(FIX, "card-grade", "standards-mini.json")
CGC_DIR = os.path.join(FIX, "card-grade", "cards")


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = grade.main(argv)
    return code, out.getvalue(), err.getvalue()


class Standards(unittest.TestCase):
    def test_every_grader_cites_a_source_and_a_date(self):
        self.assertRegex(STD["checked"], r"^\d{4}-\d{2}-\d{2}$")
        self.assertIn("only caps the grade", STD["_note"])
        for name, g in STD["graders"].items():
            self.assertTrue(g["source"].startswith("https://"), name)
            self.assertTrue(g["centering"], name)
        for name, t in STD["fees"].items():
            self.assertTrue(t["source"].startswith("https://"), name)
            self.assertIn("check current", t["how_checked"])

    def test_limits_never_tighten_as_the_grade_drops(self):
        for name, g in STD["graders"].items():
            last = {"front": 0, "back": 0}
            for row in g["centering"]:
                for k in ("front", "back"):
                    if row[k] is not None:
                        self.assertGreaterEqual(row[k], last[k], "%s %s %s" % (name, row["label"], k))
                        last[k] = row[k]

    def test_psa_published_figures(self):
        rows = {r["label"]: r for r in STD["graders"]["PSA"]["centering"]}
        self.assertEqual((rows["GEM-MT 10"]["front"], rows["GEM-MT 10"]["back"]), (55, 75))
        self.assertEqual((rows["MINT 9"]["front"], rows["MINT 9"]["back"]), (60, 90))
        self.assertEqual(rows["NM-MT 8"]["front"], 65)
        self.assertEqual(rows["EX-MT 6"]["front"], 80)
        self.assertIsNone(rows["PR 1"]["front"])

    def test_fee_levels_go_up_in_price_and_cover(self):
        lv = STD["fees"]["PSA"]["levels"]
        self.assertEqual([x["name"] for x in lv][:3], ["Value", "Standard", "Priority"])
        self.assertEqual(sorted(lv, key=lambda x: x["price"]), lv)
        self.assertEqual(sorted(lv, key=lambda x: x["max_value"]), lv)


class Centering(unittest.TestCase):
    def test_ratio_maths(self):
        a = grade.axis(55, 45)
        self.assertAlmostEqual(a["big"], 55.0)
        self.assertEqual(grade.ratio(a["big"]), "55/45")
        self.assertEqual(grade.ratio(grade.axis(41, 34)["big"]), "54.7/45.3")
        self.assertEqual(grade.axis(34, 41)["big"], grade.axis(41, 34)["big"])  # either side

    def test_any_unit_works(self):
        px = grade.side((41, 34, 38, 36))
        mm = grade.side((4.1, 3.4, 3.8, 3.6))
        self.assertAlmostEqual(px["worst"], mm["worst"])

    def test_psa_caps_down_the_scale(self):
        cases = [(50, 10), (55, 10), (57, 9), (62, 8), (66, 7), (72, 6), (82, 5), (85, 5), (88, 3), (95, 1)]
        for big, want in cases:
            res = grade.centering((big, 100 - big, 50, 50), None, "PSA", STD)
            self.assertEqual(res["cap_grade"], want, big)

    def test_the_back_counts_too(self):
        res = grade.centering((52, 48, 50, 50), (80, 20, 50, 50), "PSA", STD)
        self.assertEqual(res["cap"], "MINT 9")
        res = grade.centering((52, 48, 50, 50), (74, 26, 50, 50), "PSA", STD)
        self.assertEqual(res["cap"], "GEM-MT 10")

    def test_no_back_says_so(self):
        res = grade.centering((52, 48, 50, 50), None, "PSA", STD)
        self.assertTrue(any("back not measured" in n for n in res["notes"]))

    def test_on_the_line_and_measuring_error(self):
        res = grade.centering((41, 34, 38, 36), (40, 32, 37, 35), "PSA", STD, precision=1)
        self.assertEqual(res["cap"], "GEM-MT 10")
        self.assertTrue(any("on the line" in n for n in res["notes"]))
        self.assertEqual(res["range"], {"best": "GEM-MT 10", "worst": "MINT 9"})
        exact = grade.centering((41, 34, 38, 36), None, "PSA", STD)
        self.assertIsNone(exact["range"])

    def test_cgc_pristine_needs_dead_centre(self):
        self.assertEqual(grade.centering((50, 50, 50, 50), None, "CGC", STD)["cap"], "Pristine 10")
        res = grade.centering((53, 47, 50, 50), None, "cgc", STD)
        self.assertEqual(res["cap"], "Gem Mint 10")
        borrowed = grade.centering((59, 41, 50, 50), None, "CGC", STD)
        self.assertEqual(borrowed["cap"], "Mint+ 9.5")
        self.assertTrue(any("borrowed" in n for n in borrowed["notes"]))

    def test_miscut_and_bad_input(self):
        res = grade.centering((0, 40, 50, 50), None, "PSA", STD)
        self.assertEqual(res["cap"], "PR 1")
        self.assertTrue(any("miscut" in n for n in res["notes"]))
        with self.assertRaises(grade.GradeError):
            grade.centering((0, 0, 50, 50), None, "PSA", STD)
        with self.assertRaises(grade.GradeError):
            grade.centering((-1, 40, 50, 50), None, "PSA", STD)
        with self.assertRaises(grade.GradeError):
            grade.centering((40, 40, 50, 50), None, "BGS", STD)

    def test_custom_standards_file(self):
        mini = grade.load_standards(MINI)
        self.assertEqual(grade.centering((51, 49, 50, 50), (65, 35, 50, 50), "TEST", mini)["cap"], "T8")
        self.assertEqual(grade.centering((51, 49, 50, 50), (55, 45, 50, 50), "TEST", mini)["cap"], "T10")


class Worth(unittest.TestCase):
    def test_the_brief_example_by_hand(self):
        res = grade.worth(120, {"10": 600, "9": 220}, {"10": 0.4, "9": 0.45}, fee=25, ship=20, standards=STD)
        # 0.4*(600-45) + 0.45*(220-45) + 0.15*(120-45) = 222 + 78.75 + 11.25
        self.assertAlmostEqual(res["expected_graded_net"], 312.0)
        self.assertAlmostEqual(res["edge"], 192.0)
        self.assertEqual(res["verdict"], "grade")
        self.assertAlmostEqual(res["chance_below_raw"], 0.15)
        self.assertEqual(res["rest"]["value"], 120)

    def test_rest_defaults_to_the_conservative_value(self):
        res = grade.worth(300, {"10": 900, "9": 250}, {"10": 0.2, "9": 0.5}, fee=20, standards=STD)
        self.assertEqual(res["rest"]["value"], 250)
        self.assertAlmostEqual(res["rest"]["chance"], 0.3)
        res = grade.worth(300, {"10": 900}, {"10": 0.2}, rest=150, fee=20, standards=STD)
        self.assertEqual(res["outcomes"][-1]["price"], 150)

    def test_selling_raw_can_win(self):
        res = grade.worth(100, {"10": 160, "9": 90}, {"10": 0.2, "9": 0.6}, fee=40, ship=15, standards=STD)
        self.assertEqual(res["verdict"], "sell raw")
        self.assertLess(res["edge"], 0)
        self.assertIn("Selling raw comes out ahead", grade.worth_report(res))

    def test_bad_chances(self):
        with self.assertRaises(grade.GradeError):
            grade.worth(100, {"10": 300, "9": 150}, {"10": 0.7, "9": 0.5}, fee=20, standards=STD)
        with self.assertRaises(grade.GradeError):
            grade.worth(100, {"10": 300}, {"10": 0.5, "9": 0.2}, fee=20, standards=STD)
        with self.assertRaises(grade.GradeError):
            grade.worth(100, {"10": 300}, {"10": 40}, fee=20, standards=STD)
        with self.assertRaises(grade.GradeError):
            grade.worth(100, {}, {}, fee=20, standards=STD)

    def test_fee_table_declares_the_expected_value_and_upcharges_a_ten(self):
        res = grade.worth(977.96, {"10": 3964.50, "9": 965, "8": 850}, {"10": 0.35, "9": 0.45, "8": 0.15},
                          rest=680, ship=40, standards=STD)
        self.assertEqual(res["fee"]["level"], "Express")
        by = {o["grade"]: o for o in res["outcomes"]}
        self.assertEqual((by["10"]["level"], by["10"]["fee"]), ("Super Express", 349.0))
        self.assertEqual((by["9"]["level"], by["9"]["fee"]), ("Express", 199.0))
        self.assertAlmostEqual(res["expected_fee"], 251.5)
        self.assertAlmostEqual(res["expected_graded_net"], 1691.83, places=2)
        self.assertAlmostEqual(res["chance_below_raw"], 0.65)

    def test_cheap_card_gets_the_cheapest_level_and_service_override(self):
        res = grade.worth(40, {"10": 150, "9": 60}, {"10": 0.3, "9": 0.6}, standards=STD)
        self.assertEqual(res["fee"]["level"], "Value")
        self.assertEqual(res["outcomes"][0]["fee"], 39.99)
        res = grade.worth(40, {"10": 150}, {"10": 0.3}, service="priority", standards=STD)
        self.assertEqual(res["fee"]["level"], "Priority")
        with self.assertRaises(grade.GradeError):
            grade.worth(40, {"10": 150}, {"10": 0.3}, service="Bulk", standards=STD)

    def test_over_the_top_level_needs_a_quote(self):
        with self.assertRaises(grade.GradeError) as ctx:
            grade.worth(5000, {"10": 25000}, {"10": 0.5}, standards=STD)
        self.assertIn("Premium", str(ctx.exception))
        res = grade.worth(5000, {"10": 25000}, {"10": 0.5}, fee=999, standards=STD)
        self.assertEqual(res["fee"]["mode"], "flat")

    def test_selling_fee_hits_both_sides(self):
        res = grade.worth(100, {"10": 400}, {"10": 1.0}, fee=30, sell_fee_pct=10, standards=STD)
        self.assertAlmostEqual(res["raw_net"], 90.0)
        self.assertAlmostEqual(res["expected_graded_net"], 330.0)


class Cli(unittest.TestCase):
    def test_centering_text_and_json(self):
        code, out, _ = run(["--dir", "/nonexistent", "centering", "--front", "41", "34", "38", "36",
                            "--back", "40", "32", "37", "35", "--precision", "1"])
        self.assertEqual(code, 0)
        self.assertIn("54.7/45.3", out)
        self.assertIn("PSA: centering allows up to GEM-MT 10", out)
        self.assertIn("Centering only caps the grade", out)
        code, out, _ = run(["--dir", "/nonexistent", "--json", "centering", "--front", "55", "45", "50", "50",
                            "--grader", "all"])
        self.assertEqual([r["grader"] for r in json.loads(out)], ["PSA", "CGC"])

    def test_config_picks_the_grader_and_shipping(self):
        code, out, _ = run(["--dir", CGC_DIR, "centering", "--front", "50", "50", "50", "50"])
        self.assertIn("CGC: centering allows up to Pristine 10", out)
        code, out, _ = run(["--dir", CGC_DIR, "--standards", MINI, "--json", "worth", "--raw", "100",
                            "--g10", "500", "--p10", "0.5", "--grader", "TEST"])
        res = json.loads(out)
        self.assertEqual(res["ship"], 30)
        self.assertEqual(res["fee"]["level"], "Cheap")

    def test_worth_text_fees_and_errors(self):
        code, out, _ = run(["--dir", "/nonexistent", "worth", "--raw", "120", "--g10", "600", "--g9", "220",
                            "--p10", "0.4", "--p9", "0.45", "--fee", "25", "--ship", "20"])
        self.assertEqual(code, 0)
        self.assertIn("Grading comes out ahead by $192 on average", out)
        self.assertIn("Not financial advice", out)
        code, out, _ = run(["fees"])
        self.assertIn("check current", out)
        self.assertIn("$39.99", out)
        code, _, err = run(["worth", "--raw", "120", "--g10", "600"])
        self.assertEqual(code, 1)
        self.assertIn("--p10", err)


class AuditFixes2(unittest.TestCase):
    def test_a_grade_with_no_chance_does_not_set_the_fee_level(self):
        res = grade.worth(100, {"10": 20000, "9": 300}, {"10": 0, "9": 0.5}, grader="PSA", standards=STD)
        self.assertEqual(res["outcomes"][0]["level"], "Value")


if __name__ == "__main__":
    unittest.main()
