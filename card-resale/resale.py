#!/usr/bin/env python3
"""Resale for card-resale. Standard library only, no network of its own.

Every week it reads the drops card-scout scored, proposes the ones worth
buying (sized to your budget, checked by card-budget), and checks everything
you hold against its price history with a trailing rule. It also works out
marketplace fees, drafts listings and records sales. It never buys, lists or
sells anything by itself: you say yes, and you press the last button.

    python3 resale.py weekly [--today 2026-12-07] [--no-write]
    python3 resale.py peak sv08.5-161
    python3 resale.py fees --price 1250 [--market ebay|tcgplayer] [--shipping 0] [--tax-pct 0] [--cost 760]
    python3 resale.py list sv08.5-161 [--price 1077.81] [--market ebay] [--condition "Near mint or better"]
    python3 resale.py posted sv08.5-161 [--url URL]
    python3 resale.py sold sv08.5-161 --price 1077.81 --order-ref 27-14052-88731 [--fees 143.21]
    list and sold take --variant and --grade ("raw" for ungraded) when you hold two kinds of a card
    add --dir DIR (data folder, default cards), --json, --today YYYY-MM-DD

weekly
  drops     cards/drops.json entries with worth_it true that release between
            today and today + scout.horizon_days (default 90)
  size      qty = budget.max_qty_per_product (default 2), or the drop's
            limit_per_customer if lower; stepped down until card-budget's
            check_purchase passes, checked for the month the money is spent
            (the release; today for a pre-order) with every open order
            (proposed, ready, confirmed) counted as spent
  write     PROPOSED orders (from card-resale) into cards/orders.json, never a
            second order for a drop that already has one
  hold/sell every held or listed item in cards/collection.csv through peak,
            each printing and grade of a card on its own cost and prices

peak (the resale section of cards/config.json)
  history   cards/prices.csv USD prices for the item since you bought it, one
            source (the one with the most points, or --source), one per day
  SELL when the latest price >= cost x (1 + min_gain_pct/100)       (default 30)
       AND it has fallen >= trail_pct from its running high            (default 8)
       AND there are at least min_points prices since you bought it   (default 4)
  otherwise HOLD, with the high so far and the price that would trigger it.
  The peak is only known afterwards: this rule sells on the way DOWN from the
  high, never at the top. It cannot see the future, and a price that drops
  straight through your floor does not trigger it.
  Also flags items held max_hold_days or longer (default 365) for review.

fees (fees.json next to this file, checked 2026-12-02, check current)
  eBay (US, no Store, trading cards): 13.25% of the total sale (item +
  shipping + sales tax) up to $7,500 per item, 2.35% above; plus $0.30 per
  order of $10 or less, $0.40 over $10.
  TCGplayer (Level 1-4 seller): 10.75% commission on the subtotal, capped at
  $75 per product sold, plus 2.5% of the order total (items + shipping + tax)
  + $0.30.
  Sources: https://www.ebay.com/help/selling/fees-credits-invoices/selling-fees?id=4822
           https://help.tcgplayer.com/hc/en-us/articles/201357836-TCGplayer-Fees

Not financial advice. Prices fall too; sealed product can fall below retail.
"""

import argparse
import contextlib
import csv
import datetime
import importlib.util
import json
import math
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
FEES_PATH = os.path.join(HERE, "fees.json")
BUDGET_PATH = os.path.join(HERE, "..", "card-budget", "budget.py")
SHIP_PATH = os.path.join(HERE, "..", "card-ship", "ship.py")

COLLECTION_FIELDS = ["item_id", "name", "kind", "set", "variant", "qty", "cost_each", "bought_on", "store",
                     "grade", "status", "sold_on", "sold_price", "note"]
LEDGER_FIELDS = ["date", "type", "item_id", "name", "qty", "unit_price", "amount", "store", "note"]
OPEN_ORDER = ("proposed", "ready", "confirmed")
SOURCE_PREF = ["tcgplayer-market", "ebay-sold", "user"]
MARKETS = {"ebay": "eBay", "tcgplayer": "TCGplayer"}
DEFAULTS = {"marketplace": "ebay", "min_gain_pct": 30.0, "trail_pct": 8.0, "min_points": 4, "max_hold_days": 365,
            "max_qty_per_product": 2, "sales_tax_pct": 8.0, "horizon_days": 90, "worth_it_score": 75,
            "handling_days": 2}
STALE_DAYS = 14
EPS = 1e-9
EBAY_CONDITIONS = ("Near mint or better", "Lightly played (Excellent)", "Moderately played (Very good)",
                   "Heavily played (Poor)")


class ResaleError(Exception):
    pass


# ---------- small helpers ----------

def money(x):
    x = float(x)
    sign = "-" if x < -0.004 else ""
    s = "{:,.2f}".format(abs(x))
    return sign + "$" + (s[:-3] if s.endswith(".00") else s)


def cents(x):
    """Round half up to the cent (fees are charged that way, not banker's rounding)."""
    return math.floor(float(x) * 100 + 0.5 + EPS) / 100.0


def pct(x):
    if x is None:  # no percentage for a $0 cost (pack pulls)
        return "n/a"
    return ("%+.1f%%" % x).replace("+-", "-")


def num(s, default=0.0):
    try:
        if s is None or str(s).strip() == "":
            return default
        return float(str(s).replace("$", "").replace(",", ""))
    except ValueError:
        return default


def parse_date(s, what="date"):
    for form in ("%Y-%m-%d", "%m/%d/%Y"):       # Excel saves a CSV's dates as 12/24/2026
        try:
            return datetime.datetime.strptime(str(s)[:10], form).date()
        except ValueError:
            pass
    raise ResaleError("%s must be YYYY-MM-DD, got %r" % (what, s))


def today_of(s):
    return parse_date(s, "--today") if s else datetime.date.today()


def slugify(s):
    return re.sub(r"[^a-z0-9]+", "-", str(s).lower()).strip("-")


def read_json(path, default=None):
    if not os.path.exists(path):
        return default
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except ValueError as e:
        raise ResaleError("%s is not valid JSON: %s" % (path, e))


def replace_file(tmp, path):
    """os.replace, tried for a second: on Windows it fails while another program has the file open."""
    for i in range(5):
        try:
            return os.replace(tmp, path)
        except PermissionError:
            if i == 4:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                raise
            time.sleep(0.2)


def write_json(path, doc):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".%d.tmp" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    replace_file(tmp, path)


def read_csv(path):
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8-sig") as fh:
        rows = [dict(r) for r in csv.DictReader(fh)]
    if rows and "item_id" not in rows[0]:        # read as it is, the next save would wipe every row
        raise ResaleError("%s: the first line must hold the column names (item_id, ...); undo your last edit" % path)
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
            w.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in fields})
    replace_file(tmp, path)


def load_module(path, name):
    if not os.path.exists(path):
        return None
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_budget(path=BUDGET_PATH):
    """card-budget's budget.py (load_config, read_ledger, check_purchase), or None."""
    return load_module(os.path.abspath(path), "card_budget")


