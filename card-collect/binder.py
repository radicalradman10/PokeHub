#!/usr/bin/env python3
"""Collection Keeper for card-collect. Standard library only.

Keeps your binder in cards/collection.csv and values it from the latest
prices in cards/prices.csv (card-price writes them).

    python3 binder.py add sv08.5-161 --qty 1 --cost 760 --bought-on 2026-04-18 --store eBay
    python3 binder.py add sealed/delta-reign-etb --qty 2 --cost 64.79 --name "Delta Reign Elite Trainer Box"
    python3 binder.py list [--status held]
    python3 binder.py value
    python3 binder.py top 10 [--by value|gain]
    python3 binder.py set sv08.5 [--missing]
    python3 binder.py export --csv binder.csv
    add --dir DIR (data folder, default cards), --json, --today YYYY-MM-DD

The rules:
  ids       a TCGdex card id for singles (sv08.5-161), sealed/<slug> for
            sealed product (sealed/delta-reign-etb)
  lookup    add looks up a card's name, set, rarity and variant on TCGdex
            (api.tcgdex.net/v2/en/cards/{id}, free, no key) and caches it in
            cards/cache/ for 7 days; --offline or --name + --set skips it
  value     the latest USD price per item in cards/prices.csv; when one day
            has several sources: tcgplayer-market, then ebay-sold, then user.
            A graded card uses prices whose variant is its grade ("PSA 10")
            and says so when it only has ungraded prices. "Condition: Heavily
            Played" in a raw card's note cuts TCGplayer's near-mint price to
            its share (CONDITIONS: LP 75, MP 50, HP 30, DMG 15%). Items with no price
            are listed as unpriced, never guessed.
  gain      (price - cost each) x qty; sold rows count as realized (sold_price
            is the price each), before fees and postage
  set       what you own (not sold) of a TCGdex set's card list, cached 7 days
  network   one door (http_get), a card-skill User-Agent, 20 s timeout, stops
            on HTTP 403/429 and never retries around a block

Market prices are what copies trade for, not what you would get: marketplace
fees and postage come off (card-resale: resale.py fees).
"""

import argparse
import contextlib
import csv
import datetime
import importlib.util
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

TCGDEX = "https://api.tcgdex.net/v2/en"
UA = "card-skill/1.0 (+https://github.com/Jakeschincariol/card-skill)"
CACHE_DAYS = 7
STALE_DAYS = 14
FIELDS = ["item_id", "name", "kind", "set", "variant", "qty", "cost_each", "bought_on", "store", "grade", "status",
          "sold_on", "sold_price", "note"]
STATUSES = ("incoming", "held", "listed", "sold")
SOURCE_PREF = ["tcgplayer-market", "ebay-sold", "user"]
PRINTINGS = {"holo": "holofoil", "reverse": "reverse-holofoil"}     # TCGdex's word: the name prices.csv has
GRADED_RX = re.compile(r"^(PSA|BGS|CGC|SGC|TAG|ACE|BECKETT)\b", re.I)
CARD_ID_RX = re.compile(r"^[A-Za-z0-9.-]+-[A-Za-z0-9.]+$")  # set ids can hold hyphens: 30th-c-006, tk-dp-m-2
SEALED_RX = re.compile(r"^sealed/[a-z0-9][a-z0-9-]*$")


class CollectError(Exception):
    pass


# ---------- network: the one door ----------

