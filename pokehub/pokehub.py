#!/usr/bin/env python3
"""PokeHub: one page for the whole card-skill pack, and an app that opens it.

    python3 pokehub.py build [--dir cards] [--out PATH]   # write pokehub.html (no network)
    python3 pokehub.py build --phone [--dir cards]        # write pokehub-phone/ for a private Claude page
    python3 pokehub.py open [--dir cards]                 # build, then open it in its own window
    python3 pokehub.py install [--dir cards] [--dry-run]  # add a "PokeHub" app to your computer
    python3 pokehub.py uninstall [--dry-run]              # take that app away again

Read only: it reads cards/ with the pack's own code (card-collect, card-resale, card-budget) and
writes one HTML file next to the data folder. It never buys, lists or sells, and never changes a
card file. The page loads card pictures from TCGdex when you open it. The one network call is
build --phone: a Claude page can't load outside pictures, so it fetches the pictures it shows from
TCGdex once (cards/cache/pokehub-pic-*.webp) and puts them in the folder beside the page.

Config (cards/config.json, optional): pokehub.sell_signal_floor (default 50): the sell-signal
list starts filtered to items worth at least this much.
"""
import argparse
import copy
import csv
import datetime
import glob
import hmac
import http.server
import hashlib
import importlib.util
import json
import os
import pathlib
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))
PACK = os.path.dirname(HERE)                       # the folder that holds every card-* skill
APP_NAME = "PokeHub"
SELL_FLOOR_DEFAULT = 50.0
HISTORY_DAYS = 180
MOVER_DAYS = 7
MOVER_MIN_PRICE = 5.0
NO_WINDOW = 0x08000000                             # Windows CREATE_NO_WINDOW
PHONE_PICTURES = 240                               # card pictures the phone page carries, most wanted first
                                                   # (a binder of a couple hundred cards gets them all; under 256 files a publish)
BAK_KEEP = 10                                        # dated settings backups kept
PIC_HOST = "https://assets.tcgdex.net/"            # the only place pictures are fetched from
PIC_MAX_BYTES = 300 * 1024
PIC_PAUSE = 0.25                                   # seconds between picture fetches
UA = "card-skill/1.0 (pokehub)"
SEARCH_NOTE = ("PokeHub, a Pokemon card collection dashboard: binder value over time, the most valuable cards "
               "with pictures, price movers, store stock, upcoming drops with scores, sell signals, budget and "
               "buying rules, one tab each. A read-only copy of the PokeHub app for phone and tablet.")


class DashError(Exception):
    pass


class Blocked(DashError):
    """The picture host answered 403 or 429: no more fetching this run."""