def read_config(data_dir):
    return read_json(os.path.join(data_dir, "config.json"), {}) or {}


def settings(cfg):
    """The keys this tool uses, from cards/config.json, each defaulted if missing."""
    cfg = cfg or {}
    r, b, sc, sh = (cfg.get("resale") or {}), (cfg.get("budget") or {}), (cfg.get("scout") or {}), (cfg.get("ship") or {})
    out = dict(DEFAULTS)
    for k in ("marketplace", "min_gain_pct", "trail_pct", "min_points", "max_hold_days"):
        if r.get(k) is not None:
            out[k] = r[k]
    for k in ("max_qty_per_product", "sales_tax_pct"):
        if b.get(k) is not None:
            out[k] = b[k]
    for k in ("horizon_days", "worth_it_score"):
        if sc.get(k) is not None:
            out[k] = sc[k]
    if sh.get("handling_days") is not None:
        out["handling_days"] = sh["handling_days"]
    out["marketplace"] = str(out["marketplace"]).lower()
    for k in ("min_gain_pct", "trail_pct", "sales_tax_pct"):
        out[k] = float(out[k])
    for k in ("min_points", "max_hold_days", "max_qty_per_product", "horizon_days", "worth_it_score",
              "handling_days"):
        out[k] = int(out[k])
    return out


# ---------- prices ----------

def read_prices(path):
    rows = []
    for r in read_csv(path):
        p = num(r.get("price_usd"), None)
        if p is None or p <= 0:
            continue
        try:
            d = parse_date(r.get("date"))
        except ResaleError:
            continue
        rows.append({"date": d, "item_id": r.get("item_id", ""), "variant": (r.get("variant") or "").strip(),
                     "source": r.get("source", ""), "price": p, "name": r.get("name", "")})
    return rows


def _pick_source(rows):
    counts = {}
    for r in rows:
        counts[r["source"]] = counts.get(r["source"], 0) + 1

    def rank(s):
        return (-counts[s], SOURCE_PREF.index(s) if s in SOURCE_PREF else len(SOURCE_PREF), s)
    return sorted(counts, key=rank)[0] if counts else ""


GRADED_RX = re.compile(r"^(PSA|BGS|CGC|SGC|TAG|ACE|BECKETT)\b", re.I)  # same as card-collect/binder.py


# A played copy's share of the near-mint price, in %: the rounded middle of the ranges five public condition guides
# gave on 2026-12-24 (sources in card-collect/SKILL.md). The same in binder.py and resale.py.
CONDITIONS = {"near mint": 100, "nm": 100, "lightly played": 75, "lp": 75, "moderately played": 50, "mp": 50,
              "heavily played": 30, "hp": 30, "damaged": 15, "dmg": 15}
CONDITION_RX = re.compile(r"\bcondition:\s*(%s)\b" % "|".join(CONDITIONS), re.I)


def condition_pct(source, grade, note):
    """The % of a price that counts for this copy, from "Condition: Heavily Played" in its note. Only a TCGplayer
    market price is cut: a grade, a Collectr price or a sold price you added is already for a copy like yours."""
    m = CONDITION_RX.search(note or "")
    return CONDITIONS[m.group(1).lower()] if m and source == "tcgplayer-market" and not grade else 100


def printing_rows(rows, grade="", variant="", note=""):
    """(the prices that count for one copy, raw_for_graded): a graded copy's own grade, else raw prices; of
    those its own printing's, another printing's only when there are none; at the note's condition_pct.
    The same in binder.py and resale.py."""
    g = [r for r in rows if grade and r["variant"].lower() == grade.strip().lower()]
    if g:
        return g, False
    rows = [r for r in rows if not GRADED_RX.match(r["variant"])]
    own = [r for r in rows if variant and r["variant"].lower() == variant.strip().lower()]
    return ([dict(r, price=r["price"] * condition_pct(r["source"], grade, note) / 100.0) for r in own or rows],
            bool(grade and rows))


def history(prices, item_id, grade="", source=None, variant="", note=""):
    """(source, [(date, price)], raw_for_graded): one source, one price per day (that day's rows
    averaged, as card-price does), oldest first, for one printing or grade (printing_rows)."""
    rows, raw_for_graded = printing_rows([r for r in prices if r["item_id"] == item_id], grade, variant, note)
    src = source or _pick_source(rows)
    by_day = {}
    for r in rows:
        if r["source"] == src:
            by_day.setdefault(r["date"], []).append(r["price"])
    return src, sorted((d, sum(v) / len(v)) for d, v in by_day.items()), raw_for_graded


# ---------- the peak rule ----------

def _sell_now(pts, cost, s):
    if len(pts) < s["min_points"]:
        return False
    high = max(p for _, p in pts)
    last = pts[-1][1]
    floor = cost * (1 + s["min_gain_pct"] / 100.0)
    fall = (high - last) / high * 100.0 if high else 0.0
    return last >= floor - EPS and fall >= s["trail_pct"] - EPS


