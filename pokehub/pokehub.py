#!/usr/bin/env python3
"""PokeHub: one page for the whole card-skill pack, and an app that opens it.

    python3 pokehub.py build [--dir cards] [--out PATH]   # write pokehub.html (no network)
    python3 pokehub.py open [--dir cards]                 # build, then open it in its own window
    python3 pokehub.py install [--dir cards] [--dry-run]  # add a "PokeHub" app to your computer
    python3 pokehub.py uninstall [--dry-run]              # take that app away again

Read only: it reads cards/ with the pack's own code (card-collect, card-resale, card-budget) and
writes one HTML file next to the data folder. It never fetches anything, never buys, lists or sells,
and never changes a card file. The page loads card pictures from TCGdex when you open it.

Config (cards/config.json, optional): pokehub.sell_signal_floor (default 50): the sell-signal
list starts filtered to items worth at least this much.
"""
import argparse
import csv
import datetime
import glob
import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import sys
import webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))
PACK = os.path.dirname(HERE)                       # the folder that holds every card-* skill
APP_NAME = "PokeHub"
SELL_FLOOR_DEFAULT = 50.0
HISTORY_DAYS = 180
MOVER_DAYS = 7
MOVER_MIN_PRICE = 5.0
NO_WINDOW = 0x08000000                             # Windows CREATE_NO_WINDOW


class DashError(Exception):
    pass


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
        mine = by_item.get(iid, [])
        mine_dates = set(p["date"] for p in mine)
        hist, cur = [], None
        if dates:           # carry in the price from before the window
            cur = binder.latest_price([p for p in mine if p["date"] < dates[0]], iid, grade, variant)
        for d in dates:     # the price this row had each day: the same rule as binder.py value
            if d in mine_dates:
                cur = binder.latest_price([p for p in mine if p["date"] <= d], iid, grade, variant)
                if cur and cur[1] == d:
                    hist.append([d.isoformat(), round(cur[0], 2)])
            if cur:
                history_total[d] += cur[0] * qty
        lp = binder.latest_price(mine, iid, grade, variant)
        if not lp:
            unpriced.append(base)
            continue
        price, day, src, raw = lp
        age = (today - day).days
        base.update({"price": price, "price_date": day.isoformat(), "source": src,
                     "value": round(price * qty, 2), "gain": round((price - cost) * qty, 2),
                     "gain_pct": round((price - cost) / cost * 100, 2) if cost else None,
                     "raw_for_graded": raw, "stale_days": age if age > binder.STALE_DAYS else 0, "hist": hist})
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
        base = [p for p in x["hist"] if p[0] <= since]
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
    items = []
    for res in resale.check_holdings(collection, prices, s, today):
        item = dict((k, res.get(k)) for k in ("item_id", "name", "qty", "action", "last", "last_date", "high",
                                              "high_date", "trigger", "min_high", "floor", "gain_pct", "fall_pct", "points",
                                              "min_points", "over_max_hold", "held_days", "source", "grade",
                                              "reasons", "warnings", "cost"))
        item["img"] = pics.get(res["item_id"], "")
        items.append(item)
    keep = ("min_gain_pct", "trail_pct", "min_points", "max_hold_days", "marketplace", "worth_it_score", "horizon_days")
    return {"settings": dict((k, s[k]) for k in keep), "report_floor": floor, "items": items}


def stock_section(data_dir):
    stock = read_json(os.path.join(data_dir, "stock.json"), {}) or {}
    watch = read_json(os.path.join(data_dir, "watch.json"), {}) or {}
    maxes = dict((w.get("url"), w.get("max_price")) for w in watch.get("items", []))
    seen, items = set(), []
    for r in stock.get("results", []):
        seen.add(r.get("url"))
        items.append({"store": r.get("store", ""), "name": r.get("name", ""), "drop_id": r.get("drop_id", ""),
                      "status": r.get("status", "unknown"), "price": r.get("price"), "max_price": maxes.get(r.get("url")),
                      "url": r.get("url", ""), "checked_at": r.get("checked_at", ""), "via": r.get("via", ""),
                      "note": r.get("note", "")})
    for w in watch.get("items", []):      # watched but never checked yet
        if w.get("url") not in seen:
            items.append({"store": w.get("store", ""), "name": w.get("name", ""), "drop_id": w.get("drop_id", ""),
                          "status": "not_checked", "price": None, "max_price": w.get("max_price"),
                          "url": w.get("url", ""), "checked_at": "", "via": "", "note": ""})
    return {"checked": stock.get("checked", ""), "items": items}