def _load(name, rel):
    path = os.path.join(PACK, rel)
    if not os.path.isfile(path):
        raise DashError("missing %s next to pokehub: install the whole PokeHub pack" % rel)
    spec = importlib.util.spec_from_file_location("pokehub_" + name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def read_json(path, default):
    if not os.path.isfile(path):
        return default
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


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


def default_out(data_dir):
    return os.path.join(os.path.dirname(os.path.abspath(data_dir)), "pokehub.html")


# ---------------------------------------------------------------- the data behind the page

def images(data_dir):
    """item_id -> small TCGdex picture, from the card lookups card-collect already cached."""
    out = {}
    for path in glob.glob(os.path.join(data_dir, "cache", "collect-card-*.json")):
        try:
            doc = read_json(path, {})
        except (ValueError, OSError):
            continue
        if isinstance(doc, dict) and doc.get("id") and doc.get("image"):
            out[doc["id"]] = doc["image"] + "/low.webp"
    return out


def binder_section(binder, data_dir, today, pics):
    collection = binder.read_csv(os.path.join(data_dir, "collection.csv"))
    prices = binder.read_prices(os.path.join(data_dir, "prices.csv"))
    by_item = {}
    for p in prices:
        by_item.setdefault(p["item_id"], []).append(p)
    dates = sorted(set(p["date"] for p in prices))
    dates = [d for d in dates if d <= today][-HISTORY_DAYS:]

    rows, unpriced, sold = [], [], []
    history_total = dict((d, 0.0) for d in dates)
    for i, r in enumerate(collection):
        status = r.get("status") or "held"
        qty, cost = binder.num(r.get("qty"), 1), binder.num(r.get("cost_each"))
        iid = r.get("item_id", "")
        base = {"row": i, "item_id": iid, "name": r.get("name", ""), "kind": r.get("kind", "") or "card",
                "set": r.get("set", ""), "variant": r.get("variant", ""), "grade": r.get("grade", ""),
                "status": status, "qty": qty, "cost_each": cost, "cost": round(cost * qty, 2),
                "bought_on": r.get("bought_on", ""), "store": r.get("store", ""), "note": r.get("note", ""),
                "img": pics.get(iid, "")}
        if status == "sold":
            sp = binder.num(r.get("sold_price"), None)
            base.update({"sold_on": r.get("sold_on", ""), "sold_price": sp,
                         "gain": round((sp - cost) * qty, 2) if sp is not None else None})
            sold.append(base)
            continue
        grade, variant = r.get("grade", ""), r.get("variant", "")
        mine, by_day = binder.printing_rows(by_item.get(iid, []), grade, variant, r.get("note", ""))[0], {}
        for p in mine:
            by_day.setdefault(p["date"], []).append(p)
        hist, cur, same_since = [], None, ""
        if dates:           # carry in the price from before the window
            cur = binder.latest_price([p for p in mine if p["date"] < dates[0]], iid, grade, variant)
        early = []          # days before its first price count at that price: adding a card is not a gain
        for d in dates:     # the price this row had each day: the same rule as binder.py value
            if d in by_day:
                was, cur = cur, binder.latest_price(by_day[d], iid, grade, variant)
                if was and was[2] != cur[2]:          # another source from here on: its first price is not a move
                    same_since = d.isoformat()
                hist.append([d.isoformat(), round(cur[0], 2)])
            early.append(d)
            if cur:
                for e in early:
                    history_total[e] += cur[0] * qty
                early = []
        lp = binder.latest_price(mine, iid, grade, variant)
        if not lp:
            unpriced.append(base)
            continue
        price, day, src, raw = lp
        age = (today - day).days
        base.update({"price": price, "price_date": day.isoformat(), "source": src,
                     "value": round(price * qty, 2), "gain": round((price - cost) * qty, 2),
                     "gain_pct": round((price - cost) / cost * 100, 2) if cost else None,
                     "condition_pct": binder.condition_pct(src, grade, r.get("note")),
                     "raw_for_graded": raw, "stale_days": age if age > binder.STALE_DAYS else 0, "hist": hist,
                     "same_since": same_since})
        rows.append(base)

    cost_p = round(sum(x["cost"] for x in rows), 2)
    val = round(sum(x["value"] for x in rows), 2)
    check = binder.valuation(collection, prices, today)["totals"]
    if abs(check["value"] - val) > 0.01 or abs(check["cost"] - cost_p) > 0.01:
        raise DashError("PokeHub totals (%s / %s) differ from binder.py value (%s / %s): not writing a wrong page"
                        % (val, cost_p, check["value"], check["cost"]))
    realized = [x["gain"] for x in sold if x.get("gain") is not None]
    stale_by_source = {}
    for x in rows:
        if x["stale_days"]:
            stale_by_source[x["source"]] = stale_by_source.get(x["source"], 0) + 1
    # A pack pull has no cost of its own (the pack's price is not split over its cards), so its whole value
    # would count as gain. The page shows the gain on what was bought, and the pulls' value on its own.
    bought = [x for x in rows if x["cost_each"]]
    pulls = [x for x in rows if not x["cost_each"]]
    b_cost = round(sum(x["cost"] for x in bought), 2)
    b_val = round(sum(x["value"] for x in bought), 2)
    totals = {"rows": len(rows), "units": sum(x["qty"] for x in rows), "cost": cost_p, "value": val,
              "gain": round(val - cost_p, 2), "gain_pct": round((val - cost_p) / cost_p * 100, 2) if cost_p else None,
              "bought_rows": len(bought), "bought_cost": b_cost, "bought_value": b_val,
              "bought_gain": round(b_val - b_cost, 2),
              "bought_gain_pct": round((b_val - b_cost) / b_cost * 100, 2) if b_cost else None,
              "pulls_rows": len(pulls), "pulls_units": sum(x["qty"] for x in pulls),
              "pulls_value": round(sum(x["value"] for x in pulls), 2),
              "unpriced_rows": len(unpriced), "unpriced_cost": round(sum(x["cost"] for x in unpriced), 2),
              "stale_rows": sum(stale_by_source.values()), "stale_by_source": stale_by_source,
              "sold_rows": len(sold), "realized": round(sum(realized), 2),
              "zero_cost_rows": sum(1 for x in rows if not x["cost_each"])}

    sets = {}
    for x in rows:
        s = sets.setdefault(x["set"] or "(no set)", {"value": 0.0, "units": 0})
        s["value"] += x["value"]
        s["units"] += x["qty"]
    ranked = sorted(sets.items(), key=lambda kv: -kv[1]["value"])
    by_set = [{"set": k, "value": round(v["value"], 2), "units": v["units"]} for k, v in ranked[:9]]
    if len(ranked) > 9:
        rest = ranked[9:]
        by_set.append({"set": "Other (%d sets)" % len(rest), "value": round(sum(v["value"] for _, v in rest), 2),
                       "units": sum(v["units"] for _, v in rest), "other": True})
    return {"rows": rows, "unpriced": unpriced, "sold": sold, "totals": totals, "by_set": by_set,
            "value_history": [[d.isoformat(), round(history_total[d], 2)] for d in dates],
            "price_dates": [d.isoformat() for d in dates]}


def movers_section(rows, today):
    dates = sorted(set(p[0] for x in rows for p in x["hist"]))
    if len(dates) < 2:
        return {"since": None, "up": [], "down": [], "days": len(dates)}
    target = (today - datetime.timedelta(days=MOVER_DAYS)).isoformat()
    older = [d for d in dates if d <= target]
    since = older[-1] if older else dates[0]
    seen, out = set(), []
    for x in rows:
        key = (x["item_id"], (x["grade"] or x["variant"]).lower())
        if key in seen or len(x["hist"]) < 2:
            continue
        seen.add(key)
        base = [p for p in x["hist"] if x["same_since"] <= p[0] <= since]
        last = x["hist"][-1]
        if not base or base[-1][0] == last[0] or not base[-1][1] or last[1] < MOVER_MIN_PRICE:
            continue
        b = base[-1]
        out.append({"item_id": x["item_id"], "name": x["name"], "set": x["set"], "printing": x["grade"] or x["variant"],
                    "img": x["img"], "from": b[1], "from_date": b[0], "to": last[1], "to_date": last[0],
                    "change": round(last[1] - b[1], 2), "change_pct": round((last[1] - b[1]) / b[1] * 100, 2)})
    up = sorted([m for m in out if m["change_pct"] > 0], key=lambda m: -m["change_pct"])[:6]
    down = sorted([m for m in out if m["change_pct"] < 0], key=lambda m: m["change_pct"])[:6]
    return {"since": since, "up": up, "down": down, "days": len(dates)}


def resale_section(resale, data_dir, today, cfg, pics, floor):
    s = resale.settings(cfg)
    collection = resale.read_csv(os.path.join(data_dir, "collection.csv"))
    prices = resale.read_prices(os.path.join(data_dir, "prices.csv"))
    fees = resale.load_fees()
    items = []
    for res in resale.check_holdings(collection, prices, s, today):
        item = dict((k, res.get(k)) for k in ("item_id", "name", "qty", "action", "last", "last_date", "high",
                                              "high_date", "trigger", "min_high", "floor", "gain_pct", "fall_pct", "points",
                                              "min_points", "over_max_hold", "held_days", "source", "variant", "grade",
                                              "reasons", "warnings", "cost"))
        item["img"] = pics.get(res["item_id"], "")
        # one copy at the latest price, after that marketplace's fees, before postage: what `resale.py fees` prints
        item["net"] = (resale.fee_calc(res["last"], s["marketplace"], table=fees)["net"]
                       if res.get("last") and s["marketplace"] in resale.MARKETS else None)
        items.append(item)
    keep = ("min_gain_pct", "trail_pct", "min_points", "max_hold_days", "marketplace", "worth_it_score", "horizon_days")
    return {"settings": dict((k, s[k]) for k in keep), "report_floor": floor, "items": items}


def _barred(budget, bcfg, drop_id, name, preorder=False):
    """Why your rules never buy this, whatever its price: "blocked", "not allowed" (pre-orders are off) or ""."""
    b = bcfg["budget"] if budget else {}
    if budget and budget._blocked_hit({"item_id": "sealed/%s" % drop_id, "name": name}, b.get("blocked")):
        return "blocked"
    return "not allowed" if preorder and not b.get("allow_preorders", True) else ""


def stock_section(data_dir, budget=None, bcfg=None):
    stock = read_json(os.path.join(data_dir, "stock.json"), {}) or {}
    watch = read_json(os.path.join(data_dir, "watch.json"), {}) or {}
    drops = dict((d.get("id"), d) for d in (read_json(os.path.join(data_dir, "drops.json"), {}) or {}).get("drops", []))
    seen, items = set(), []
    for r in stock.get("results", []):
        seen.add(r.get("url"))
        items.append({"store": r.get("store", ""), "name": r.get("name", ""), "drop_id": r.get("drop_id", ""),
                      "status": r.get("status", "unknown"), "price": r.get("price"),
                      "url": r.get("url", ""), "checked_at": r.get("checked_at", ""), "via": r.get("via", ""),
                      "note": r.get("note", "")})
    for w in watch.get("items", []):      # watched but never checked yet
        if w.get("url") not in seen:
            items.append({"store": w.get("store", ""), "name": w.get("name", ""), "drop_id": w.get("drop_id", ""),
                          "status": "not_checked", "price": None,
                          "url": w.get("url", ""), "checked_at": "", "via": "", "note": ""})
    for it in items:                      # your price rule for its type decides (a page has no max of its own)
        d = drops.get(it["drop_id"]) or {}
        it["ptype"] = budget.product_type({"product": d.get("product"), "name": it["name"]}) if budget else "other"
        it["type_max"] = budget.price_rule(bcfg, it["ptype"])[0] if budget else None
        it["barred"] = _barred(budget, bcfg, it["drop_id"], "%s %s" % (it["name"], d.get("name", "")),
                               it["status"] == "preorder")
    return {"checked": stock.get("checked", ""), "items": items}


def drops_section(data_dir, today, budget=None, bcfg=None):
    doc = read_json(os.path.join(data_dir, "drops.json"), {}) or {}
    out = []
    for d in doc.get("drops", []):
        try:
            days = (datetime.date(*[int(x) for x in str(d.get("release", ""))[:10].split("-")]) - today).days
        except (TypeError, ValueError):
            days = None
        out.append({"id": d.get("id"), "name": d.get("name", ""), "product": d.get("product", ""),
                    "release": d.get("release", ""), "days": days, "score": d.get("score"),
                    "worth_it": bool(d.get("worth_it")), "confirmed": bool(d.get("confirmed")),
                    "msrp": d.get("msrp"), "source": d.get("source", ""), "why": d.get("why") or []})
        x = out[-1]
        x["ptype"] = budget.product_type({"product": d.get("product"), "item_id": "sealed/%s" % d.get("id", ""),
                                          "name": x["name"]}) if budget else "other"
        x["type_max"] = budget.price_rule(bcfg, x["ptype"])[0] if budget else None
        x["barred"] = _barred(budget, bcfg, d.get("id", ""), x["name"])
        try:
            msrp = float(x["msrp"])
        except (TypeError, ValueError):                   # "TBA" and the like: price unknown
            msrp = None
        x["over_max"] = bool(x["type_max"] is not None and msrp is not None and msrp > x["type_max"] + 0.005)
    out.sort(key=lambda d: (d["days"] is None or d["days"] < 0, str(d["release"] or "")))
    return {"updated": doc.get("updated", ""), "drops": out}


def orders_section(data_dir):
    doc = read_json(os.path.join(data_dir, "orders.json"), {}) or {}
    orders = doc if isinstance(doc, list) else doc.get("orders", [])
    keep = ("id", "name", "store", "qty", "price_each", "release", "status", "from")
    return [dict((k, o.get(k)) for k in keep) for o in orders if isinstance(o, dict)]


def listings_section(data_dir):
    out = []
    for path in sorted(glob.glob(os.path.join(data_dir, "listings", "*.json"))):
        try:
            doc = read_json(path, {})
        except (ValueError, OSError):
            continue
        out.append({"item_id": doc.get("item_id", ""), "title": doc.get("title", ""), "price": doc.get("price"),
                    "marketplace": doc.get("marketplace", ""), "status": doc.get("status", "")})
    return out


def collect(data_dir, today, now=None):
    """Everything the page shows, as one JSON-ready dict. Pure apart from reading data_dir."""
    if not os.path.isfile(os.path.join(data_dir, "collection.csv")):
        raise DashError("no %s yet: add cards with /card-collect first"
                        % os.path.join(data_dir, "collection.csv"))
    binder = _load("binder", os.path.join("card-collect", "binder.py"))
    resale = _load("resale", os.path.join("card-resale", "resale.py"))
    budget = _load("budget", os.path.join("card-budget", "budget.py"))
    cfg = read_json(os.path.join(data_dir, "config.json"), {}) or {}
    floor = float(((cfg.get("pokehub") or {}).get("sell_signal_floor", SELL_FLOOR_DEFAULT)) or 0)
    pics = images(data_dir)
    b = binder_section(binder, data_dir, today, pics)
    bcfg = budget.load_config(data_dir)
    ledger = budget.read_ledger(os.path.join(data_dir, "ledger.csv"))
    bud = budget.summary(bcfg, ledger, today)
    # a sale with no buy in the ledger: the collection knows what that card cost
    bought, cost = set(budget._key(r) for r in ledger if r.get("type") == "buy"), {}
    left = {}                                        # copies the ledger sold; one sold before it was kept has no sale there
    for r in ledger:
        if r.get("type") == "sell":
            left[budget._key(r)] = left.get(budget._key(r), 0.0) + float(r.get("qty") or 1)
    for x in sorted(b["sold"], key=lambda x: str(x["sold_on"]), reverse=True):
        k = budget._key(x)
        n = min(x["qty"], left.get(k, 0.0))
        left[k] = left.get(k, 0.0) - n
        cost[k] = cost.get(k, 0.0) + x["cost_each"] * n
    loose = dict((budget._key(r), str(r.get("name") or r.get("item_id"))) for r in ledger
                 if r.get("type") == "sell" and budget._key(r) not in bought)
    bud["profit_on_sold"] = round(bud["profit_on_sold"] - sum(cost.get(k, 0.0) for k in loose), 2)
    bud["no_cost"] = sorted(name for k, name in loose.items() if k not in cost)     # counts as $0; the page says so
    bud["rules"] = dict((k, bcfg["budget"].get(k)) for k in ("monthly_limit", "per_item_max", "max_qty_per_product",
                                                             "reserve", "sales_tax_pct", "allow_preorders", "blocked"))
    bud["rules"]["max_price_by_type"] = dict((t, budget.price_rule(bcfg, t)[0]) for t in budget.PRICE_TYPES)
    bud["recent"] = sorted(ledger, key=lambda r: str(r.get("date", "")), reverse=True)[:8]
    now = now or datetime.datetime.now().astimezone()
    return {"built_at": now.isoformat(timespec="seconds"), "today": today.isoformat(),
            "binder": b, "movers": movers_section(b["rows"], today),
            "resale": resale_section(resale, data_dir, today, cfg, pics, floor), "stock": stock_section(data_dir, budget, bcfg),
            "drops": drops_section(data_dir, today, budget, bcfg), "budget": bud, "orders": orders_section(data_dir),
            "listings": listings_section(data_dir), "settings": settings_current(data_dir)}


def render(data, edit=None, phone=False):
    """The page. `edit` ({"token": ...}) only in the copy the helper serves, never in the file."""
    data = dict(data, edit=edit)
    with open(os.path.join(HERE, "template.html"), encoding="utf-8") as fh:
        page = fh.read()
    blob = json.dumps(data, ensure_ascii=False, separators=(",", ":"), default=str)
    blob = blob.replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    marker = "/*__DATA__*/null"
    if page.count(marker) != 1:
        raise DashError("template.html must hold the data marker exactly once")
    if phone:
        title = "<title>PokeHub</title>"
        if page.count(title) != 1:
            raise DashError("template.html must hold %s exactly once" % title)
        page = page.replace(title, title + '\n<meta name="claude:search" content="%s">' % SEARCH_NOTE, 1)
    return page.replace(marker, blob, 1)


def build(data_dir, out=None, today=None):
    today = today or datetime.date.today()
    data = collect(data_dir, today)
    out = out or default_out(data_dir)
    page = render(data)
    tmp = "%s.%d.tmp" % (out, os.getpid())        # the app and a scheduled run may build at the same time
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(page)
    replace_file(tmp, out)
    return out, data


# ---------------------------------------------------------------- the phone copy (build --phone)
#
# A folder for a private Claude page you open on iPhone and iPad: index.html (the same page, read
# only, Settings at #rules because claude.ai keeps #settings) and pics/, the card pictures it shows.
# A Claude page loads no outside pictures, so they travel with it. Claude publishes the folder to
# your own account when you ask; this code only writes it.

def default_phone_out(data_dir):
    return os.path.join(os.path.dirname(os.path.abspath(data_dir)), "pokehub-phone")


def http_get(url):
    """GET a card picture and return the body. The only network call in this tool."""
    time.sleep(PIC_PAUSE)
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "image/webp"})
    host = url.split("/")[2]
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            if not resp.geturl().startswith(PIC_HOST):    # redirected off the picture host: don't keep it
                raise DashError("%s redirected off %s" % (url, PIC_HOST))
            return resp.read(PIC_MAX_BYTES + 1)
    except urllib.error.HTTPError as e:
        if e.code in (403, 429):
            raise Blocked("%s answered HTTP %d: no more pictures this run (no retries)" % (host, e.code))
        raise DashError("HTTP %d for %s" % (e.code, url))
    except (urllib.error.URLError, OSError) as e:
        raise DashError("could not reach %s: %s" % (host, getattr(e, "reason", e)))


