#!/usr/bin/env python3
"""Budget Keeper for card-skill: never spends past your limit. Standard library only, no network.

    python3 budget.py check --name "Pokemon Day 2027 Collection" --qty 2 --price 14.99
    python3 budget.py check --name "..." --item-id sealed/x --qty 2 --price 59.99 --preorder
    python3 budget.py log buy --name "..." --item-id sealed/x --qty 2 --price 14.99 --store "Pokemon Center" --amount 32.38
    python3 budget.py log sell --name "..." --item-id sealed/x --qty 1 --price 45 --store eBay
    python3 budget.py log fee --name "eBay fee" --amount 6.12
    python3 budget.py log ship --name "label" --amount 5.25
    python3 budget.py log refund --name "..." --qty 1 --amount 16.19
    python3 budget.py status

Every command takes --dir (the data folder, default cards), --json and --today YYYY-MM-DD.

The rules live in the "budget" section of cards/config.json (copy config.example.json from this
folder). A key you leave out uses the default below, and the tool says so.

  monthly_limit        the most you spend in one calendar month: buys minus refunds, sales tax
                       included, counted in the month of --today
  per_item_max         the most you pay for one unit, before tax: the "everything else" price rule
  max_price_by_type    price rules: the most you pay for one unit, before tax, by product type
                       ({"booster-box": 160, "etb": 55, "bundle": 30, "tin": 25, "blister": 15});
                       a type left out uses per_item_max. The type comes from the item's
                       "product", else its item id ("sealed/...-etb"), else its name
  max_qty_per_product  the most units of one product in a calendar month: this buy plus the buys
                       of the same product (item id, else name) already in the ledger that month
  reserve              dollars of the monthly limit you keep back: a buy may not leave less than this
  sales_tax_pct        added to every planned total as an estimate; the real checkout total wins
                       when it is known (item "total")
  allow_preorders      false blocks pre-orders
  blocked              item ids or names you never buy. An item id matches exactly; a name matches
                       when the blocked word or phrase appears in it (case does not matter)

check exits 0 on PASS and 1 on BLOCK. log only records what already happened: it never blocks,
but it warns when a buy takes the month over the limit.

The ledger is cards/ledger.csv: date,type,item_id,name,qty,unit_price,amount,store,note with type
buy, sell, fee, ship or refund and amount always positive (total incl. tax for a buy, gross for a
sell).

Shared API (card-snipe and card-resale import this file):

    load_config(data_dir) -> dict
    read_ledger(path) -> list of dict
    check_purchase(config, ledger, item, today) -> {"verdict", "reasons", "total",
        "spent_this_month", "remaining_after", ...}
"""

import argparse
import copy
import csv
import datetime
import json
import os
import sys
import time
import contextlib

DEFAULTS = {
    "budget": {
        "monthly_limit": 300.0,
        "per_item_max": 200.0,
        "max_qty_per_product": 2,
        "reserve": 0.0,
        "sales_tax_pct": 8.0,
        "allow_preorders": True,
        "blocked": [],
    },
    "scout": {"worth_it_score": 75, "horizon_days": 90},
    "stores": {"check_every_minutes": 10, "min_minutes_between_checks": 5},
    "snipe": {"arrive_minutes_early": 10, "refresh_seconds": 15},
    "resale": {"marketplace": "ebay", "min_gain_pct": 30, "trail_pct": 8, "min_points": 4,
               "max_hold_days": 365},
    "ship": {"handling_days": 2},
    "grade": {"grader": "PSA"},
}
PRICE_TYPES = ("booster-box", "etb", "bundle", "ultra-premium-collection", "super-premium-collection",
               "poster-collection", "tech-sticker-collection", "tin", "mini-tin", "blister")
TYPE_LABELS = {"booster-box": "booster box", "etb": "ETB", "bundle": "bundle",
               "ultra-premium-collection": "Ultra-Premium Collection", "super-premium-collection": "Super-Premium Collection",
               "poster-collection": "poster collection", "tech-sticker-collection": "tech sticker collection",
               "tin": "tin", "mini-tin": "mini tin", "blister": "blister", "other": "everything else"}
