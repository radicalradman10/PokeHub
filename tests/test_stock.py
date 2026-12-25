import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

from _load import load, ROOT, FIX

stock = load("card-stock", "stock")

SF = os.path.join(FIX, "card-stock")
NOW = "2026-12-02T21:30:00-05:00"
GS = "https://www.gamestop.com/toys-games/trading-cards/products/pokemon-trading-card-game-30th-celebration-elite-trainer-box/20036324.html"


def page(name):
    with open(os.path.join(SF, name), "rb") as fh:
        return fh.read()


def parse(name):
    return stock.parse_page(page(name))


class FakeNet(object):
    """Stands in for http_get: url -> bytes, or an exception to raise. Records every call."""

    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    def __call__(self, url, headers=None):
        self.calls.append(url)
        a = self.answers[url]
        if isinstance(a, Exception):
            raise a
        return a


class Net(unittest.TestCase):
    def setUp(self):
        self.real = stock.http_get

    def tearDown(self):
        stock.http_get = self.real

    def use(self, answers):
        fake = FakeNet(answers)
        stock.http_get = fake
        return fake


class Availability(unittest.TestCase):
    def test_schema_values_in_every_spelling(self):
        cases = {"https://schema.org/InStock": "in_stock", "http://schema.org/InStock/": "in_stock",
                 "schema:LimitedAvailability": "in_stock", "InStoreOnly": "in_stock", "in stock": "in_stock",
                 "https://schema.org/PreOrder": "preorder", "PreSale": "preorder",
                 "BackOrder": "backorder", "https://schema.org/OutOfStock": "out_of_stock",
                 "SoldOut": "out_of_stock", "Discontinued": "out_of_stock", "": None, "Maybe": None, None: None}
        for raw, want in cases.items():
            self.assertEqual(stock.norm_availability(raw), want, raw)

    def test_prices(self):
        self.assertEqual(stock.to_price("$1,077.81"), 1077.81)
        self.assertEqual(stock.to_price(49.99), 49.99)
        self.assertIsNone(stock.to_price("free"))
        self.assertIsNone(stock.to_price(0))


class RealPages(unittest.TestCase):
    """Cut from pages fetched on 2026-12-02 with this tool's User-Agent."""

    def test_gamestop_json_ld_offer_list(self):
        r = parse("gamestop-30th-celebration-etb.html")
        self.assertEqual((r["status"], r["price"], r["via"]), ("out_of_stock", 99.99, "json-ld"))
        self.assertEqual(r["name"], "Pokemon Trading Card Game: 30th Celebration Elite Trainer Box")

    def test_miniature_market_microdata(self):
        r = parse("miniaturemarket-flowing-fists-etb.html")
        self.assertEqual((r["status"], r["price"], r["via"]), ("out_of_stock", 79.99, "microdata"))

    def test_pages_that_mention_captcha_are_not_block_pages(self):
        for name in ("walmart-30th-celebration-etb.html", "target-phantasmal-flames-etb.html"):
            r = parse(name)
            self.assertEqual(r["status"], "unknown", name)
            self.assertEqual(r["via"], "text", name)
            self.assertIn("check it in your browser", r["note"])
        self.assertEqual(parse("walmart-30th-celebration-etb.html")["price"], 118.75)

    def test_a_shopify_429_page_is_a_block(self):
        r = parse("shopify-429.html")
        self.assertEqual((r["status"], r["via"]), ("unknown", "blocked"))