def peak_check(points, cost, s, today, bought_on=None):
    """Pure: SELL or HOLD for one item, with the numbers behind it.

    points: [(date, price)] oldest first. cost: what you paid each. s: settings()."""
    pts = [(d, p) for d, p in points if bought_on is None or d >= bought_on]
    n = len(pts)
    floor = cost * (1 + s["min_gain_pct"] / 100.0)
    trail = s["trail_pct"]
    out = {"action": "HOLD", "points": n, "min_points": s["min_points"], "cost": round(cost, 2),
           "floor": round(floor, 2), "trail_pct": trail, "min_gain_pct": s["min_gain_pct"],
           "high": None, "high_date": None, "last": None, "last_date": None, "fall_pct": None, "gain_pct": None,
           "trigger": None, "min_high": round(floor / (1 - trail / 100.0), 2) if trail < 100 else None,
           "first_signal": None, "held_days": None, "over_max_hold": False, "stale_days": None,
           "reasons": [], "warnings": []}
    if bought_on is not None:
        out["held_days"] = (today - bought_on).days
        if out["held_days"] >= s["max_hold_days"]:
            out["over_max_hold"] = True
            out["warnings"].append("held %d days, past your %d-day max_hold_days: review it (sell, or keep it "
                                   "and say why)" % (out["held_days"], s["max_hold_days"]))
    if not n:
        out["reasons"].append("no price history since you bought it: add prices with /card-price")
        return out
    high = max(p for _, p in pts)
    high_date = min(d for d, p in pts if p == high)
    last_date, last = pts[-1]
    fall = (high - last) / high * 100.0 if high else 0.0
    trigger = high * (1 - trail / 100.0)
    out.update({"high": round(high, 2), "high_date": high_date.isoformat(), "last": round(last, 2),
                "last_date": last_date.isoformat(), "fall_pct": round(fall, 4),
                "gain_pct": round((last - cost) / cost * 100.0, 2) if cost else None,
                "trigger": round(trigger, 2)})
    age = (today - last_date).days
    if age > STALE_DAYS:
        out["stale_days"] = age
        out["warnings"].append("the latest price is %d days old: refresh it with /card-price" % age)
    for i in range(n):
        if _sell_now(pts[:i + 1], cost, s):
            out["first_signal"] = pts[i][0].isoformat()
            break
    if n < s["min_points"]:
        out["reasons"].append("only %d price point%s since you bought it (the rule needs %d): keep adding prices"
                              % (n, "" if n == 1 else "s", s["min_points"]))
        return out
    if _sell_now(pts, cost, s):
        out["action"] = "SELL"
        over = ("still %s over your %s cost (your floor is %s, +%s%%)"
                % (pct(out["gain_pct"]), money(cost), money(floor), _n(s["min_gain_pct"]))
                if cost else "it cost you nothing (a pack pull), so there is no floor")
        out["reasons"].append("down %.1f%% from its high of %s (%s), past your %s%% trail, and %s"
                              % (fall, money(high), high_date.isoformat(), _n(trail), over))
        out["reasons"].append("the high is only known afterwards: the rule sells on the way down, it never "
                              "catches the top")
        return out
    if last < floor - EPS:
        if fall >= trail - EPS:
            out["reasons"].append("down %.1f%% from its high of %s, but at %s it is under your floor of %s "
                                  "(+%s%% on %s): the rule does not sell under your target gain; deciding "
                                  "to cut it is yours" % (fall, money(high), money(last), money(floor),
                                                          _n(s["min_gain_pct"]), money(cost)))
        else:
            out["reasons"].append("at %s it is under your floor of %s (+%s%% on %s): waiting for a gain"
                                  % (money(last), money(floor), _n(s["min_gain_pct"]), money(cost)))
    else:
        out["reasons"].append("high so far %s (%s); it sells if the price falls to %s (%s%% under the high)"
                              % (money(high), high_date.isoformat(), money(trigger), _n(trail)))
    if trigger < floor - EPS:
        out["reasons"].append("an %s%% fall from today's high would land under your floor, so the high has to "
                              "reach %s first" % (_n(trail), money(out["min_high"])))
    return out


def _n(x):
    x = float(x)
    return str(int(x)) if x == int(x) else ("%.2f" % x).rstrip("0").rstrip(".")


def _printing(r):
    """(printing, grade) of a collection row: copies that share both have the same price."""
    return (r.get("variant") or "").strip().lower(), (r.get("grade") or "").strip().lower()


def printings_held(collection, item_id):
    return list(dict.fromkeys(_printing(r) for r in collection
                              if r.get("item_id") == item_id and r.get("status", "held") != "sold"))


def which_copy(collection, item_id, variant=None, grade=None):
    """The _printing that --variant and --grade name; they are needed only when you hold two kinds of a card."""
    held = printings_held(collection, item_id)
    fit = [p for p in held if (variant is None or p[0] == variant.strip().lower())
           and (grade is None or (p[1] or "raw") == (grade.strip().lower() or "raw"))]
    if held and len(fit) != 1:
        raise ResaleError("you hold %s of %s: say which copy with --variant and --grade (raw for ungraded)"
                          % (" and ".join("%s, %s" % (p[0] or "no printing", p[1] or "raw") for p in held), item_id))
    return fit[0] if fit else None


def holding(collection, item_id, printing=None):
    """The held/listed/incoming rows for one item (one _printing of it): qty, average cost, first bought_on, grade, name."""
    rows = [r for r in collection if r.get("item_id") == item_id and r.get("status", "held") != "sold"
            and printing in (None, _printing(r))]
    if not rows:
        return None
    qty = sum(num(r.get("qty"), 1) for r in rows)
    cost = sum(num(r.get("qty"), 1) * num(r.get("cost_each")) for r in rows) / qty if qty else 0.0
    dates = []
    for r in rows:
        try:
            dates.append(parse_date(r.get("bought_on")))
        except ResaleError:
            pass
    first = rows[0]
    return {"item_id": item_id, "name": first.get("name", ""), "kind": first.get("kind", ""),
            "set": first.get("set", ""), "variant": first.get("variant", ""), "grade": first.get("grade", ""),
            # shortcut: copies of one printing in two conditions go by the first row's, group by it when you hold such a pair
            "note": first.get("note", ""), "qty": qty, "cost": cost, "bought_on": min(dates) if dates else None,
            "status": ",".join(sorted(set(r.get("status", "held") for r in rows))), "rows": rows}


def peak_item(collection, prices, item_id, s, today, source=None, printing=None):
    h = holding(collection, item_id, printing)
    if not h:
        raise ResaleError("%s is not in cards/collection.csv as held (add it with /card-collect)" % item_id)
    src, pts, raw = history(prices, item_id, h["grade"], source, h["variant"], h["note"])
    res = peak_check(pts, h["cost"], s, today, h["bought_on"])
    res.update({"item_id": item_id, "name": h["name"], "qty": h["qty"], "status": h["status"], "source": src,
                "bought_on": h["bought_on"].isoformat() if h["bought_on"] else None, "variant": h["variant"],
                "grade": h["grade"]})
    if raw:
        res["warnings"].append("graded %s, but these prices are for ungraded copies: add graded sold prices "
                               "(variant \"%s\") with /card-price" % (h["grade"], h["grade"]))
    return res


def _who(res):
    """'sv08.5-161 Umbreon ex (holofoil)': two printings of a card are two checks, so each says which it is."""
    which = ", ".join(x for x in (res["variant"], res["grade"]) if x)
    return "%s %s%s" % (res["item_id"], res["name"], " (%s)" % which if which else "")


def peak_report(res):
    lines = ["%s  %s" % (res["action"], _who(res))]
    if res["last"] is not None:
        lines.append("  latest %s on %s (%s), high since you bought it %s on %s"
                     % (money(res["last"]), res["last_date"], res["source"], money(res["high"]), res["high_date"]))
        lines.append("  cost %s each, floor %s (+%s%%), trail %s%%: trigger %s, %d price points"
                     % (money(res["cost"]), money(res["floor"]), _n(res["min_gain_pct"]), _n(res["trail_pct"]),
                        money(res["trigger"]), res["points"]))
    for r in res["reasons"]:
        lines.append("  " + r)
    for w in res["warnings"]:
        lines.append("  Note: " + w)
    if res["first_signal"] and res["action"] == "SELL" and res["first_signal"] != res["last_date"]:
        lines.append("  The rule first said SELL on %s." % res["first_signal"])
    return "\n".join(lines)


# ---------- fees ----------

def load_fees(path=FEES_PATH):
    doc = read_json(path)
    if not doc:
        raise ResaleError("no fees.json next to resale.py (%s): reinstall card-resale" % path)
    return doc


