#!/usr/bin/env python3
"""Release Sniper for card-skill: gets them on release for you, with your yes. Standard library only.

This tool never opens a store, never clicks and never pays. It keeps the plan, the run sheet,
the clock and the record of your yes. Claude does the clicking in your own signed-in browser and
stops at the final "Place order" button until you say yes.

    python3 snipe.py plan --drop pokemon-day-2027-collection --store "Pokemon Center" --url URL \\
                          --qty 2 --price 14.99 --at 2027-01-29T09:00:00-05:00
    python3 snipe.py plan --from-order o-2027-01-29-1          # a card-resale proposal
    python3 snipe.py ready [ID]          # the run sheet: release time, T-minus, checklist, your yes line
    python3 snipe.py countdown ID [--wait]
    python3 snipe.py confirm ID --total 32.38 --yes "yes, buy 2 for $32.38" [--price 14.99]
    python3 snipe.py bought ID --total 32.38 --order-no P0012345
    python3 snipe.py missed ID [--note "sold out in 40 s"]
    python3 snipe.py cancel ID
    python3 snipe.py list

Every command takes --dir (the data folder, default cards) and --json. --today YYYY-MM-DD and
--now ISO-TIME pin the clock (tests, demos).

Order status: proposed -> ready -> confirmed -> bought, or missed / cancelled.

  plan      writes or updates the order in cards/orders.json and runs card-budget's
            check_purchase against the month the money is spent (the release day, or today if that
            is later; today for a pre-order; confirm and bought use the same rule), counting the
            other ready and confirmed orders as already spent, each in its own such month. status
            "ready" only when the budget says PASS (which includes your price rule for the
            product's type, set in PokeHub's Settings) and the quantity is within the store's
            per-customer limit (when known). A max_price left in cards/watch.json from before is
            not a limit. Re-planning clears any earlier yes.
  ready     prints the run sheet. It re-runs the budget check and does not change the file.
  countdown seconds to release; --wait sleeps until snipe.arrive_minutes_early (cards/config.json,
            default 10) before the release, then exits 0, so Claude is on the page early.
  confirm   records your yes word for word with the time. It refuses when the order is not ready,
            when the budget check BLOCKs at the real checkout total and price, when the total is
            above the planned total and --price (the price each on the screen) is missing or your
            yes does not name the total, or when the text is not a clear yes (it must start with
            "yes" and hold only words of a yes, of the item and of the store; "ok", "sure", "go",
            "yes but...", "yes once it drops", "yes to all", a question, or a yes naming another
            quantity or amount do not count).
  bought    only after confirm: appends the buy to cards/ledger.csv and the item to
            cards/collection.csv as "incoming".

Defaults used when cards/config.json leaves them out: snipe.arrive_minutes_early 10,
snipe.refresh_seconds 15 (and every budget default in card-budget/budget.py).
"""

import argparse
import csv
import datetime
import importlib.util
import json
import os
import re
import sys
import time
import unicodedata

STATUSES = ("proposed", "ready", "confirmed", "bought", "missed", "cancelled")
OPEN = ("proposed", "ready", "confirmed")
SNIPE_DEFAULTS = {"arrive_minutes_early": 10, "refresh_seconds": 15}
COLLECTION_HEADER = ["item_id", "name", "kind", "set", "variant", "qty", "cost_each", "bought_on", "store",
                     "grade", "status", "sold_on", "sold_price", "note"]
YES_WORDS = ("yes", "yep", "yeah")
# a yes may hold only these words and the words of the item and the store: anything else could be a condition
OK_WORDS = set("yes yep yeah ok please thanks thank you i want go ahead do confirm confirmed buy order place get it this "
               "that them the a and for from at to of x total".split())
DOUBT_WORDS = {"no", "not", "dont", "don't", "wait", "cancel", "stop", "but", "maybe", "later", "hold",
               "unless", "if", "only", "after", "hmm", "nope", "right"}
BATCH_WORDS = {"all", "every", "everything", "rest", "remaining", "orders"}
CENT = 0.005


class SnipeError(Exception):
    pass


# ---------------------------------------------------------------- the budget, shared with card-budget