def drops_section(data_dir, today):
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
    out.sort(key=lambda d: (d["days"] is None or d["days"] < 0, d["release"]))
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
    bud["rules"] = dict((k, bcfg["budget"].get(k)) for k in ("monthly_limit", "per_item_max", "max_qty_per_product",
                                                             "reserve", "sales_tax_pct", "allow_preorders", "blocked"))
    bud["recent"] = sorted(ledger, key=lambda r: str(r.get("date", "")), reverse=True)[:8]
    now = now or datetime.datetime.now().astimezone()
    return {"built_at": now.isoformat(timespec="seconds"), "today": today.isoformat(),
            "binder": b, "movers": movers_section(b["rows"], today),
            "resale": resale_section(resale, data_dir, today, cfg, pics, floor), "stock": stock_section(data_dir),
            "drops": drops_section(data_dir, today), "budget": bud, "orders": orders_section(data_dir),
            "listings": listings_section(data_dir)}


def render(data):
    with open(os.path.join(HERE, "template.html"), encoding="utf-8") as fh:
        page = fh.read()
    blob = json.dumps(data, ensure_ascii=False, separators=(",", ":"), default=str)
    blob = blob.replace("</", "<\\/").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    marker = "/*__DATA__*/null"
    if page.count(marker) != 1:
        raise DashError("template.html must hold the data marker exactly once")
    return page.replace(marker, blob, 1)


def build(data_dir, out=None, today=None):
    today = today or datetime.date.today()
    data = collect(data_dir, today)
    out = out or default_out(data_dir)
    page = render(data)
    tmp = "%s.%d.tmp" % (out, os.getpid())        # the app and a scheduled run may build at the same time
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(page)
    os.replace(tmp, out)
    return out, data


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
    url = pathlib.Path(os.path.abspath(page)).as_uri()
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


def cmd_open(data_dir, out=None):
    out = out or default_out(data_dir)
    log = os.path.join(data_dir, "state", "pokehub-app.log")
    try:
        _, data = build(data_dir, out)
        note = "rebuilt: %d priced rows, value %.2f" % (data["binder"]["totals"]["rows"], data["binder"]["totals"]["value"])
        ok = True
    except Exception as e:                               # keep the last page rather than nothing
        note, ok = "%s: %s" % (type(e).__name__, e), False
    if os.path.isfile(out):
        where = open_window(out)
        if not ok:
            tell("Couldn't refresh PokeHub, so this is the last version it built.\n\n" + note[-600:])
    else:
        where = "nothing"
        tell("PokeHub couldn't be built:\n\n" + note[-600:])
    try:
        os.makedirs(os.path.dirname(log), exist_ok=True)
        with open(log, "w", encoding="utf-8") as fh:
            fh.write("%s  %s  opened with %s\n" % (datetime.datetime.now().isoformat(timespec="seconds"), note, where))
    except OSError:
        pass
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
                        ("install", "add the PokeHub app to this computer"),
                        ("uninstall", "remove that app")):
        p = sub.add_parser(name, help=help_)
        p.add_argument("--dir", default="cards", help="the data folder (default cards)")
        if name in ("build", "open"):
            p.add_argument("--out", help="where to write the page (default: pokehub.html next to the data folder)")
        if name == "build":
            p.add_argument("--today", help="YYYY-MM-DD (default: today)")
            p.add_argument("--json", action="store_true", help="print the page's data instead of a summary")
        if name in ("install", "uninstall"):
            p.add_argument("--dry-run", action="store_true", help="say what would change, change nothing")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 2
    try:
        if a.cmd == "build":
            today = datetime.date(*[int(x) for x in a.today.split("-")]) if a.today else None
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
    except DashError as e:
        sys.stderr.write("pokehub: %s\n" % e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