def fee_calc(price, market="ebay", qty=1, shipping=0.0, tax_pct=0.0, table=None):
    """Pure: the fees and what you get for one order. price is each, shipping is what the buyer pays."""
    table = table or load_fees()
    market = (market or "ebay").lower()
    if market not in MARKETS:
        raise ResaleError("market must be ebay or tcgplayer")
    price, qty, shipping, tax_pct = float(price), int(qty), float(shipping or 0), float(tax_pct or 0)
    if price <= 0 or qty < 1:
        raise ResaleError("price must be above 0 and qty at least 1")
    subtotal = price * qty
    total = subtotal + shipping
    with_tax = total * (1 + tax_pct / 100.0)
    lines = []
    if market == "ebay":
        t = table["ebay"]
        tiers = t["final_value_fee"]
        cap = float(tiers[0]["up_to"])
        lo, hi = float(tiers[0]["pct"]), float(tiers[1]["pct"])
        fvf = cents(min(with_tax, cap) * lo / 100.0) + cents(max(with_tax - cap, 0) * hi / 100.0)
        lines.append(("final value fee, %s%% of %s%s" % (_n(lo), money(with_tax),
                                                         (" up to %s, %s%% above" % (money(cap), _n(hi)))
                                                         if with_tax > cap else ""), cents(fvf)))
        small = t["per_order_fee"][0]
        per = float(small["fee"]) if with_tax <= float(small["up_to"]) + EPS else float(t["per_order_fee"][1]["fee"])
        lines.append(("per-order fee (order %s %s)" % ("of" if with_tax <= float(small["up_to"]) else "over",
                                                       money(small["up_to"])), per))
    else:
        t = table["tcgplayer"]
        rate, capp = float(t["commission_pct"]), float(t["commission_cap_per_product"])
        each = cents(price * rate / 100.0)
        capped = each > capp + EPS
        com = min(each, capp) * qty
        lines.append(("commission %s%% of %s%s" % (_n(rate), money(subtotal),
                                                   (", capped at %s per product" % money(capp)) if capped else ""),
                      cents(com)))
        tr = cents(with_tax * float(t["transaction_pct"]) / 100.0 + float(t["transaction_fixed"]))
        lines.append(("transaction fee %s%% of %s + %s" % (_n(t["transaction_pct"]), money(with_tax),
                                                           money(t["transaction_fixed"])), tr))
    fees = cents(sum(v for _, v in lines))
    net = cents(total - fees)
    return {"market": market, "price": price, "qty": qty, "shipping": shipping, "tax_pct": tax_pct,
            "subtotal": cents(subtotal), "gross": cents(total), "fee_base": cents(with_tax),
            "lines": [{"what": w, "usd": v} for w, v in lines], "fees": fees, "net": net,
            "fees_pct": round(fees / total * 100.0, 2) if total else 0.0,
            "checked": table.get("checked", ""), "source": table[market].get("source", "")}


def fees_report(res, other=None, cost=None):
    lines = ["Selling %s at %s on %s%s:" % ("1" if res["qty"] == 1 else str(res["qty"]), money(res["price"]),
                                            MARKETS[res["market"]],
                                            (" + %s shipping" % money(res["shipping"])) if res["shipping"] else "")]
    for ln in res["lines"]:
        lines.append("  %-58s %10s" % (ln["what"], money(ln["usd"])))
    lines.append("  %-58s %10s" % ("fees (%.1f%% of %s)" % (res["fees_pct"], money(res["gross"])), money(res["fees"])))
    lines.append("  %-58s %10s" % ("you get", money(res["net"])))
    if cost is not None:
        c = float(cost) * res["qty"]
        lines.append("  %-58s %10s" % ("profit on %s cost, before postage (%s)" % (money(c), pct((res["net"] - c) / c * 100)
                                                                                    if c else "n/a"),
                                      money(res["net"] - c)))
    if other:
        lines.append("Same sale on %s: fees %s, you get %s." % (MARKETS[other["market"]], money(other["fees"]),
                                                               money(other["net"])))
    if res["tax_pct"] == 0 and res["market"] == "ebay":
        lines.append("eBay also charges its percentage on the sales tax the buyer pays: add --tax-pct for a closer number.")
    lines.append("Fees checked %s (check current): %s" % (res["checked"], res["source"]))
    return "\n".join(lines)


# ---------- the weekly run ----------

def where_to_buy(drop, watch, stock):
    """(store, url, price, preorder) for a drop: card-stock's results for the pages you watch, else the watch list,
    else MSRP."""
    msrp = num(drop.get("msrp"))
    items = [w for w in (watch or {}).get("items", []) if w.get("drop_id") == drop.get("id")]
    urls = [w.get("url") for w in items]
    res = [r for r in (stock or {}).get("results", []) if r.get("url") in urls
           and r.get("status") in ("in_stock", "preorder") and num(r.get("price")) > 0]
    if res:
        best = sorted(res, key=lambda r: num(r.get("price")))[0]
        return best.get("store", ""), best.get("url", ""), num(best.get("price")), best.get("status") == "preorder"
    if items:
        return items[0].get("store", ""), items[0].get("url", ""), msrp, False
    return "", "", msrp, False


def _release_at(drop):
    rel, t = drop.get("release", ""), str(drop.get("release_time") or "").strip()
    if not t:
        return rel
    if re.match(r"^\d{1,2}:\d{2}$", t):
        t += ":00"
    return rel + "T" + t


def _next_id(orders, release):
    prefix = "o-%s-" % release
    n = 0
    for o in orders:
        oid = str(o.get("id", ""))
        if oid.startswith(prefix) and oid[len(prefix):].isdigit():
            n = max(n, int(oid[len(prefix):]))
    return prefix + str(n + 1)


def _pending_rows(orders, tax_pct, today):
    """Open orders as buys on their budget_day; one that is still open is not paid before today."""
    rows = []
    for o in orders:
        if o.get("status") not in OPEN_ORDER:
            continue
        qty, each = num(o.get("qty"), 1), num(o.get("price_each"))
        rows.append({"date": max(str(o.get("budget_day") or o.get("release_at") or "")[:10], today.isoformat()),
                     "type": "buy", "item_id": o.get("item_id", ""),
                     "name": o.get("name", ""), "qty": qty, "unit_price": each,
                     "amount": round(qty * each * (1 + tax_pct / 100.0), 2), "store": o.get("store", ""),
                     "note": "open order %s (%s)" % (o.get("id", ""), o.get("status"))})
    return rows