def _is_webp(body):
    return isinstance(body, bytes) and len(body) <= PIC_MAX_BYTES and body[:4] == b"RIFF" and body[8:12] == b"WEBP"


def _pic_key(url):
    return hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]


def _write_bytes(path, body):
    tmp = "%s.%d.tmp" % (path, os.getpid())
    with open(tmp, "wb") as fh:
        fh.write(body)
    replace_file(tmp, path)


def phone_picks(data, limit):
    """The pictures the phone page carries: the 12 most valuable, the movers, the sell signals, then by value."""
    by_value = sorted(data["binder"]["rows"], key=lambda r: -(r.get("value") or 0))
    want = [r.get("img") for r in by_value[:12]]
    want += [m.get("img") for m in data["movers"]["up"] + data["movers"]["down"]]
    want += [i.get("img") for i in data["resale"]["items"] if i.get("action") == "SELL"]
    want += [r.get("img") for r in by_value[12:]]
    out = []
    for url in want:
        if len(out) >= limit:
            break
        if url and url.startswith(PIC_HOST) and url not in out:
            out.append(url)
    return out


def phone_pictures(data, data_dir, fetch, limit=None):
    """{url: picture bytes} for phone_picks, from the cache or fetched once; and what happened."""
    cache = os.path.join(data_dir, "cache")
    got, rep = {}, {"fetched": 0, "cached": 0, "failed": 0, "blocked": None}
    for url in phone_picks(data, PHONE_PICTURES if limit is None else limit):
        path = os.path.join(cache, "pokehub-pic-%s.webp" % _pic_key(url))
        body = None
        if os.path.isfile(path):
            with open(path, "rb") as fh:
                body = fh.read()
            if _is_webp(body):
                rep["cached"] += 1
            else:
                body = None
        if body is None:
            if rep["blocked"]:
                rep["failed"] += 1
                continue
            try:
                body = fetch(url)
            except Blocked as e:
                rep["blocked"], rep["failed"] = str(e), rep["failed"] + 1
                continue
            except DashError:
                rep["failed"] += 1
                continue
            if not _is_webp(body):
                rep["failed"] += 1
                continue
            os.makedirs(cache, exist_ok=True)
            _write_bytes(path, body)
            rep["fetched"] += 1
        got[url] = body
    return got, rep