PRODUCTS = ("booster-box", "etb", "bundle", "collection", "ultra-premium-collection", "super-premium-collection",
            "poster-collection", "tech-sticker-collection", "tin", "mini-tin", "blister", "pack", "other")
# words in a name (lower case, punctuation as spaces), the most specific first; a leading space means a whole word
_NAME_TYPES = (("elite trainer box", "etb"), (" etb", "etb"), ("ultra premium collection", "ultra-premium-collection"),
               ("super premium collection", "super-premium-collection"), ("poster collection", "poster-collection"),
               ("tech sticker collection", "tech-sticker-collection"), ("mini tin", "mini-tin"),
               ("booster box", "booster-box"), ("booster display", "booster-box"), ("bundle", "bundle"),
               ("blister", "blister"), (" upc", "ultra-premium-collection"), (" spc", "super-premium-collection"),
               (" tin", "tin"))
# card-scout's types are broader than the price rules: its "collection" or "tin" is narrowed by the name
_NARROWS = {"collection": ("ultra-premium-collection", "super-premium-collection", "poster-collection",
                           "tech-sticker-collection"),
            "tin": ("mini-tin",)}
LEDGER_HEADER = ["date", "type", "item_id", "name", "qty", "unit_price", "amount", "store", "note"]
TYPES = ("buy", "sell", "fee", "ship", "refund")
CENT = 0.005


class BudgetError(ValueError):
    pass


# ---------------------------------------------------------------- config and ledger

@contextlib.contextmanager
def data_lock(data_dir, wait=10.0, stale=600.0):
    """Exclusive lock on the data folder, held across a command's read -> check -> write."""
    os.makedirs(data_dir or ".", exist_ok=True)
    path = os.path.join(data_dir or ".", ".lock")
    end = time.time() + wait
    while True:
        try:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            break
        except (FileExistsError, PermissionError):      # PermissionError: Windows, while the last lock is being deleted
            try:
                if time.time() - os.path.getmtime(path) > stale:
                    os.remove(path)
                    continue
            except OSError:
                pass
            if time.time() > end:
                raise BudgetError("%s is busy (another card-skill run holds %s); try again" % (data_dir, path))
            time.sleep(0.1)
    try:
        yield
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def load_config(data_dir):
    """cards/config.json merged over the defaults, section by section. A missing file gives the
    defaults. The keys that came from the defaults are listed in config["_defaults_used"]."""
    cfg = copy.deepcopy(DEFAULTS)
    used = []
    path = os.path.join(data_dir or ".", "config.json")
    user = {}
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as fh:
                user = json.load(fh)
        except ValueError as e:
            raise BudgetError("%s is not valid JSON: %s" % (path, e))
        if not isinstance(user, dict):
            raise BudgetError("%s must be a JSON object" % path)
    for key, value in user.items():
        if key in cfg and isinstance(cfg[key], dict) and isinstance(value, dict):
            cfg[key].update(value)
        else:
            cfg[key] = value
    for section, keys in DEFAULTS.items():
        given = user.get(section) if isinstance(user.get(section), dict) else {}
        for k in keys:
            if k not in given:
                used.append("%s.%s" % (section, k))
    cfg["_defaults_used"] = used
    cfg["_path"] = path if os.path.exists(path) else ""
    return cfg


def _num(x, default=0.0):
    if x is None or x == "":
        return default
    try:
        return float(str(x).replace("$", "").replace(",", "").strip())
    except ValueError:
        return default


def _qty(x):
    q = _num(x, 0.0)
    return int(q) if q == int(q) else q


def _check_names(path, first, header):
    """A file that lost its column names would be read as an empty one: $0 spent."""
    if first is not None and not set(first) & set(header):
        raise BudgetError("%s: the first line must hold the column names (%s, ...); undo your last edit"
                          % (path, header[0]))