def plan_drops(drops_doc, orders, ledger, watch, stock, cfg, s, budget, today):
    """Pure (budget is injected): which drops to propose, which are blocked, which already have an order."""
    drops = (drops_doc or {}).get("drops", [])
    horizon = today + datetime.timedelta(days=s["horizon_days"])
    have = {}
    for o in orders:
        have.setdefault(o.get("drop_id"), o)
    pending = _pending_rows(orders, s["sales_tax_pct"], today)
    new, blocked, already, skipped, watching = [], [], [], [], []
    taken = list(orders)
    for d in sorted(drops, key=lambda x: (x.get("release", ""), x.get("name", ""))):
        try:
            rel = parse_date(d.get("release"), "release of %s" % d.get("id"))
        except ResaleError:
            if d.get("worth_it"):
                skipped.append({"drop": d, "why": "no release date yet"})
            continue
        if rel < today or rel > horizon:
            continue
        if not d.get("worth_it"):
            watching.append(d)
            continue
        if d.get("id") in have:
            already.append({"drop": d, "order": have[d.get("id")]})
            continue
        store, url, price, preorder = where_to_buy(d, watch, stock)
        if price <= 0:
            skipped.append({"drop": d, "why": "no price yet (no MSRP, no store price): run /card-stock"})
            continue
        cap = s["max_qty_per_product"]
        limit = int(num((d.get("signals") or {}).get("limit_per_customer"), 0))
        if limit > 0:
            cap = min(cap, limit)
        day = (today if preorder else rel).isoformat()          # a pre-order is charged the day you place it
        verdict, res, qty = None, None, 0
        for q in range(max(cap, 1), 0, -1):
            item = {"name": d.get("name", ""), "item_id": "sealed/" + d.get("id", ""), "qty": q,
                    "price_each": price, "store": store, "preorder": bool(preorder), "product": d.get("product") or ""}
            res = budget.check_purchase(cfg, list(ledger) + pending, item, day)
            verdict, qty = res.get("verdict"), q
            if verdict == "PASS":
                break
        if verdict != "PASS":
            blocked.append({"drop": d, "price_each": price, "store": store, "result": res})
            continue
        order = {"id": _next_id(taken, d.get("release")), "drop_id": d.get("id"), "item_id": "sealed/" + d.get("id"),
                 "name": d.get("name", ""), "product": d.get("product") or "", "store": store, "url": url, "qty": qty,
                 "price_each": price, "release_at": _release_at(d), "preorder": bool(preorder), "budget_day": day,
                 "from": "card-resale", "status": "proposed", "budget": "PASS",
                 "yes_text": "", "yes_at": "", "total": None,
                 "note": "card-resale %s: budget PASS, about %s incl. tax; %s left that month after it. Why: %s"
                         % (today.isoformat(), money(res.get("total", 0)), money(res.get("remaining_after", 0)),
                            "; ".join(d.get("why") or []) or "scored worth it by card-scout")}
        taken.append(order)
        pending.append({"date": day, "type": "buy", "item_id": order["item_id"], "name": order["name"],
                        "qty": qty, "unit_price": price, "amount": float(res.get("total") or 0), "store": store,
                        "note": "proposed " + order["id"]})
        new.append({"drop": d, "order": order, "result": res})
    watching.sort(key=lambda x: (-num(x.get("score")), x.get("release", "")))
    return {"new": new, "blocked": blocked, "already": already, "skipped": skipped, "watching": watching}


def check_holdings(collection, prices, s, today):
    """One check for each printing and grade of each item you hold."""
    by_item, seen = {}, []
    for p in prices:
        by_item.setdefault(p["item_id"], []).append(p)
    for r in collection:
        key = (r.get("item_id"), _printing(r))
        if r.get("status", "held") in ("held", "listed") and key[0] and key not in seen:
            seen.append(key)
    return [peak_item(collection, by_item.get(iid, []), iid, s, today, printing=p) for iid, p in seen]


def weekly_report(plan, held, today, drops_doc, s):
    upd = (drops_doc or {}).get("updated", "")
    lines = ["Weekly resale run, %s %s%s" % (today.strftime("%A"), today.isoformat(),
                                              (" (drops from card-scout, updated %s)" % upd) if upd else ""), ""]
    if drops_doc is None:
        lines.append("No cards/drops.json yet: run /card-scout first.")
        lines.append("")
    lines.append("WORTH BUYING: %d new proposal%s in cards/orders.json (nothing is bought until you say yes)"
                 % (len(plan["new"]), "" if len(plan["new"]) == 1 else "s"))
    if not plan["new"]:
        lines.append("  none this week")
    for i, x in enumerate(plan["new"], 1):
        o, d, r = x["order"], x["drop"], x["result"]
        lines.append("  %d. %s, releases %s (%s)" % (i, o["name"], o["release_at"], o["id"]))
        lines.append("     %d x %s%s, budget PASS: %s incl. tax, %s left that month"
                     % (o["qty"], money(o["price_each"]), (" at " + o["store"]) if o["store"] else
                        " (store not checked yet: run /card-stock)", money(r.get("total", 0)),
                        money(r.get("remaining_after", 0))))
        if d.get("why"):
            lines.append("     why: " + "; ".join(d["why"]))
    if plan["already"]:
        lines.append("ALREADY IN cards/orders.json")
        for x in plan["already"]:
            lines.append("  %s, releases %s: %s (%s)" % (x["drop"].get("name"), x["drop"].get("release"),
                                                         x["order"].get("status"), x["order"].get("id")))
    if plan["blocked"]:
        lines.append("WORTH IT BUT BLOCKED BY YOUR BUDGET")
        for x in plan["blocked"]:
            lines.append("  %s, releases %s: %s" % (x["drop"].get("name"), x["drop"].get("release"),
                                                    "; ".join((x["result"] or {}).get("reasons") or ["BLOCK"])))
    for x in plan["skipped"]:
        lines.append("  skipped %s: %s" % (x["drop"].get("name"), x["why"]))
    if plan.get("watching"):
        lines.append("WATCHING (upcoming, scored under your %d-point bar by card-scout)" % s["worth_it_score"])
        for d in plan["watching"][:5]:
            lines.append("  %s, releases %s: score %s%s" % (d.get("name"), d.get("release"), _n(num(d.get("score"))),
                                                           "" if d.get("confirmed", True) else ", not confirmed"))
        if len(plan["watching"]) > 5:
            lines.append("  and %d more" % (len(plan["watching"]) - 5))
    sell = [h for h in held if h["action"] == "SELL"]
    hold = [h for h in held if h["action"] == "HOLD"]
    lines.append("")
    lines.append("SELL NOW (the trailing rule fired)")
    if not sell:
        lines.append("  nothing")
    for h in sell:
        lines.append("  %s: %s on %s, high %s on %s, down %.1f%%; cost %s, %s"
                     % (_who(h), money(h["last"]), h["last_date"], money(h["high"]),
                        h["high_date"], h["fall_pct"], money(h["cost"]), pct(h["gain_pct"])))
        lines.append("     next: resale.py fees --price %s, then resale.py list %s" % (_n(h["last"]), h["item_id"]))
    lines.append("HOLD")
    if not hold:
        lines.append("  nothing")
    for h in hold:
        if h["last"] is None:
            lines.append("  %s: no prices yet" % _who(h))
        else:
            lines.append("  %s: %s on %s (%s), high so far %s, trigger %s, floor %s"
                         % (_who(h), money(h["last"]), h["last_date"], pct(h["gain_pct"]),
                            money(h["high"]), money(h["trigger"]), money(h["floor"])))
        lines.append("     " + h["reasons"][-1] if len(h["reasons"]) > 1 and "high has to reach" in h["reasons"][-1]
                     else "     " + h["reasons"][0])
    review = [h for h in held if h["warnings"]]
    if review:
        lines.append("CHECK")
        for h in review:
            for w in h["warnings"]:
                lines.append("  %s: %s" % (_who(h), w))
    lines.append("")
    lines.append("Next: /card-stock finds where each proposal is sold, /card-snipe lines it up for release day and "
                 "asks your yes for each order. Selling: draft a listing with resale.py list; you post it.")
    lines.append("Rule: SELL when the price is at least +%s%% over cost and has fallen %s%% from its high "
                 "(%d+ prices). The peak is only known afterwards. Not financial advice; sealed product can "
                 "fall below retail." % (_n(s["min_gain_pct"]), _n(s["trail_pct"]), s["min_points"]))
    return "\n".join(lines)