def _swap_pics(node, names):
    """Every "img" in the page's data: its file in pics/, or "" (the page's placeholder)."""
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "img" and isinstance(v, str):
                node[k] = names.get(v, "")
            else:
                _swap_pics(v, names)
    elif isinstance(node, list):
        for v in node:
            _swap_pics(v, names)


def build_phone(data_dir, out=None, today=None, fetch=None, limit=None):
    """Write the phone folder. -> ({"folder", "files", "pictures"}, the page's data)"""
    today = today or datetime.date.today()
    data = collect(data_dir, today)
    out = os.path.abspath(out or default_phone_out(data_dir))
    got, rep = phone_pictures(data, data_dir, fetch or http_get, limit)
    names = dict((url, "pics/%s.webp" % _pic_key(url)) for url in got)
    data = copy.deepcopy(data)
    _swap_pics(data, names)
    data["phone"] = True
    page = render(data, phone=True)
    pics = os.path.join(out, "pics")
    os.makedirs(pics, exist_ok=True)
    keep = set()
    for url, body in got.items():
        name = names[url].split("/", 1)[1]
        keep.add(name)
        _write_bytes(os.path.join(pics, name), body)
    for f in os.listdir(pics):
        if f.endswith(".webp") and f not in keep:
            os.remove(os.path.join(pics, f))
    _write_bytes(os.path.join(out, "index.html"), page.encode("utf-8"))
    return {"folder": out, "files": ["index.html"] + sorted("pics/" + n for n in keep), "pictures": rep}, data