def read_ledger(path):
    """Rows of ledger.csv with qty, unit_price and amount as numbers. Missing file: []."""
    if path and os.path.isdir(path):
        path = os.path.join(path, "ledger.csv")
    if not path or not os.path.exists(path):
        return []
    rows = []
    with open(path, encoding="utf-8-sig", newline="") as fh:
        table = csv.DictReader(fh)
        _check_names(path, table.fieldnames, LEDGER_HEADER)
        for r in table:
            if not any((v or "").strip() for v in r.values() if isinstance(v, str)):
                continue
            row = {k: (v or "").strip() if isinstance(v, str) else v for k, v in r.items() if k}
            row["type"] = row.get("type", "").lower()
            row["qty"] = _qty(row.get("qty"))
            row["unit_price"] = _num(row.get("unit_price"))
            row["amount"] = _num(row.get("amount"), None)
            try:
                if "/" in row.get("date", ""):          # Excel saves a CSV's dates as 12/24/2026
                    row["date"] = datetime.datetime.strptime(row["date"], "%m/%d/%Y").date().isoformat()
                datetime.date.fromisoformat(row.get("date", ""))
            except ValueError:
                row["amount"] = None
            if row["amount"] is None:
                raise BudgetError("%s: bad row (date must be YYYY-MM-DD, amount a number): %s"
                                  % (path, ",".join(str(v or "") for v in r.values() if isinstance(v, str))))
            rows.append(row)
    return rows


def append_row(path, row, header):
    """Append one row to a CSV under the file's own columns, on its own line even when the last one has no end
    (a file saved by hand). A new file gets `header`."""
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    text = ""
    if os.path.exists(path):
        with open(path, encoding="utf-8-sig", newline="") as fh:
            text = fh.read()
    own = next(csv.reader(text.splitlines()), None)
    _check_names(path, own, header)
    with open(path, "a", encoding="utf-8", newline="") as fh:
        if own and not text.endswith(("\n", "\r")):
            fh.write("\r\n")
        w = csv.DictWriter(fh, fieldnames=own or header, extrasaction="ignore")
        if not own:
            w.writeheader()
        w.writerow(row)


def append_ledger(path, row):
    """Append one row to ledger.csv, writing the header if the file is new."""
    out = dict((k, row.get(k, "")) for k in LEDGER_HEADER)
    for k in ("unit_price", "amount"):
        if out[k] != "":
            out[k] = "%.2f" % float(out[k])
    append_row(path, out, LEDGER_HEADER)


# ---------------------------------------------------------------- the check

def _day(today):
    if today is None or today == "":
        return datetime.date.today()
    if isinstance(today, datetime.datetime):
        return today.date()
    if isinstance(today, datetime.date):
        return today
    try:
        return datetime.date.fromisoformat(str(today)[:10])
    except ValueError:
        raise BudgetError("today must be YYYY-MM-DD, got %r" % (today,))


def month_of(today):
    return _day(today).strftime("%Y-%m")


def money(x):
    x = float(x)
    s = "{:,.2f}".format(abs(x))
    return ("-$" if x < -CENT else "$") + s


def _key(row):
    iid = str(row.get("item_id") or "").strip().lower()
    return iid if iid else "name:" + str(row.get("name") or "").strip().lower()


def month_spend(ledger, today):
    """Buys minus refunds in the calendar month of today (amounts include tax)."""
    m = month_of(today)
    spent = 0.0
    for r in ledger:
        if str(r.get("date", ""))[:7] != m:
            continue
        if r.get("type") == "buy":
            spent += _num(r.get("amount"))
        elif r.get("type") == "refund":
            spent -= _num(r.get("amount"))
    return round(max(spent, 0.0), 2)  # a refund of an earlier month's buy makes no room


def units_this_month(ledger, item, today):
    m = month_of(today)
    k = _key(item)
    n = 0.0
    for r in ledger:
        if str(r.get("date", ""))[:7] != m or _key(r) != k:
            continue
        if r.get("type") == "buy":
            n += _num(r.get("qty"))
        elif r.get("type") == "refund":
            n -= _num(r.get("qty"))
    return max(n, 0.0)


def _blocked_hit(item, blocked):
    iid = str(item.get("item_id") or "").strip().lower()
    name = " ".join(str(item.get("name") or "").lower().split())
    for b in [x.strip() for x in blocked.split(",")] if isinstance(blocked, str) else blocked or []:
        term = " ".join(str(b).lower().split())
        if not term:
            continue
        if iid and term == iid:
            return b
        if term in name:
            return b
    return None