# ---------- listings ----------

def card_cache(data_dir, item_id):
    """TCGdex card JSON that card-collect cached when the card was added, or None (no network here)."""
    path = os.path.join(data_dir, "cache", "collect-card-%s.json" % item_id.replace("/", "_"))
    try:
        return read_json(path)
    except ResaleError:
        return None


def build_title(parts, max_len=80):
    """parts: [(text, priority)] in display order; drops the highest priority number first until it fits."""
    parts = [(t.strip(), p) for t, p in parts if t and t.strip()]
    while len(" ".join(t for t, _ in parts)) > max_len and len(parts) > 1:
        worst = max(range(len(parts)), key=lambda i: (parts[i][1], i))
        if parts[worst][1] == 0:
            break
        parts.pop(worst)
    title = " ".join(t for t, _ in parts)
    if len(title) > max_len:
        title = title[:max_len].rstrip()
    return title


def ascii_pokemon(s):
    return str(s).replace("Pokémon", "Pokemon").replace("pokémon", "pokemon")


def draft_listing(h, info, price, market, today, condition="", ship_choice=None, fee=None):
    """Pure: the listing draft for one held item."""
    name = h["name"] or (info or {}).get("name", "") or h["item_id"]
    kind = h["kind"] or ("sealed" if h["item_id"].startswith("sealed/") else "card")
    grade = h.get("grade", "")
    if kind == "sealed":
        title = build_title([("Pokemon TCG" if "pokemon" not in ascii_pokemon(name).lower() else "", 3),
                             (ascii_pokemon(name), 0), ("Factory Sealed", 1), ("New", 2)])
        cond = condition or "New (factory sealed)"
        desc = ["%s, factory sealed." % name,
                "Condition: new, unopened, in the original factory seal. The photos show the actual item."]
    else:
        number, set_name, rarity = "", h.get("set", ""), ""
        if info:
            local = str(info.get("localId", "") or "")
            official = ((info.get("set") or {}).get("cardCount") or {}).get("official")
            number = ("%s/%s" % (local, official)) if local and official else local
            set_name = (info.get("set") or {}).get("name") or set_name
            rarity = info.get("rarity") or ""
        elif "-" in h["item_id"]:
            number = h["item_id"].rsplit("-", 1)[1]
        title = build_title([(ascii_pokemon(name), 0), (number, 2), (set_name, 3), (grade, 1),
                             (rarity.title(), 5), ("Pokemon", 4), ("TCG", 6)])
        if grade:
            cond = condition or "Graded: %s (add the certification number)" % grade
        else:
            cond = condition or "Ungraded (set the card condition after you look at it)"
        about = ", ".join(x for x in (name, number, set_name, rarity, h.get("variant", "")) if x)
        desc = ["Pokémon TCG single: %s." % about,
                ("Graded %s. Certification number: (add it)." % grade) if grade else
                ("Condition: %s." % (condition if condition else "see the condition field and the photos")),
                "The photos show the actual card, front and back."]
    if ship_choice:
        how = ship_choice["method"]
        desc.append("Ships within %s business days: %s." % (h.get("handling_days", 2), how))
        shipping = {"method": how, "tracking": ship_choice["tracking"], "signature": ship_choice["signature"],
                    "weight_oz": ship_choice["weight_oz"]}
    else:
        shipping = {"method": "tracked package (install card-ship for the rules)", "tracking": True,
                    "signature": None, "weight_oz": None}
    doc = {"item_id": h["item_id"], "name": name, "variant": h.get("variant", ""), "grade": grade,
           "marketplace": market, "price": round(float(price), 2),
           "title": title, "description": "\n".join(desc), "condition": cond, "shipping": shipping,
           "status": "draft", "created": today.isoformat()}
    if fee:
        doc["fees_estimate"] = fee["fees"]
        doc["net_estimate"] = fee["net"]
    return doc


def listing_path(data_dir, item_id):
    return os.path.join(data_dir, "listings", slugify(item_id) + ".json")


def listing_report(doc, path, s):
    lines = ["Draft listing (%s): %s" % (MARKETS.get(doc["marketplace"], doc["marketplace"]), path),
             "  title (%d/80): %s" % (len(doc["title"]), doc["title"]),
             "  price: %s%s" % (money(doc["price"]), ("  (fees about %s, you get about %s)"
                                                     % (money(doc["fees_estimate"]), money(doc["net_estimate"])))
                               if "fees_estimate" in doc else ""),
             "  condition: %s" % doc["condition"],
             "  shipping: %s" % doc["shipping"]["method"], "  description:"]
    for ln in doc["description"].splitlines():
        lines.append("    " + ln)
    lines.append("Before it goes up:")
    lines.append("  [ ] your own photos of the actual item, front and back")
    if doc["condition"].startswith("Ungraded"):
        lines.append("  [ ] the card condition, after you look at it: %s (eBay's ungraded conditions)"
                     % ", ".join(EBAY_CONDITIONS))
    if doc["condition"].startswith("Graded"):
        lines.append("  [ ] the grader's certification number")
    lines.append("  [ ] handling time %d business days, the shipping method above" % s["handling_days"])
    lines.append("Nothing is listed yet. Claude can fill the form in your browser and stop at the last button: "
                 "you press it, or say yes for this exact listing. Then: resale.py posted %s" % doc["item_id"])
    return "\n".join(lines)


# ---------- sales ----------

def record_sale(collection, item_id, qty, price, on, printing=None):
    """Pure: the collection with qty of item_id (of one _printing of it) marked sold, splitting a row if you sold
    part of it."""
    rows = [dict(r) for r in collection]
    order = {"listed": 0, "held": 1, "incoming": 2}
    cands = sorted([i for i, r in enumerate(rows) if r.get("item_id") == item_id and r.get("status", "held") in order
                    and printing in (None, _printing(r))],
                   key=lambda i: (order[rows[i].get("status", "held")], i))
    if not cands:
        raise ResaleError("%s is not held in cards/collection.csv (nothing to sell)" % item_id)
    have = sum(num(rows[i].get("qty"), 1) for i in cands)
    if qty > have + EPS:
        raise ResaleError("you hold %s of %s, not %s" % (_n(have), item_id, _n(qty)))
    left, cost, sold_rows = qty, 0.0, []
    for i in cands:
        if left <= EPS:
            break
        r = rows[i]
        q = num(r.get("qty"), 1)
        take = min(q, left)
        cost += take * num(r.get("cost_each"))
        if take < q - EPS:
            r["qty"] = _n(q - take)
            new = dict(r)
            new.update({"qty": _n(take), "status": "sold", "sold_on": on, "sold_price": "%.2f" % price})
            rows.append(new)
            sold_rows.append(new)
        else:
            r.update({"status": "sold", "sold_on": on, "sold_price": "%.2f" % price})
            sold_rows.append(r)
        left -= take
    return rows, sold_rows, cost


