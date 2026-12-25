#!/usr/bin/env python3
"""Shipper for card-ship. Standard library only, no network.

Picks how to ship each sale, prints the packing checklist and a weight
estimate, and keeps the shipping log in cards/shipments.csv. It never buys
postage: you buy the label on the marketplace or a label service.

    python3 ship.py pack --value 1250                        # a single card
    python3 ship.py pack --value 84.99 --kind sealed --product etb
    python3 ship.py pack --value 12 --marketplace tcgplayer
    python3 ship.py log sv08.5-161 --value 1077.81 --order-ref 27-14052-88731
    python3 ship.py shipped sv08.5-161 --tracking 9400111202555842761234 [--postage 6.45]
    python3 ship.py due [--today 2026-12-07]
    python3 ship.py list
    pack and log take --item-price (one item, before shipping and tax) and --cards N
    add --dir DIR (data folder, default cards), --json, --today YYYY-MM-DD

The rules (rules.json next to this file, checked 2026-12-02, check current):
  eBay standard envelope  raw cards only, item price $20 or less (before tax),
                          up to 3 oz, at most 2 cards in toploaders, no graded
                          cards; label bought on eBay, tracking built in
  eBay signature          order total (incl. shipping and tax) of $750 or more
                          needs signature confirmation for seller protection
  TCGplayer tracking      recommended over $20, required over $49.99
  TCGplayer signature     required for orders of $250 or more
  everything else         a tracked package: bubble mailer for cards, a box
                          with padding for sealed product (double box for a
                          booster box)
  due                     a sale is due within ship.handling_days business
                          days (Mon-Fri; public holidays are not skipped)
  value                   what the buyer paid for the order, incl. shipping
                          and tax (that is what the signature rules use)

Sources: ebay.com/help ... ebay-standard-envelope?id=5308, ebay.com/help ...
signature-confirmation-policy?id=5154, help.tcgplayer.com articles 202366108
and 201400697 (full URLs in rules.json).
"""

import argparse
import contextlib
import csv
import datetime
import importlib.util
import json
import math
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
RULES_PATH = os.path.join(HERE, "rules.json")
BUDGET_PATH = os.path.join(HERE, "..", "card-budget", "budget.py")
SHIP_FIELDS = ["sold_on", "item_id", "name", "order_ref", "value", "method", "signature", "insured",
               "tracking", "shipped_on", "status"]
LEDGER_FIELDS = ["date", "type", "item_id", "name", "qty", "unit_price", "amount", "store", "note"]
PRODUCTS = ["booster-box", "etb", "bundle", "collection", "tin", "blister", "pack", "other"]
MARKETS = {"ebay": "eBay", "tcgplayer": "TCGplayer"}
DEFAULTS = {"handling_days": 2, "marketplace": "ebay"}


class ShipError(Exception):
    pass


# ---------- small helpers ----------

def money(x):
    x = float(x)
    sign = "-" if x < -0.004 else ""
    s = "{:,.2f}".format(abs(x))
    return sign + "$" + (s[:-3] if s.endswith(".00") else s)


def parse_date(s, what="date"):
    for form in ("%Y-%m-%d", "%m/%d/%Y"):       # Excel saves a CSV's dates as 12/24/2026
        try:
            return datetime.datetime.strptime(str(s)[:10], form).date()
        except ValueError:
            pass
    raise ShipError("%s must be YYYY-MM-DD, got %r" % (what, s))


def today_of(s):
    return parse_date(s, "--today") if s else datetime.date.today()


def load_rules(path=RULES_PATH):
    if not os.path.exists(path):
        raise ShipError("no rules.json next to ship.py (%s): reinstall card-ship" % path)
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def read_config(data_dir):
    """The ship and resale sections of cards/config.json, over the defaults."""
    cfg = dict(DEFAULTS)
    path = os.path.join(data_dir, "config.json")
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as fh:
                doc = json.load(fh)
        except ValueError as e:
            raise ShipError("%s is not valid JSON: %s" % (path, e))
        ship = doc.get("ship") or {}
        if "handling_days" in ship:
            cfg["handling_days"] = int(ship["handling_days"])
        mk = (doc.get("resale") or {}).get("marketplace")
        if mk:
            cfg["marketplace"] = str(mk).lower()
    return cfg


def read_csv(path):
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8-sig") as fh:
        rows = [dict(r) for r in csv.DictReader(fh)]
    if rows and "item_id" not in rows[0]:        # read as it is, the next save would wipe every row
        raise ShipError("%s: the first line must hold the column names (item_id, ...); undo your last edit" % path)
    return rows


