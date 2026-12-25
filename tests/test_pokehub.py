import csv
import datetime
import io
import json
import os
import re
import shutil
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout

from _load import load, ROOT, FIX

dash = load("pokehub", "pokehub")
binder = load("card-collect", "binder")
FX = os.path.join(FIX, "card-resale")
CFG_PATH = os.path.join(ROOT, "card-budget", "config.example.json")
TODAY = datetime.date(2026, 12, 7)


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = dash.main(args)
    return code, out.getvalue(), err.getvalue()


class Fixture(unittest.TestCase):
    """The resale test binder in a temp folder: <tmp>/cards/..."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.d = os.path.join(self.tmp, "cards")
        os.makedirs(self.d)
        for f in ("collection.csv", "prices.csv", "drops.json", "ledger.csv"):
            shutil.copy(os.path.join(FX, f), os.path.join(self.d, f))
        shutil.copy(CFG_PATH, os.path.join(self.d, "config.json"))

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def config(self, **pokehub):
        path = os.path.join(self.d, "config.json")
        with open(path, encoding="utf-8") as fh:
            cfg = json.load(fh)
        cfg["pokehub"] = pokehub
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh)

    def write(self, name, doc):
        with open(os.path.join(self.d, name), "w", encoding="utf-8") as fh:
            json.dump(doc, fh)


class Build(Fixture):
    def test_totals_are_the_binders_own(self):
        out, data = dash.build(self.d, today=TODAY)
        self.assertEqual(out, os.path.join(self.tmp, "pokehub.html"))
        self.assertTrue(os.path.isfile(out))
        coll = binder.read_csv(os.path.join(self.d, "collection.csv"))
        prices = binder.read_prices(os.path.join(self.d, "prices.csv"))
        want = binder.valuation(coll, prices, TODAY)["totals"]
        t = data["binder"]["totals"]
        self.assertEqual((t["rows"], t["cost"], t["value"]), (4, want["cost"], want["value"]))
        self.assertEqual((t["value"], t["gain"]), (1675.9, 432.92))
        self.assertEqual([f for f in os.listdir(self.tmp) if f.endswith(".tmp")], [])

    def test_a_played_copy_is_reduced_once_everywhere(self):
        def one():
            data = dash.build(self.d, today=TODAY)[1]
            return (next(r for r in data["binder"]["rows"] if r["item_id"] == "sv08.5-161"), data["binder"],
                    next(r for r in data["resale"]["items"] if r["item_id"] == "sv08.5-161"))
        row, b, sell = one()
        path = os.path.join(self.d, "collection.csv")
        coll = binder.read_csv(path)
        for r in coll:
            if r["item_id"] == "sv08.5-161":
                r["note"] = "Condition: Heavily Played"
        binder.write_csv(path, coll, binder.FIELDS)
        row2, b2, sell2 = one()
        self.assertAlmostEqual(row2["price"], row["price"] * 0.3)
        self.assertEqual((row["condition_pct"], row2["condition_pct"]), (100, 30))
        self.assertAlmostEqual(row2["hist"][-1][1], row["hist"][-1][1] * 0.3, places=1)
        self.assertAlmostEqual(b["value_history"][-1][1] - b2["value_history"][-1][1], row["value"] - row2["value"], places=1)
        self.assertAlmostEqual(sell2["last"], sell["last"] * 0.3, places=1)

    def test_pack_pulls_count_as_value_not_gain(self):
        with open(os.path.join(self.d, "collection.csv"), "a", encoding="utf-8", newline="") as fh:
            csv.writer(fh).writerow(["sv08.5-018", "Slowpoke", "card", "Prismatic Evolutions", "holofoil", "2", "",
                                     "", "", "", "held", "", "", "pulled from a pack"])
        with open(os.path.join(self.d, "prices.csv"), "a", encoding="utf-8", newline="") as fh:
            csv.writer(fh).writerow(["2026-12-02", "sv08.5-018", "Slowpoke", "card", "holofoil", "tcgplayer-market", "7.47", ""])
        _, data = dash.build(self.d, today=TODAY)
        t = data["binder"]["totals"]
        # the binder's own totals still count the pull at $0 cost ...
        self.assertEqual((t["value"], t["gain"]), (1690.84, 447.86))
        # ... but the page's gain is on what was bought, and the pull's value stands on its own
        self.assertEqual((t["bought_rows"], t["bought_cost"], t["bought_value"], t["bought_gain"], t["bought_gain_pct"]),
                         (4, 1242.98, 1675.9, 432.92, 34.83))
        self.assertEqual((t["pulls_rows"], t["pulls_units"], t["pulls_value"]), (1, 2, 14.94))
        self.assertEqual(round(t["bought_value"] + t["pulls_value"], 2), t["value"])

    def test_no_pulls_means_the_bought_gain_is_the_whole_gain(self):
        _, data = dash.build(self.d, today=TODAY)
        t = data["binder"]["totals"]
        self.assertEqual((t["pulls_rows"], t["pulls_value"]), (0, 0))
        self.assertEqual((t["bought_gain"], t["bought_value"]), (t["gain"], t["value"]))

    def test_a_trigger_under_the_floor_carries_the_high_it_needs(self):
        _, data = dash.build(self.d, today=TODAY)
        ray = [i for i in data["resale"]["items"] if i["item_id"] == "me06-138"][0]
        # cost $280, floor +30% = $364; an 8% fall from $302.85 lands under it, so the high must reach $395.65
        self.assertLess(ray["trigger"], ray["floor"])
        self.assertEqual((ray["floor"], ray["min_high"]), (364.0, 395.65))

    def test_value_history_is_one_point_per_price_day(self):
        _, data = dash.build(self.d, today=TODAY)
        with open(os.path.join(self.d, "prices.csv"), encoding="utf-8") as fh:
            days = sorted(set(r["date"] for r in csv.DictReader(fh)))
        vh = data["binder"]["value_history"]
        self.assertEqual([d for d, _ in vh], days)
        self.assertEqual(vh[-1], ["2026-12-02", 1675.9])
        self.assertEqual(data["binder"]["by_set"][0]["set"], "Prismatic Evolutions")

    def test_adding_a_card_later_is_not_a_gain(self):
        vh = dash.build(self.d, today=TODAY)[1]["binder"]["value_history"]
        with open(os.path.join(self.d, "collection.csv"), "a", encoding="utf-8", newline="") as fh:
            csv.writer(fh).writerow(["sv08.5-018", "Slowpoke", "card", "Prismatic Evolutions", "holofoil", "2", "",
                                     "", "", "", "held", "", "", "pulled from a pack"])
        with open(os.path.join(self.d, "prices.csv"), "a", encoding="utf-8", newline="") as fh:
            csv.writer(fh).writerow(["2026-12-02", "sv08.5-018", "Slowpoke", "card", "holofoil", "tcgplayer-market", "7.47", ""])
        after = dash.build(self.d, today=TODAY)[1]["binder"]["value_history"]
        # its first price counts on the days before it too, so every day goes up by the same 2 x $7.47
        self.assertGreater(len(vh), 1)
        self.assertEqual([[d, round(v - 14.94, 2)] for d, v in after], vh)

    def test_sell_signals_come_from_the_resale_rule(self):
        _, data = dash.build(self.d, today=TODAY)
        act = dict((i["item_id"], i["action"]) for i in data["resale"]["items"])
        self.assertEqual(act["sv08.5-161"], "SELL")
        self.assertEqual(act["sv08.5-167"], "HOLD")
        umb = [i for i in data["resale"]["items"] if i["item_id"] == "sv08.5-161"][0]
        self.assertEqual((umb["last"], umb["high"]), (1077.81, 1214.5))
        self.assertEqual(data["resale"]["report_floor"], 50.0)

    def test_signals_carry_what_one_copy_nets_after_fees(self):
        """The number `resale.py fees` prints, for the marketplace under Settings, "Fees for"."""
        path = os.path.join(self.d, "config.json")
        for market, umbreon, etb in (("ebay", 934.60, 66.85), ("tcgplayer", 975.56, 66.95),
                                     ("mercari", None, None)):      # fees not known: no number, and the page still builds
            with self.subTest(market):
                with open(path, encoding="utf-8") as fh:
                    cfg = json.load(fh)
                cfg.setdefault("resale", {})["marketplace"] = market
                self.write("config.json", cfg)
                _, data = dash.build(self.d, today=TODAY)
                items = dict((i["item_id"], i) for i in data["resale"]["items"])
                self.assertEqual(items["sv08.5-161"].get("net", "missing"), umbreon)
                box = [i for i in data["resale"]["items"] if i["qty"] == 2][0]
                self.assertEqual((box["last"], box.get("net", "missing")), (77.52, etb))     # one of the two

    def test_the_sell_floor_comes_from_config(self):
        self.config(sell_signal_floor=500)
        _, data = dash.build(self.d, today=TODAY)
        self.assertEqual(data["resale"]["report_floor"], 500.0)

    def test_movers_over_the_week(self):
        _, data = dash.build(self.d, today=TODAY)
        m = data["movers"]
        self.assertEqual(m["since"], "2026-11-24")
        self.assertEqual([x["item_id"] for x in m["up"]], ["sealed/delta-reign-etb"])
        self.assertEqual([x["item_id"] for x in m["down"]], ["sv08.5-161"])

    def test_released_drops_carry_negative_days(self):
        _, data = dash.build(self.d, today=TODAY)
        days = dict((d["id"], d["days"]) for d in data["drops"]["drops"])
        self.assertEqual(days["delta-reign-pokemon-center-etb"], -31)
        self.assertEqual(days["pokemon-day-2027-collection"], 53)
        self.assertEqual(data["drops"]["drops"][-1]["id"], "delta-reign-pokemon-center-etb")

    def test_watched_pages_show_before_their_first_check(self):
        self.write("watch.json", {"items": [
            {"drop_id": "d1", "name": "ETB", "store": "Shop A", "url": "https://a.example/etb", "max_price": 49.99},
            {"drop_id": "d1", "name": "ETB", "store": "Shop B", "url": "https://b.example/etb", "max_price": 49.99}]})
        self.write("stock.json", {"checked": "2026-12-07T09:00:00-05:00", "results": [
            {"url": "https://a.example/etb", "store": "Shop A", "name": "ETB", "status": "in_stock", "price": 59.99}]})
        _, data = dash.build(self.d, today=TODAY)
        got = [(s["store"], s["status"], s["price"], s["type_max"]) for s in data["stock"]["items"]]
        self.assertEqual(got, [("Shop A", "in_stock", 59.99, 200), ("Shop B", "not_checked", None, 200)])

    def rules(self, **types):
        path = os.path.join(self.d, "config.json")
        with open(path, encoding="utf-8") as fh:
            cfg = json.load(fh)
        cfg["budget"]["max_price_by_type"] = types
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh)

    def test_drop_over_its_type_rule_is_marked(self):
        self.rules(etb=55)
        _, data = dash.build(self.d, today=TODAY)
        d = dict((x["id"], x) for x in data["drops"]["drops"])
        self.assertTrue(d["delta-reign-pokemon-center-etb"]["over_max"])        # etb at 59.99
        self.assertEqual(d["delta-reign-pokemon-center-etb"]["type_max"], 55)
        self.assertFalse(d["flowing-fists-etb"]["over_max"])                     # no MSRP: not judged
        self.assertFalse(d["pokemon-day-2027-collection"]["over_max"])           # everything else: 200
        self.assertEqual(d["pokemon-day-2027-collection"]["ptype"], "other")

    def test_drop_with_a_tba_msrp_still_builds(self):
        self.rules(etb=55)
        path = os.path.join(self.d, "drops.json")
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
        for x in doc["drops"]:
            if x["id"] == "delta-reign-pokemon-center-etb":
                x["msrp"] = "TBA"
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(doc, fh)
        _, data = dash.build(self.d, today=TODAY)
        d = dict((x["id"], x) for x in data["drops"]["drops"])
        self.assertFalse(d["delta-reign-pokemon-center-etb"]["over_max"])

    def test_links_only_http_or_hash(self):
        with open(os.path.join(dash.HERE, "template.html"), encoding="utf-8") as fh:
            self.assertIn('k === "href" && !/^(https?:|#)/i.test(String(v))) continue', fh.read())

    def test_stock_pages_use_their_types_price_rule(self):
        self.rules(etb=45)
        self.write("drops.json", {"drops": [{"id": "d1", "name": "Some Box", "product": "etb"}]})
        self.write("watch.json", {"items": [
            {"drop_id": "d1", "name": "Some Box", "store": "A", "url": "https://a.example/", "max_price": 49.99},
            {"drop_id": "", "name": "Phantasmal Flames Elite Trainer Box", "store": "B", "url": "https://b.example/",
             "max_price": None},
            {"drop_id": "", "name": "Mystery Collection", "store": "C", "url": "https://c.example/", "max_price": 30}]})
        _, data = dash.build(self.d, today=TODAY)
        got = [(s["store"], s["ptype"], s["type_max"]) for s in data["stock"]["items"]]
        self.assertEqual(got, [("A", "etb", 45), ("B", "etb", 45), ("C", "other", 200)])     # a page's own max is gone
        for s in data["stock"]["items"]:
            self.assertNotIn("max_price", s)
            self.assertNotIn("effective_max", s)
        self.assertEqual(data["budget"]["rules"]["max_price_by_type"],
                         {"booster-box": 200, "etb": 45, "bundle": 200, "ultra-premium-collection": 200,
                          "super-premium-collection": 200, "poster-collection": 200, "tech-sticker-collection": 200,
                          "tin": 200, "mini-tin": 200, "blister": 200})
        # Settings has a box for every price rule card-budget knows
        self.assertEqual([f[0] for f in dash.SETTINGS_FIELDS if f[0].startswith("budget.max_price_by_type.")],
                         ["budget.max_price_by_type." + t for t in data["budget"]["rules"]["max_price_by_type"]])

    def test_the_page_has_a_settings_tab_that_is_read_only_as_a_file(self):
        out, data = dash.build(self.d, today=TODAY)
        with open(out, encoding="utf-8") as fh:
            page = fh.read()
        self.assertIn('<a href="#settings">Settings</a>', page)
        self.assertIn("function settingsSec()", page)
        self.assertIn('"edit":null', page)                                 # the file never carries a token
        self.assertEqual(data["settings"]["config"]["budget.max_price_by_type.etb"], 200)
        self.assertIn("Open PokeHub from its app to change these.", page)

    def test_the_stock_tab_judges_by_the_price_rule(self):
        with open(os.path.join(ROOT, "pokehub", "template.html"), encoding="utf-8") as fh:
            page = fh.read()
        self.assertIn("const maxOf = s => s.type_max;", page)
        self.assertNotIn("Store pages", page)                       # Settings has no per-page max boxes
        self.assertNotIn("S.watch", page)

    def test_the_settings_tab_has_every_setting_with_its_kind(self):
        # the page checks values before saving; its kinds must be the ones pokehub.py enforces
        with open(os.path.join(ROOT, "pokehub", "template.html"), encoding="utf-8") as fh:
            page = fh.read()
        for path, kind, _ in dash.SETTINGS_FIELDS:
            self.assertIn('["%s", "%s",' % (path, kind), page, path)

    def test_card_pictures_come_from_the_lookup_cache(self):
        os.makedirs(os.path.join(self.d, "cache"))
        self.write(os.path.join("cache", "collect-card-sv08.5-161.json"),
                   {"id": "sv08.5-161", "image": "https://assets.tcgdex.net/en/sv/sv08.5/161"})
        _, data = dash.build(self.d, today=TODAY)
        umb = [r for r in data["binder"]["rows"] if r["item_id"] == "sv08.5-161"][0]
        self.assertEqual(umb["img"], "https://assets.tcgdex.net/en/sv/sv08.5/161/low.webp")

    def test_a_name_cannot_close_the_script(self):
        path = os.path.join(self.d, "collection.csv")
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text.replace("Eevee ex", "Eevee <!--<script> </script><img src=x onerror=alert(1)>", 1))
        out, _ = dash.build(self.d, today=TODAY)
        with open(os.path.join(dash.HERE, "template.html"), encoding="utf-8") as fh:
            template = fh.read()
        with open(out, encoding="utf-8") as fh:
            page = fh.read()
        self.assertEqual(page.count("<"), template.count("<"))       # none of the data's own: "<!--<script>" blanked the page
        self.assertIn("Eevee \\u003c!--", page)

    def test_a_wrong_total_writes_nothing(self):
        fake = types.SimpleNamespace(**vars(binder))
        real = binder.valuation

        def off_by_a_dollar(coll, prices, today):
            v = real(coll, prices, today)
            v["totals"]["value"] += 1
            return v
        fake.valuation = off_by_a_dollar
        with self.assertRaises(dash.DashError):
            dash.binder_section(fake, self.d, TODAY, {})

    def test_it_needs_the_rest_of_the_pack(self):
        pack = dash.PACK
        dash.PACK = self.tmp
        try:
            with self.assertRaises(dash.DashError) as cm:
                dash.build(self.d, today=TODAY)
        finally:
            dash.PACK = pack
        self.assertIn("whole PokeHub pack", str(cm.exception))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "pokehub.html")))


class Cli(Fixture):
    def test_build_says_what_it_wrote(self):
        out = os.path.join(self.tmp, "page.html")
        code, text, _ = run(["build", "--dir", self.d, "--out", out, "--today", "2026-12-07"])
        self.assertEqual(code, 0)
        self.assertIn("4 priced rows, value $1,675.90, 0 unpriced", text)
        self.assertTrue(os.path.isfile(out))
        code, text, _ = run(["build", "--dir", self.d, "--out", out, "--today", "2026-12-07", "--json"])
        self.assertEqual(json.loads(text)["today"], "2026-12-07")

    def test_no_binder_yet(self):
        code, _, err = run(["build", "--dir", os.path.join(self.tmp, "empty")])
        self.assertEqual(code, 1)
        self.assertIn("/card-collect", err)
        code, _, err = run(["install", "--dir", os.path.join(self.tmp, "empty"), "--dry-run"])
        self.assertEqual(code, 1)

    def test_install_dry_run_changes_nothing(self):
        code, text, _ = run(["install", "--dir", self.d, "--dry-run"])
        self.assertEqual(code, 0)
        plan = dash.shortcut_plan(self.d)
        self.assertIn("Would create " + plan["path"], text)
        self.assertIn('open --dir "%s"' % os.path.abspath(self.d), plan["args"])
        self.assertIn(os.path.join("pokehub", "pokehub.py"), plan["args"])
        self.assertEqual(plan["kind"], {"win32": "windows-shortcut", "darwin": "mac-app"}.get(sys.platform, "linux-desktop"))

    def test_the_template_holds_one_data_marker(self):
        with open(os.path.join(dash.HERE, "template.html"), encoding="utf-8") as fh:
            self.assertEqual(fh.read().count("/*__DATA__*/null"), 1)

    def test_the_template_works_on_iphone_ipad_and_mac(self):
        with open(os.path.join(dash.HERE, "template.html"), encoding="utf-8") as fh:
            page = fh.read()
        # notch and Dynamic Island, no zoom on rotate, and a layout for phones, iPad portrait and big Macs
        for need in ("viewport-fit=cover", "env(safe-area-inset-left)", "text-size-adjust", "-webkit-backdrop-filter",
                     "(max-width: 640px)", "(max-width: 900px)", "(min-width: 1800px)", "(pointer: coarse)",
                     "pointerdown", "replaceChildren = function"):
            self.assertIn(need, page)
        # CSS that iOS 15 Safari does not have
        for newer in ("color-mix(", ":has(", "@container", "inset:"):
            self.assertNotIn(newer, page)
        # a section with its tab link's own id makes the browser scroll to it: tabs opened part way down
        self.assertIn('id: "tab-" + id', page)


WEBP = b"RIFF\x10\x00\x00\x00WEBPVP8 " + b"\x00" * 8


class Phone(Fixture):
    """build --phone: a folder for a private Claude page on iPhone and iPad."""

    def setUp(self):
        super().setUp()
        os.makedirs(os.path.join(self.d, "cache"))
        for cid, path in (("sv08.5-161", "sv/sv08.5/161"), ("sv08.5-167", "sv/sv08.5/167"), ("me06-138", "me/me06/138")):
            self.write(os.path.join("cache", "collect-card-%s.json" % cid),
                       {"id": cid, "image": "https://assets.tcgdex.net/en/" + path})
        self.out = os.path.join(self.tmp, "phone")
        self.asked = []

    def fetch(self, url):
        self.asked.append(url)
        return WEBP + url.encode()

    def phone(self, fetch=None, **kw):
        return dash.build_phone(self.d, self.out, TODAY, fetch=fetch or self.fetch, **kw)

    def page(self):
        with open(os.path.join(self.out, "index.html"), encoding="utf-8") as fh:
            return fh.read()

    def img(self, data, item_id):
        return [r for r in data["binder"]["rows"] if r["item_id"] == item_id][0]["img"]

    def test_the_folder_holds_the_page_and_its_pictures(self):
        man, data = self.phone()
        self.assertEqual(man["files"][0], "index.html")
        self.assertEqual(len(man["files"]), 4)                      # the page and three card pictures
        for f in man["files"]:
            self.assertTrue(os.path.isfile(os.path.join(self.out, f)), f)
        umb = self.img(data, "sv08.5-161")
        self.assertTrue(umb.startswith("pics/") and umb.endswith(".webp"), umb)
        self.assertIn(umb, man["files"])
        with open(os.path.join(self.out, umb), "rb") as fh:
            self.assertEqual(fh.read(), WEBP + b"https://assets.tcgdex.net/en/sv/sv08.5/161/low.webp")
        page = self.page()
        self.assertNotIn("assets.tcgdex.net", page)                 # a Claude page blocks outside pictures
        self.assertIn('"phone":true', page)
        self.assertIn('"edit":null', page)                          # read only, never a token
        self.assertIn('<meta name="claude:search"', page)

    def test_pictures_are_fetched_once(self):
        self.phone()
        self.assertEqual(len(self.asked), 3)

        def no_network(url):
            raise AssertionError("fetched " + url)
        man, _ = self.phone(fetch=no_network)
        self.assertEqual(man["pictures"]["cached"], 3)
        self.assertEqual(len(man["files"]), 4)

    def test_a_binder_of_a_couple_hundred_cards_gets_every_picture(self):
        rows = [{"img": dash.PIC_HOST + "en/x/%d/low.webp" % i, "value": i} for i in range(230)]
        data = {"binder": {"rows": rows}, "movers": {"up": [], "down": []}, "resale": {"items": []}}
        self.assertEqual(len(dash.phone_picks(data, dash.PHONE_PICTURES)), 230)
        self.assertLess(dash.PHONE_PICTURES, 256)                    # a first publish stays one call

    def test_phones_show_the_pictures_in_lists(self):
        with open(os.path.join(ROOT, "pokehub", "template.html"), encoding="utf-8") as fh:
            css = fh.read().split("</style>")[0]
        self.assertIsNone(re.search(r"\.thumb\s*\{[^}]*display:\s*none", css))

    def test_only_the_most_wanted_pictures_ship(self):
        man, data = self.phone(limit=1)
        self.assertEqual(man["files"], ["index.html", self.img(data, "sv08.5-161")])      # the most valuable
        others = [r["img"] for r in data["binder"]["rows"] if r["item_id"] != "sv08.5-161"]
        self.assertEqual(set(others), {""})                          # the page shows its placeholder

    def test_a_blocked_host_stops_the_fetching(self):
        def blocked(url):
            self.asked.append(url)
            raise dash.Blocked("assets.tcgdex.net answered HTTP 429")
        man, _ = self.phone(fetch=blocked)
        self.assertEqual(len(self.asked), 1)                         # no retries, no next picture
        self.assertEqual(man["files"], ["index.html"])
        self.assertIn("429", man["pictures"]["blocked"])
        self.assertEqual(man["pictures"]["failed"], 3)

    def test_something_that_is_not_a_picture_is_dropped(self):
        man, data = self.phone(fetch=lambda url: b"<html>not found</html>")
        self.assertEqual(man["files"], ["index.html"])
        self.assertEqual(self.img(data, "sv08.5-161"), "")
        self.assertEqual(glob_pics(self.d), [])                      # and never cached

    def test_only_tcgdex_pictures_are_fetched(self):
        self.write(os.path.join("cache", "collect-card-me06-138.json"), {"id": "me06-138", "image": "https://example.com/x"})
        self.phone()
        self.assertEqual(len(self.asked), 2)
        self.assertTrue(all(u.startswith("https://assets.tcgdex.net/") for u in self.asked))

    def test_pictures_no_longer_shown_are_removed(self):
        os.makedirs(os.path.join(self.out, "pics"))
        old = os.path.join(self.out, "pics", "old.webp")
        open(old, "wb").close()
        mine = os.path.join(self.out, "notes.txt")
        open(mine, "w").close()
        self.phone()
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.exists(mine))                        # it only clears its own pictures

    def test_settings_moves_off_the_address_claude_keeps(self):
        # claude.ai keeps #settings for itself, so the phone page's Settings tab is #rules
        self.phone()
        page = self.page()
        self.assertIn('const SET_ID = D.phone ? "rules" : "settings";', page)
        self.assertIn("Change these in PokeHub on your computer, or ask Claude.", page)

    def test_the_default_folder_sits_next_to_cards(self):
        self.assertEqual(dash.default_phone_out(self.d), os.path.join(self.tmp, "pokehub-phone"))

    def test_the_cli_lists_the_files_to_publish(self):
        real = dash.http_get
        dash.http_get = self.fetch
        try:
            args = ["build", "--phone", "--dir", self.d, "--out", self.out, "--today", "2026-12-07"]
            code, text, _ = run(args + ["--json"])
            self.assertEqual(code, 0)
            man = json.loads(text)
            self.assertEqual(man["folder"], os.path.abspath(self.out))
            self.assertEqual(len(man["files"]), 4)
            code, text, _ = run(args)
            self.assertEqual(code, 0)
            self.assertIn("index.html and 3 card pictures", text)
        finally:
            dash.http_get = real


def glob_pics(data_dir):
    return sorted(f for f in os.listdir(os.path.join(data_dir, "cache")) if f.startswith("pokehub-pic-"))


class Door(unittest.TestCase):
    """The one network call: card pictures for build --phone."""

    def test_a_403_or_429_is_a_block(self):
        import urllib.error
        real, pause = dash.urllib.request.urlopen, dash.PIC_PAUSE
        seen = []

        def refuse(req, timeout=None):
            seen.append((req.get_header("User-agent"), timeout))
            raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {}, None)
        dash.urllib.request.urlopen, dash.PIC_PAUSE = refuse, 0
        try:
            with self.assertRaises(dash.Blocked):
                dash.http_get("https://assets.tcgdex.net/en/sv/sv08.5/161/low.webp")
        finally:
            dash.urllib.request.urlopen, dash.PIC_PAUSE = real, pause
        self.assertIn("card-skill/1.0", seen[0][0])
        self.assertEqual(seen[0][1], 20)

    def test_a_redirect_off_the_picture_host_is_refused(self):
        real, pause = dash.urllib.request.urlopen, dash.PIC_PAUSE

        class Resp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def geturl(self): return "https://evil.example/x.webp"
            def read(self, n): return b"RIFF0000WEBP"
        dash.urllib.request.urlopen, dash.PIC_PAUSE = (lambda req, timeout=None: Resp()), 0
        try:
            with self.assertRaises(dash.DashError):
                dash.http_get("https://assets.tcgdex.net/en/sv/sv08.5/161/low.webp")
        finally:
            dash.urllib.request.urlopen, dash.PIC_PAUSE = real, pause


class PriceSource(Fixture):
    """The day a card's price starts coming from somewhere else is not a price move."""

    def movers(self, *last):
        with open(os.path.join(self.d, "prices.csv"), "a", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["2026-11-20", "sv08.5-018", "Slowpoke", "card", "holofoil", "collectr", "10", ""])
            for day, source, usd in last:
                w.writerow([day, "sv08.5-018", "Slowpoke", "card", "holofoil", source, usd, ""])
        with open(os.path.join(self.d, "collection.csv"), "a", encoding="utf-8", newline="") as fh:
            csv.writer(fh).writerow(["sv08.5-018", "Slowpoke", "card", "Prismatic Evolutions", "holofoil", "1", "5",
                                     "", "", "", "held", "", "", ""])
        data = dash.build(self.d, today=TODAY)[1]
        return [m["change_pct"] for m in data["movers"]["up"] if m["item_id"] == "sv08.5-018"]

    def test_a_new_source_is_not_a_move(self):
        self.assertEqual(self.movers(("2026-12-02", "tcgplayer-market", "20")), [])

    def test_the_same_source_still_is(self):
        self.assertEqual(self.movers(("2026-12-02", "collectr", "20")), [100.0])

    def test_two_printings_of_a_card_are_two_sell_checks(self):
        with open(os.path.join(self.d, "collection.csv"), "a", encoding="utf-8", newline="") as fh:
            csv.writer(fh).writerow(["sv08.5-161", "Umbreon ex", "card", "Prismatic Evolutions", "reverse-holofoil", "1", "5",
                                     "", "", "", "held", "", "", ""])
        items = dash.build(self.d, today=TODAY)[1]["resale"]["items"]
        self.assertEqual([(i["variant"], i["cost"]) for i in items if i["item_id"] == "sv08.5-161"],
                         [("holofoil", 760.0), ("reverse-holofoil", 5.0)])