class SchemaShapes(unittest.TestCase):
    def test_every_shape(self):
        table = [
            ("shopify-graph-instock.html", "in_stock", 14.99, "json-ld", "InStock"),
            ("aggregate-offer-nested.html", "preorder", 54.99, "json-ld", "PreOrder"),
            ("aggregate-offer-flat.html", "in_stock", 29.99, "json-ld", "InStock"),
            ("productgroup-variants.html", "backorder", 599.9, "json-ld", "BackOrder"),
            ("limited-schema-prefix.html", "in_stock", 129.99, "json-ld", "LimitedAvailability"),
            ("discontinued.html", "out_of_stock", 21.99, "json-ld", "Discontinued"),
            ("bare-offer.html", "in_stock", 31.99, "json-ld", "InStock"),
            ("microdata-link.html", "preorder", 49.99, "microdata", "PreOrder"),
            ("microdata-text.html", "in_stock", 161.64, "microdata", "In stock"),
        ]
        for name, status, price, via, raw in table:
            with self.subTest(name):
                r = parse(name)
                self.assertEqual((r["status"], r["price"], r["via"], r["availability"]), (status, price, via, raw))

    def test_the_first_product_wins_over_recommendations(self):
        self.assertEqual(parse("shopify-graph-instock.html")["name"], "Pokemon TCG: Pokemon Day 2027 Collection")

    def test_a_broken_json_ld_block_falls_back_to_microdata(self):
        r = parse("microdata-link.html")
        self.assertIn("did not parse", r["note"])

    def test_robot_and_challenge_pages(self):
        for name in ("robot-or-human.html", "cloudflare-challenge.html"):
            r = parse(name)
            self.assertEqual((r["status"], r["via"]), ("unknown", "blocked"), name)

    def test_a_page_with_nothing(self):
        r = stock.parse_page(b"<html><head><title>Pokemon</title></head><body>Add to cart</body></html>")
        self.assertEqual((r["status"], r["via"]), ("unknown", "text"))


class Check(Net):
    STORES = {"min_minutes_between_checks": 5}

    def items(self, *urls_stores):
        return [{"drop_id": "d", "name": "Item %d" % i, "store": s, "url": u, "max_price": None}
                for i, (u, s) in enumerate(urls_stores)]

    def test_one_get_per_url_with_a_pause_between(self):
        fake = self.use({GS: page("gamestop-30th-celebration-etb.html"),
                         "https://a.example/1": page("shopify-graph-instock.html")})
        slept = []
        res, new, notes = stock.check_items(self.items((GS, "GameStop"), ("https://a.example/1", "A")),
                                            {}, self.STORES, NOW, sleep=slept.append)
        self.assertEqual(fake.calls, [GS, "https://a.example/1"])
        self.assertEqual(slept, [stock.PAUSE])
        self.assertEqual([r["status"] for r in res], ["out_of_stock", "in_stock"])
        self.assertEqual(res[0]["http"], 200)
        self.assertEqual(res[0]["checked_at"], NOW)
        self.assertEqual(len(new), 1)
        self.assertTrue(new[0].startswith("NEW: in stock  Item 1 at A, $14.99"))

    def test_403_429_and_robot_pages_stop_that_store_for_the_run(self):
        fake = self.use({"https://b.example/1": stock.HttpError(403), "https://b.example/2": page("bare-offer.html"),
                         "https://c.example/1": stock.HttpError(429),
                         "https://w.example/1": page("robot-or-human.html"), "https://w.example/2": b"",
                         "https://ok.example/1": page("bare-offer.html")})
        items = self.items(("https://b.example/1", "B"), ("https://b.example/2", "B"),
                           ("https://c.example/1", "C"), ("https://w.example/1", "Walmart"),
                           ("https://w.example/2", "Walmart"), ("https://ok.example/1", "OK"))
        res, _, _ = stock.check_items(items, {}, self.STORES, NOW, sleep=lambda s: None)
        self.assertEqual(fake.calls, ["https://b.example/1", "https://c.example/1", "https://w.example/1",
                                      "https://ok.example/1"])
        self.assertEqual([r["via"] for r in res], ["blocked"] * 5 + ["json-ld"])
        self.assertEqual([r["status"] for r in res], ["unknown"] * 5 + ["in_stock"])
        self.assertEqual(res[0]["http"], 403)
        self.assertIn("skipped: B refused a request (HTTP 403)", res[1]["note"])
        self.assertIn("skipped: Walmart showed a robot check", res[4]["note"])

    def test_no_answer_and_404(self):
        self.use({"https://slow.example/1": OSError("timed out"), "https://slow.example/2": b"",
                  "https://g.example/1": stock.HttpError(404)})
        items = self.items(("https://slow.example/1", "Slow"), ("https://slow.example/2", "Slow"),
                           ("https://g.example/1", "G"))
        res, _, _ = stock.check_items(items, {}, self.STORES, NOW, sleep=lambda s: None)
        self.assertEqual(res[0]["note"], "no answer: timed out")
        self.assertIn("did not answer earlier this run", res[1]["note"])
        self.assertEqual((res[2]["http"], res[2]["via"]), (404, "text"))
        self.assertIn("not listed yet", res[2]["note"])

    def test_the_minimum_interval_and_force(self):
        prev = {"results": [{"url": GS, "store": "GameStop", "status": "out_of_stock", "price": 99.99,
                             "checked_at": "2026-12-02T21:27:00-05:00", "via": "json-ld", "http": 200}]}
        fake = self.use({GS: page("shopify-graph-instock.html")})
        res, new, notes = stock.check_items(self.items((GS, "GameStop")), prev, self.STORES, NOW)
        self.assertEqual(fake.calls, [])
        self.assertEqual(res[0]["status"], "out_of_stock")
        self.assertIn("checked 3 min ago (minimum 5 min", notes[0])
        res, new, _ = stock.check_items(self.items((GS, "GameStop")), prev, self.STORES, NOW, force=True)
        self.assertEqual(fake.calls, [GS])
        self.assertEqual(res[0]["status"], "in_stock")
        self.assertEqual(len(new), 1)
        res, _, _ = stock.check_items(self.items((GS, "GameStop")), prev, self.STORES, "2026-12-02T21:33:00-05:00")
        self.assertEqual(len(fake.calls), 2)

    def test_new_lines_only_on_a_change_to_in_stock_or_preorder(self):
        old = {"status": "in_stock"}
        r = {"status": "in_stock", "name": "X", "store": "S", "price": 70.0, "url": "u"}
        self.assertIsNone(stock.new_line(r, old))
        self.assertIn("NEW: preorder", stock.new_line(dict(r, status="preorder"), old))
        self.assertIsNone(stock.new_line(dict(r, status="out_of_stock"), None))
        etb = {"type": "etb", "max": 59.99, "words": "your $59.99 ETB rule", "short": "$59.99 ETB"}
        self.assertIn("(over your $59.99 ETB rule)", stock.new_line(r, None, etb))
        self.assertIn("(within your $59.99 ETB rule)", stock.new_line(dict(r, price=55.0), None, etb))
        self.assertNotIn("rule", stock.new_line(dict(r, price=None), None, etb))

    def test_http_get_identifies_itself(self):
        seen = {}

        class Resp(object):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b"ok"

        def fake_urlopen(req, timeout=None):
            seen["ua"] = req.get_header("User-agent")
            seen["timeout"] = timeout
            return Resp()

        real = stock.urllib.request.urlopen
        stock.urllib.request.urlopen = fake_urlopen
        try:
            self.assertEqual(self.real("https://x.example/"), b"ok")
        finally:
            stock.urllib.request.urlopen = real
        self.assertEqual(seen["ua"], "card-skill/1.0 (+https://github.com/Jakeschincariol/card-skill)")
        self.assertEqual(seen["timeout"], 20)


