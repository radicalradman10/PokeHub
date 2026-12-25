import csv
import datetime
import io
import json
import os
import shutil
import tempfile
import unittest
import xml.etree.ElementTree as ET
from contextlib import redirect_stdout, redirect_stderr

from _load import load, ROOT, FIX

prices = load("card-price", "prices")
prices.PAUSE = 0
prices.RETRY_WAIT = 0

HERE = os.path.join(FIX, "card-price")
D = datetime.date


def fixture(name):
    with open(os.path.join(HERE, name), encoding="utf-8") as fh:
        return json.load(fh)


def fixture_get(calls):
    def get(url, headers=None):
        calls.append(url)
        path = os.path.join(HERE, prices.cache_key(url))
        if not os.path.isfile(path):
            raise prices.HttpError(404, url)
        with open(path, "rb") as fh:
            return fh.read()
    return get


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = prices.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def row(date, iid, usd, source="tcgplayer-market", name="", eur=""):
    return {"date": date, "item_id": iid, "name": name, "kind": "card", "variant": "holofoil",
            "source": source, "price_usd": "" if usd is None else str(usd), "price_eur": eur}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.dir = os.path.join(self.tmp, "cards")
        os.makedirs(self.dir)
        self.csv = os.path.join(self.dir, "prices.csv")
        self.calls = []
        self._get = prices.http_get
        prices.http_get = fixture_get(self.calls)

    def tearDown(self):
        prices.http_get = self._get
        shutil.rmtree(self.tmp)

    def rows(self):
        with open(self.csv, encoding="utf-8", newline="") as fh:
            return list(csv.DictReader(fh))


class PickPrice(unittest.TestCase):
    def test_umbreon_holofoil_and_its_cardmarket_trend(self):
        p = prices.pick_price(fixture("en_cards_sv08.5-161.json"))
        self.assertEqual((p["variant"], p["usd"], p["eur"]), ("holofoil", 1077.81, 1289.68))

    def test_a_common_prices_normal_unless_you_ask_for_the_reverse(self):
        card = fixture("en_cards_me06-001.json")
        p = prices.pick_price(card)
        self.assertEqual((p["variant"], p["usd"], p["eur"]), ("normal", 0.13, 0.03))
        p = prices.pick_price(card, prefer="reverse-holofoil")
        self.assertEqual((p["variant"], p["usd"], p["eur"]), ("reverse-holofoil", 0.22, 0.05))

    def test_a_card_tcgdex_cannot_price_gives_no_row(self):
        self.assertIsNone(prices.row_for_card(fixture("en_cards_A1-001.json"), D(2026, 12, 2)))

    def test_cardmarket_only_and_variants_detailed_fallback(self):
        card = fixture("en_cards_me06-141.json")
        card["pricing"]["tcgplayer"] = None
        r = prices.row_for_card(card, D(2026, 12, 2))
        self.assertEqual((r["source"], r["price_usd"]), ("cardmarket-trend", ""))
        self.assertTrue(float(r["price_eur"]) > 0)
        card = fixture("en_cards_me06-141.json")
        card.pop("pricing")
        self.assertEqual(prices.pick_price(card)["usd"], 210.92)

    def test_quick_trend_from_cardmarket_averages(self):
        t = prices.quick_trend(fixture("en_cards_sv08.5-161.json"))
        self.assertEqual((t["eur"]["avg1"], t["eur"]["avg7"], t["eur"]["avg30"]), (950, 981.41, 1121.12))
        self.assertAlmostEqual(t["change_7_vs_30"], 100 * (981.41 - 1121.12) / 1121.12)
        t = prices.quick_trend({"pricing": {"tcgplayer": {"reverse-holofoil": {"marketPrice": 1.0}},
                                            "cardmarket": {"avg7": 9, "avg30": 9, "avg7-holo": 2,
                                                           "avg30-holo": 1}}})
        self.assertEqual(t["change_7_vs_30"], 100.0)


