import json
import os
import shutil
import tempfile
import unittest

from _load import load, ROOT

_hub = load("pokehub", "pokehub")


class settings:
    """The Settings part of pokehub.py, under short names."""
    FIELDS = _hub.SETTINGS_FIELDS
    current = staticmethod(_hub.settings_current)
    validate = staticmethod(_hub.settings_validate)
    save = staticmethod(_hub.settings_save)
    SettingsConflict = _hub.SettingsConflict
    SettingsInvalid = _hub.SettingsInvalid

EXAMPLE = os.path.join(ROOT, "card-budget", "config.example.json")
WATCH = {"items": [
    {"drop_id": "d1", "name": "Some ETB", "store": "A", "url": "https://a.example/etb", "max_price": 49.99},
    {"drop_id": "d2", "name": "Some Box", "store": "B", "url": "https://b.example/box", "max_price": 161.64}]}


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        shutil.copy(EXAMPLE, os.path.join(self.d, "config.json"))
        self.write("watch.json", WATCH)

    def tearDown(self):
        shutil.rmtree(self.d)

    def write(self, name, doc):
        with open(os.path.join(self.d, name), "w", encoding="utf-8") as fh:
            json.dump(doc, fh)

    def read(self, name):
        with open(os.path.join(self.d, name), encoding="utf-8") as fh:
            return json.load(fh)


class Current(Base):
    def test_current_has_every_field_and_the_watch_list(self):
        cur = settings.current(self.d)
        self.assertEqual(set(cur["config"]), set(f[0] for f in settings.FIELDS))
        self.assertEqual(cur["config"]["budget.max_price_by_type.etb"], 200)
        self.assertEqual(cur["config"]["pokehub.sell_signal_floor"], 50)
        self.assertEqual(cur["config"]["grade.grader"], "PSA")
        self.assertNotIn("watch", cur)                                # store pages have no max of their own
        self.assertEqual(len(cur["base"]), 64)

    def test_a_missing_type_shows_the_everything_else_rule(self):
        c = self.read("config.json")
        del c["budget"]["max_price_by_type"]
        c["budget"]["per_item_max"] = 120
        self.write("config.json", c)
        self.assertEqual(settings.current(self.d)["config"]["budget.max_price_by_type.tin"], 120)


class Validate(unittest.TestCase):
    def test_validate_accepts_good_values(self):
        clean, errors = settings.validate({"config": {
            "budget.max_price_by_type.etb": 55, "budget.monthly_limit": "300", "budget.allow_preorders": False,
            "budget.blocked": [" booster box ", "", "booster box", "sealed/x"], "resale.marketplace": "TCGplayer",
            "scout.worth_it_score": 80, "grade.grader": "cgc", "ship.handling_days": 0}})
        self.assertEqual(errors, {})
        self.assertEqual(clean["config"]["budget.monthly_limit"], 300)
        self.assertEqual(clean["config"]["budget.blocked"], ["booster box", "sealed/x"])
        self.assertEqual(clean["config"]["resale.marketplace"], "tcgplayer")
        self.assertEqual(clean["config"]["grade.grader"], "CGC")

    def test_validate_rejects_each_bad_kind(self):
        bad = {"budget.max_price_by_type.etb": 0, "budget.reserve": -1, "budget.sales_tax_pct": 150,
               "budget.max_qty_per_product": 0, "budget.monthly_limit": "lots", "resale.marketplace": "amazon",
               "budget.allow_preorders": "yes", "scout.worth_it_score": 101, "budget.nope": 1,
               "resale.min_points": 2.5, "budget.per_item_max": True}
        _, errors = settings.validate({"config": bad, "watch": {"u": -5}})
        self.assertEqual(set(errors["config"]), set(bad))
        self.assertIn("watch", errors)                            # store pages have no max of their own
        self.assertEqual(errors["config"]["budget.max_price_by_type.etb"], "must be more than $0")