# ---------------------------------------------------------------- settings (the Settings tab)
#
# settings_current(data_dir) -> {"config": {path: value}, "set": [...], "base": hash}
# settings_validate(changes) -> (clean, errors)
# settings_save(data_dir, changes, base) -> settings_current() after the save
# changes = {"config": {"budget.max_price_by_type.etb": 55, ...}}
# A save checks every value, refuses it when config.json changed since `base` (a hash of the file
# as the page read it), merges only the changed values (other keys are kept), copies the old file
# to config.json.bak and replaces it in one step. Nothing else is written: store pages have no max
# of their own (your price rule for each type decides), so Settings never writes watch.json.

# card-budget's PRICE_TYPES, in the same order (a test keeps them equal)
SETTINGS_TYPES = ("booster-box", "etb", "bundle", "ultra-premium-collection", "super-premium-collection",
                  "poster-collection", "tech-sticker-collection", "tin", "mini-tin", "blister")

# (path in config.json, kind, extra). Kinds: price (> 0), money (>= 0), pct (0-100), pct+ (> 0, <= 100),
# gain (0-1000), count (whole, >= 1), count0 (whole, >= 0), score (whole, 0-100), bool, choice, list.
SETTINGS_FIELDS = [("budget.max_price_by_type." + t, "price", None) for t in SETTINGS_TYPES] + [
    ("budget.per_item_max", "price", None),
    ("budget.monthly_limit", "money", None),
    ("budget.reserve", "money", None),
    ("budget.max_qty_per_product", "count", None),
    ("budget.sales_tax_pct", "pct", None),
    ("budget.allow_preorders", "bool", None),
    ("budget.blocked", "list", None),
    ("resale.min_gain_pct", "gain", None),
    ("resale.trail_pct", "pct+", None),
    ("resale.min_points", "count", None),
    ("resale.max_hold_days", "count", None),
    ("resale.marketplace", "choice", ("ebay", "tcgplayer")),
    ("pokehub.sell_signal_floor", "money", None),
    ("scout.worth_it_score", "score", None),
    ("scout.horizon_days", "count", None),
    ("stores.check_every_minutes", "count", None),
    ("stores.min_minutes_between_checks", "count", None),
    ("snipe.arrive_minutes_early", "count0", None),
    ("snipe.refresh_seconds", "count", None),
    ("ship.handling_days", "count0", None),
    ("grade.grader", "choice", ("PSA", "CGC")),
]
SETTINGS_KIND = dict((f[0], (f[1], f[2])) for f in SETTINGS_FIELDS)


class SettingsConflict(Exception):
    pass


class SettingsInvalid(Exception):
    def __init__(self, errors):
        Exception.__init__(self, "some settings are not valid")
        self.errors = errors


def _s_budget():
    return _load("budget", os.path.join("card-budget", "budget.py"))


def _s_raw(path):
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except FileNotFoundError:
        return b""


def _s_path(data_dir):
    return os.path.join(data_dir, "config.json")


def settings_base(data_dir):
    return hashlib.sha256(_s_raw(_s_path(data_dir))).hexdigest()


def _s_get(doc, path):
    cur = doc
    for k in path.split("."):
        if not isinstance(cur, dict) or k not in cur:
            return None, False
        cur = cur[k]
    return cur, True


def _s_set(doc, path, value):
    keys = path.split(".")
    cur = doc
    for k in keys[:-1]:
        if not isinstance(cur.get(k), dict):
            cur[k] = {}
        cur = cur[k]
    cur[keys[-1]] = value


def _s_json(raw, default):
    if not raw:
        return default
    return json.loads(raw.decode("utf-8-sig"))


def settings_current(data_dir):
    """Every setting's value as the skills see it (the defaults filled in), and the base."""
    budget = _s_budget()
    cpath = _s_path(data_dir)
    user = _s_json(_s_raw(cpath), {})
    cfg = budget.load_config(data_dir)
    vals, given = {}, []
    for path, kind, _ in SETTINGS_FIELDS:
        v, there = _s_get(user, path)
        if there:
            given.append(path)
        if path.startswith("budget.max_price_by_type."):
            v = budget.price_rule(cfg, path.rsplit(".", 1)[1])[0]
        elif path == "pokehub.sell_signal_floor":
            v = v if there else SELL_FLOOR_DEFAULT
        else:
            v = _s_get(cfg, path)[0]
        if isinstance(v, float) and v == int(v) and kind not in ("bool",):
            v = int(v)
        vals[path] = copy.deepcopy(v)
    return {"config": vals, "set": given, "base": settings_base(data_dir)}


def _s_number(v):
    if isinstance(v, bool) or v is None:
        raise ValueError
    if isinstance(v, (int, float)):
        x = float(v)
    else:
        x = float(str(v).replace("$", "").replace(",", "").replace("%", "").strip())
    if x != x or x in (float("inf"), float("-inf")):
        raise ValueError
    return int(x) if x == int(x) else round(x, 2)


def _s_check(kind, extra, v):
    """(clean value, None) or (None, reason)."""
    if kind == "bool":
        return (v, None) if isinstance(v, bool) else (None, "must be on or off")
    if kind == "choice":
        hit = [c for c in extra if str(v).strip().lower() == c.lower()]
        return (hit[0], None) if hit else (None, "must be one of " + ", ".join(extra))
    if kind == "list":
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            return None, "must be a list of names or item ids"
        out = []
        for x in (" ".join(x.split()) for x in v):
            if x and x.lower() not in [o.lower() for o in out]:
                out.append(x[:120])
        return (out, None) if len(out) <= 200 else (None, "at most 200 entries")
    try:
        x = _s_number(v)
    except (TypeError, ValueError):
        return None, "must be a number"
    whole = kind in ("count", "count0", "score")
    if whole and x != int(x):
        return None, "must be a whole number"
    if kind == "price":
        return (x, None) if x > 0 else (None, "must be more than $0")
    if kind == "money":
        return (x, None) if x >= 0 else (None, "can't be negative")
    if kind == "pct":
        return (x, None) if 0 <= x <= 100 else (None, "must be from 0 to 100")
    if kind == "pct+":
        return (x, None) if 0 < x <= 100 else (None, "must be more than 0 and at most 100")
    if kind == "gain":
        return (x, None) if 0 <= x <= 1000 else (None, "must be from 0 to 1000")
    if kind == "count":
        return (int(x), None) if x >= 1 else (None, "must be 1 or more")
    if kind == "count0":
        return (int(x), None) if x >= 0 else (None, "can't be negative")
    if kind == "score":
        return (int(x), None) if 0 <= x <= 100 else (None, "must be from 0 to 100")
    return None, "unknown setting"