class Update(Base):
    def test_one_row_per_card_per_day(self):
        code, out, _ = run("update", "sv08.5-161", "me06-141", "--dir", self.dir, "--today", "2026-12-02")
        self.assertEqual(code, 0)
        rows = self.rows()
        self.assertEqual([r["item_id"] for r in rows], ["sv08.5-161", "me06-141"])
        self.assertEqual(rows[0], {"date": "2026-12-02", "item_id": "sv08.5-161", "name": "Umbreon ex",
                                   "kind": "card", "variant": "holofoil", "source": "tcgplayer-market",
                                   "price_usd": "1077.81", "price_eur": "1289.68"})
        code, out, _ = run("update", "sv08.5-161", "--dir", self.dir, "--today", "2026-12-02")
        self.assertIn("already has today's row", out)
        self.assertEqual(len(self.rows()), 2)
        run("update", "sv08.5-161", "--dir", self.dir, "--today", "2026-12-03")
        self.assertEqual(len(self.rows()), 3)

    def test_ids_from_the_collection_and_the_watchlist(self):
        with open(os.path.join(self.dir, "collection.csv"), "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["item_id", "name", "kind", "set", "variant", "qty", "cost_each", "bought_on",
                        "store", "grade", "status", "sold_on", "sold_price", "note"])
            w.writerow(["me06-001", "Heracross", "card", "Delta Reign", "reverse-holofoil", "1", "0.25",
                        "2026-11-07", "", "", "held", "", "", ""])
            w.writerow(["sv08.5-161", "Umbreon ex", "card", "", "", "1", "900", "", "", "", "sold",
                        "2026-11-30", "1100", ""])
            w.writerow(["sealed/delta-reign-etb", "Delta Reign ETB", "sealed", "", "", "2", "49.99", "",
                        "", "", "held", "", "", ""])
        with open(os.path.join(self.dir, "watchlist.txt"), "w") as fh:
            fh.write("# cards I want\nme06-141   # Mega Rayquaza ex MHR\n\nme06-001\nsealed/x\n")
        ids = prices.tracked_ids(self.dir)
        self.assertEqual(ids, [("me06-001", "reverse-holofoil"), ("me06-141", None), ("sealed/x", None)])
        res = prices.do_update(self.dir, ids, D(2026, 12, 2))
        self.assertEqual([(r["item_id"], r["variant"], r["price_usd"]) for r in res["added"]],
                         [("me06-001", "reverse-holofoil", "0.22"), ("me06-141", "holofoil", "210.92")])
        self.assertEqual(res["skipped"], [("sealed/x", "sealed: add its price with `add`")])

    def test_unknown_ids_fail_alone_and_a_429_keeps_what_was_fetched(self):
        res = prices.do_update(self.dir, [("zz-999", None), ("A1-001", None), ("sv08.5-161", None)],
                               D(2026, 12, 2))
        self.assertEqual([i for i, _ in res["failed"]], ["zz-999", "A1-001"])
        self.assertEqual(len(res["added"]), 1)
        good = fixture_get(self.calls)

        def then_blocked(url, headers=None):
            if url.endswith("me06-141"):
                raise prices.HttpError(429, url)
            return good(url)
        prices.http_get = then_blocked
        with self.assertRaises(prices.PriceError) as ctx:
            prices.do_update(self.dir, [("me06-001", None), ("me06-141", None)], D(2026, 12, 3))
        self.assertIn("Stopping", str(ctx.exception))
        self.assertEqual([r["item_id"] for r in self.rows()], ["sv08.5-161", "me06-001"])

    def test_the_cache_is_reused_within_the_update_window(self):
        prices.do_update(self.dir, [("sv08.5-161", None)], D(2026, 12, 2))
        prices.do_update(self.dir, [("sv08.5-161", None)], D(2026, 12, 3))
        self.assertEqual(len(self.calls), 1)
        path = os.path.join(self.dir, "cache", "tcgdex", "en_cards_sv08.5-161.json")
        old = os.path.getmtime(path) - 7 * prices.HOUR
        os.utime(path, (old, old))
        prices.do_update(self.dir, [("sv08.5-161", None)], D(2026, 12, 4))
        self.assertEqual(len(self.calls), 2)