class StuckPage(Fixture):
    def test_a_page_in_use_for_a_moment_is_tried_again(self):
        import unittest.mock
        real, tries = os.replace, []

        def flaky(src, dst):
            tries.append(dst)
            if len(tries) < 3:
                raise PermissionError("in use")
            return real(src, dst)
        with unittest.mock.patch.object(os, "replace", flaky), unittest.mock.patch.object(dash.time, "sleep", lambda s: None):
            out, _ = dash.build(self.d, today=TODAY)
            self.assertEqual((os.path.isfile(out), len(tries)), (True, 3))
            del tries[:]
            dash._s_write(os.path.join(self.d, "config.json"), {"a": 1})
            self.assertEqual(len(tries), 3)


class Honest(Fixture):
    """The page shows what the tools know: what a sold card really cost, and what your rules never buy."""

    def add(self, name, *rows):
        with open(os.path.join(self.d, name), "a", encoding="utf-8", newline="") as fh:
            csv.writer(fh).writerows(rows)

    def test_profit_counts_what_a_sold_card_cost(self):
        def sold(iid, name, cost):
            self.add("collection.csv", [iid, name, "card", "S", "holofoil", "1", cost, "2026-01-02", "", "", "sold", "2026-12-05", "60.00", ""])
            self.add("ledger.csv", ["2026-12-05", "sell", iid, name, "1", "60.00", "60.00", "eBay", ""],
                     ["2026-12-05", "fee", iid, name, "1", "", "8.35", "eBay", ""])

        def profit():
            b = dash.build(self.d, today=TODAY)[1]["budget"]
            return b["profit_on_sold"], b["no_cost"]
        self.assertEqual(profit(), (0, []))
        sold("x-1", "Not in the ledger", "40.00")                    # the collection knows its cost
        self.assertEqual(profit(), (11.65, []))
        sold("x-2", "Pack pull", "")                                 # nothing paid: all of it is profit
        self.assertEqual(profit(), (63.3, []))
        sold("x-3", "Bought and logged", "50.00")                    # the ledger's own cost, once
        self.add("ledger.csv", ["2026-11-05", "buy", "x-3", "Bought and logged", "1", "50.00", "50.00", "eBay", ""])
        self.assertEqual(profit(), (64.95, []))
        self.add("ledger.csv", ["2026-12-05", "sell", "x-4", "In neither", "1", "5.00", "5.00", "eBay", ""])
        self.assertEqual(profit(), (69.95, ["In neither"]))          # its cost counts as $0, and the page says so

    def test_only_the_copies_in_the_ledger_count_against_its_sales(self):
        for cost, day in (("40.00", "2026-12-05"), ("35.00", "2026-10-01")):         # the older one was never in the ledger
            self.add("collection.csv", ["x-1", "A", "card", "S", "holofoil", "1", cost, "2026-01-02", "", "", "sold", day, "60.00", ""])
        self.add("ledger.csv", ["2026-12-05", "sell", "x-1", "A", "1", "60.00", "60.00", "eBay", ""])
        self.assertEqual(dash.build(self.d, today=TODAY)[1]["budget"]["profit_on_sold"], 20.0)

    def test_an_odd_value_is_shown_or_said_in_one_line(self):
        self.write("drops.json", {"drops": [{"id": "a", "name": "A", "release": None}, {"id": "b", "name": "B", "release": "2027-01-02"},
                                         {"id": "c", "name": "C", "release": "2026-01-02"}]})
        out, data = dash.build(self.d, today=TODAY)
        self.assertEqual([d["id"] for d in data["drops"]["drops"]], ["b", "a", "c"])
        with open(os.path.join(self.d, "config.json"), encoding="utf-8") as fh:
            cfg = json.load(fh)
        cfg.setdefault("resale", {})["trail_pct"] = "8%"
        self.write("config.json", cfg)
        code, _, err = run(["build", "--dir", self.d])
        self.assertEqual((code, len(err.strip().splitlines()), os.path.isfile(out)), (1, 1, True), err)
        self.assertIn("8%", err)

    def test_what_your_rules_never_buy_is_marked(self):
        path = os.path.join(self.d, "config.json")
        with open(path, encoding="utf-8") as fh:
            cfg = json.load(fh)
        cfg["budget"].update(blocked=["day 2027"], allow_preorders=False)
        self.write("config.json", cfg)
        self.write("watch.json", {"items": []})
        self.write("stock.json", {"results": [
            {"url": "https://a.example/", "name": "Day box", "drop_id": "pokemon-day-2027-collection", "status": "in_stock", "price": 15},
            {"url": "https://b.example/", "name": "Some ETB", "status": "preorder", "price": 50},
            {"url": "https://c.example/", "name": "Some ETB", "status": "in_stock", "price": 50}]})
        _, data = dash.build(self.d, today=TODAY)
        self.assertEqual([s["barred"] for s in data["stock"]["items"]], ["blocked", "not allowed", ""])
        self.assertEqual([d["id"] for d in data["drops"]["drops"] if d["barred"]], ["pokemon-day-2027-collection"])

    def test_one_bad_value_cannot_blank_the_page(self):
        with open(os.path.join(dash.HERE, "template.html"), encoding="utf-8") as fh:
            page = fh.read()
        self.assertIn('try { tab = make(); } catch (e) {', page)
        self.assertNotIn("v.join(", page.replace("Array.isArray(v) ? v.join(", ""))     # a list typed as plain text
        self.assertNotIn("r.blocked.join(", page)

    def test_the_page_shows_the_warnings_and_the_marks(self):
        with open(os.path.join(dash.HERE, "template.html"), encoding="utf-8") as fh:
            page = fh.read()
        self.assertEqual(page.count("...doubts(r)"), 2)                              # a sell signal and a review
        for part in ("doubts(r).map(", "!s.barred && !overMax(s)", "!d.barred && ", 'd.barred ? chip("neutral", "Blocked")'):
            self.assertIn(part, page)


if __name__ == "__main__":
    unittest.main()