def settings_validate(changes):
    """Check every changed value. Returns (clean, errors); errors is {} when all are good."""
    clean, errors = {"config": {}}, {}
    conf = (changes or {}).get("config") or {}
    if not isinstance(conf, dict):
        return clean, {"config": {"_": "the settings_save was not in the expected shape"}}
    if (changes or {}).get("watch"):         # a page from before: store pages have no max of their own now
        errors["watch"] = {"_": "store pages have no max of their own: your price rule for each type decides"}
    for path, v in conf.items():
        if path not in SETTINGS_KIND:
            errors.setdefault("config", {})[path] = "not a setting PokeHub can change"
            continue
        val, why = _s_check(SETTINGS_KIND[path][0], SETTINGS_KIND[path][1], v)
        if why:
            errors.setdefault("config", {})[path] = why
        else:
            clean["config"][path] = val
    return clean, errors


def _s_write(path, doc):
    """Keep the old file as <path>.bak (latest) and <path>.bak-YYYYmmdd-HHMMSS (newest BAK_KEEP), then replace it in one step."""
    folder = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".pokehub-", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(doc, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        if os.path.isfile(path):
            shutil.copy2(path, path + ".bak")
            now = datetime.datetime.now()   # microseconds keep same-second saves in order by name
            shutil.copy2(path, path + ".bak-" + now.strftime("%Y%m%d-%H%M%S-%f"))
            for old in sorted(glob.glob(glob.escape(path) + ".bak-*"))[:-BAK_KEEP]:   # names sort by time
                os.remove(old)
        replace_file(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def settings_save(data_dir, changes, base):
    """Validate, check `base`, merge and write. Raises SettingsConflict or SettingsInvalid."""
    clean, errors = settings_validate(changes)
    cpath = _s_path(data_dir)
    craw = _s_raw(cpath)
    if hashlib.sha256(craw).hexdigest() != base:
        raise SettingsConflict("your settings changed since this page loaded")
    if errors:
        raise SettingsInvalid(errors)
    if clean["config"]:
        try:
            cdoc = _s_json(craw, {})
        except ValueError:
            cdoc = None
        if not isinstance(cdoc, dict):
            raise SettingsInvalid({"config": {"_": "config.json is not a JSON object: fix or restore it from "
                                                    "config.json.bak, then save again"}})
        for path, v in clean["config"].items():
            _s_set(cdoc, path, v)
        _s_write(cpath, cdoc)
    return settings_current(data_dir)


# ---------------------------------------------------------------- the app

def find_browser():
    """[argv prefix] that opens a URL in an app window (no tabs, no address bar), or None."""
    if sys.platform == "win32":
        for b in (r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
                  r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
                  r"%LocalAppData%\Google\Chrome\Application\chrome.exe",
                  r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
                  r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"):
            exe = os.path.expandvars(b)
            if os.path.isfile(exe):
                return [exe]
    elif sys.platform == "darwin":
        for app in ("Google Chrome", "Microsoft Edge", "Chromium", "Brave Browser"):
            if os.path.isdir("/Applications/%s.app" % app):
                return ["open", "-na", app, "--args"]
    else:
        for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge", "brave-browser"):
            exe = shutil.which(name)
            if exe:
                return [exe]
    return None


def open_window(page):
    url = page if page.startswith("http://") else pathlib.Path(os.path.abspath(page)).as_uri()
    argv = find_browser()
    if argv:
        flags = NO_WINDOW if sys.platform == "win32" else 0
        subprocess.Popen(argv + ["--app=" + url, "--window-size=1360,920"], creationflags=flags)
        return argv[0] if argv[0] != "open" else argv[2]
    webbrowser.open(url)                                 # no Chrome-family browser: a normal tab
    return "default browser"


def tell(text):
    """A message the user sees even when the app runs without a console."""
    if sys.platform == "win32" and (sys.stdout is None or "pythonw" in os.path.basename(sys.executable).lower()):
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, text, APP_NAME, 0x30)
            return
        except Exception:
            pass
    sys.stderr.write(text + "\n") if sys.stderr else None


# ---------------------------------------------------------------- the helper (Settings saves)
#
# `serve` runs while the app window is open: a server on 127.0.0.1 only, on a free port, that
# hands out the page with a new random token and saves settings sent back with that token.
# Every request must name 127.0.0.1:PORT as its Host (no DNS-rebinding trick), every POST must
# carry the token and come from no Origin or from the page itself, and a body is at most 64 KB.
# It stops 90 s after the page's last ping (the window closed) and after 12 hours in any case.

SERVE_IDLE = 90.0
SERVE_MAX = 12 * 3600.0
MAX_BODY = 65536


class _Hub(http.server.BaseHTTPRequestHandler):
    server_version = "PokeHub"
    sys_version = ""

    def log_message(self, *args):                         # quiet: pythonw has no console
        pass

    def _send(self, code, body=b"", ctype="application/json; charset=utf-8"):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(body)

    def _here(self):
        return "127.0.0.1:%d" % self.server.server_address[1]

    def _host_ok(self):
        return self.headers.get("Host", "") == self._here()

    def _post_ok(self):
        origin = self.headers.get("Origin")
        token = self.headers.get("X-PokeHub-Token", "")
        return (self._host_ok() and origin in (None, "http://" + self._here())
                and hmac.compare_digest(token.encode("utf-8"), self.server.hub["token"].encode("utf-8")))

    def do_GET(self):
        hub = self.server.hub
        if not self._host_ok():
            return self._send(403, {"error": "forbidden"})
        hub["last"] = time.monotonic()
        if self.path.split("?", 1)[0] not in ("/", "/index.html"):
            return self._send(404, {"error": "not found"})
        try:
            _, data = build(hub["dir"], hub["out"])
            page = render(data, edit={"token": hub["token"]})
        except Exception as e:                            # show why, rather than a blank window
            return self._send(500, ("<!doctype html><meta charset=utf-8><title>PokeHub</title><p>PokeHub couldn't be "
                                    "built: %s</p>" % str(e).replace("<", "&lt;")).encode("utf-8"),
                              "text/html; charset=utf-8")
        self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")

    def do_POST(self):
        hub = self.server.hub
        if not self._post_ok():
            return self._send(403, {"error": "forbidden"})
        hub["last"] = time.monotonic()
        try:
            size = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            size = -1
        if size < 0 or size > MAX_BODY:
            self.close_connection = True
            return self._send(413, {"error": "too big"})
        raw = self.rfile.read(size) if size else b""
        path = self.path.split("?", 1)[0]
        if path == "/api/ping":
            return self._send(204)
        if path != "/api/settings":
            return self._send(404, {"error": "not found"})
        try:
            req = json.loads(raw.decode("utf-8"))
            if not isinstance(req, dict):
                raise ValueError
        except (ValueError, UnicodeDecodeError):
            return self._send(400, {"error": "the save was not valid JSON"})
        with hub["lock"]:
            try:
                cur = settings_save(hub["dir"], {"config": req.get("config") or {}, "watch": req.get("watch") or {}},
                                    str(req.get("base") or ""))
            except SettingsConflict:
                return self._send(409, {"conflict": True, "error": "Your settings changed since this page loaded: "
                                                                    "reload to see them."})
            except SettingsInvalid as e:
                return self._send(400, {"errors": e.errors})
            except Exception as e:                        # answer, rather than drop the connection
                return self._send(500, {"error": "could not save: %s" % e})
            try:
                build(hub["dir"], hub["out"])
            except Exception:                             # saved; the file copy catches up on the next build
                pass
        _log(hub["dir"], "settings saved: %s" % ", ".join(sorted((req.get("config") or {}).keys())))
        self._send(200, {"ok": True, "settings": cur})


def make_server(data_dir, out=None, idle=SERVE_IDLE, max_age=SERVE_MAX):
    """A helper bound to 127.0.0.1 on a free port, not yet serving. Returns (server, token)."""
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Hub)
    httpd.daemon_threads = True
    token = secrets.token_urlsafe(32)
    now = time.monotonic()
    httpd.hub = {"dir": data_dir, "out": out or default_out(data_dir), "token": token, "lock": threading.Lock(),
                 "last": now, "started": now, "idle": idle, "max": max_age}
    return httpd, token


def run_until_idle(httpd, tick=1.0):
    """Serve until the page stops pinging (or the hard stop). Returns "idle" or "max"."""
    t = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": min(0.5, tick)}, daemon=True)
    t.start()
    hub = httpd.hub
    try:
        while True:
            time.sleep(tick)
            now = time.monotonic()
            if now - hub["started"] > hub["max"]:
                return "max"
            if now - hub["last"] > hub["idle"]:
                return "idle"
    finally:
        httpd.shutdown()
        httpd.server_close()


def _log(data_dir, line, keep=200):
    """One line in cards/state/pokehub-app.log, keeping the last `keep` lines."""
    try:
        path = os.path.join(data_dir, "state", "pokehub-app.log")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        old = []
        if os.path.isfile(path):
            with open(path, encoding="utf-8", errors="replace") as fh:
                old = fh.read().splitlines()[-(keep - 1):]
        with open(path, "w", encoding="utf-8") as fh:
            lines = old + ["%s  %s" % (datetime.datetime.now().isoformat(timespec="seconds"), line)]
            fh.write("\n".join(lines) + "\n")
    except OSError:
        pass


def cmd_serve(data_dir, out=None, ready=None):
    httpd, _ = make_server(data_dir, out)
    url = "http://%s:%d/" % httpd.server_address
    where = open_window(url)
    if ready:
        with open(ready, "w", encoding="utf-8") as fh:
            fh.write(url)
    _log(data_dir, "helper on %s, opened with %s" % (url, where))
    _log(data_dir, "helper stopped (%s)" % run_until_idle(httpd))
    return 0


def spawn_serve(data_dir, out=None, wait=8.0):
    """Start `serve` in the background, detached from this process. True once it has opened its window."""
    os.makedirs(os.path.join(data_dir, "state"), exist_ok=True)
    ready = os.path.join(data_dir, "state", "pokehub-ready-%s" % secrets.token_hex(6))
    py = sys.executable
    kw = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "close_fds": True}
    if sys.platform == "win32":
        w = os.path.join(os.path.dirname(py), "pythonw.exe")
        py = w if os.path.isfile(w) else py
        kw["creationflags"] = 0x00000008 | 0x00000200 | NO_WINDOW   # detached, own group, no console
    else:
        kw["start_new_session"] = True
    argv = [py, "-I", "-X", "utf8", os.path.abspath(__file__), "serve", "--dir", os.path.abspath(data_dir),
            "--ready", ready] + (["--out", os.path.abspath(out)] if out else [])
    try:
        subprocess.Popen(argv, **kw)
    except OSError:
        return False
    end = time.monotonic() + wait
    while time.monotonic() < end:
        if os.path.isfile(ready):
            try:
                os.remove(ready)
            except OSError:
                pass
            return True
        time.sleep(0.1)
    return False