def _found_type(item):
    """The type the item id's slug or the name says, or None."""
    slug = str(item.get("item_id") or "").strip().lower().rsplit("/", 1)[-1]
    for t in sorted(PRICE_TYPES, key=len, reverse=True):           # "-mini-tin" before "-tin"
        if slug == t or slug.endswith("-" + t):
            return t
    name = " %s " % " ".join("".join(c if c.isalnum() else " " for c in str(item.get("name") or "").lower()).split())
    for words, t in _NAME_TYPES:
        if words in name and (not words.startswith(" ") or (words + " ") in name or (words + "s ") in name):
            return t
    return None


def product_type(item):
    """The price-rule type of an item: one of PRICE_TYPES, or "other" (everything else).
    Its "product" first (card-scout's "collection" and "tin" narrowed by the name, as in "Mini Tin" or
    "Ultra-Premium Collection"), then the slug of its item id, then words in its name."""
    given = str(item.get("product") or "").strip().lower()
    found = _found_type(item)
    if given:
        if found in _NARROWS.get(given, ()):
            return found
        return given if given in PRICE_TYPES else "other"
    return found or "other"


def price_rule(config, ptype):
    """(max per unit before tax, label) for a price-rule type. A type with no rule uses per_item_max."""
    b = copy.deepcopy(DEFAULTS["budget"])
    b.update((config or {}).get("budget") or {})
    rules = b.get("max_price_by_type") or {}
    if ptype in PRICE_TYPES and rules.get(ptype) not in (None, ""):
        return _num(rules[ptype]), TYPE_LABELS[ptype]
    v = b.get("per_item_max")
    return (None if v in (None, "") else _num(v)), "per-item"


def check_purchase(config, ledger, item, today):
    """Pure function. PASS or BLOCK for one planned purchase, with the reasons.

    item = {"name", "item_id", "qty", "price_each", "store", "preorder": bool}
    optional: "product" (a card-scout product type, for the price rules), "shipping" (added to the total), "total" (the real checkout total, which then
    replaces the estimate)."""
    b = copy.deepcopy(DEFAULTS["budget"])
    b.update((config or {}).get("budget") or {})
    ledger = ledger or []
    reasons = []
    name = str(item.get("name") or item.get("item_id") or "").strip()
    qty_raw = item.get("qty", 1)
    price = _num(item.get("price_each"), None)
    try:
        qty = int(qty_raw)
        if qty != float(qty_raw):
            raise ValueError
    except (TypeError, ValueError):
        qty = 0
        reasons.append("format: qty must be a whole number, got %r" % (qty_raw,))
    if qty_raw is not None and qty < 1 and not reasons:
        reasons.append("format: qty must be at least 1, got %r" % (qty_raw,))
    if price is None or price <= 0:
        reasons.append("format: price_each must be a positive number, got %r" % (item.get("price_each"),))
        price = 0.0
    if not name:
        reasons.append("format: the item needs a name or an item_id")

    tax = _num(b.get("sales_tax_pct"))
    shipping = _num(item.get("shipping"))
    estimate = round(qty * price * (1 + tax / 100.0) + shipping, 2)
    total = estimate
    if item.get("total") not in (None, ""):
        total = _num(item.get("total"), -1)
        if total <= 0:
            reasons.append("format: total must be a positive number, got %r" % (item.get("total"),))
            total = estimate
        total = round(total, 2)

    limit = _num(b.get("monthly_limit"))
    reserve = _num(b.get("reserve"))
    spent = month_spend(ledger, today)
    remaining_after = round(limit - spent - total, 2)

    hit = _blocked_hit(item, b.get("blocked"))
    if hit is not None:
        reasons.append("blocked: %r is on your blocked list" % hit)
    if item.get("preorder") and not b.get("allow_preorders", True):
        reasons.append("preorder: pre-orders are off (\"allow_preorders\": false)")
    ptype = product_type(item)
    rule, label = price_rule(config, ptype)
    if rule is not None and price > rule + CENT:
        reasons.append("price rule: %s each is over your %s max of %s" % (money(price), label, money(rule))
                       if label != "per-item" else
                       "per item: %s each is over your %s per-item max" % (money(price), money(rule)))
    max_qty = b.get("max_qty_per_product")
    had = units_this_month(ledger, item, today)
    if max_qty not in (None, "") and qty and qty + had > _num(max_qty) + 1e-9:
        if had:
            reasons.append("quantity: %d now plus %s already bought this month is over your max of %s per product"
                           % (qty, _fmt_n(had), _fmt_n(max_qty)))
        else:
            reasons.append("quantity: %d is over your max of %s per product" % (qty, _fmt_n(max_qty)))
    if spent + total > limit + CENT:
        reasons.append("monthly limit: %s spent in %s plus this %s is %s, over your %s limit"
                       % (money(spent), _month_name(today), money(total), money(spent + total), money(limit)))
    elif remaining_after < reserve - CENT:
        reasons.append("reserve: this leaves %s of the month's %s, under the %s you keep in reserve"
                       % (money(remaining_after), money(limit), money(reserve)))

    return {
        "verdict": "BLOCK" if reasons else "PASS",
        "reasons": reasons,
        "total": total,
        "estimate": estimate,
        "spent_this_month": spent,
        "remaining_after": remaining_after,
        "month": month_of(today),
        "monthly_limit": limit,
        "reserve": reserve,
        "sales_tax_pct": tax,
        "units_this_month": had,
        "product": ptype,
        "price_rule": rule,
    }