def load_budget():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "card-budget", "budget.py")
    if not os.path.exists(path):
        raise SnipeError("card-budget is missing: run /card-budget (install the card-budget folder next "
                         "to card-snipe). Nothing is planned without a budget check.")
    spec = importlib.util.spec_from_file_location("card_budget_for_snipe", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------- files

def read_json(path, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except ValueError as e:
        raise SnipeError("%s is not valid JSON: %s" % (path, e))


def write_json(path, data):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".%d.tmp" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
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


def load_orders(data_dir):
    doc = read_json(os.path.join(data_dir, "orders.json"), {"orders": []})
    doc.setdefault("orders", [])
    return doc


def find(doc, oid):
    for o in doc["orders"]:
        if o.get("id") == oid:
            return o
    raise SnipeError("no order %s in orders.json (snipe.py list shows them)" % oid)


def snipe_config(cfg):
    s = dict(SNIPE_DEFAULTS)
    s.update((cfg or {}).get("snipe") or {})
    return s


# ---------------------------------------------------------------- time

def parse_time(s, need_tz=True):
    if isinstance(s, datetime.datetime):
        dt = s
    else:
        s = str(s or "").strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        try:
            dt = datetime.datetime.fromisoformat(s)
        except ValueError:
            raise SnipeError("not a date and time: %r (use 2027-01-29T09:00:00-05:00)" % s)
    if dt.tzinfo is None:
        if need_tz:
            raise SnipeError("the release time needs its timezone offset, e.g. 2027-01-29T09:00:00-05:00 "
                             "(-05:00 is US Eastern in winter, -04:00 in summer)")
        dt = dt.astimezone()
    return dt


def clock(now=None):
    if now:
        return parse_time(now, need_tz=False)
    return datetime.datetime.now().astimezone().replace(microsecond=0)


def tminus(seconds):
    s = int(round(abs(seconds)))
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    parts = (["%dd" % d] if d else []) + (["%dh" % h] if d or h else []) + ["%dm" % m, "%02ds" % s]
    txt = " ".join(parts)
    return txt if seconds >= 0 else "released %s ago" % txt


def fmt_time(dt):
    off = dt.strftime("%z")
    off = "UTC%s:%s" % (off[:3], off[3:]) if off else ""
    name = dt.tzname() or ""
    label = name if name and not name.startswith(("UTC", "GMT+", "GMT-")) and name != off else off
    return "%s %s" % (dt.strftime("%a %d %b %Y %H:%M"), label)


# ---------------------------------------------------------------- money and the yes

def money(x):
    return "$" + "{:,.2f}".format(float(x))


def _num(x):
    try:
        return float(str(x).replace("$", "").replace(",", ""))
    except (TypeError, ValueError):
        return None


def question(order, total):
    return "Place order: %d x %s at %s, %s total. Yes?" % (int(order["qty"]), order["name"], order["store"],
                                                          money(total))


def yes_line(order, total):
    return "yes, buy %d for %s" % (int(order["qty"]), money(total))


def _plain(text):
    """Lower case, without accents, and with full-width signs as the usual ones."""
    return "".join(c for c in unicodedata.normalize("NFKD", str(text or "").lower()) if not unicodedata.combining(c))


def _words(text):
    return re.findall(r"[^\s\d.,:;!$()\"-]+", text)


def parse_yes(reply, order, total):
    """Is this reply a clear yes for THIS order at THIS total? Returns (ok, why)."""
    raw = _plain(reply).strip()
    if not raw:
        return False, "the reply is empty"
    if "?" in raw:
        return False, "the reply is a question, not a yes"
    words = _words(raw)
    if not words or words[0] not in YES_WORDS:
        return False, "only a reply that starts with \"yes\" counts (not ok, sure, go, do it)"
    if BATCH_WORDS & set(words):
        return False, "a yes covers one order, not a batch"
    if DOUBT_WORDS & set(words[1:]):
        return False, "the reply has a condition or a doubt in it; ask again"
    named = _words(_plain("%s %s" % (order["name"], order["store"])))
    other = [w for w in words if w not in OK_WORDS.union(named, [n + "s" for n in named], [n + "es" for n in named])]
    if other:
        return False, "the reply says more than yes to this one order (%s); ask again" % " ".join(other)
    nums = [_num(n) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", raw)]
    allowed = [float(order["qty"]), float(total)]
    for n in nums:
        if n is None or not any(abs(n - a) < CENT for a in allowed):
            return False, "the reply says %s, but this order is %d x %s for %s" % (
                n, int(order["qty"]), order["name"], money(total))
    planned = order.get("planned_total")
    if planned is not None and float(total) > float(planned) + CENT:
        if not any(abs(n - float(total)) < CENT for n in nums if n is not None):
            return False, ("the checkout total %s is above the planned %s; ask again with the real total and "
                           "get a yes that names it (%s)" % (money(total), money(planned), yes_line(order, total)))
    return True, "a clear yes for %d x %s at %s, %s" % (int(order["qty"]), order["name"], order["store"],
                                                       money(total))


# ---------------------------------------------------------------- checks

def pending_rows(doc, exclude_id, now):
    """Other ready / confirmed orders count as spent on their budget_day."""
    rows = []
    for o in doc["orders"]:
        if o.get("id") == exclude_id or o.get("status") not in ("ready", "confirmed"):
            continue
        if o.get("total") is None:
            continue
        rows.append({"date": budget_day(o, now), "type": "buy", "item_id": o.get("item_id", ""), "name": o.get("name", ""),
                     "qty": o.get("qty", 0), "unit_price": o.get("price_each", 0),
                     "amount": float(o.get("total") or 0), "store": o.get("store", ""),
                     "note": "planned %s" % o.get("id")})
    return rows


def budget_check(budget, cfg, data_dir, doc, order, now, total=None):
    ledger = budget.read_ledger(os.path.join(data_dir, "ledger.csv")) + pending_rows(doc, order.get("id"), now)
    item = {"name": order["name"], "item_id": order.get("item_id", ""), "qty": order["qty"],
            "price_each": order["price_each"], "store": order.get("store", ""),
            "preorder": bool(order.get("preorder")), "product": order.get("product") or ""}
    if order.get("shipping"):
        item["shipping"] = order["shipping"]
    if total is not None:
        item["total"] = total
    return budget.check_purchase(cfg, ledger, item, budget_day(order, now))


def plan_problems(order):
    out = []
    lim = order.get("limit_per_customer") or 0
    if lim and int(order["qty"]) > int(lim):
        out.append("store limit: %s allows %d per customer, the plan says %d" % (order["store"], int(lim),
                                                                              int(order["qty"])))
    return out


def budget_day(order, now):
    """The day the money is spent: today for a pre-order (charged when placed), else the release day
    or today if that is later. plan, confirm, bought and pending_rows each work it out with this same rule."""
    if order.get("preorder"):
        return now.date().isoformat()
    rel = parse_time(order["release_at"]).date()
    today = now.date()
    return max(rel, today).isoformat()


# ---------------------------------------------------------------- commands

def _ctx(a):
    budget = load_budget()
    cfg = budget.load_config(a.dir)
    now = clock(a.now) if a.now or not a.today else parse_time(a.today + "T12:00:00", need_tz=False)
    return budget, cfg, load_orders(a.dir), now


def _new_id(doc, release_at):
    day = str(release_at)[:10]
    n = sum(1 for o in doc["orders"] if str(o.get("id", "")).startswith("o-%s-" % day)) + 1
    oid = "o-%s-%d" % (day, n)
    while any(o.get("id") == oid for o in doc["orders"]):
        n += 1
        oid = "o-%s-%d" % (day, n)
    return oid


def cmd_plan(a):
    budget, cfg, doc, now = _ctx(a)
    drops = read_json(os.path.join(a.dir, "drops.json"), {"drops": []})
    if a.from_order:
        order = find(doc, a.from_order)
        if order.get("status") not in OPEN:
            raise SnipeError("order %s is %s; plan a new one instead" % (order["id"], order.get("status")))
    else:
        if not a.drop and not a.name:
            raise SnipeError("give --drop (an id from cards/drops.json) or --name, or --from-order")
        order = None
        for o in doc["orders"]:
            if (a.drop and o.get("drop_id") == a.drop and o.get("status") in OPEN and
                    str(o.get("store", "")).lower() == str(a.store or "").lower()):
                order = o
        if order is None:
            order = {"id": "", "drop_id": a.drop or "", "item_id": "", "name": "", "store": "", "url": "",
                     "qty": 1, "price_each": None, "release_at": "", "from": "card-snipe", "status": "proposed",
                     "budget": "", "yes_text": "", "yes_at": "", "total": None, "note": ""}
    drop = next((d for d in drops.get("drops", []) if d.get("id") == (a.drop or order.get("drop_id"))), None)
    if a.drop:
        order["drop_id"] = a.drop
    if drop:
        order["name"] = order.get("name") or drop.get("name", "")
        order["item_id"] = order.get("item_id") or "sealed/%s" % drop["id"]
        order["product"] = order.get("product") or drop.get("product") or ""
        if order.get("price_each") is None and drop.get("msrp"):
            order["price_each"] = float(drop["msrp"])
        lim = (drop.get("signals") or {}).get("limit_per_customer") or 0
        if lim and not order.get("limit_per_customer"):
            order["limit_per_customer"] = int(lim)
        if not order.get("release_at") and drop.get("release_time"):
            try:
                order["release_at"] = parse_time(drop["release_time"]).isoformat()
            except SnipeError:
                pass
    for key, val in (("name", a.name), ("item_id", a.item_id), ("store", a.store), ("url", a.url),
                     ("qty", a.qty), ("price_each", a.price), ("shipping", a.shipping),
                     ("limit_per_customer", a.limit)):
        if val is not None:
            order[key] = val
    if a.preorder is not None:
        order["preorder"] = a.preorder
    if a.at:
        order["release_at"] = (now if a.at == "now" else parse_time(a.at)).isoformat()
    if a.note:
        order["note"] = a.note
    order["item_id"] = order.get("item_id") or ("sealed/%s" % order["drop_id"] if order.get("drop_id") else "")

    missing = [k for k, label in (("name", "--name"), ("store", "--store"), ("url", "--url"),
                                  ("price_each", "--price"), ("release_at", "--at")) if not order.get(k)]
    if missing:
        raise SnipeError("the plan needs %s. Stores rarely publish an exact time: use the time you expect "
                         "the listing to go live, with its offset (--at 2027-01-29T09:00:00-05:00), or --at now"
                         % ", ".join(missing))
    if not str(order["url"]).lower().startswith(("http://", "https://")):
        raise SnipeError("--url must be the store's product page (http or https)")
    if int(order["qty"]) < 1:
        raise SnipeError("--qty must be at least 1")
    parse_time(order["release_at"])

    problems = plan_problems(order)
    res = budget_check(budget, cfg, a.dir, doc, order, now)
    order["budget_day"] = budget_day(order, now)
    had_yes = bool(order.get("yes_text"))
    order.update(budget=res["verdict"], total=res["total"], planned_total=res["total"],
                 budget_month=res["month"], budget_reasons=res["reasons"], problems=problems,
                 checked_at=now.isoformat(), yes_text="", yes_at="")
    order["status"] = "ready" if res["verdict"] == "PASS" and not problems else "proposed"
    if not order.get("id"):
        order["id"] = _new_id(doc, order["release_at"])
        doc["orders"].append(order)
    write_json(os.path.join(a.dir, "orders.json"), doc)

    if a.json:
        print(json.dumps({"order": order, "budget": res}, indent=2, ensure_ascii=False))
    else:
        rel = parse_time(order["release_at"])
        print("%s  %s" % (order["id"], order["status"].upper()))
        print("  %d x %s at %s, %s each" % (int(order["qty"]), order["name"], order["store"],
                                            money(order["price_each"])))
        print("  release   %s" % fmt_time(rel))
        print("  budget    %s: %s incl. %s%% tax, %s left of %s in %s" % (
            res["verdict"], money(res["total"]), _n(res["sales_tax_pct"]), money(res["remaining_after"]),
            money(res["monthly_limit"]), _month(res["month"])))
        for r in res["reasons"] + problems:
            print("  - " + r)
        if had_yes:
            print("  The plan changed, so the earlier yes no longer counts.")
        if order["status"] == "ready":
            print("Ready. Next: snipe.py ready %s for the run sheet." % order["id"])
        else:
            print("Not ready: nothing is bought from this plan until the reasons above are fixed.")
    return 0 if order["status"] == "ready" else 1


def _n(x):
    x = float(x)
    return str(int(x)) if x == int(x) else ("%.2f" % x).rstrip("0")


def _month(ym):
    return datetime.date(int(ym[:4]), int(ym[5:7]), 1).strftime("%B %Y")


def run_sheet(order, cfg, res, now, local_tz=None):
    """Pure function: the run sheet text for one order."""
    s = snipe_config(cfg)
    rel = parse_time(order["release_at"])
    local = rel.astimezone(local_tz) if local_tz else rel.astimezone()
    arrive = local - datetime.timedelta(minutes=float(s["arrive_minutes_early"]))
    secs = (rel - now).total_seconds()
    ready = res["verdict"] == "PASS" and order.get("status") in ("ready", "confirmed") and not order.get("problems")
    head = "NOT READY" if not ready else ("CONFIRMED" if order.get("status") == "confirmed" else "READY")
    total = res["total"]
    lines = ["RELEASE RUN SHEET  %s  %s" % (order["id"], head),
             "  %d x %s at %s, %s each" % (int(order["qty"]), order["name"], order["store"],
                                           money(order["price_each"])),
             "  %s" % order["url"],
             "  release    %s (store time as planned)" % fmt_time(rel),
             "             %s (your time)" % fmt_time(local),
             "  T-minus    %s" % tminus(secs),
             "  be there   %s your time, %s min early; refresh no faster than every %s s" % (
                 arrive.strftime("%H:%M"), _n(s["arrive_minutes_early"]), _n(s["refresh_seconds"])),
             "",
             "Checklist"]
    lim = order.get("limit_per_customer") or 0
    lines += [
        "  [ ] you are signed in at %s in your own browser (the one Claude in Chrome uses)" % order["store"],
        "  [ ] your shipping address and payment are saved at %s, by you (Claude never types them)" % order["store"],
        "  [ ] your %s cart is empty" % order["store"],
        "  [%s] budget %s: %s incl. %s%% tax, %s left of %s in %s" % (
            "x" if res["verdict"] == "PASS" else "!", res["verdict"], money(total), _n(res["sales_tax_pct"]),
            money(res["remaining_after"]), money(res["monthly_limit"]), _month(res["month"])),
    ]
    if lim:
        ok = int(order["qty"]) <= int(lim)
        lines.append("  [%s] per-customer limit %d: you plan %d" % ("x" if ok else "!", int(lim), int(order["qty"])))
    else:
        lines.append("  [ ] per-customer limit: not known yet; read it on the product page, you plan %d"
                     % int(order["qty"]))
    for r in res["reasons"] + list(order.get("problems") or []):
        lines.append("  ! " + r)
    lines.append("")
    if head == "NOT READY":
        lines.append("Not ready: fix the plan (snipe.py plan) before release. Nothing is bought from it.")
        return "\n".join(lines), False
    if order.get("status") == "confirmed":
        lines.append("Your yes is recorded (%s): \"%s\"" % (order.get("yes_at"), order.get("yes_text")))
        lines.append("Claude may click Place order once, then: snipe.py bought %s --total T --order-no N"
                     % order["id"])
        return "\n".join(lines), True
    lines += ["At the final Place order button Claude stops and asks:",
              "  " + question(order, total),
              "The yes it needs from you, typed in the chat:",
              "  " + yes_line(order, total),
              "A plain \"yes\" to that question counts too. If the checkout total is different (shipping,",
              "tax, a price change), Claude asks again with the real total."]
    return "\n".join(lines), True


def cmd_ready(a):
    budget, cfg, doc, now = _ctx(a)
    if a.id:
        orders = [find(doc, a.id)]
    else:
        orders = [o for o in doc["orders"] if o.get("status") in ("ready", "confirmed")]
        if not orders:
            raise SnipeError("no ready orders: plan one with snipe.py plan")
    out, any_ready = [], False
    for o in orders:
        if o.get("status") not in OPEN:
            raise SnipeError("order %s is %s" % (o["id"], o.get("status")))
        total = o.get("total") if o.get("status") == "confirmed" else None
        res = budget_check(budget, cfg, a.dir, doc, o, now, total)
        text, ok = run_sheet(o, cfg, res, now)
        any_ready = any_ready or ok
        out.append({"id": o["id"], "ready": ok, "sheet": text, "budget": res,
                    "seconds_to_release": int((parse_time(o["release_at"]) - now).total_seconds()),
                    "question": question(o, res["total"]), "yes_line": yes_line(o, res["total"])})
    if a.json:
        print(json.dumps(out if not a.id else out[0], indent=2, ensure_ascii=False))
    else:
        print("\n\n".join(x["sheet"] for x in out))
        print("\nNothing is bought without your yes for that exact order. Not financial advice.")
    return 0 if any_ready else 1


def _sleep(seconds):
    """Module level so tests can replace it."""
    time.sleep(seconds)


def cmd_countdown(a):
    budget, cfg, doc, now = _ctx(a)
    o = find(doc, a.id)
    if o.get("status") not in OPEN:
        raise SnipeError("order %s is %s" % (o["id"], o.get("status")))
    s = snipe_config(cfg)
    rel = parse_time(o["release_at"])
    early = datetime.timedelta(minutes=float(s["arrive_minutes_early"]))
    secs = int((rel - now).total_seconds())
    if a.json and not a.wait:
        print(json.dumps({"id": o["id"], "release_at": o["release_at"], "seconds": secs,
                          "arrive_at": (rel - early).isoformat()}, indent=2))
        return 0
    print("%s: %d s to release (%s). Be on the page from %s." % (o["id"], secs, tminus(secs),
                                                                fmt_time((rel - early).astimezone())))
    if not a.wait:
        return 0
    target = rel - early
    waited = 0
    while True:
        left = (target - clock(a.now) - datetime.timedelta(seconds=waited if a.now else 0)).total_seconds()
        if left <= 0:
            break
        step = min(left, 30.0)
        _sleep(step)
        waited += step
    print("Time to open %s at %s: %s" % (o["name"], o["store"], o["url"]))
    print("Refresh no faster than every %s s. Stop at the final Place order button and ask for the yes."
          % _n(s["refresh_seconds"]))
    return 0


def cmd_confirm(a):
    budget, cfg, doc, now = _ctx(a)
    o = find(doc, a.id)
    if o.get("status") not in ("ready", "confirmed"):
        raise SnipeError("order %s is %s, not ready: run snipe.py plan %s first; nothing was recorded"
                         % (o["id"], o.get("status"), "--from-order " + o["id"]))
    total = round(float(a.total), 2)
    if total <= 0:
        raise SnipeError("--total must be the checkout total, a positive number")
    if a.price is not None:
        o["price_each"] = a.price
    elif total > float(o.get("planned_total") or 0) + CENT:
        raise SnipeError("%s is above the planned %s: add --price with the price each on the screen (before tax and "
                         "shipping), so your price rule is checked at that price; nothing was recorded"
                         % (money(total), money(o.get("planned_total") or 0)))
    res = budget_check(budget, cfg, a.dir, doc, o, now, total)
    if res["verdict"] != "PASS":
        print("Not recorded: the budget check BLOCKs %s at %s:" % (o["id"], money(total)))
        for r in res["reasons"]:
            print("  - " + r)
        print("Do not place this order. Tell the user why.")
        return 1
    ok, why = parse_yes(a.yes, o, total)
    if not ok:
        print("Not recorded: %s." % why)
        print("Ask again: %s" % question(o, total))
        return 1
    o.setdefault("yes_log", []).append({"at": now.isoformat(), "text": a.yes, "total": total})
    o.update(status="confirmed", yes_text=a.yes, yes_at=now.isoformat(), total=total)
    write_json(os.path.join(a.dir, "orders.json"), doc)
    if a.json:
        print(json.dumps({"order": o, "budget": res}, indent=2, ensure_ascii=False))
    else:
        print("Recorded your yes for %s: \"%s\" at %s." % (o["id"], a.yes, now.isoformat()))
        print("%d x %s at %s, %s total. Budget PASS, %s left of %s in %s." % (
            int(o["qty"]), o["name"], o["store"], money(total), money(res["remaining_after"]),
            money(res["monthly_limit"]), _month(res["month"])))
        print("Claude may click Place order once. Then: snipe.py bought %s --total %s --order-no N"
              % (o["id"], _n(total)))
    return 0


def _mine(row, o):
    note = str(row.get("note") or "").strip()
    return note == o["id"] or note.endswith("(%s)" % o["id"])


def cmd_bought(a):
    budget, cfg, doc, now = _ctx(a)
    o = find(doc, a.id)
    if o.get("status") != "confirmed" or not o.get("yes_text"):
        raise SnipeError("order %s has no yes recorded (status %s). This pack does not record a purchase made "
                         "without the user's yes here; if you bought it yourself, log it with "
                         "card-budget: budget.py log buy" % (o["id"], o.get("status")))
    total = round(float(a.total), 2)
    day = budget_day(o, now)
    warn = ""
    if abs(total - float(o.get("total") or 0)) > CENT:
        warn = "the charged total %s differs from the %s you said yes to; check the receipt" % (
            money(total), money(o.get("total") or 0))
    note = "order %s (%s)" % (a.order_no, o["id"]) if a.order_no else o["id"]
    # re-run after a crash: skip what an earlier run already wrote (the note holds the order id)
    led_path = os.path.join(a.dir, "ledger.csv")
    if not any(_mine(r, o) for r in budget.read_ledger(led_path)):
        budget.append_ledger(led_path, {
            "date": day, "type": "buy", "item_id": o.get("item_id", ""), "name": o["name"], "qty": o["qty"],
            "unit_price": o["price_each"], "amount": total, "store": o["store"], "note": note})
    drops = read_json(os.path.join(a.dir, "drops.json"), {"drops": []})
    drop = next((d for d in drops.get("drops", []) if d.get("id") == o.get("drop_id")), {}) or {}
    iid = o.get("item_id", "")
    coll_path = os.path.join(a.dir, "collection.csv")
    done = False
    if os.path.exists(coll_path):
        with open(coll_path, encoding="utf-8-sig", newline="") as fh:
            done = any(_mine(r, o) for r in csv.DictReader(fh))
    if not done:
        budget.append_row(coll_path, {
            "item_id": iid, "name": o["name"], "kind": "sealed" if iid.startswith("sealed/") or not iid else "card",
            "set": drop.get("set", ""), "variant": "", "qty": o["qty"], "cost_each": "%.2f" % (total / int(o["qty"])),
            "bought_on": day, "store": o["store"], "grade": "", "status": "incoming", "sold_on": "",
            "sold_price": "", "note": note}, COLLECTION_HEADER)
    o.update(status="bought", order_no=a.order_no or "", bought_at=now.isoformat(), total=total)
    if warn:
        o["note"] = (o.get("note", "") + "; " if o.get("note") else "") + warn
    write_json(os.path.join(a.dir, "orders.json"), doc)
    if a.json:
        print(json.dumps({"order": o, "warning": warn}, indent=2, ensure_ascii=False))
    else:
        print("Bought: %d x %s at %s, %s, %s. Added to ledger.csv and to collection.csv as incoming."
              % (int(o["qty"]), o["name"], o["store"], money(total), note))
        if warn:
            print("WARNING: " + warn)
    return 0


def _close(a, status):
    budget, cfg, doc, now = _ctx(a)
    o = find(doc, a.id)
    if o.get("status") not in OPEN:
        raise SnipeError("order %s is already %s" % (o["id"], o.get("status")))
    o["status"] = status
    o["closed_at"] = now.isoformat()
    if a.note:
        o["note"] = (o.get("note", "") + "; " if o.get("note") else "") + a.note
    write_json(os.path.join(a.dir, "orders.json"), doc)
    if a.json:
        print(json.dumps(o, indent=2, ensure_ascii=False))
    else:
        print("%s is now %s. Nothing was bought." % (o["id"], status))
    return 0


def cmd_list(a):
    doc = load_orders(a.dir)
    if a.json:
        print(json.dumps(doc, indent=2, ensure_ascii=False))
        return 0
    if not doc["orders"]:
        print("No orders yet.")
        return 1
    for o in doc["orders"]:
        print("%-16s %-9s %-5s %d x %s at %s, %s  release %s" % (
            o.get("id"), o.get("status"), o.get("budget") or "-", int(o.get("qty") or 0), o.get("name"),
            o.get("store"), money(o["total"]) if o.get("total") is not None else "no total",
            o.get("release_at") or "?"))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Release Sniper (card-snipe): plans, run sheet, countdown, your yes.")
    sub = ap.add_subparsers(dest="cmd")

    def common(p):
        p.add_argument("--dir", default="cards", help="the data folder (default cards)")
        p.add_argument("--json", action="store_true")
        p.add_argument("--today", help="YYYY-MM-DD (default: today)")
        p.add_argument("--now", help="pin the clock, ISO time (tests, demos)")

    p = sub.add_parser("plan", help="write or update an order and run the budget check")
    common(p)
    p.add_argument("--drop")
    p.add_argument("--from-order")
    p.add_argument("--name")
    p.add_argument("--item-id")
    p.add_argument("--store")
    p.add_argument("--url")
    p.add_argument("--qty", type=int)
    p.add_argument("--price", type=float, help="price each, before tax (default: the drop's MSRP)")
    p.add_argument("--shipping", type=float)
    p.add_argument("--at", help="release time with offset, e.g. 2027-01-29T09:00:00-05:00, or now")
    p.add_argument("--limit", type=int, help="the store's per-customer limit, if it shows one")
    p.add_argument("--preorder", action="store_true", default=None, help="the store charges it when it is placed")
    p.add_argument("--no-preorder", dest="preorder", action="store_false", help="buy it on release day after all")
    p.add_argument("--note")
    p = sub.add_parser("ready", help="the run sheet")
    common(p)
    p.add_argument("id", nargs="?")
    p = sub.add_parser("countdown", help="seconds to release; --wait sleeps until it is time to be there")
    common(p)
    p.add_argument("id")
    p.add_argument("--wait", action="store_true")
    p = sub.add_parser("confirm", help="record the user's yes, word for word")
    common(p)
    p.add_argument("id")
    p.add_argument("--total", type=float, required=True, help="the checkout total on the screen")
    p.add_argument("--price", type=float, help="the price each on the screen; needed when the total is above the plan")
    p.add_argument("--yes", required=True, help="the user's reply, word for word")
    p = sub.add_parser("bought", help="record the purchase after the yes")
    common(p)
    p.add_argument("id")
    p.add_argument("--total", type=float, required=True)
    p.add_argument("--order-no")
    for name in ("missed", "cancel"):
        p = sub.add_parser(name, help="close the order without buying")
        common(p)
        p.add_argument("id")
        p.add_argument("--note")
    p = sub.add_parser("list", help="every order")
    common(p)
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        if a.cmd in ("plan", "confirm", "bought", "missed", "cancel"):
            with load_budget().data_lock(a.dir):
                if a.cmd == "missed":
                    return _close(a, "missed")
                if a.cmd == "cancel":
                    return _close(a, "cancelled")
                return {"plan": cmd_plan, "confirm": cmd_confirm, "bought": cmd_bought}[a.cmd](a)
        return {"plan": cmd_plan, "ready": cmd_ready, "countdown": cmd_countdown, "confirm": cmd_confirm,
                "bought": cmd_bought, "list": cmd_list}[a.cmd](a)
    except (SnipeError, ValueError, OSError) as e:  # ValueError: card-budget's BudgetError; OSError: a file in use
        print("snipe.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