def cmd_open(data_dir, out=None):
    out = out or default_out(data_dir)
    try:
        _, data = build(data_dir, out)
        note = "rebuilt: %d priced rows, value %.2f" % (data["binder"]["totals"]["rows"], data["binder"]["totals"]["value"])
        ok = True
    except Exception as e:                               # keep the last page rather than nothing
        note, ok = "%s: %s" % (type(e).__name__, e), False
    if os.path.isfile(out):
        # the helper serves the page so Settings can save; without it, the file opens read-only
        where = "the helper" if ok and spawn_serve(data_dir, out) else open_window(out)
        if not ok:
            tell("Couldn't refresh PokeHub, so this is the last version it built.\n\n" + note[-600:])
    else:
        where = "nothing"
        tell("PokeHub couldn't be built:\n\n" + note[-600:])
    _log(data_dir, "%s  opened with %s" % (note, where))
    return 0 if ok else 1


def shortcut_plan(data_dir):
    """Where the app goes and what it runs, for this platform. Pure."""
    data_dir = os.path.abspath(data_dir)
    me = os.path.abspath(__file__)
    py = sys.executable
    if sys.platform == "win32":
        w = os.path.join(os.path.dirname(py), "pythonw.exe")
        py = w if os.path.isfile(w) else py
        start = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "Microsoft", "Windows",
                             "Start Menu", "Programs")
        return {"kind": "windows-shortcut", "path": os.path.join(start, APP_NAME + ".lnk"), "target": py,
                "args": '-I -X utf8 "%s" open --dir "%s"' % (me, data_dir), "workdir": os.path.dirname(data_dir),
                "icon": os.path.join(HERE, "pokehub.ico")}
    if sys.platform == "darwin":
        return {"kind": "mac-app", "path": os.path.join(os.path.expanduser("~/Applications"), APP_NAME + ".app"),
                "target": py, "args": '-I "%s" open --dir "%s"' % (me, data_dir), "workdir": os.path.dirname(data_dir)}
    return {"kind": "linux-desktop", "path": os.path.join(os.path.expanduser("~/.local/share/applications"),
                                                          "pokehub.desktop"),
            "target": py, "args": '-I "%s" open --dir "%s"' % (me, data_dir), "workdir": os.path.dirname(data_dir),
            "icon": os.path.join(HERE, "pokehub.ico")}