def _fmt_n(x):
    x = float(x)
    return str(int(x)) if x == int(x) else ("%.2f" % x)


def _month_name(today):
    return _day(today).strftime("%B %Y")


# ---------------------------------------------------------------- status

def summary(config, ledger, today):
    """This month against the limit, and everything to date."""
    b = copy.deepcopy(DEFAULTS["budget"])
    b.update((config or {}).get("budget") or {})
    limit = _num(b.get("monthly_limit"))
    spent = month_spend(ledger, today)
    tot = dict((t, 0.0) for t in TYPES)
    cost_amt, cost_qty, sold = {}, {}, []
    for r in ledger:
        t = r.get("type")
        if t not in tot:
            continue
        tot[t] += _num(r.get("amount"))
        k = _key(r)
        if t == "buy":
            cost_amt[k] = cost_amt.get(k, 0.0) + _num(r.get("amount"))
            cost_qty[k] = cost_qty.get(k, 0.0) + _num(r.get("qty"))
        elif t == "sell":
            sold.append(r)
    cogs, unmatched = 0.0, []
    for r in sold:
        k = _key(r)
        if cost_qty.get(k):
            cogs += _num(r.get("qty")) * cost_amt[k] / cost_qty[k]
        else:
            unmatched.append(r.get("name") or r.get("item_id"))
    profit = tot["sell"] - cogs - tot["fee"] - tot["ship"]
    net = tot["sell"] + tot["refund"] - tot["buy"] - tot["fee"] - tot["ship"]
    return {
        "month": month_of(today),
        "monthly_limit": limit,
        "spent_this_month": spent,
        "remaining": round(limit - spent, 2),
        "reserve": _num(b.get("reserve")),
        "bought": round(tot["buy"], 2),
        "refunds": round(tot["refund"], 2),
        "sales": round(tot["sell"], 2),
        "fees": round(tot["fee"], 2),
        "shipping": round(tot["ship"], 2),
        "cost_of_sold": round(cogs, 2),
        "profit_on_sold": round(profit, 2),
        "net_cash": round(net, 2),
        "sales_without_a_buy": unmatched,
        "rows": len(ledger),
    }


# ---------------------------------------------------------------- reports