class Manual(Base):
    def test_add_a_sealed_sold_price(self):
        code, out, _ = run("add", "sealed/delta-reign-etb", "77.52", "--name", "Delta Reign Elite Trainer Box",
                           "--source", "ebay-sold", "--dir", self.dir, "--today", "2026-12-02")
        self.assertEqual(code, 0)
        self.assertEqual(self.rows()[0], {"date": "2026-12-02", "item_id": "sealed/delta-reign-etb",
                                          "name": "Delta Reign Elite Trainer Box", "kind": "sealed",
                                          "variant": "", "source": "ebay-sold", "price_usd": "77.52",
                                          "price_eur": ""})
        run("add", "sealed/delta-reign-etb", "80", "--date", "2026-12-01", "--dir", self.dir)
        self.assertEqual(self.rows()[1]["name"], "Delta Reign Elite Trainer Box")

    def test_add_checks_its_input(self):
        for args, msg in ((["delta-etb", "70", "--kind", "sealed"], "sealed/<slug>"),
                          (["sealed/x", "0"], "above 0"),
                          (["sealed/x", "5", "--source", "a,b"], "one word")):
            code, _, err = run("add", *(args + ["--dir", self.dir]))
            self.assertEqual(code, 1, args)
            self.assertIn(msg, err)


class History(unittest.TestCase):
    ROWS = [row("2026-11-01", "a", 100), row("2026-11-20", "a", 80), row("2026-11-25", "a", 90),
            row("2026-11-25", "a", 110, source="ebay-sold"), row("2026-11-26", "a", None, eur="5"),
            row("2026-12-02", "a", 120), row("2026-11-25", "b", 10), row("2026-12-02", "b", 9),
            row("2026-12-01", "c", 3)]

    def test_series_averages_a_day_and_skips_euro_only_rows(self):
        pts = prices.series(self.ROWS, "a")
        self.assertEqual(pts, [("2026-11-01", 100.0), ("2026-11-20", 80.0), ("2026-11-25", 100.0),
                               ("2026-12-02", 120.0)])
        self.assertEqual(prices.series(self.ROWS, "a", source="ebay-sold"), [("2026-11-25", 110.0)])
        self.assertEqual(prices.series(self.ROWS, "a", days=10, today=D(2026, 12, 2))[0][0], "2026-11-25")
        self.assertEqual(prices.series(self.ROWS, "a", today=D(2026, 11, 30))[-1][0], "2026-11-25")

    def test_stats_and_sparkline(self):
        st = prices.stats(prices.series(self.ROWS, "a"))
        self.assertEqual((st["first"], st["last"], st["high"], st["low"]), (100.0, 120.0, 120.0, 80.0))
        self.assertAlmostEqual(st["change_pct"], 20.0)
        self.assertEqual(st["off_high_pct"], 0.0)
        self.assertEqual(prices.sparkline([1, 2, 3, 4, 5, 6, 7, 8]), prices.SPARKS)
        self.assertEqual(prices.sparkline([5, 5, 5]), prices.SPARKS[3] * 3)
        self.assertEqual(prices.sparkline([]), "")

    def test_movers_compare_against_the_price_days_ago(self):
        found, short = prices.movers(self.ROWS, 7, D(2026, 12, 2))
        self.assertEqual([(m["item_id"], round(m["change_pct"], 1)) for m in found],
                         [("a", 33.3), ("b", -10.0)])
        self.assertEqual(found[0]["from_date"], "2026-11-25")
        self.assertEqual(short, ["c"])
        found, short = prices.movers(self.ROWS, 8, D(2026, 12, 2))
        self.assertEqual([(m["item_id"], round(m["change_pct"], 1)) for m in found], [("a", 50.0)])
        self.assertEqual(found[0]["from_date"], "2026-11-20")
        self.assertEqual(short, ["b", "c"])
        found, _ = prices.movers(self.ROWS, 7, D(2026, 12, 2), min_price=50)
        self.assertEqual([m["item_id"] for m in found], ["a"])