def http_get(url, headers=None):
    """GET url and return the body. The only network call in this tool."""
    h = {"User-Agent": UA, "Accept": "application/json"}
    h.update(headers or {})
    req = urllib.request.Request(url, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.read()
    except urllib.error.HTTPError as e:
        if e.code in (403, 429):
            raise CollectError("%s answered HTTP %d: stopping here, try again later (no retries)"
                               % (url.split("/")[2], e.code))
        if e.code == 404:
            raise CollectError("not found on TCGdex: %s" % url)
        raise CollectError("HTTP %d for %s" % (e.code, url))
    except urllib.error.URLError as e:
        raise CollectError("could not reach %s: %s" % (url.split("/")[2], e.reason))


def cached_json(data_dir, kind, key, url, max_age_days=CACHE_DAYS, offline=False):
    """JSON from cards/cache/collect-<kind>-<key>.json if fresh, else from url (stale cache if the fetch fails)."""
    path = os.path.join(data_dir, "cache", "collect-%s-%s.json" % (kind, key.replace("/", "_")))
    old = None
    try:
        with open(path, encoding="utf-8") as fh:
            old = json.load(fh)
        if offline or time.time() - os.path.getmtime(path) < max_age_days * 86400:
            return old
    except (OSError, ValueError):
        pass  # no cache file, or one that can't be read, is a miss
    if offline:
        raise CollectError("offline and nothing cached for %s %s" % (kind, key))
    try:
        body = http_get(url)
        doc = json.loads(body.decode("utf-8"))
    except (CollectError, ValueError) as e:
        if old is not None:
            return old
        raise CollectError(str(e))
    tmp = path + ".%d.tmp" % os.getpid()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, ensure_ascii=False)
        os.replace(tmp, path)
    except OSError:        # a file OneDrive holds: this run has its answer, the next one asks again
        with contextlib.suppress(OSError):
            os.remove(tmp)
    return doc


def card_info(data_dir, card_id, offline=False):
    return cached_json(data_dir, "card", card_id, "%s/cards/%s" % (TCGDEX, urllib.parse.quote(card_id)),
                       offline=offline)


def set_info(data_dir, set_id, offline=False):
    return cached_json(data_dir, "set", set_id, "%s/sets/%s" % (TCGDEX, urllib.parse.quote(set_id)),
                       offline=offline)


# ---------- small helpers ----------

def money(x, signed=False):
    x = float(x)
    sign = "-" if x < -0.004 else ("+" if signed and x > 0.004 else "")
    s = "{:,.2f}".format(abs(x))
    return sign + "$" + (s[:-3] if s.endswith(".00") else s)


def pct(x):
    return "n/a" if x is None else ("%+.1f%%" % x)


def num(s, default=0.0):
    try:
        if s is None or str(s).strip() == "":
            return default
        return float(str(s).replace("$", "").replace(",", ""))
    except ValueError:
        return default


def qty_text(x):
    x = float(x)
    return str(int(x)) if x == int(x) else ("%.2f" % x).rstrip("0").rstrip(".")


def parse_date(s, what="date"):
    for form in ("%Y-%m-%d", "%m/%d/%Y"):       # Excel saves a CSV's dates as 12/24/2026
        try:
            return datetime.datetime.strptime(str(s)[:10], form).date()
        except ValueError:
            pass
    raise CollectError("%s must be YYYY-MM-DD, got %r" % (what, s))


def today_of(s):
    return parse_date(s, "--today") if s else datetime.date.today()


def read_csv(path):
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8-sig") as fh:
        rows = [dict(r) for r in csv.DictReader(fh)]
    if rows and "item_id" not in rows[0]:        # read as it is, the next save would wipe every row
        raise CollectError("%s: the first line must hold the column names (item_id, ...); undo your last edit" % path)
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


BUDGET_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "card-budget", "budget.py")