def check_report(item, res):
    qty = item.get("qty")
    lines = ["%s  %s x %s at %s each%s" % (res["verdict"], qty, item.get("name") or item.get("item_id"),
                                            money(_num(item.get("price_each"))),
                                            (" (" + item["store"] + ")") if item.get("store") else "")]
    how = "your checkout total" if item.get("total") not in (None, "") else \
        "incl. %s%% sales tax (estimate)" % _fmt_n(res["sales_tax_pct"])
    lines.append("  total             %s %s" % (money(res["total"]), how))
    lines.append("  spent this month  %s of %s in %s" % (money(res["spent_this_month"]), money(res["monthly_limit"]),
                                                         _month_name(res["month"] + "-01")))
    lines.append("  left after this   %s%s" % (money(res["remaining_after"]),
                                               ("  (reserve %s)" % money(res["reserve"])) if res["reserve"] else ""))
    for r in res["reasons"]:
        lines.append("  - " + r)
    if res["verdict"] == "PASS":
        lines.append("Within your budget. This is a rules check, not a yes: nothing is bought until you say yes.")
    else:
        lines.append("Blocked. Nothing over your limits gets bought. Change the plan or, if you decide to, your rules.")
    return "\n".join(lines)


def status_report(s, cfg):
    lines = ["Budget for %s%s" % (_month_name(s["month"] + "-01"),
                                  (" (" + cfg["_path"] + ")") if cfg.get("_path") else " (defaults: no config.json)")]
    lines.append("  spent this month   %s of %s (buys minus refunds, incl. tax)"
                 % (money(s["spent_this_month"]), money(s["monthly_limit"])))
    lines.append("  remaining          %s%s" % (money(s["remaining"]),
                                                ("  (keep %s in reserve)" % money(s["reserve"])) if s["reserve"] else ""))
    lines.append("To date (%d ledger row%s)" % (s["rows"], "" if s["rows"] == 1 else "s"))
    lines.append("  bought             %s" % money(s["bought"]))
    lines.append("  refunds            %s" % money(s["refunds"]))
    lines.append("  sales (gross)      %s" % money(s["sales"]))
    lines.append("  fees               %s" % money(s["fees"]))
    lines.append("  shipping           %s" % money(s["shipping"]))
    lines.append("  profit on sold     %s (sales minus their cost, fees and shipping)" % money(s["profit_on_sold"]))
    lines.append("  net cash           %s (in minus out; what you still hold is not counted)" % money(s["net_cash"]))
    if s["sales_without_a_buy"]:
        lines.append("  note: no buy in the ledger for %s, so their cost counts as $0"
                     % ", ".join(sorted(set(str(x) for x in s["sales_without_a_buy"]))))
    lines.append("Not financial advice. Prices fall too.")
    return "\n".join(lines)


# ---------------------------------------------------------------- CLI

def _common(p):
    p.add_argument("--dir", default="cards", help="the data folder (default cards)")
    p.add_argument("--today", help="YYYY-MM-DD (default: today)")
    p.add_argument("--json", action="store_true")


def cmd_check(a):
    cfg = load_config(a.dir)
    ledger = read_ledger(os.path.join(a.dir, "ledger.csv"))
    item = {"name": a.name or a.item_id, "item_id": a.item_id or "", "qty": a.qty, "price_each": a.price,
            "store": a.store or "", "preorder": bool(a.preorder)}
    if a.product:
        item["product"] = a.product
    if a.shipping is not None:
        item["shipping"] = a.shipping
    if a.total is not None:
        item["total"] = a.total
    res = check_purchase(cfg, ledger, item, a.today)
    if a.json:
        print(json.dumps(dict(res, item=item, defaults_used=cfg["_defaults_used"]), indent=2))
    else:
        print(check_report(item, res))
        _defaults_note(cfg)
    return 0 if res["verdict"] == "PASS" else 1


def _defaults_note(cfg):
    used = [k for k in cfg.get("_defaults_used", []) if k.startswith("budget.")]
    if not cfg.get("_path"):
        print("No %s yet: using the default rules. Copy config.example.json there and make the numbers yours."
              % os.path.join("cards", "config.json"), file=sys.stderr)
    elif used:
        print("Defaults used for: %s" % ", ".join(used), file=sys.stderr)