class Chart(unittest.TestCase):
    def test_nice_ticks_cover_the_range_in_round_steps(self):
        self.assertEqual(prices.nice_ticks(140.45, 527.97), [100, 200, 300, 400, 500, 600])
        self.assertEqual(prices.nice_ticks(0.13, 0.22), [0.1, 0.15, 0.2, 0.25])
        t = prices.nice_ticks(50, 50)
        self.assertLess(t[0], 50)
        self.assertGreater(t[-1], 50)

    def test_the_svg_is_well_formed_with_axes_and_one_line(self):
        pts = [("2026-10-01", 527.97), ("2026-11-02", 294.94), ("2026-12-02", 140.45)]
        svg = prices.svg_chart(pts, title="Delta Reign Pokémon Center ETB & more")
        root = ET.fromstring(svg)
        ns = "{http://www.w3.org/2000/svg}"
        texts = [t.text for t in root.iter(ns + "text")]
        self.assertIn("Delta Reign Pokémon Center ETB & more", texts)
        for label in ("$100", "$600", "2026-10-01", "2026-11-02", "2026-12-02", "$140.45"):
            self.assertIn(label, texts)
        paths = list(root.iter(ns + "path"))
        self.assertEqual(len(paths), 1)
        self.assertEqual(paths[0].get("d").count("L"), 2)
        self.assertEqual(len(list(root.iter(ns + "circle"))), 3)

    def test_one_point_is_not_a_chart(self):
        with self.assertRaises(prices.PriceError):
            prices.svg_chart([("2026-12-02", 1.0)])


class Commands(Base):
    def test_show_with_short_history_adds_the_quick_trend(self):
        run("update", "sv08.5-161", "--dir", self.dir, "--today", "2026-12-02")
        code, out, _ = run("show", "sv08.5-161", "--dir", self.dir, "--today", "2026-12-02")
        self.assertEqual(code, 0)
        self.assertIn("Umbreon ex", out)
        self.assertIn("$1,077.81", out)
        self.assertIn("7-day vs 30-day average: -12.5% (falling)", out)
        code, out, _ = run("show", "sv08.5-161", "--dir", self.dir, "--no-fetch", "--json")
        self.assertIsNone(json.loads(out)["quick_trend"])

    def test_chart_and_movers_from_the_csv(self):
        for args in (("sealed/delta-reign-pc-etb", "527.97", "--date", "2026-10-01"),
                     ("sealed/delta-reign-pc-etb", "140.45", "--date", "2026-12-02")):
            run("add", *(args + ("--name", "Delta Reign Pokemon Center ETB", "--source",
                                 "tcgplayer-market", "--dir", self.dir)))
        out_svg = os.path.join(self.tmp, "c.svg")
        code, out, _ = run("chart", "sealed/delta-reign-pc-etb", "--svg", out_svg, "--dir", self.dir,
                           "--today", "2026-12-02")
        self.assertEqual(code, 0)
        self.assertIn("2 points", out)
        ET.parse(out_svg)
        code, out, _ = run("movers", "--days", "30", "--dir", self.dir, "--today", "2026-12-02", "--json")
        m = json.loads(out)["movers"][0]
        self.assertEqual(m["item_id"], "sealed/delta-reign-pc-etb")
        self.assertAlmostEqual(m["change_pct"], 100 * (140.45 - 527.97) / 527.97)
        self.assertEqual(self.calls, [])


class AuditFixes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)

    def test_excel_bom_is_read(self):
        p = os.path.join(self.tmp, "p.csv")
        with open(p, "w", encoding="utf-8-sig", newline="") as fh:
            fh.write("date,item_id,price_usd\n2026-12-01,a,5\n")
        self.assertEqual(prices.read_rows(p)[0]["date"], "2026-12-01")

    def test_append_after_a_file_without_a_final_newline(self):
        p = os.path.join(self.tmp, "p.csv")
        with open(p, "w", encoding="utf-8", newline="") as fh:
            fh.write(",".join(prices.HEADER) + "\r\n2026-12-01,a,,card,,user,5,")
        prices.append_rows(p, [row("2026-12-02", "b", 6)])
        self.assertEqual([r["item_id"] for r in prices.read_rows(p)], ["a", "b"])

    def test_movers_ignore_graded_sales_and_other_sources(self):
        rows = [row("2026-11-20", "a", 100), row("2026-12-02", "a", 101), row("2026-12-02", "a", 150, source="ebay-sold"),
                dict(row("2026-11-20", "a", 500), variant="PSA 10"), dict(row("2026-12-02", "a", 900), variant="PSA 10")]
        found, _ = prices.movers(rows, 7, D(2026, 12, 2))
        self.assertEqual([round(m["change_pct"], 1) for m in found], [1.0])