def write_csv(path, rows, fields):
    fields = fields + [k for k in (rows[0] if rows else {}) if k is not None and k not in fields]  # your own columns stay
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".%d.tmp" % os.getpid()
    with open(tmp, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in fields})
    for i in range(5):  # Windows: PermissionError while another process has the target open
        try:
            os.replace(tmp, path)
            break
        except PermissionError:
            if i == 4:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                raise
            time.sleep(0.2)


def load_budget(path=BUDGET_PATH):
    """card-budget's budget.py (for data_lock), or None when it is not next to this skill."""
    path = os.path.abspath(path)
    if not os.path.exists(path):
        return None
    spec = importlib.util.spec_from_file_location("card_budget", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def add_business_days(d, n):
    """The date n business days (Mon-Fri) after d."""
    out = d
    left = int(n)
    while left > 0:
        out += datetime.timedelta(days=1)
        if out.weekday() < 5:
            left -= 1
    return out


def business_days_between(a, b):
    """Business days after a, up to and including b (0 when b <= a)."""
    n, d = 0, a
    while d < b:
        d += datetime.timedelta(days=1)
        if d.weekday() < 5:
            n += 1
    return n


# ---------- the method ----------

def _label_weight(oz):
    up = int(math.ceil(oz - 1e-9))
    if up <= 16:
        return "%d oz" % max(up, 1)
    lb = int(up // 16)
    rest = up - 16 * lb
    return "%d lb" % lb if not rest else "%d lb %d oz" % (lb, rest)


def choose(value, kind="card", product="", graded=False, cards=1, marketplace="ebay", rules=None, item_price=None):
    """Pure function: method, checklist and weight for one sale.

    value is the order total the buyer paid (the signature rules use it); for the
    eBay standard envelope the item price must be $20 or less, so pass the item
    price as item_price when it differs."""
    rules = rules or load_rules()
    value = float(value)
    kind = (kind or "card").lower()
    product = (product or "").lower()
    marketplace = (marketplace or "ebay").lower()
    if kind not in ("card", "sealed"):
        raise ShipError("kind must be card or sealed")
    if marketplace not in MARKETS:
        raise ShipError("marketplace must be ebay or tcgplayer")
    if kind == "sealed" and not product:
        product = "other"
    if kind == "sealed" and product not in PRODUCTS:
        raise ShipError("product must be one of %s" % ", ".join(PRODUCTS))
    cards = max(int(cards or 1), 1)
    w = rules.get("weights_oz_estimate", {})
    eb = rules.get("ebay", {})
    env = eb.get("standard_envelope", {})
    tp = rules.get("tcgplayer", {})
    why, notes = [], []
    tracking, signature, envelope_ok = True, False, False

    if kind == "card" and not graded:
        one = w.get("card", 0.06) + w.get("penny_sleeve", 0.02) + w.get("toploader", 0.25) + w.get("team_bag", 0.03)
        env_oz = cards * one + w.get("cardboard", 0.3) + w.get("envelope", 0.2)
        mailer_oz = cards * one + 2 * w.get("cardboard", 0.3) + w.get("bubble_mailer", 0.5)
    elif kind == "card":
        env_oz = 0
        mailer_oz = cards * (w.get("graded_slab", 1.7) + w.get("slab_bag", 0.1)) + 2 * w.get("cardboard", 0.3) \
            + w.get("bubble_mailer", 0.5)
    else:
        env_oz = 0
        box = w.get("double_box", 14) if product == "booster-box" else w.get("box_and_padding", 8)
        mailer_oz = w.get(product, w.get("other", 16)) + box

    if marketplace == "ebay":
        sig_from = float(eb.get("signature_from", 750))
        signature = value >= sig_from - 1e-9
        if signature:
            why.append("signature confirmation: eBay protects orders of %s or more (total incl. shipping and tax) "
                       "only with signature confirmation" % money(sig_from))
        if kind == "card" and not graded:
            reasons = []
            if (value if item_price is None else float(item_price)) > float(env.get("max_item_price", 20)) + 1e-9:
                reasons.append("over the %s item price limit" % money(env.get("max_item_price", 20)))
            if cards > int(env.get("max_toploader_cards", 2)):
                reasons.append("more than %d cards in toploaders" % int(env.get("max_toploader_cards", 2)))
            if env_oz > float(env.get("max_weight_oz", 3)) + 1e-9:
                reasons.append("over %s oz" % env.get("max_weight_oz", 3))
            if reasons:
                notes.append("eBay standard envelope: no (%s)" % ", ".join(reasons))
            else:
                envelope_ok = True
        elif kind == "card":
            notes.append("eBay standard envelope: no (graded cards are not eligible)")
    else:
        sig_from = float(tp.get("signature_from", 250))
        req = float(tp.get("tracking_required_over", 49.99))
        rec = float(tp.get("tracking_recommended_over", 20))
        signature = value >= sig_from - 1e-9
        if signature:
            why.append("signature confirmation: TCGplayer requires it for orders of %s or more" % money(sig_from))
        if value > req + 1e-9:
            why.append("tracking: TCGplayer requires it over %s" % money(req))
        elif value > rec + 1e-9:
            why.append("tracking: TCGplayer recommends it over %s" % money(rec))
        else:
            tracking = False
            why.append("tracking: optional at %s or less (TCGplayer recommends it over %s)" % (money(rec), money(rec)))

    if envelope_ok:
        method = "eBay standard envelope (label bought on eBay, tracking built in)"
        oz = env_oz
        tracking = True
        checklist = ["penny sleeve", "toploader", "team bag over the toploader (no tape on the card or sleeve)",
                     "a piece of cardboard as a stiffener",
                     "plain envelope, no larger than 6.125 x 11.5 in and under 0.25 in thick",
                     "the eBay standard envelope label"]
        label = env.get("label_price_usd", {}).get(str(max(int(math.ceil(oz - 1e-9)), 1)))
        if label is not None:
            notes.append("eBay standard envelope label for %s: %s (eBay's price on %s, check current)"
                         % (_label_weight(oz), money(label), rules.get("checked", "")))
        why.insert(0, "raw card at %s: fits eBay standard envelope (up to %s, %s oz, 2 toploaders)"
                   % (money(value), money(env.get("max_item_price", 20)), env.get("max_weight_oz", 3)))
    elif kind == "card" and not graded and marketplace == "tcgplayer" and \
            value <= float(tp.get("tracking_required_over", 49.99)) + 1e-9:
        method = ("plain envelope with TCGplayer's tracked packing slip (free for eligible orders of $49.99 or "
                  "less), or a stamp")
        oz = env_oz
        checklist = ["penny sleeve", "toploader", "team bag over the toploader (no tape on the card or sleeve)",
                     "a piece of cardboard as a stiffener", "windowed envelope", "the TCGplayer packing slip"]
    elif kind == "card":
        method = "bubble mailer, tracked package service (for example USPS Ground Advantage)"
        oz = mailer_oz
        if graded:
            checklist = ["the slab in a slab bag or a wrap of bubble wrap", "cardboard on both sides",
                         "bubble mailer (or a small box for more than one slab)", "packing slip inside"]
        else:
            checklist = ["penny sleeve", "toploader", "team bag over the toploader (no tape on the card or sleeve)",
                         "cardboard on both sides", "bubble mailer", "packing slip inside"]
    else:
        boxed = "double box (the product boxed, then that box in a bigger box)" if product == "booster-box" \
            else "a box slightly bigger than the product"
        method = "box with padding, tracked package service (for example USPS Ground Advantage)"
        oz = mailer_oz
        checklist = ["leave the factory seal on; never tape onto the product",
                     "bubble wrap around the product, corners covered", boxed,
                     "padding so nothing moves when you shake it", "packing slip inside"]
    if signature:
        method += ", signature confirmation"
    checklist = list(checklist)
    if signature:
        checklist.append("signature confirmation added to the label")
    checklist.append("no value written on the outside")
    return {"marketplace": marketplace, "value": round(value, 2), "kind": kind, "product": product,
            "graded": bool(graded), "cards": cards, "method": method, "tracking": tracking, "signature": signature,
            "envelope": envelope_ok, "weight_oz": round(oz, 1), "label_weight": _label_weight(oz),
            "checklist": checklist, "why": why, "notes": notes,
            "insurance": "optional, your call",
            "rules_checked": rules.get("checked", "")}


def pack_report(res, rules=None):
    rules = rules or {}
    what = "card" if res["kind"] == "card" else "sealed " + (res["product"] or "product")
    if res["kind"] == "card" and res["graded"]:
        what = "graded card"
    if res["cards"] > 1:
        what = "%d cards" % res["cards"]
    lines = ["Pack: %s, order total %s, selling on %s" % (what, money(res["value"]), MARKETS[res["marketplace"]]),
             "Method: " + res["method"]]
    for w in res["why"]:
        lines.append("  " + w)
    for n in res["notes"]:
        lines.append("  " + n)
    lines.append("Checklist:")
    for c in res["checklist"]:
        lines.append("  [ ] " + c)
    lines.append("Weight estimate: about %.1f oz packed (label weight %s). Weigh it before you buy the label."
                 % (res["weight_oz"], res["label_weight"]))
    lines.append("Insurance: %s." % res["insurance"])
    lines.append("You buy the label on the marketplace or a label service; this tool never buys postage.")
    src = rules.get(res["marketplace"], {})
    urls = []
    if res["marketplace"] == "ebay":
        if res["envelope"] or (res["kind"] == "card" and not res["graded"]):
            urls.append(src.get("standard_envelope", {}).get("source", ""))
        urls.append(src.get("signature_source", ""))
    else:
        urls.append(src.get("source", ""))
    urls = [u for u in urls if u]
    lines.append("Rules checked %s (check current): %s" % (res["rules_checked"], " ".join(urls)))
    return "\n".join(lines)


# ---------- the log ----------

def find_collection(data_dir, item_id):
    """The item's row in your binder: the copy sold last (the one you ship), else the first."""
    def sold(r):
        return parse_date(r["sold_on"], "sold_on") if r.get("status") == "sold" and r.get("sold_on") else datetime.date.min
    return max((r for r in read_csv(os.path.join(data_dir, "collection.csv")) if r.get("item_id") == item_id),
               key=sold, default=None)


def log_sale(rows, item_id, value, order_ref, choice, name="", tracking="", sold_on="", insured=False):
    """Pure: the rows with one new sale to ship. Refuses a duplicate order line."""
    for r in rows:
        if r.get("item_id") == item_id and r.get("order_ref") == order_ref:
            raise ShipError("%s for order %s is already in the log (status %s)"
                            % (item_id, order_ref, r.get("status")))
    row = {"sold_on": sold_on, "item_id": item_id, "name": name, "order_ref": order_ref,
           "value": "%.2f" % float(value), "method": choice["method"],
           "signature": "yes" if choice["signature"] else "no", "insured": "yes" if insured else "no",
           "tracking": tracking or "", "shipped_on": "", "status": "to_ship"}
    return rows + [row], row


def mark_shipped(rows, item_id, tracking="", order_ref="", on=""):
    """Pure: mark one to_ship row shipped. Needs tracking unless the method has none."""
    open_rows = [r for r in rows if r.get("item_id") == item_id and r.get("status") != "shipped"
                 and (not order_ref or r.get("order_ref") == order_ref)]
    if not open_rows:
        raise ShipError("no unshipped sale of %s%s in the log (ship.py log first)"
                        % (item_id, (" for order " + order_ref) if order_ref else ""))
    if len(open_rows) > 1:
        raise ShipError("%d unshipped sales of %s: say which with --order-ref (%s)"
                        % (len(open_rows), item_id, ", ".join(r.get("order_ref", "") for r in open_rows)))
    r = open_rows[0]
    tracking = tracking or r.get("tracking", "")
    needs = "stamp" not in r.get("method", "")
    if needs and not tracking:
        raise ShipError("this sale ships tracked (%s): pass --tracking" % r.get("method", ""))
    r["tracking"] = tracking
    r["shipped_on"] = on
    r["status"] = "shipped"
    return rows, r


def due_list(rows, today, handling_days):
    """Pure: every unshipped sale with its ship-by date, overdue first."""
    out = []
    for r in rows:
        if r.get("status") == "shipped":
            continue
        try:
            sold = parse_date(r.get("sold_on"), "sold_on")
        except ShipError:
            out.append({"item_id": r.get("item_id"), "name": r.get("name", ""), "order_ref": r.get("order_ref", ""),
                        "sold_on": r.get("sold_on"), "ship_by": "", "state": "bad date", "late_days": 0,
                        "method": r.get("method", ""), "signature": r.get("signature", ""),
                        "tracking": r.get("tracking", "")})
            continue
        by = add_business_days(sold, handling_days)
        late = business_days_between(by, today)
        if late > 0:
            state = "OVERDUE"
        elif today >= by:  # on the day, or a weekend just after it
            state, late = "DUE TODAY", 0
        else:
            state, late = "due", 0
        out.append({"item_id": r.get("item_id"), "name": r.get("name", ""), "order_ref": r.get("order_ref", ""),
                    "sold_on": r.get("sold_on"), "ship_by": by.isoformat(), "state": state, "late_days": late,
                    "method": r.get("method", ""), "signature": r.get("signature", ""),
                    "tracking": r.get("tracking", "")})
    order = {"OVERDUE": 0, "bad date": 1, "DUE TODAY": 2, "due": 3}
    out.sort(key=lambda x: (order[x["state"]], x["ship_by"], x["item_id"]))
    return out


def due_report(items, today, handling_days):
    if not items:
        return "Nothing to ship. Every logged sale has shipped (as of %s)." % today.isoformat()
    lines = ["To ship, as of %s (handling time %d business days):" % (today.isoformat(), handling_days)]
    for it in items:
        tag = it["state"]
        if it["late_days"]:
            tag += ", %d business day%s late" % (it["late_days"], "" if it["late_days"] == 1 else "s")
        lines.append("  [%s] %s %s, order %s, sold %s, ship by %s"
                     % (tag, it["item_id"], it["name"], it["order_ref"], it["sold_on"], it["ship_by"]))
        lines.append("      %s%s" % (it["method"], "" if not it["tracking"] else ", tracking " + it["tracking"]))
    lines.append("Mark each one when it ships: ship.py shipped ITEM_ID --tracking NUMBER.")
    return "\n".join(lines)


# ---------- CLI ----------

def main(argv=None):
    ap = argparse.ArgumentParser(description="Pack and ship every sale (card-ship). Never buys postage.")
    ap.add_argument("--dir", default="cards", help="data folder (default cards)")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--today", help="YYYY-MM-DD (default: today)")
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("pack", help="method, packing checklist and weight for one sale")
    p.add_argument("--value", type=float, required=True, help="order total the buyer paid, USD")
    p.add_argument("--kind", choices=["card", "sealed"], default="card")
    p.add_argument("--product", choices=PRODUCTS, help="for sealed product")
    p.add_argument("--graded", action="store_true", help="a graded (slabbed) card")
    p.add_argument("--cards", type=int, default=1, help="number of cards in the order (default 1)")
    p.add_argument("--item-price", type=float, help="item price alone, for the eBay envelope $20 limit (default: --value)")
    p.add_argument("--marketplace", choices=sorted(MARKETS))

    p = sub.add_parser("log", help="add a sale to cards/shipments.csv")
    p.add_argument("item_id")
    p.add_argument("--value", type=float, required=True, help="order total the buyer paid, USD")
    p.add_argument("--item-price", type=float, help="item price alone, for the eBay envelope $20 limit (default: --value)")
    p.add_argument("--order-ref", required=True)
    p.add_argument("--tracking", default="")
    p.add_argument("--name", default="")
    p.add_argument("--kind", choices=["card", "sealed"])
    p.add_argument("--product", choices=PRODUCTS)
    p.add_argument("--graded", action="store_true")
    p.add_argument("--cards", type=int, default=1, help="number of cards in the order (default 1)")
    p.add_argument("--sold-on", help="YYYY-MM-DD (default: today)")
    p.add_argument("--insured", action="store_true", help="you bought insurance on the label")
    p.add_argument("--marketplace", choices=sorted(MARKETS))

    p = sub.add_parser("shipped", help="mark a sale shipped")
    p.add_argument("item_id")
    p.add_argument("--tracking", default="")
    p.add_argument("--order-ref", default="")
    p.add_argument("--postage", type=float, help="what the label cost you; logged to cards/ledger.csv")

    sub.add_parser("due", help="sales not shipped within ship.handling_days")
    sub.add_parser("list", help="the whole shipping log")

    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        today = today_of(a.today)
        cfg = read_config(a.dir)
        path = os.path.join(a.dir, "shipments.csv")
        if a.cmd == "pack":
            rules = load_rules()
            res = choose(a.value, a.kind, a.product, a.graded, a.cards, a.marketplace or cfg["marketplace"], rules,
                         a.item_price)
            print(json.dumps(res, indent=2) if a.json else pack_report(res, rules))
            return 0
        if a.cmd == "log":
            rules = load_rules()
            col = find_collection(a.dir, a.item_id) or {}
            kind = a.kind or col.get("kind") or ("sealed" if a.item_id.startswith("sealed/") else "card")
            graded = a.graded or bool(col.get("grade"))
            product = a.product
            if kind == "sealed" and not product:
                slug = a.item_id.split("/")[-1]
                product = next((p for p in PRODUCTS if slug.endswith("-" + p) or slug == p), "other")
            choice = choose(a.value, kind, product, graded, a.cards, a.marketplace or cfg["marketplace"], rules,
                            a.item_price)
            sold_on = parse_date(a.sold_on, "--sold-on").isoformat() if a.sold_on else today.isoformat()
            budget = load_budget()
            with (budget.data_lock(a.dir) if budget else contextlib.nullcontext()):
                rows, row = log_sale(read_csv(path), a.item_id, a.value, a.order_ref, choice,
                                     a.name or col.get("name", ""), a.tracking, sold_on, a.insured)
                write_csv(path, rows, SHIP_FIELDS)
            by = add_business_days(parse_date(sold_on), cfg["handling_days"])
            if a.json:
                print(json.dumps(dict(row, ship_by=by.isoformat()), indent=2))
            else:
                print("Logged: %s %s, order %s, %s, sold %s. Ship by %s (%d business days)."
                      % (a.item_id, row["name"], a.order_ref, money(a.value), sold_on, by.isoformat(),
                         cfg["handling_days"]))
                print("Method: %s" % row["method"])
                print("Pack it: ship.py pack --value %s%s%s%s --marketplace %s. Buy the label yourself on the "
                      "marketplace or a label service, then: ship.py shipped %s --tracking NUMBER"
                      % (("%.2f" % a.value).rstrip("0").rstrip("."),
                         (" --kind sealed --product %s" % product) if kind == "sealed" else
                         (" --graded" if graded else ""),
                         " --cards %d" % a.cards if a.cards > 1 else "",
                         " --item-price %.2f" % a.item_price if a.item_price is not None else "",
                         choice["marketplace"], a.item_id))
            return 0
        if a.cmd == "shipped":
            budget = load_budget()
            # one run at a time on the data folder: read -> write (shipments.csv, ledger.csv)
            with (budget.data_lock(a.dir) if budget else contextlib.nullcontext()):
                rows, row = mark_shipped(read_csv(path), a.item_id, a.tracking, a.order_ref, today.isoformat())
                led = os.path.join(a.dir, "ledger.csv")
                led_rows = read_csv(led)
                if a.postage is not None:
                    write_csv(led, led_rows + [
                        {"date": today.isoformat(), "type": "ship", "item_id": a.item_id,
                         "name": row.get("name", ""), "qty": "1", "unit_price": "%.2f" % a.postage,
                         "amount": "%.2f" % a.postage, "store": "postage",
                         "note": "order %s, tracking %s" % (row.get("order_ref", ""), row.get("tracking", ""))}],
                              LEDGER_FIELDS)
                try:
                    write_csv(path, rows, SHIP_FIELDS)
                except OSError:
                    if a.postage is not None:
                        write_csv(led, led_rows, LEDGER_FIELDS)        # a shipment is in both files or in neither
                    raise
            if a.json:
                print(json.dumps(row, indent=2))
            else:
                print("Shipped: %s, order %s, tracking %s, on %s."
                      % (a.item_id, row.get("order_ref", ""), row.get("tracking") or "none", today.isoformat()))
                if row.get("signature") == "yes":
                    print("This one needs signature confirmation: check the label has it.")
                if a.postage is not None:
                    print("Logged postage %s to %s." % (money(a.postage), os.path.join(a.dir, "ledger.csv")))
                print("Add the tracking number to the order on the marketplace too.")
            return 0
        if a.cmd == "due":
            items = due_list(read_csv(path), today, cfg["handling_days"])
            print(json.dumps(items, indent=2) if a.json else due_report(items, today, cfg["handling_days"]))
            return 0
        if a.cmd == "list":
            rows = read_csv(path)
            if a.json:
                print(json.dumps(rows, indent=2))
            elif not rows:
                print("No sales logged yet (%s)." % path)
            else:
                for r in rows:
                    print("%-10s %-22s %-14s %10s  %-9s %s" % (r["sold_on"], r["item_id"], r["order_ref"],
                                                                money(r["value"] or 0), r["status"],
                                                                r.get("tracking", "")))
            return 0
    except (ShipError, ValueError, OSError) as e:  # ValueError: card-budget's BudgetError; OSError: a file in use
        print("ship.py: %s" % e, file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    sys.exit(main())