def cmd_log(a):
    cfg = load_config(a.dir)
    b = cfg["budget"]
    day = _day(a.date or a.today).isoformat()
    qty = a.qty
    if a.amount is not None:
        amount = a.amount
        estimated = False
    elif a.price is not None:
        base = qty * a.price
        if a.type in ("buy", "refund"):
            amount = base * (1 + _num(b.get("sales_tax_pct")) / 100.0)
        else:
            amount = base
        estimated = a.type in ("buy", "refund") and _num(b.get("sales_tax_pct")) > 0
    else:
        raise BudgetError("give --amount, or --price (and --qty)")
    if amount <= 0:
        raise BudgetError("amounts are positive; the type (%s) says which way the money went" % a.type)
    if not (a.name or a.item_id):
        raise BudgetError("give --name or --item-id")
    row = {"date": day, "type": a.type, "item_id": a.item_id or "", "name": a.name or a.item_id,
           "qty": qty, "unit_price": a.price if a.price is not None else round(amount / qty, 2) if qty else amount,
           "amount": round(amount, 2), "store": a.store or "", "note": a.note or ""}
    path = os.path.join(a.dir, "ledger.csv")
    before = month_spend(read_ledger(path), day)
    append_ledger(path, row)
    after = month_spend(read_ledger(path), day)
    limit = _num(b.get("monthly_limit"))
    if a.json:
        print(json.dumps({"logged": row, "spent_this_month": after, "monthly_limit": limit,
                          "estimated": estimated}, indent=2))
        return 0
    print("Logged %s: %s x %s, %s%s on %s." % (a.type, qty, row["name"], money(row["amount"]),
                                              (" at " + row["store"]) if row["store"] else "", day))
    if estimated:
        print("The amount includes an estimated %s%% sales tax. Use --amount with the receipt total next time."
              % _fmt_n(b.get("sales_tax_pct")))
    if a.type in ("buy", "refund"):
        print("Spent in %s: %s of %s." % (_month_name(day), money(after), money(limit)))
        if after > limit + CENT and before <= limit + CENT:
            print("WARNING: this month is now over your %s limit." % money(limit))
    return 0


def cmd_status(a):
    cfg = load_config(a.dir)
    ledger = read_ledger(os.path.join(a.dir, "ledger.csv"))
    s = summary(cfg, ledger, a.today)
    if a.json:
        print(json.dumps(dict(s, defaults_used=cfg["_defaults_used"]), indent=2))
    else:
        print(status_report(s, cfg))
        _defaults_note(cfg)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Budget Keeper (card-budget): never spends past your limit.")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("check", help="PASS or BLOCK one planned purchase (exit 0 / 1)")
    _common(p)
    p.add_argument("--name")
    p.add_argument("--item-id")
    p.add_argument("--qty", type=int, default=1)
    p.add_argument("--price", type=float, required=True, help="price each, before tax")
    p.add_argument("--store")
    p.add_argument("--preorder", action="store_true")
    p.add_argument("--product", choices=PRODUCTS, help="the product type, for your price rules")
    p.add_argument("--shipping", type=float, help="shipping to add to the total")
    p.add_argument("--total", type=float, help="the real checkout total, if you have it")
    p = sub.add_parser("log", help="append a buy, sell, fee, ship or refund to the ledger")
    _common(p)
    p.add_argument("type", choices=TYPES)
    p.add_argument("--name")
    p.add_argument("--item-id")
    p.add_argument("--qty", type=int, default=1)
    p.add_argument("--price", type=float, help="unit price (before tax for a buy)")
    p.add_argument("--amount", type=float, help="the real total (receipt total for a buy, gross for a sell)")
    p.add_argument("--store")
    p.add_argument("--note")
    p.add_argument("--date", help="YYYY-MM-DD (default: --today or today)")
    p = sub.add_parser("status", help="spent this month, remaining, sales, fees, profit to date")
    _common(p)
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        if a.cmd == "check" and not (a.name or a.item_id):
            raise BudgetError("give --name or --item-id")
        if a.cmd == "log":
            with data_lock(a.dir):
                return cmd_log(a)
        return {"check": cmd_check, "log": cmd_log, "status": cmd_status}[a.cmd](a)
    except (BudgetError, OSError) as e:  # OSError: a file in use
        print("budget.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