def ledger_rows(item_id, name, qty, price, shipping, fee, market, order_ref, on):
    store = MARKETS.get(market, market)
    gross = cents(price * qty + (shipping or 0))
    out = [{"date": on, "type": "sell", "item_id": item_id, "name": name, "qty": _n(qty), "unit_price": "%.2f" % price,
            "amount": "%.2f" % gross, "store": store, "note": "order %s" % order_ref}]
    if fee:
        out.append({"date": on, "type": "fee", "item_id": item_id, "name": name, "qty": "1",
                    "unit_price": "%.2f" % fee, "amount": "%.2f" % fee, "store": store,
                    "note": "%s fees, order %s" % (store, order_ref)})
    return out


# ---------- CLI ----------

def main(argv=None):
    ap = argparse.ArgumentParser(description="Weekly drops to buy, and what to hold or sell (card-resale).")
    ap.add_argument("--dir", default="cards", help="data folder (default cards)")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--today", help="YYYY-MM-DD (default: today)")
    sub = ap.add_subparsers(dest="cmd")

    def which(p):
        p.add_argument("--variant", help="which printing, when you hold two kinds of this card")
        p.add_argument("--grade", help="which grade, when you hold two kinds of this card (raw for ungraded)")
    p = sub.add_parser("weekly", help="the Monday run: proposals + hold/sell for everything you hold")
    p.add_argument("--no-write", action="store_true", help="report only, do not touch cards/orders.json")
    p = sub.add_parser("peak", help="the trailing rule for one item")
    p.add_argument("item_id")
    p.add_argument("--source", help="price source to use (default: the one with the most points)")
    p = sub.add_parser("fees", help="what you get after marketplace fees")
    p.add_argument("--price", type=float, required=True, help="sale price each, USD")
    p.add_argument("--market", "--marketplace", dest="market", choices=sorted(MARKETS))
    p.add_argument("--qty", type=int, default=1)
    p.add_argument("--shipping", type=float, default=0.0, help="shipping the buyer pays, USD")
    p.add_argument("--tax-pct", type=float, default=0.0, help="the buyer's sales tax, %% (eBay's fee includes it)")
    p.add_argument("--cost", type=float, help="what you paid each, to show the profit")
    p = sub.add_parser("list", help="draft a listing in cards/listings/")
    p.add_argument("item_id")
    p.add_argument("--price", type=float, help="default: the latest price in cards/prices.csv")
    p.add_argument("--market", "--marketplace", dest="market", choices=sorted(MARKETS))
    p.add_argument("--condition", default="", help="e.g. \"Near mint or better\"")
    which(p)
    p = sub.add_parser("posted", help="you posted the listing: mark it listed")
    p.add_argument("item_id")
    p.add_argument("--url", default="")
    p = sub.add_parser("sold", help="record a sale: collection.csv + ledger.csv")
    p.add_argument("item_id")
    p.add_argument("--price", type=float, required=True, help="sale price each, USD")
    p.add_argument("--order-ref", required=True)
    p.add_argument("--qty", type=float, default=1)
    p.add_argument("--shipping", type=float, default=0.0, help="shipping the buyer paid, USD")
    p.add_argument("--fees", type=float, help="the fees from your invoice (default: worked out from fees.json)")
    p.add_argument("--market", "--marketplace", dest="market", choices=sorted(MARKETS))
    which(p)
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        writes = a.cmd in ("weekly", "list", "posted", "sold") and not getattr(a, "no_write", False)
        budget_mod = load_budget() if writes else None
        # one run at a time on the data folder: read -> check -> write
        with (budget_mod.data_lock(a.dir) if budget_mod else contextlib.nullcontext()):
            today = today_of(a.today)
            d = a.dir
            coll_path = os.path.join(d, "collection.csv")
            if a.cmd == "fees":
                s = settings(read_config(d))
                market = a.market or s["marketplace"]
                table = load_fees()
                res = fee_calc(a.price, market, a.qty, a.shipping, a.tax_pct, table)
                other = fee_calc(a.price, "tcgplayer" if market == "ebay" else "ebay", a.qty, a.shipping, a.tax_pct, table)
                if a.json:
                    out = dict(res)
                    out["other"] = other
                    if a.cost is not None:
                        out["profit"] = cents(res["net"] - a.cost * a.qty)
                    print(json.dumps(out, indent=2))
                else:
                    print(fees_report(res, other, a.cost))
                return 0
            if a.cmd == "peak":
                s = settings(read_config(d))
                coll, prices = read_csv(coll_path), read_prices(os.path.join(d, "prices.csv"))
                res = [peak_item(coll, prices, a.item_id, s, today, a.source, p)
                       for p in printings_held(coll, a.item_id) or [None]]
                print(json.dumps(res if len(res) > 1 else res[0], indent=2) if a.json
                      else "\n".join(peak_report(r) for r in res))
                return 0
            if a.cmd == "weekly":
                drops_doc = read_json(os.path.join(d, "drops.json"))
                orders_path = os.path.join(d, "orders.json")
                orders_doc = read_json(orders_path, {"orders": []}) or {"orders": []}
                orders = orders_doc.setdefault("orders", [])
                s0 = settings(read_config(d))
                horizon = today + datetime.timedelta(days=s0["horizon_days"])
                need_budget = any(x.get("worth_it") and today.isoformat() <= str(x.get("release", "")) <= horizon.isoformat()
                                  for x in (drops_doc or {}).get("drops", []))
                budget = load_budget()
                if budget is None and need_budget:
                    raise ResaleError("card-budget/budget.py is missing: run /card-budget (install the whole card-skill "
                                      "pack, folders side by side), then run this again")
                cfg = budget.load_config(d) if budget else read_config(d)
                s = settings(cfg)
                ledger = budget.read_ledger(os.path.join(d, "ledger.csv")) if budget else []
                plan = plan_drops(drops_doc, orders, ledger, read_json(os.path.join(d, "watch.json"), {}),
                                  read_json(os.path.join(d, "stock.json"), {}), cfg, s, budget, today) if budget else \
                    {"new": [], "blocked": [], "already": [], "skipped": [], "watching": []}
                held = check_holdings(read_csv(coll_path), read_prices(os.path.join(d, "prices.csv")), s, today)
                if plan["new"] and not a.no_write:
                    orders.extend(x["order"] for x in plan["new"])
                    write_json(orders_path, orders_doc)
                if a.json:
                    print(json.dumps({"today": today.isoformat(), "proposed": [x["order"] for x in plan["new"]],
                                      "blocked": [{"drop_id": x["drop"].get("id"), "reasons": (x["result"] or {}).get("reasons")}
                                                  for x in plan["blocked"]],
                                      "already": [x["order"].get("id") for x in plan["already"]],
                                      "watching": [{"drop_id": x.get("id"), "score": x.get("score"),
                                                    "release": x.get("release")} for x in plan["watching"]],
                                      "held": held, "written": bool(plan["new"]) and not a.no_write}, indent=2, default=str))
                else:
                    print(weekly_report(plan, held, today, drops_doc, s))
                    if plan["new"]:
                        print("Wrote %d proposed order%s to %s." % (len(plan["new"]), "" if len(plan["new"]) == 1 else "s",
                                                                   orders_path) if not a.no_write
                              else "--no-write: %s not changed." % orders_path)
                return 0
            if a.cmd == "list":
                s = settings(read_config(d))
                market = a.market or s["marketplace"]
                coll = read_csv(coll_path)
                h = holding(coll, a.item_id, which_copy(coll, a.item_id, a.variant, a.grade))
                if not h:
                    raise ResaleError("%s is not held in cards/collection.csv (add it with /card-collect)" % a.item_id)
                price = a.price
                if price is None:
                    src, pts, raw = history(read_prices(os.path.join(d, "prices.csv")), a.item_id, h["grade"],
                                            variant=h["variant"], note=h["note"])
                    if raw or not pts:           # a slab is not drafted at an ungraded price
                        raise ResaleError("no %sprice for %s in cards/prices.csv: pass --price"
                                          % (h["grade"] and h["grade"] + " ", a.item_id))
                    price = pts[-1][1]
                h["handling_days"] = s["handling_days"]
                ship = load_module(os.path.abspath(SHIP_PATH), "card_ship")
                choice = None
                if ship:
                    kind = h["kind"] or ("sealed" if a.item_id.startswith("sealed/") else "card")
                    product = "other"
                    if kind == "sealed":
                        slug = a.item_id.split("/")[-1]
                        product = next((p for p in ship.PRODUCTS if slug.endswith("-" + p) or slug == p), "other")
                    choice = ship.choose(price, kind, product, bool(h["grade"]), 1, market)
                fee = fee_calc(price, market)
                doc = draft_listing(h, card_cache(d, a.item_id), price, market, today, a.condition, choice, fee)
                path = listing_path(d, a.item_id)
                old = read_json(path)
                if old and old.get("status") == "listed":
                    raise ResaleError("%s is already listed (%s)" % (a.item_id, path))
                write_json(path, doc)
                print(json.dumps(doc, indent=2, ensure_ascii=False) if a.json else listing_report(doc, path, s))
                return 0
            if a.cmd == "posted":
                path = listing_path(d, a.item_id)
                doc = read_json(path)
                if not doc:
                    raise ResaleError("no draft at %s: run resale.py list %s first" % (path, a.item_id))
                doc["status"] = "listed"
                doc["listed_on"] = today.isoformat()
                if a.url:
                    doc["url"] = a.url
                write_json(path, doc)
                rows = read_csv(coll_path)
                for r in rows:
                    if r.get("item_id") == a.item_id and r.get("status", "held") == "held" \
                            and _printing(r) == _printing(dict(r, **doc)):        # an old draft names no printing: any
                        r["status"] = "listed"
                write_csv(coll_path, rows, COLLECTION_FIELDS)
                print("Marked %s listed (%s)." % (a.item_id, path))
                return 0
            if a.cmd == "sold":
                s = settings(read_config(d))
                market = a.market or s["marketplace"]
                coll, led = read_csv(coll_path), os.path.join(d, "ledger.csv")
                led_rows = read_csv(led)
                if ("sell", a.item_id, "order " + a.order_ref) in [(r.get("type"), r.get("item_id"), r.get("note"))
                                                                   for r in led_rows]:
                    raise ResaleError("order %s of %s is already in %s; nothing was recorded (another copy, another "
                                      "sale: give it its own --order-ref)" % (a.order_ref, a.item_id, led))
                copy = which_copy(coll, a.item_id, a.variant, a.grade)
                rows, sold, cost = record_sale(coll, a.item_id, a.qty, a.price, today.isoformat(), copy)
                fee = a.fees if a.fees is not None else fee_calc(a.price, market, int(math.ceil(a.qty)), a.shipping)["fees"]
                name = sold[0].get("name", "")
                lp = listing_path(d, a.item_id)
                doc = read_json(lp)
                write_csv(led, led_rows + ledger_rows(a.item_id, name, a.qty, a.price, a.shipping, fee, market,
                                                      a.order_ref, today.isoformat()), LEDGER_FIELDS)
                try:
                    write_csv(coll_path, rows, COLLECTION_FIELDS)
                    if doc and copy == _printing(dict(sold[0], **doc)):        # not the listing of your other copy
                        write_json(lp, dict(doc, status="sold"))
                except OSError:                                    # a sale is in every file or in none
                    write_csv(led, led_rows, LEDGER_FIELDS)
                    write_csv(coll_path, coll, COLLECTION_FIELDS)
                    raise
                gross = cents(a.price * a.qty + a.shipping)
                net = cents(gross - fee)
                out = {"item_id": a.item_id, "name": name, "qty": a.qty, "price": a.price, "gross": gross, "fees": fee,
                       "net": net, "cost": round(cost, 2), "profit": cents(net - cost), "order_ref": a.order_ref}
                if a.json:
                    print(json.dumps(out, indent=2))
                else:
                    print("Sold %s x %s for %s on %s (order %s)." % (_n(a.qty), name or a.item_id, money(a.price),
                                                                    MARKETS[market], a.order_ref))
                    print("Fees %s%s, you get %s; cost %s, profit %s (%s) before postage."
                          % (money(fee), "" if a.fees is not None else " (worked out from fees.json; use --fees with "
                                                                          "your invoice)", money(net), money(cost),
                             money(net - cost), pct((net - cost) / cost * 100) if cost else "n/a"))
                    print("Wrote %s and %s." % (coll_path, led))
                    print("Ship it with /card-ship: ship.py log %s --value %s --order-ref %s --marketplace %s "
                          "--item-price %s%s%s (the value is the order total: add the buyer's sales tax if you know it)"
                          % (a.item_id, _n(gross), a.order_ref, market, _n(a.price),
                             " --cards %s" % _n(a.qty) if a.qty > 1 and not a.item_id.startswith("sealed/") else "",
                             " --graded" if sold[0].get("grade") else ""))
                return 0
    except (ResaleError, ValueError, OSError) as e:  # ValueError: card-budget's BudgetError; OSError: a file in use
        print("resale.py: %s" % e, file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    sys.exit(main())