class AuditFixes2(Base):
    def test_broken_cache_file_is_a_miss(self):
        url = prices.card_url("sv08.5-161")
        cache = os.path.join(self.dir, "cache")
        path = os.path.join(cache, "tcgdex", prices.cache_key(url))
        os.makedirs(os.path.dirname(path))
        with open(path, "w") as fh:
            fh.write("{half")
        self.assertEqual(prices.fetch_json(url, cache)["id"], "sv08.5-161")
        self.assertEqual(os.listdir(os.path.dirname(path)), [prices.cache_key(url)])


def card(cid, **usd):
    """A TCGdex card priced per printing: card("x-1", holofoil=5)."""
    return {"id": cid, "name": cid.upper(),
            "pricing": {"tcgplayer": dict((k.replace("_", "-"), {"marketPrice": v}) for k, v in usd.items())}}


class Cards(Base):
    """A collection of made-up cards, and a TCGdex that knows them."""

    def setUp(self):
        Base.setUp(self)
        self.cards = {"x-1": card("x-1", holofoil=5.0, reverse_holofoil=1.0), "x-2": card("x-2", unlimited=45.0, holofoil=90.0)}
        prices.http_get = self.get

    def get(self, url, headers=None):
        self.calls.append(url)
        got = self.cards[url.rsplit("/", 1)[1]]
        if isinstance(got, Exception):
            raise got
        return json.dumps(got).encode("utf-8")

    def hold(self, *rows):
        with open(os.path.join(self.dir, "collection.csv"), "w", encoding="utf-8") as fh:
            fh.write("item_id,kind,variant,grade,status\n" + "".join("%s,card,%s,%s,held\n" % r for r in rows))

    def got(self):
        return [(r["date"][-2:], r["item_id"], r["variant"], r["price_usd"]) for r in self.rows()]


class Printings(Cards):
    """Every printing you hold gets its own row a day."""

    def test_each_printing_held_is_saved_once_a_day(self):
        self.hold(("x-1", "reverse-holofoil", ""), ("x-1", "Holofoil", ""), ("x-1", "holofoil", ""), ("x-2", "unlimited", ""))
        want = [("02", "x-1", "reverse-holofoil", "1.00"), ("02", "x-1", "holofoil", "5.00"), ("02", "x-2", "unlimited", "45.00")]
        run("update", "--dir", self.dir, "--today", "2026-12-02")
        self.assertEqual(self.got(), want)
        self.assertEqual(len(self.calls), 2)                    # one fetch a card, not one a printing
        run("update", "--dir", self.dir, "--today", "2026-12-02")
        self.assertEqual(self.got(), want)

    def test_a_printing_tcgdex_lacks_falls_back_once(self):
        self.hold(("x-2", "1st-edition", ""), ("x-2", "shadowless", ""))
        run("update", "--dir", self.dir, "--today", "2026-12-02")
        run("update", "--dir", self.dir, "--today", "2026-12-02")
        self.assertEqual(self.got(), [("02", "x-2", "holofoil", "90.00")])

    def test_update_with_an_id_saves_the_printing_you_hold(self):
        self.hold(("x-2", "unlimited", ""))
        run("update", "x-2", "x-1", "--dir", self.dir, "--today", "2026-12-02")
        self.assertEqual(self.got(), [("02", "x-2", "unlimited", "45.00"), ("02", "x-1", "holofoil", "5.00")])

    def two(self):
        return [dict(row("2026-11-20", "x-1", 1), variant="reverse-holofoil"),
                dict(row("2026-12-02", "x-1", 1), variant="reverse-holofoil"), row("2026-12-02", "x-1", 5)]

    def test_a_second_printing_is_not_a_price_move(self):
        self.assertEqual(prices.movers(self.two(), 7, D(2026, 12, 2))[0][0]["change_pct"], 0.0)
        later = self.two() + [row("2026-12-12", "x-1", 6), dict(row("2026-12-12", "x-1", 2), variant="reverse-holofoil")]
        found, _ = prices.movers(later, 7, D(2026, 12, 12))
        self.assertEqual([(m["variant"], round(m["change_pct"])) for m in found], [("reverse-holofoil", 100), ("holofoil", 20)])

    def test_show_and_chart_follow_one_printing(self):
        prices.append_rows(self.csv, self.two())
        args = ("--dir", self.dir, "--today", "2026-12-02")
        show = lambda *a: json.loads(run("show", "x-1", "--no-fetch", "--json", *(args + a))[1])["series"]
        self.assertEqual(show(), [["2026-11-20", 1.0], ["2026-12-02", 1.0]])
        self.assertEqual(show("--variant", "holofoil"), [["2026-12-02", 5.0]])
        svg = os.path.join(self.tmp, "c.svg")
        self.assertEqual(run("chart", "x-1", "--svg", svg, *args)[0], 0)
        self.assertIn("2 days", run("chart", "x-1", "--svg", svg, "--variant", "holofoil", *args)[2])