class Save(Base):
    def test_save_merges_and_keeps_unknown_keys(self):
        c = self.read("config.json")
        c["mine"] = {"x": 1}
        self.write("config.json", c)
        base = settings.current(self.d)["base"]
        cur = settings.save(self.d, {"config": {"budget.max_price_by_type.etb": 55, "resale.trail_pct": 10}}, base)
        c = self.read("config.json")
        self.assertEqual(c["budget"]["max_price_by_type"]["etb"], 55)
        self.assertEqual(c["budget"]["max_price_by_type"]["tin"], 200)
        self.assertEqual(c["resale"]["trail_pct"], 10)
        self.assertEqual(c["mine"], {"x": 1})
        self.assertIn("_note", c)
        self.assertEqual(cur["config"]["budget.max_price_by_type.etb"], 55)

    def test_save_refuses_a_stale_base(self):
        base = settings.current(self.d)["base"]
        c = self.read("config.json")
        c["budget"]["reserve"] = 5
        self.write("config.json", c)
        with self.assertRaises(settings.SettingsConflict):
            settings.save(self.d, {"config": {"budget.reserve": 10}}, base)
        self.assertEqual(self.read("config.json")["budget"]["reserve"], 5)

    def test_save_refuses_bad_values_and_writes_nothing(self):
        base = settings.current(self.d)["base"]
        before = open(os.path.join(self.d, "config.json"), "rb").read()
        with self.assertRaises(settings.SettingsInvalid) as cm:
            settings.save(self.d, {"config": {"budget.reserve": -1, "budget.monthly_limit": 500}}, base)
        self.assertIn("budget.reserve", cm.exception.errors["config"])
        self.assertEqual(open(os.path.join(self.d, "config.json"), "rb").read(), before)

    def test_save_keeps_a_backup(self):
        before = open(os.path.join(self.d, "config.json"), "rb").read()
        settings.save(self.d, {"config": {"budget.reserve": 25}}, settings.current(self.d)["base"])
        self.assertEqual(open(os.path.join(self.d, "config.json.bak"), "rb").read(), before)
        names = sorted(os.listdir(self.d))
        self.assertEqual([n for n in names if not n.startswith("config.json.bak-")],
                         ["config.json", "config.json.bak", "watch.json"])
        self.assertEqual(len(names), 4)

    def test_save_keeps_the_newest_ten_dated_backups(self):
        for i in range(12):
            settings.save(self.d, {"config": {"budget.reserve": 20 + i}}, settings.current(self.d)["base"])
        dated = [n for n in os.listdir(self.d) if n.startswith("config.json.bak-")]
        self.assertEqual(len(dated), 10)
        self.assertEqual(self.read("config.json.bak")["budget"]["reserve"], 30)
        self.assertEqual(self.read(max(dated))["budget"]["reserve"], 30)   # newest kept, even past -9 in one second

    def test_save_refuses_a_config_that_is_not_an_object(self):
        with open(os.path.join(self.d, "config.json"), "w") as fh:
            fh.write("[1, 2]")
        with self.assertRaises(settings.SettingsInvalid) as cm:
            settings.save(self.d, {"config": {"budget.reserve": 25}}, _hub.settings_base(self.d))
        self.assertIn("not a JSON object", cm.exception.errors["config"]["_"])

    def test_store_pages_have_no_max_to_save(self):
        # your price rules decide at every store: Settings never writes watch.json
        before = open(os.path.join(self.d, "watch.json"), "rb").read()
        with self.assertRaises(settings.SettingsInvalid) as cm:
            settings.save(self.d, {"watch": {"https://a.example/etb": 55}}, settings.current(self.d)["base"])
        self.assertIn("watch", cm.exception.errors)
        self.assertEqual(open(os.path.join(self.d, "watch.json"), "rb").read(), before)
        self.assertFalse(os.path.exists(os.path.join(self.d, "watch.json.bak")))

    def test_save_without_a_config_file_starts_one(self):
        os.remove(os.path.join(self.d, "config.json"))
        settings.save(self.d, {"config": {"budget.max_price_by_type.blister": 15}}, settings.current(self.d)["base"])
        self.assertEqual(self.read("config.json"), {"budget": {"max_price_by_type": {"blister": 15}}})


if __name__ == "__main__":
    unittest.main()