class Cli(Net):
    def setUp(self):
        Net.setUp(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        shutil.copy(os.path.join(FIX, "card-snipe", "drops.json"), os.path.join(self.d, "drops.json"))

    def tearDown(self):
        Net.tearDown(self)
        self.tmp.cleanup()

    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = stock.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_add_check_mark_show(self):
        code, out, _ = self.run_cli(["add", "--dir", self.d, "--drop", "pokemon-day-2027-collection",
                                     "--store", "Example Games", "--url", "https://games.example/p/day-2027"])
        self.assertEqual(code, 0)
        self.assertIn("your $200.00 everything-else rule decides", out)
        with open(os.path.join(self.d, "watch.json"), encoding="utf-8") as fh:
            w = json.load(fh)
        self.assertEqual(w["items"][0]["name"], "Pokémon Day 2027 Collection")
        self.assertNotIn("max_price", w["items"][0])                 # no max of its own: the rule decides
        self.run_cli(["add", "--dir", self.d, "--name", "30th ETB", "--store", "GameStop", "--url", GS])
        self.use({"https://games.example/p/day-2027": page("shopify-graph-instock.html"),
                  GS: page("gamestop-30th-celebration-etb.html")})
        stock.PAUSE, pause = 0, stock.PAUSE
        try:
            code, out, _ = self.run_cli(["check", "--dir", self.d, "--now", NOW])
        finally:
            stock.PAUSE = pause
        self.assertEqual(code, 0)
        self.assertIn("NEW: in stock  Pokémon Day 2027 Collection at Example Games, $14.99", out)
        with open(os.path.join(self.d, "stock.json"), encoding="utf-8") as fh:
            doc = json.load(fh)
        self.assertEqual(doc["checked"], NOW)
        for key in ("url", "store", "name", "drop_id", "status", "price", "checked_at", "http", "via"):
            self.assertIn(key, doc["results"][0])
        code, out, _ = self.run_cli(["mark", "--dir", self.d, GS, "in_stock", "--price", "99.99",
                                     "--now", "2026-12-02T21:40:00-05:00"])
        self.assertIn("NEW: in stock  30th ETB at GameStop, $99.99", out)
        with open(os.path.join(self.d, "stock.json"), encoding="utf-8") as fh:
            doc = json.load(fh)
        self.assertEqual([r["via"] for r in doc["results"]], ["json-ld", "browser"])
        code, _, err = self.run_cli(["mark", "--dir", self.d, GS, "maybe"])
        self.assertEqual(code, 1)
        code, out, _ = self.run_cli(["show", "--dir", self.d])
        self.assertIn("browser", out)

    def rules(self, **budget):
        with open(os.path.join(self.d, "config.json"), "w", encoding="utf-8") as fh:
            json.dump({"budget": budget}, fh)

    def two_pages(self):
        self.rules(max_price_by_type={"etb": 50}, per_item_max=20)
        with open(os.path.join(self.d, "watch.json"), "w", encoding="utf-8") as fh:
            json.dump({"items": [
                {"drop_id": "", "name": "Flowing Fists Elite Trainer Box", "store": "A", "url": "https://a.example/etb",
                 "max_price": 500},                                   # left from before: counts for nothing
                {"drop_id": "pokemon-day-2027-collection", "name": "Pokémon Day 2027 Collection", "store": "B",
                 "url": "https://b.example/day"}]}, fh)
        self.use({"https://a.example/etb": page("aggregate-offer-nested.html"),       # preorder $54.99
                  "https://b.example/day": page("shopify-graph-instock.html")})       # in stock $14.99

    def check(self, *extra):
        stock.PAUSE, pause = 0, stock.PAUSE
        try:
            return self.run_cli(["check", "--dir", self.d, "--now", NOW] + list(extra))
        finally:
            stock.PAUSE = pause

    def test_pages_are_judged_by_their_types_price_rule(self):
        self.two_pages()
        code, out, _ = self.check()
        self.assertEqual(code, 0)
        self.assertIn("(over your $50.00 ETB rule)", out)
        self.assertIn("(within your $20.00 everything-else rule)", out)
        self.assertIn("over $50.00 ETB", out)                       # the table's rule column
        self.assertIn("within $20.00 everything else", out)
        code, out, _ = self.run_cli(["show", "--dir", self.d])
        self.assertIn("over $50.00 ETB", out)

    def test_a_price_exactly_at_the_rule_is_within_it(self):
        self.assertEqual([stock.judge({"price": p}, {"max": 50.0}) for p in (49.99, 50.0, 50.01)],
                         ["within", "within", "over"])

    def test_check_json_carries_the_rule(self):
        self.two_pages()
        code, out, _ = self.check("--json")
        res = json.loads(out)["results"]
        self.assertEqual([(r["rule_type"], r["rule_max"], r["over_rule"]) for r in res],
                         [("etb", 50.0, True), ("other", 20.0, False)])
        with open(os.path.join(self.d, "stock.json"), encoding="utf-8") as fh:
            self.assertNotIn("rule_max", fh.read())                  # judged when shown, never stored

    def test_add_keeps_no_max_of_its_own(self):
        self.rules(max_price_by_type={"etb": 60})
        code, out, _ = self.run_cli(["add", "--dir", self.d, "--name", "Flowing Fists Elite Trainer Box",
                                     "--store", "GameStop", "--url", GS])
        self.assertEqual(code, 0)
        self.assertIn("your $60.00 ETB rule decides", out)
        with open(os.path.join(self.d, "watch.json"), encoding="utf-8") as fh:
            self.assertNotIn("max_price", json.load(fh)["items"][0])
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            stock.main(["add", "--dir", self.d, "--name", "x", "--store", "s", "--url", GS, "--max-price", "10"])

    def test_check_without_a_watch_list(self):
        code, _, err = self.run_cli(["check", "--dir", self.d])
        self.assertEqual(code, 1)
        self.assertIn("stock.py add", err)

    def test_parse_exit_codes(self):
        code, out, _ = self.run_cli(["parse", os.path.join(SF, "aggregate-offer-nested.html")])
        self.assertEqual(code, 0)
        self.assertIn("preorder  $54.99  via json-ld", out)
        code, _, _ = self.run_cli(["parse", os.path.join(SF, "robot-or-human.html")])
        self.assertEqual(code, 1)


class AuditFixes(Net):
    def test_ambiguous_prices_are_unknown(self):
        self.assertIsNone(stock.to_price("1.299,99 \u20ac"))
        self.assertIsNone(stock.to_price("USD 1 299.00"))
        self.assertEqual(stock.to_price("$1,299.99"), 1299.99)
        self.assertEqual(stock.to_price("49.99 USD"), 49.99)

    def test_related_products_list_does_not_win_over_the_product(self):
        ld = [{"@type": "ItemList", "itemListElement": [{"@type": "ListItem", "item": {
                  "@type": "Product", "name": "Other", "offers": {"@type": "Offer", "price": "49.99",
                  "availability": "https://schema.org/InStock"}}}]},
              {"@type": "Product", "name": "Real", "offers": {"@type": "Offer", "price": "59.99",
               "availability": "https://schema.org/OutOfStock"}}]
        html = "<script type=\"application/ld+json\">%s</script>" % json.dumps(ld)
        r = stock.parse_jsonld(html)
        self.assertEqual((r["status"], r["price"]), ("out_of_stock", 59.99))

    def test_recently_blocked_store_is_skipped_unless_forced(self):
        url = "https://b.example/1"
        prev = {"results": [{"url": url, "store": "B", "via": "blocked", "status": "unknown",
                             "checked_at": "2026-12-02T19:30:00-05:00"}]}
        items = [{"name": "X", "store": "B", "url": url}, {"name": "Y", "store": "B", "url": url + "x"}]
        fake = self.use({url: page("bare-offer.html"), url + "x": page("bare-offer.html")})
        stores = {"min_minutes_between_checks": 5, "blocked_cooldown_hours": 6}
        res, _, notes = stock.check_items(items, prev, stores, NOW, sleep=lambda s: None)
        self.assertEqual(fake.calls, [])
        self.assertTrue(any("was blocked 120 min ago" in n for n in notes))
        stock.check_items(items, prev, stores, NOW, force=True, sleep=lambda s: None)
        self.assertEqual(len(fake.calls), 2)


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
        with tempfile.TemporaryDirectory() as d, unittest.mock.patch.object(stock.os, "replace", flaky), \
                unittest.mock.patch.object(stock.time, "sleep", lambda s: None):
            path = os.path.join(d, "f")
            stock.write_json(path, {})
            self.assertTrue(os.path.exists(path))
            self.assertEqual(len(srcs), 3)
            self.assertTrue(srcs[0].endswith(".%d.tmp" % os.getpid()))


class MainProduct(unittest.TestCase):
    """Only the product the page is about counts, at a price in dollars."""
    LD = '<script type="application/ld+json">%s</script>'

    def test_related_products_do_not_count(self):
        etb = ('<meta itemprop="priceValidUntil" content="2027-12-31"><meta itemprop="price" content="79.99">'
               '<link itemprop="availability" href="https://schema.org/OutOfStock">')
        sleeves = '<span itemprop="price">$4.99</span><link itemprop="availability" href="https://schema.org/InStock">'
        listed = self.LD % json.dumps({"@type": "ItemList", "itemListElement": [{"@type": "ListItem", "item": {
            "@type": "Product", "name": "Sleeves", "offers": {"price": 4.99, "availability": "InStock"}}}]})
        for html, want in ((etb + sleeves, ("out_of_stock", 79.99, "microdata")),
                           (listed + etb, ("out_of_stock", 79.99, "microdata")),
                           (listed, ("unknown", None, "text"))):
            r = stock.parse_page(html)
            self.assertEqual((r["status"], r["price"], r["via"]), want)

    def test_a_price_that_is_not_in_dollars_is_unknown(self):
        def ld(offers):
            return self.LD % json.dumps({"@type": "Product", "offers": offers})
        micro = '<meta itemprop="priceCurrency" content="%s"><meta itemprop="price" content="79.99"><i itemprop="availability">InStock</i>'
        offer = {"@type": "Offer", "availability": "InStock"}
        for cur, want in (("CAD", None), ("usd", 79.99), ("$", 79.99)):
            money = {"price": "79.99", "priceCurrency": cur}
            for html in (ld(dict(offer, **money)), ld(dict(offer, priceSpecification=money)), micro % cur,
                         ld({"@type": "AggregateOffer", "priceCurrency": cur, "offers": [dict(offer, price=79.99)]})):
                r = stock.parse_page(html)
                self.assertEqual((r["status"], r["price"]), ("in_stock", want), html)


class Refusals(Net):
    setUp, tearDown, run_cli = Cli.setUp, Cli.tearDown, Cli.run_cli
    STORES = {"min_minutes_between_checks": 5, "blocked_cooldown_hours": 6}
    A, B, C = ({"name": n, "store": "S", "url": "https://s.example/" + n} for n in "abc")

    def test_a_robot_check_is_a_refusal_whatever_its_code(self):
        widget = b'<title>Not found</title><div class="g-recaptcha"></div>'       # a sign-up form, not a robot check
        fake = self.use({self.A["url"]: stock.HttpError(404, widget), self.C["url"]: b"",
                         self.B["url"]: stock.HttpError(503, page("cloudflare-challenge.html"))})
        res, _, _ = stock.check_items([self.A, self.B, self.C], {}, self.STORES, NOW, sleep=lambda s: None)
        self.assertEqual(fake.calls, [self.A["url"], self.B["url"]])
        self.assertEqual([(r["via"], r["http"]) for r in res], [("text", 404), ("blocked", 503), ("blocked", None)])

    def test_the_whole_store_rests_until_the_cooldown_ends(self):
        items = [self.B, self.A]
        fake = self.use({self.A["url"]: stock.HttpError(403), self.B["url"]: page("bare-offer.html"),
                         self.C["url"]: page("bare-offer.html")})

        def go(cmd, clock, *extra):
            with open(os.path.join(self.d, "watch.json"), "w", encoding="utf-8") as fh:
                json.dump({"items": items}, fh)
            code, _, err = self.run_cli([cmd, "--dir", self.d, "--now", "2026-12-02T%s:00-05:00" % clock] + list(extra))
            self.assertEqual(code, 0, err)
            with open(os.path.join(self.d, "stock.json"), encoding="utf-8") as fh:
                return [r["status"] for r in json.load(fh)["results"]]
        stock.PAUSE, pause = 0, stock.PAUSE
        self.addCleanup(setattr, stock, "PAUSE", pause)
        self.assertEqual(go("check", "09:00"), ["in_stock", "unknown"])
        go("mark", "09:06", self.A["url"], "preorder")                     # you read the refused page in your browser
        items.append(self.C)                                               # and watch one more page of that store
        for clock in ("10:00", "12:00", "14:55"):
            self.assertEqual(go("check", clock), ["in_stock", "preorder", "unknown"])
        self.assertEqual(fake.calls, [self.B["url"], self.A["url"]])
        fake.answers.update({i["url"]: page("discontinued.html") for i in items})
        self.assertEqual(go("check", "15:05"), ["out_of_stock"] * 3)       # the runs in between didn't make it longer
        self.assertEqual(fake.calls, [self.B["url"], self.A["url"]] * 2 + [self.C["url"]])


class Together(Net):
    """Runs that overlap don't lose each other's work."""
    setUp, tearDown, run_cli = Cli.setUp, Cli.tearDown, Cli.run_cli
    rules, two_pages, check = Cli.rules, Cli.two_pages, Cli.check

    def test_the_lock_is_held_from_read_to_write_but_not_while_fetching(self):
        import unittest.mock
        seen, lock = [], os.path.join(self.d, ".lock")

        def spy(what, real):
            def call(path, *a):
                seen.append((what, os.path.basename(path), os.path.exists(lock)))
                return real(path, *a)
            return call
        self.two_pages()
        with unittest.mock.patch.multiple(stock, read_json=spy("read", stock.read_json),
                                          write_json=spy("write", stock.write_json), http_get=spy("get", stock.http_get)):
            for name, go in (("watch.json", lambda: self.run_cli(["add", "--dir", self.d, "--name", "x", "--store", "A",
                                                                  "--url", "https://a.example/etb"])),
                             ("stock.json", self.check),
                             ("stock.json", lambda: self.run_cli(["mark", "--dir", self.d, GS, "in_stock"]))):
                del seen[:]
                self.assertEqual(go()[0], 0)
                self.assertIn(("read", name, True), seen[:seen.index(("write", name, True))])
                self.assertFalse([s for s in seen if s[0] == "get" and s[2]])

    def test_a_check_keeps_what_was_saved_while_it_was_fetching(self):
        self.two_pages()
        a, b, gone, real = "https://a.example/etb", "https://b.example/day", "https://gone.example/", stock.http_get
        with open(os.path.join(self.d, "stock.json"), "w", encoding="utf-8") as fh:
            json.dump({"results": [{"url": gone, "drop_id": "x", "status": "in_stock", "price": 5, "via": "json-ld",
                                    "checked_at": "2026-06-01T09:00:00-05:00"}]}, fh)

        def slow(url, headers=None):
            if url == a:                      # Claude reads the other page in your browser meanwhile
                self.run_cli(["mark", "--dir", self.d, b, "out_of_stock", "--now", "2026-12-02T21:30:20-05:00"])
            return real(url)
        stock.http_get = slow
        self.assertEqual(self.check()[0], 0)
        with open(os.path.join(self.d, "stock.json"), encoding="utf-8") as fh:
            saved = sorted((r["url"], r["status"], r["via"]) for r in json.load(fh)["results"])
        self.assertEqual(saved, [(a, "preorder", "json-ld"), (b, "out_of_stock", "browser")])    # `gone` isn't watched


class Reviewed(Net):
    setUp, tearDown, run_cli = Cli.setUp, Cli.tearDown, Cli.run_cli

    def test_a_first_product_without_a_status_is_unknown(self):
        ld = lambda *docs: "".join(MainProduct.LD % json.dumps(dict(d, **{"@type": "Product"})) for d in docs)
        stock_of = lambda s, p: {"price": p, "availability": s}
        etb, sleeves = {"name": "ETB"}, {"name": "Sleeves", "offers": stock_of("InStock", 4.99)}
        item = '<div itemscope itemtype="https://schema.org/%s">'
        micro = '<meta itemprop="price" content="%s"><link itemprop="availability" href="https://schema.org/%s">'
        for html, want in ((ld(etb, sleeves), ("unknown", None)), (ld({}, sleeves), ("unknown", None)),
                           (ld(etb, dict(etb, offers=stock_of("OutOfStock", 79.99)), sleeves), ("out_of_stock", 79.99)),
                           (item % "Product" + "ETB</div>" + item % "Product" + micro % (4.99, "InStock"), ("unknown", None)),
                           (item % "Product" + item % "Offer" + micro % (54.99, "OutOfStock") + "</div>" + item % "Offer"
                            + micro % (55.99, "InStock"), ("in_stock", 55.99))):
            r = stock.parse_page(html)
            self.assertEqual((r["status"], r["price"]), want, html)

    def test_a_refusal_rests_the_site_whatever_the_watch_list_says(self):
        stock.PAUSE, pause = 0, stock.PAUSE
        self.addCleanup(setattr, stock, "PAUSE", pause)
        a, b = "https://s.example/a", "https://s.example/b"
        other = "https://other.example/c"
        fake = self.use({a: stock.HttpError(403), b: page("bare-offer.html"), other: page("bare-offer.html")})

        def check(clock, *items):
            with open(os.path.join(self.d, "watch.json"), "w", encoding="utf-8") as fh:
                json.dump({"items": [{"name": "x", "store": s, "url": u} for s, u in items]}, fh)
            self.assertEqual(self.run_cli(["check", "--dir", self.d, "--now", "2026-12-02T%s:00-05:00" % clock])[0], 0)
        check("09:00", ("Pok\u00e9mon Center", a))
        check("09:10", ("Pokemon Center", a))                              # the store under another name
        for clock in ("09:20", "09:30"):                                   # none of its pages is watched for a while
            check(clock, ("Other", other))
        check("14:50", ("Pokemon Center", b))
        self.assertEqual(fake.calls, [a, other, other])
        check("15:05", ("Pokemon Center", b))
        self.assertEqual(fake.calls, [a, other, other, b])