class OneBadCard(Cards):
    """A card that fails is noted and skipped; a refusal, or three failures in a row, ends the run."""

    def run_all(self, **cards):
        self.cards = dict((k.replace("_", "-"), v) for k, v in cards.items())
        self.hold(*[(k, "holofoil", "") for k in self.cards])
        return run("update", "--dir", self.dir, "--today", "2026-12-02")

    def test_a_bad_card_is_skipped(self):
        odd = card("x-2")
        odd["pricing"] = {"tcgplayer": {"holofoil": {"marketPrice": "n/a"}}}
        code, out, _ = self.run_all(x_1=prices.HttpError(0, "u", "timed out"), x_2=odd, x_3=card("x-3", holofoil=3.0),
                                    x_4=prices.HttpError(500, "u"), x_5=["not a card"], x_6=card("x-6", holofoil=6.0))
        self.assertEqual((code, [r["item_id"] for r in self.rows()]), (0, ["x-3", "x-6"]))
        self.assertEqual(out.count("FAILED"), 4)

    def test_a_refusal_stops_at_once(self):
        for http in (403, 429):
            with self.subTest(http=http):
                del self.calls[:]
                code, _, err = self.run_all(x_1=prices.HttpError(http, "u"), x_2=card("x-2", holofoil=2.0))
                self.assertEqual((code, len(self.calls)), (1, 1))
                self.assertIn("Stopping", err)

    def test_three_failures_in_a_row_stop_and_keep_what_was_saved(self):
        down = prices.HttpError(0, "u", "no network")
        code, _, err = self.run_all(x_1=card("x-1", holofoil=1.0), x_2=down, x_3=down, x_4=down, x_5=card("x-5", holofoil=5.0))
        self.assertEqual((code, [r["item_id"] for r in self.rows()]), (1, ["x-1"]))
        self.assertIn("3 cards in a row", err)