def load_budget(path=BUDGET_PATH):
    """card-budget's budget.py (for data_lock), or None when it is not next to this skill."""
    path = os.path.abspath(path)
    if not os.path.exists(path):
        return None
    spec = importlib.util.spec_from_file_location("card_budget", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------- add ----------

def card_fields(info):
    """name, set name, rarity and (when there is only one) variant from a TCGdex card.

    The variant is named the way TCGplayer prices it (holofoil, normal, reverse-holofoil), the
    same names card-price writes to prices.csv; TCGdex's own variant type when there is no price."""
    variants = []
    for v in info.get("variants_detailed") or []:
        tp = ((v.get("pricing") or {}).get("tcgplayer") or {})
        for k, val in tp.items():
            if isinstance(val, dict) and k not in variants:
                variants.append(k)
    if not variants:
        variants = [v.get("type") for v in info.get("variants_detailed") or [] if v.get("type")]
    if not variants:
        variants = [k for k, v in (info.get("variants") or {}).items() if v is True]
    return {"name": info.get("name", ""), "set": (info.get("set") or {}).get("name", ""),
            "rarity": info.get("rarity", ""), "variant": variants[0] if len(variants) == 1 else "",
            "variants": variants}


def new_row(item_id, qty, cost, today, name="", kind="", set_name="", variant="", grade="", bought_on="",
            store="", status="held", note=""):
    """Pure: one validated collection row."""
    item_id = item_id.strip()
    if item_id.startswith("sealed/"):
        if not SEALED_RX.match(item_id):
            raise CollectError("sealed ids look like sealed/delta-reign-etb (lowercase, digits, hyphens)")
        kind = kind or "sealed"
    elif CARD_ID_RX.match(item_id):
        kind = kind or "card"
    else:
        raise CollectError("%r is not a TCGdex card id (sv08.5-161) or sealed/<slug>" % item_id)
    if kind not in ("card", "sealed"):
        raise CollectError("kind must be card or sealed")
    if float(qty) <= 0:
        raise CollectError("qty must be above 0")
    if float(cost) < 0:
        raise CollectError("cost can't be negative")
    if status not in STATUSES[:3]:
        raise CollectError("status must be incoming, held or listed (sales go through card-resale: resale.py sold)")
    if not name:
        raise CollectError("no name for %s: pass --name (or let it look the card up on TCGdex)" % item_id)
    bought = parse_date(bought_on, "--bought-on").isoformat() if bought_on else today.isoformat()
    return {"item_id": item_id, "name": name, "kind": kind, "set": set_name,
            "variant": PRINTINGS.get(variant.strip().lower(), variant.strip()),
            "qty": qty_text(qty), "cost_each": "%.2f" % float(cost), "bought_on": bought, "store": store,
            "grade": grade, "status": status, "sold_on": "", "sold_price": "", "note": note}


# ---------- prices ----------

def read_prices(path):
    rows = []
    for r in read_csv(path):
        p = num(r.get("price_usd"), None)
        if p is None or p <= 0:
            continue
        try:
            d = parse_date(r.get("date"))
        except CollectError:
            continue
        rows.append({"date": d, "item_id": r.get("item_id", ""), "variant": (r.get("variant") or "").strip(),
                     "source": r.get("source", ""), "price": p})
    return rows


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


def latest_price(prices, item_id, grade="", variant="", note=""):
    """(price, date, source, raw_for_graded) or None: the newest USD price for this item."""
    rows, raw = printing_rows([r for r in prices if r["item_id"] == item_id], grade, variant, note)
    if not rows:
        return None
    last = max(r["date"] for r in rows)
    day = [r for r in rows if r["date"] == last]
    day.sort(key=lambda r: (SOURCE_PREF.index(r["source"]) if r["source"] in SOURCE_PREF else len(SOURCE_PREF),
                            r["source"]))
    src = day[0]["source"]
    # several rows that day for this source and variant: their average, as prices.series() does
    same = [r["price"] for r in day if r["source"] == src and r["variant"].lower() == day[0]["variant"].lower()]
    return sum(same) / len(same), last, src, raw


def valuation(collection, prices, today):
    """Pure: every row not sold, with its price, value and gain; totals; unpriced; realized."""
    rows, unpriced, sold, by_item = [], [], [], {}
    for p in prices:
        by_item.setdefault(p["item_id"], []).append(p)
    for r in collection:
        status = r.get("status") or "held"
        qty, cost = num(r.get("qty"), 1), num(r.get("cost_each"))
        if status == "sold":
            sp = num(r.get("sold_price"), None)
            sold.append({"item_id": r.get("item_id"), "name": r.get("name", ""), "qty": qty, "cost_each": cost,
                         "sold_price": sp, "sold_on": r.get("sold_on", ""),
                         "gain": round((sp - cost) * qty, 2) if sp is not None else None})
            continue
        iid = r.get("item_id", "")
        lp = latest_price(by_item.get(iid, []), iid, r.get("grade", ""), r.get("variant", ""), r.get("note", ""))
        base = {"item_id": r.get("item_id"), "name": r.get("name", ""), "kind": r.get("kind", ""),
                "set": r.get("set", ""), "variant": r.get("variant", ""), "grade": r.get("grade", ""),
                "status": status, "qty": qty, "cost_each": cost, "cost": round(cost * qty, 2),
                "bought_on": r.get("bought_on", "")}
        if not lp:
            unpriced.append(base)
            continue
        price, day, src, raw = lp
        value = price * qty
        base.update({"price": price, "price_date": day.isoformat(), "source": src, "value": round(value, 2),
                     "gain": round(value - cost * qty, 2),
                     "gain_pct": round((price - cost) / cost * 100, 2) if cost else None,
                     "condition_pct": condition_pct(src, r.get("grade"), r.get("note")),
                     "raw_for_graded": raw, "stale_days": (today - day).days if (today - day).days > STALE_DAYS else 0})
        rows.append(base)
    cost_p = round(sum(x["cost"] for x in rows), 2)
    val = round(sum(x["value"] for x in rows), 2)
    realized = [x["gain"] for x in sold if x["gain"] is not None]
    return {"rows": rows, "unpriced": unpriced, "sold": sold,
            "totals": {"items": len(rows), "cost": cost_p, "value": val, "gain": round(val - cost_p, 2),
                       "gain_pct": round((val - cost_p) / cost_p * 100, 2) if cost_p else None,
                       "unpriced_cost": round(sum(x["cost"] for x in unpriced), 2),
                       "realized": round(sum(realized), 2), "sold_rows": len(sold)}}


def value_table(rows):
    lines = ["%-24s %-30s %4s %10s %10s  %-28s %11s %22s" % ("item", "name", "qty", "cost each", "price",
                                                               "(date, source)", "value", "gain")]
    for x in rows:
        name = x["name"] + ((" " + x["grade"]) if x["grade"] else "")
        lines.append("%-24s %-30s %4s %10s %10s  %-28s %11s %22s"
                     % (x["item_id"][:24], name[:30], qty_text(x["qty"]), money(x["cost_each"]), money(x["price"]),
                        "%s %s" % (x["price_date"], x["source"]), money(x["value"]),
                        "%s (%s)" % (money(x["gain"], True), pct(x["gain_pct"]))))
    return lines


def value_report(v, today):
    lines = ["Collection value, %s (latest price per item from cards/prices.csv)" % today.isoformat(), ""]
    if v["rows"]:
        lines += value_table(v["rows"])
    else:
        lines.append("No priced items yet.")
    t = v["totals"]
    lines.append("")
    if t["items"]:
        lines.append("Priced: %d row%s, cost %s, value %s, gain %s (%s)"
                     % (t["items"], "" if t["items"] == 1 else "s", money(t["cost"]), money(t["value"]),
                        money(t["gain"], True), pct(t["gain_pct"])))
    if v["unpriced"]:
        lines.append("Unpriced (no price in cards/prices.csv, not counted above; cost %s):" % money(t["unpriced_cost"]))
        for x in v["unpriced"]:
            lines.append("  %s %s, %s x %s" % (x["item_id"], x["name"], qty_text(x["qty"]), money(x["cost_each"])))
        lines.append("  Price them with /card-price (sealed: its add command, from sold listings).")
    for x in v["rows"]:
        if x["raw_for_graded"]:
            lines.append("Note: %s is graded %s but only has ungraded prices." % (x["item_id"], x["grade"]))
        if x["condition_pct"] < 100:
            lines.append("Note: %s is priced at %d%% of near mint for its condition." % (x["item_id"], x["condition_pct"]))
        if x["stale_days"]:
            lines.append("Note: %s's latest price is %d days old." % (x["item_id"], x["stale_days"]))
    if v["sold"]:
        lines.append("Sold so far: %d row%s, realized %s before fees and postage."
                     % (t["sold_rows"], "" if t["sold_rows"] == 1 else "s", money(t["realized"], True)))
    lines.append("Market prices are what copies trade for, not what you would get: fees and postage come off "
                 "(resale.py fees). Not financial advice.")
    return "\n".join(lines)


# ---------- set completion ----------

def set_progress(info, collection):
    """Pure: owned vs the set's card list (TCGdex /sets/{id})."""
    sid = info.get("id", "")
    cards = info.get("cards") or []
    owned_ids = set(r.get("item_id") for r in collection if (r.get("status") or "held") != "sold")
    official = int(((info.get("cardCount") or {}).get("official")) or 0)
    total = int(((info.get("cardCount") or {}).get("total")) or len(cards))
    owned, missing = [], []
    for c in cards:
        (owned if c.get("id") in owned_ids else missing).append(c)

    def main_set(c):
        lid = str(c.get("localId", ""))
        return lid.isdigit() and official and int(lid) <= official
    return {"id": sid, "name": info.get("name", ""), "release": info.get("releaseDate", ""), "total": total,
            "listed": len(cards), "official": official, "owned": owned, "missing": missing,
            "owned_main": sum(1 for c in owned if main_set(c)),
            "pct": round(100.0 * len(owned) / total, 1) if total else 0.0,
            "extra": sorted(i for i in owned_ids if i and i.startswith(sid + "-")
                            and i not in set(c.get("id") for c in cards))}


def set_report(p, show_all=False):
    lines = ["%s (%s), released %s: you own %d of %d cards (%.1f%%), %d of the %d-card main set."
             % (p["name"], p["id"], p["release"], len(p["owned"]), p["total"], p["pct"], p["owned_main"],
                p["official"])]
    if p["owned"]:
        lines.append("Owned: " + ", ".join("%s %s" % (c.get("localId"), c.get("name")) for c in p["owned"]))
    miss = p["missing"] if show_all else p["missing"][:20]
    if p["missing"]:
        lines.append("Missing: %d card%s%s:" % (len(p["missing"]), "" if len(p["missing"]) == 1 else "s",
                                                "" if show_all or len(p["missing"]) <= 20 else ", first 20 (--missing for all)"))
        lines.append("  " + ", ".join("%s %s" % (c.get("localId"), c.get("name")) for c in miss))
    if p["extra"]:
        lines.append("In your binder but not in TCGdex's list: " + ", ".join(p["extra"]))
    return "\n".join(lines)


# ---------- CLI ----------

def main(argv=None):
    ap = argparse.ArgumentParser(description="Keep your binder and its value (card-collect).")
    ap.add_argument("--dir", default="cards", help="data folder (default cards)")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--today", help="YYYY-MM-DD (default: today)")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("add", help="add a card or sealed product")
    p.add_argument("item_id")
    p.add_argument("--qty", type=float, default=1)
    p.add_argument("--cost", type=float, required=True, help="what you paid each, USD, incl. tax and shipping")
    p.add_argument("--name", default="")
    p.add_argument("--kind", choices=["card", "sealed"])
    p.add_argument("--set", dest="set_name", default="")
    p.add_argument("--variant", default="", help="holofoil, normal, reverse-holofoil ... (as card-price names it)")
    p.add_argument("--grade", default="", help='e.g. "PSA 10"; empty for raw')
    p.add_argument("--bought-on", default="")
    p.add_argument("--store", default="")
    p.add_argument("--status", default="held", choices=["incoming", "held", "listed"])
    p.add_argument("--note", default="")
    p.add_argument("--offline", action="store_true", help="no TCGdex lookup")
    p = sub.add_parser("list", help="every row in the binder")
    p.add_argument("--status", choices=STATUSES)
    sub.add_parser("value", help="value, gain and loss per item and in total")
    p = sub.add_parser("top", help="the most valuable items")
    p.add_argument("n", nargs="?", type=int, default=10)
    p.add_argument("--by", choices=["value", "gain"], default="value")
    p = sub.add_parser("set", help="set completion against TCGdex's card list")
    p.add_argument("set_id")
    p.add_argument("--missing", action="store_true", help="list every missing card")
    p.add_argument("--offline", action="store_true")
    p = sub.add_parser("export", help="the binder with prices, as CSV")
    p.add_argument("--csv", required=True, dest="out")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        today = today_of(a.today)
        path = os.path.join(a.dir, "collection.csv")
        if a.cmd == "add":
            name, set_name, variant, rarity = a.name, a.set_name, a.variant, ""
            is_card = not a.item_id.startswith("sealed/") and a.kind != "sealed"
            if is_card and not a.offline and not (name and set_name and variant):
                f = card_fields(card_info(a.dir, a.item_id))
                name, set_name = name or f["name"], set_name or f["set"]
                variant, rarity = variant or f["variant"], f["rarity"]
                if not variant and len(f["variants"]) > 1:
                    print("Note: TCGdex lists %s variants (%s): pass --variant to say which you have."
                          % (len(f["variants"]), ", ".join(f["variants"])), file=sys.stderr)
            row = new_row(a.item_id, a.qty, a.cost, today, name, a.kind or "", set_name, variant, a.grade,
                          a.bought_on, a.store, a.status, a.note)
            budget = load_budget()
            # one run at a time on the data folder: read -> write
            with (budget.data_lock(a.dir) if budget else contextlib.nullcontext()):
                rows = read_csv(path)
                rows.append(row)
                write_csv(path, rows, FIELDS)
            if a.json:
                print(json.dumps(row, indent=2, ensure_ascii=False))
            else:
                about = ", ".join(x for x in (row["set"], row["item_id"], rarity, row["variant"], row["grade"]) if x)
                print("Added %s x %s (%s) at %s each, %s, bought %s."
                      % (row["qty"], row["name"], about, money(row["cost_each"]), row["status"], row["bought_on"]))
                print("Track its price with /card-price; value the binder with binder.py value.")
            return 0
        rows = read_csv(path)
        if a.cmd == "list":
            shown = [r for r in rows if not a.status or (r.get("status") or "held") == a.status]
            if a.json:
                print(json.dumps(shown, indent=2, ensure_ascii=False))
            elif not shown:
                print("Nothing in %s%s yet." % (path, (" with status " + a.status) if a.status else ""))
            else:
                print("%-24s %-30s %4s %10s %-8s %-10s %s" % ("item", "name", "qty", "cost each", "grade",
                                                             "bought", "status"))
                for r in shown:
                    print("%-24s %-30s %4s %10s %-8s %-10s %s"
                          % (r["item_id"][:24], r["name"][:30], r["qty"], money(num(r["cost_each"])),
                             r.get("grade", "") or "raw" if r.get("kind") == "card" else r.get("grade", "") or "-",
                             r.get("bought_on", ""), r.get("status", "")))
                print("%d row%s." % (len(shown), "" if len(shown) == 1 else "s"))
            return 0
        prices = read_prices(os.path.join(a.dir, "prices.csv"))
        if a.cmd == "value":
            v = valuation(rows, prices, today)
            print(json.dumps(v, indent=2, ensure_ascii=False) if a.json else value_report(v, today))
            return 0
        if a.cmd == "top":
            v = valuation(rows, prices, today)
            key = "value" if a.by == "value" else "gain"
            top = sorted(v["rows"], key=lambda x: (-x[key], x["item_id"]))[:max(a.n, 1)]
            if a.json:
                print(json.dumps(top, indent=2, ensure_ascii=False))
            else:
                print("Top %d by %s, %s:" % (len(top), a.by, today.isoformat()))
                print("\n".join(value_table(top)))
                if v["unpriced"]:
                    print("(%d unpriced row%s not ranked)" % (len(v["unpriced"]), "" if len(v["unpriced"]) == 1 else "s"))
            return 0
        if a.cmd == "set":
            p = set_progress(set_info(a.dir, a.set_id, a.offline), rows)
            if a.json:
                out = dict(p)
                out["owned"] = [c.get("id") for c in p["owned"]]
                out["missing"] = [c.get("id") for c in p["missing"]]
                print(json.dumps(out, indent=2, ensure_ascii=False))
            else:
                print(set_report(p, a.missing))
            return 0
        if a.cmd == "export":
            v = valuation(rows, prices, today)
            out = []
            for x in v["rows"] + v["unpriced"]:
                out.append({"item_id": x["item_id"], "name": x["name"], "kind": x["kind"], "set": x["set"],
                            "variant": x["variant"], "grade": x["grade"], "qty": qty_text(x["qty"]),
                            "cost_each": "%.2f" % x["cost_each"], "bought_on": x["bought_on"], "status": x["status"],
                            "price": "%.2f" % x["price"] if "price" in x else "",
                            "price_date": x.get("price_date", ""), "price_source": x.get("source", ""),
                            "value": "%.2f" % x["value"] if "value" in x else "",
                            "gain": "%.2f" % x["gain"] if "gain" in x else "",
                            "gain_pct": "" if x.get("gain_pct") is None else "%.2f" % x["gain_pct"]})
            fields = ["item_id", "name", "kind", "set", "variant", "grade", "qty", "cost_each", "bought_on", "status",
                      "price", "price_date", "price_source", "value", "gain", "gain_pct"]
            write_csv(a.out, out, fields)
            print("Wrote %d row%s to %s (sold rows left out)." % (len(out), "" if len(out) == 1 else "s", a.out))
            return 0
    except (CollectError, ValueError, OSError) as e:  # ValueError: card-budget's BudgetError; OSError: a file in use
        print("binder.py: %s" % e, file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    sys.exit(main())