def _ps_quote(s):
    return "'" + s.replace("'", "''") + "'"


def install(plan):
    path = plan["path"]
    if plan["kind"] == "windows-shortcut":
        script = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut(%s);$s.TargetPath=%s;$s.Arguments=%s;"
                  "$s.WorkingDirectory=%s;$s.IconLocation=%s;$s.Description=%s;$s.Save()"
                  % (_ps_quote(path), _ps_quote(plan["target"]), _ps_quote(plan["args"]), _ps_quote(plan["workdir"]),
                     _ps_quote(plan["icon"] + ",0"), _ps_quote("Your card binder, stock, drops, sell signals and budget")))
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                           capture_output=True, text=True, creationflags=NO_WINDOW)
        if r.returncode != 0 or not os.path.isfile(path):
            raise DashError("could not create the shortcut: %s" % (r.stderr or r.stdout).strip()[-300:])
    elif plan["kind"] == "mac-app":
        macos = os.path.join(path, "Contents", "MacOS")
        os.makedirs(macos, exist_ok=True)
        run = os.path.join(macos, "pokehub")
        with open(run, "w", encoding="utf-8") as fh:
            fh.write('#!/bin/sh\ncd "%s" && exec "%s" %s\n' % (plan["workdir"], plan["target"], plan["args"]))
        os.chmod(run, 0o755)
        with open(os.path.join(path, "Contents", "Info.plist"), "w", encoding="utf-8") as fh:
            fh.write('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
                     '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n<plist version="1.0"><dict>'
                     '<key>CFBundleName</key><string>%s</string><key>CFBundleExecutable</key><string>pokehub'
                     '</string><key>CFBundleIdentifier</key><string>io.github.radicalradman10.pokehub</string>'
                     '<key>CFBundlePackageType</key><string>APPL</string></dict></plist>\n' % APP_NAME)
    else:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("[Desktop Entry]\nType=Application\nName=%s\nComment=Your card binder, stock, drops, sell "
                     "signals and budget\nExec=\"%s\" %s\nPath=%s\nIcon=%s\nTerminal=false\nCategories=Office;\n"
                     % (APP_NAME, plan["target"], plan["args"], plan["workdir"], plan.get("icon", "")))
    return path


def uninstall(plan):
    path = plan["path"]
    if not os.path.exists(path):
        return None
    if plan["kind"] == "mac-app":
        shutil.rmtree(path)
    else:
        os.remove(path)
    return path


# ---------------------------------------------------------------- command line

def main(argv=None):
    ap = argparse.ArgumentParser(prog="pokehub.py", description="PokeHub: one page for the card-skill pack, and an app.")
    sub = ap.add_subparsers(dest="cmd")
    for name, help_ in (("build", "write pokehub.html from cards/ (no network)"),
                        ("open", "build, then open the page in its own window"),
                        ("serve", "the helper the app runs so Settings can save (open starts it)"),
                        ("install", "add the PokeHub app to this computer"),
                        ("uninstall", "remove that app")):
        p = sub.add_parser(name, help=help_)
        p.add_argument("--dir", default="cards", help="the data folder (default cards)")
        if name == "serve":
            p.add_argument("--ready", help=argparse.SUPPRESS)
        if name in ("build", "open", "serve"):
            p.add_argument("--out", help="where to write the page (default: pokehub.html next to the data folder)")
        if name == "build":
            p.add_argument("--today", help="YYYY-MM-DD (default: today)")
            p.add_argument("--json", action="store_true", help="print the page's data instead of a summary")
            p.add_argument("--phone", action="store_true",
                           help="write a folder for a private Claude page on iPhone and iPad instead (default "
                                "pokehub-phone/ next to the data folder; fetches card pictures from TCGdex once)")
        if name in ("install", "uninstall"):
            p.add_argument("--dry-run", action="store_true", help="say what would change, change nothing")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 2
    try:
        if a.cmd == "build":
            today = datetime.date(*[int(x) for x in a.today.split("-")]) if a.today else None
            if a.phone:
                man, _ = build_phone(a.dir, a.out, today)
                if a.json:
                    print(json.dumps(man, indent=1, ensure_ascii=False))
                else:
                    p = man["pictures"]
                    print("Wrote %s: index.html and %d card pictures (%d fetched, %d already here, %d without a picture)"
                          % (man["folder"], len(man["files"]) - 1, p["fetched"], p["cached"], p["failed"]))
                    if p["blocked"]:
                        print(p["blocked"])
                return 0
            out, data = build(a.dir, a.out, today)
            if a.json:
                print(json.dumps(data, indent=1, ensure_ascii=False, default=str))
            else:
                t = data["binder"]["totals"]
                print("Wrote %s: %d priced rows, value $%s, %d unpriced, %d stock pages, %d drops, %d sell checks"
                      % (out, t["rows"], "{:,.2f}".format(t["value"]), t["unpriced_rows"], len(data["stock"]["items"]),
                         len(data["drops"]["drops"]), len(data["resale"]["items"])))
            return 0
        if a.cmd == "open":
            return cmd_open(a.dir, a.out)
        if a.cmd == "serve":
            return cmd_serve(a.dir, a.out, a.ready)
        if not os.path.isfile(os.path.join(a.dir, "collection.csv")) and a.cmd == "install":
            raise DashError("no %s: run install from the folder that holds cards/, or pass --dir"
                            % os.path.join(a.dir, "collection.csv"))
        plan = shortcut_plan(a.dir)
        if a.dry_run:
            print("Would %s %s\n  runs: %s %s" % ("create" if a.cmd == "install" else "remove", plan["path"],
                                                 plan["target"], plan["args"]))
            return 0
        if a.cmd == "install":
            path = install(plan)
            print("Added %s: %s\nIt rebuilds the page from %s each time you open it." % (APP_NAME, path,
                                                                                       os.path.abspath(a.dir)))
        else:
            path = uninstall(plan)
            print("Removed %s" % path if path else "Nothing to remove: %s is not there." % plan["path"])
        return 0
    except Exception as e:                   # a file or a value one of the tools can't read: the last page stays
        sys.stderr.write("pokehub: %s%s\n" % ("" if isinstance(e, DashError) else type(e).__name__ + ": ", e))
        return 1


if __name__ == "__main__":
    sys.exit(main())