class OpenFiles(Cards):
    def update(self):
        self.hold(("x-1", "holofoil", ""))
        return run("update", "--dir", self.dir, "--today", "2026-12-02")

    def test_a_cache_that_cannot_be_saved_does_not_stop_the_run(self):
        open(os.path.join(self.dir, "cache"), "w").close()               # a file where the folder should be
        self.assertEqual((self.update()[0], len(self.rows())), (0, 1))

    def test_prices_csv_open_in_excel_is_a_clear_error(self):
        os.makedirs(self.csv)                                            # like Excel's lock: it can't be opened
        code, _, err = self.update()
        self.assertEqual((code, "open in Excel" in err), (1, True))

    def test_excel_dates_are_read(self):
        with open(self.csv, "w", encoding="utf-8") as fh:
            fh.write("date,item_id,price_usd\n12/2/2026,x-1,5\n2026-12-03,x-1,6\n")
        self.assertEqual([r["date"] for r in prices.read_rows(self.csv)], ["2026-12-02", "2026-12-03"])
        with open(self.csv, "a", encoding="utf-8") as fh:
            fh.write("24/12/2026,x-1,5\n")
        err = io.StringIO()
        with redirect_stderr(err):                                       # one odd row must not stop the daily run
            self.assertEqual(len(prices.read_rows(self.csv)), 2)
        self.assertIn("24/12/2026", err.getvalue())


class LostHeader(unittest.TestCase):
    def test_a_price_file_that_lost_its_column_names_says_so(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "prices.csv")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("\n" + ",".join(prices.HEADER) + "\n2026-12-01,x-1,X,card,holofoil,user,5,\n")
            with self.assertRaisesRegex(prices.PriceError, "column names"):
                prices.read_rows(path)


class HeldCache(Cards):
    def test_a_cache_file_another_program_holds_is_a_miss(self):
        import unittest.mock
        cache = os.path.join(self.dir, "cache")
        url = prices.card_url("x-1")
        self.assertEqual(prices.fetch_json(url, cache)["id"], "x-1")
        real = open

        def held(path, mode="r", *a, **k):
            if str(path).startswith(cache) and mode == "rb":
                raise PermissionError("in use")
            return real(path, mode, *a, **k)
        del self.calls[:]
        with unittest.mock.patch("builtins.open", held):
            self.assertEqual(prices.fetch_json(url, cache)["id"], "x-1")
        self.assertEqual(len(self.calls), 1)                             # asked again instead of stopping


class Reviewed(Cards):
    def test_a_bad_card_held_in_three_printings_is_asked_for_once(self):
        self.cards = {"x-1": prices.HttpError(404, "u"), "x-2": prices.HttpError(500, "u"), "x-3": card("x-3", holofoil=3.0)}
        self.hold(*([("x-1", v, "") for v in ("normal", "holofoil")] + [("x-2", v, "") for v in ("normal", "holofoil", "reverse-holofoil")]
                    + [("x-3", "holofoil", "")]))
        self.assertEqual(run("update", "--dir", self.dir, "--today", "2026-12-02")[0], 0)
        self.assertEqual([r["item_id"] for r in self.rows()], ["x-3"])
        self.assertEqual([u[-3:] for u in self.calls], ["x-1", "x-2", "x-2", "x-3"])     # x-2: its one second try

    def test_refresh_asks_for_a_card_once_not_once_a_printing(self):
        self.hold(("x-1", "holofoil", ""), ("x-1", "reverse-holofoil", ""))
        run("update", "--refresh", "--dir", self.dir, "--today", "2026-12-02")
        self.assertEqual((len(self.rows()), len(self.calls)), (2, 1))

    def test_show_and_chart_follow_the_source_and_the_printing_you_hold(self):
        psa = [dict(row(d, "x-1", p, source="ebay-sold"), variant="PSA 10") for d, p in (("2026-11-20", 90), ("2026-12-02", 95))]
        raw = [dict(row(d, "x-1", p), variant=v) for v, p in (("1st-edition", 5), ("unlimited", 2)) for d in ("2026-12-01", "2026-12-02")]
        prices.append_rows(self.csv, psa + raw)
        self.hold(("x-1", "unlimited", ""))
        args = ("x-1", "--dir", self.dir, "--today", "2026-12-02")
        show = lambda *a: [p for _, p in json.loads(run("show", "--no-fetch", "--json", *(args + a))[1])["series"]]
        self.assertEqual((show(), show("--source", "ebay-sold")), ([2.0, 2.0], [90.0, 95.0]))
        self.assertEqual(run("chart", "--source", "ebay-sold", "--svg", os.path.join(self.tmp, "c.svg"), *args)[0], 0)


if __name__ == "__main__":
    unittest.main()
