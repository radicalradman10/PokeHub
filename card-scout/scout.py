#!/usr/bin/env python3
"""Drop Scout for card-scout. Standard library only.

Keeps the list of upcoming Pokémon TCG products in cards/drops.json, scores
each one with a formula you can read below, and tells you which are worth
your attention.

    python3 scout.py sets                          # newest English sets on TCGdex, NEW ones flagged
    python3 scout.py sets --since 2026-06-01       # every set released since a date
    python3 scout.py add --name "Flowing Fists Elite Trainer Box" --set "Flowing Fists" \\
        --product etb --release 2027-02-06 --msrp 49.99 --confirmed \\
        --source https://www.pokemon.com/us/news/... \\
        --signal chase_usd=420 --signal limit_per_customer=2
    python3 scout.py score                         # score every drop, write it back, ranked table
    python3 scout.py score --json                  # the same as JSON

Common flags: --dir DIR (the data folder, default cards), --today YYYY-MM-DD
(pretend it is this day), --json (machine output), --refresh (ignore the cache).

Where the data comes from:
  - Released sets: TCGdex (https://api.tcgdex.net/v2/en/sets, then /sets/{id}
    for the release date). Free, no key. TCGdex lists RELEASED sets only. Pokémon
    TCG Pocket sets (series "tcgp", digital only) are left out unless --pocket.
    Responses are cached in cards/cache/tcgdex/: the list of sets for 12 hours, the rest for 7 days.
  - Upcoming drops: research. Official sources first (pokemon.com news,
    press.pokemon.com, Pokémon Center product pages, retailer pre-order pages),
    then community news. Every drop needs a source URL. A drop stays
    "confirmed": false (a rumour) until an official or retailer page shows it.

THE SCORE (0 to 100: the sum of these points, kept between 0 and 100)
  special_set true                 +20  special sets get a short print window
  chase_usd (the top card's TCGplayer market price in the set, or in the
             comparable previous set: run /card-rarity)
                                   >= 500: +20   >= 200: +15   >= 100: +10   >= 50: +5
  exclusive true                   +10  sold by one store only (a Pokémon Center ETB)
  limit_per_customer               1 or 2: +10   3 or 4: +5   (0 = no limit known)
  preorders_sold_out true          +15
  prior_premium_pct (how far above MSRP the comparable previous product sells
             now, from /card-price sold data; null = unknown, no points)
                                   >= 100: +20   >= 50: +15   >= 25: +10   >= 10: +5
                                   below 0 (sells under MSRP): -10
  product                          booster-box +10, etb +8, bundle +5, collection +5,
                                   tin +2, blister +2, pack 0, other 0
  confirmed false (a rumour)       -5

WORTH IT = score >= scout.worth_it_score (config, default 75) AND the release
is between today and today + scout.horizon_days (config, default 90). A drop
already released, without a date, or further out is listed but never worth_it.

The score ranks your attention. It is not a forecast and not financial advice:
sealed product can sell under MSRP, and past premiums do not repeat on cue.

Network: every call goes through http_get() (User-Agent card-skill/1.0, 20 s
timeout, a short pause between calls). On 403 or 429 the tool stops and says
so: no retries, no other user agents.
"""

import argparse
import contextlib
import datetime
import importlib.util
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.tcgdex.net/v2/en"
UA = "card-skill/1.0 (+https://github.com/Jakeschincariol/card-skill)"
TIMEOUT = 20
PAUSE = 0.3          # seconds between network calls
RETRY_WAIT = 2.0     # one retry when TCGdex answers 5xx
DAY = 86400
SET_TTL = 7 * DAY    # set details
LIST_TTL = DAY / 2   # the list of sets: a run every day sees a new set that day
BUDGET_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "card-budget", "budget.py")

PRODUCTS = ("booster-box", "etb", "bundle", "collection", "tin", "blister", "pack", "other")
PRODUCT_POINTS = {"booster-box": 10, "etb": 8, "bundle": 5, "collection": 5,
                  "tin": 2, "blister": 2, "pack": 0, "other": 0}
SIGNALS = {"special_set": "bool", "chase_usd": "number", "exclusive": "bool",
           "limit_per_customer": "int", "preorders_sold_out": "bool",
           "prior_premium_pct": "number"}
DEFAULT_SIGNALS = {"special_set": False, "chase_usd": 0, "exclusive": False,
                   "limit_per_customer": 0, "preorders_sold_out": False,
                   "prior_premium_pct": None}
DEFAULT_SCOUT = {"worth_it_score": 75, "horizon_days": 90}


class ScoutError(Exception):
    pass


class HttpError(Exception):
    def __init__(self, code, url, reason=""):
        if code:
            msg = "HTTP %s for %s" % (code, url)
        else:
            msg = "could not reach %s: %s" % (url, reason)
        Exception.__init__(self, msg)
        self.code = code
        self.url = url


# ---------------------------------------------------------------- network

def http_get(url, headers=None):
    """The one network call in this tool. GET url, return the body as bytes."""
    h = {"User-Agent": UA, "Accept": "application/json"}
    h.update(headers or {})
    req = urllib.request.Request(url, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return resp.read()
    except urllib.error.HTTPError as exc:
        raise HttpError(exc.code, url)
    except (urllib.error.URLError, OSError) as exc:
        raise HttpError(0, url, getattr(exc, "reason", exc))


_last_call = [0.0]


def cache_key(url):
    """api.tcgdex.net/v2/en/sets/me06 -> en_sets_me06.json (the same in every card tool)."""
    p = urllib.parse.urlparse(url)
    raw = p.path.replace("/v2/", "", 1)
    if p.query:
        raw += "_" + urllib.parse.unquote(p.query)
    return re.sub(r"[^A-Za-z0-9.=-]+", "_", raw).strip("_") + ".json"


def _get_once_more(url):
    """http_get, with ONE more try after RETRY_WAIT seconds when TCGdex is briefly down
    (5xx or no answer): retries once. Never on 403/429 (or 404)."""
    try:
        return http_get(url)
    except HttpError as exc:
        if exc.code and exc.code < 500:
            raise
        time.sleep(RETRY_WAIT)
        return http_get(url)


def fetch_json(url, cache_dir=None, ttl=SET_TTL, refresh=False):
    """GET JSON through the cache. Stops on 403/429. Falls back to a stale copy if TCGdex is down."""
    path = os.path.join(cache_dir, "tcgdex", cache_key(url)) if cache_dir else None
    have = path and os.path.isfile(path)
    if have and not refresh and time.time() - os.path.getmtime(path) < ttl:
        try:
            with open(path, "rb") as fh:
                return json.loads(fh.read().decode("utf-8"))
        except (ValueError, OSError):
            pass  # a cache file that is broken or can't be opened is a miss
    gap = time.time() - _last_call[0]
    if gap < PAUSE:
        time.sleep(PAUSE - gap)
    _last_call[0] = time.time()
    try:
        body = _get_once_more(url)
    except HttpError as exc:
        if exc.code in (403, 429):
            raise ScoutError("TCGdex answered %s for %s. Stopping here (no retries around a "
                             "block). Wait a while and run it again." % (exc.code, url))
        if exc.code == 404:
            raise ScoutError("TCGdex has nothing at %s (404). Check the id." % url)
        if have:
            try:
                with open(path, "rb") as fh:
                    data = json.loads(fh.read().decode("utf-8"))
                sys.stderr.write("TCGdex did not answer (%s); using the cached copy.\n" % exc)
                return data
            except (ValueError, OSError):
                pass
        raise ScoutError("TCGdex did not answer (%s). Try again later." % exc)
    try:
        data = json.loads(body.decode("utf-8"))
    except ValueError:
        raise ScoutError("TCGdex sent something that is not JSON for %s" % url)
    if path:
        tmp = path + ".%d.tmp" % os.getpid()
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(tmp, "wb") as fh:
                fh.write(body)
            os.replace(tmp, path)
        except OSError:        # a file OneDrive holds: this run has its answer, the next one asks again
            with contextlib.suppress(OSError):
                os.remove(tmp)
    return data


# ---------------------------------------------------------------- files

def parse_date(text, what="date"):
    try:
        return datetime.date.fromisoformat(str(text).strip()[:10])
    except ValueError:
        raise ScoutError("%s must look like YYYY-MM-DD, got %r" % (what, text))


def today_from(arg):
    return parse_date(arg, "--today") if arg else datetime.date.today()


def read_json(path, default):
    if not os.path.isfile(path):
        return default
    with open(path, encoding="utf-8") as fh:
        try:
            return json.load(fh)
        except ValueError as exc:
            raise ScoutError("%s is not valid JSON: %s" % (path, exc))


def write_json(path, data):
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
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


def load_budget(path=BUDGET_PATH):
    """card-budget's budget.py (for data_lock), or None when it is not next to this skill."""
    path = os.path.abspath(path)
    if not os.path.exists(path):
        return None
    spec = importlib.util.spec_from_file_location("card_budget", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_scout_config(data_dir):
    """The "scout" section of cards/config.json over the defaults (worth_it_score 75, horizon_days 90)."""
    cfg = read_json(os.path.join(data_dir, "config.json"), {})
    out = dict(DEFAULT_SCOUT)
    out.update({k: v for k, v in (cfg.get("scout") or {}).items() if v is not None})
    return out


def load_drops(data_dir):
    data = read_json(os.path.join(data_dir, "drops.json"), {"updated": "", "drops": []})
    data.setdefault("drops", [])
    return data


# ---------------------------------------------------------------- sets

def pocket_ids(cache_dir, refresh=False):
    """Ids of the Pokémon TCG Pocket sets (digital only), from /series/tcgp."""
    data = fetch_json(API + "/series/tcgp", cache_dir, SET_TTL, refresh)
    return set(s.get("id") for s in data.get("sets") or [])


def summarize_set(detail):
    count = detail.get("cardCount") or {}
    serie = detail.get("serie") or {}
    return {"id": detail.get("id"), "name": detail.get("name"),
            "release": detail.get("releaseDate") or "",
            "series": serie.get("name") or "", "series_id": serie.get("id") or "",
            "official": count.get("official"), "total": count.get("total")}


def recent_sets(cache_dir, newest=8, since=None, pocket=False, refresh=False):
    """Newest English sets, newest first. TCGdex lists sets in release order, so this
    walks the list from the end and fetches /sets/{id} only for the sets it needs."""
    listing = fetch_json(API + "/sets", cache_dir, LIST_TTL, refresh)
    skip = set() if pocket else pocket_ids(cache_dir, refresh)
    out, older = [], 0
    cap = 60 if since else newest
    for item in reversed(listing):
        if item.get("id") in skip:
            continue
        detail = fetch_json(API + "/sets/" + urllib.parse.quote(item["id"]), cache_dir,
                            SET_TTL, refresh)
        if not pocket and (detail.get("serie") or {}).get("id") == "tcgp":
            continue
        s = summarize_set(detail)
        if since and s["release"] and s["release"] < since.isoformat():
            older += 1
            if older >= 2:     # two in a row older than --since: we are past it
                break
            continue
        older = 0
        out.append(s)
        if len(out) >= cap:
            break
    return out


def mark_new(sets, seen, today):
    """Flag sets not in seen as new and record them. Returns the new ids."""
    new = []
    for s in sets:
        s["new"] = s["id"] not in seen
        if s["new"]:
            seen[s["id"]] = today.isoformat()
            new.append(s["id"])
        days = None
        if s["release"]:
            days = (parse_date(s["release"]) - today).days
        s["days"] = days
    return new


def render_sets(sets, new, first_run):
    lines = ["English Pokémon TCG sets on TCGdex, newest first (released sets only; "
             "TCG Pocket left out)", ""]
    lines.append("  %-4s %-8s %-28s %-11s %-18s %s" % ("", "id", "name", "released", "series",
                                                     "cards (official/total)"))
    for s in sets:
        flag = "NEW" if s.get("new") else ""
        rel = s["release"] or "?"
        if s.get("days") is not None and s["days"] > 0:
            rel += " (in %dd)" % s["days"]
        lines.append("  %-4s %-8s %-28s %-11s %-18s %s/%s" % (
            flag, s["id"], (s["name"] or "")[:28], rel, (s["series"] or "")[:18],
            s.get("official"), s.get("total")))
    lines.append("")
    if first_run:
        lines.append("First run in this folder: every set is new to it. Next time only real "
                     "additions are flagged.")
    elif new:
        lines.append("New since last time: %s" % ", ".join(new))
    else:
        lines.append("No new sets since last time.")
    lines.append("Upcoming products are not on TCGdex: research them (SKILL.md) and add them "
                 "with `scout.py add`.")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- drops

def slugify(text):
    t = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "-", t.lower()).strip("-")


def parse_signal(pair):
    """"chase_usd=420" -> ("chase_usd", 420.0). Booleans take true/false/yes/no/1/0."""
    if "=" not in pair:
        raise ScoutError("--signal wants key=value, got %r" % pair)
    key, value = [p.strip() for p in pair.split("=", 1)]
    kind = SIGNALS.get(key)
    if not kind:
        raise ScoutError("unknown signal %r. Known: %s" % (key, ", ".join(sorted(SIGNALS))))
    low = value.lower()
    if kind == "bool":
        if low in ("true", "yes", "1", "y"):
            return key, True
        if low in ("false", "no", "0", "n"):
            return key, False
        raise ScoutError("%s is true or false, got %r" % (key, value))
    if low in ("", "null", "none", "unknown"):
        return key, None if key == "prior_premium_pct" else 0
    try:
        num = float(value.replace(",", "").replace("$", "").replace("%", ""))
    except ValueError:
        raise ScoutError("%s wants a number, got %r" % (key, value))
    if kind == "int":
        return key, int(num)
    return key, num


def make_drop(name, product, release, source, msrp=None, set_name="", release_time="",
              confirmed=False, signals=None, drop_id=None, note=""):
    if not name:
        raise ScoutError("a drop needs --name")
    if product not in PRODUCTS:
        raise ScoutError("--product must be one of %s" % ", ".join(PRODUCTS))
    parse_date(release, "--release")
    if not re.match(r"^https?://\S+$", source or ""):
        raise ScoutError("every drop needs --source: the URL of the page that shows it "
                         "(official news, a store page, a retailer pre-order page)")
    if msrp is not None and msrp < 0:
        raise ScoutError("--msrp cannot be negative")
    sig = dict(DEFAULT_SIGNALS)
    sig.update(signals or {})
    drop = {"id": drop_id or slugify(name), "name": name, "set": set_name, "product": product,
            "release": str(release)[:10], "release_time": release_time or "",
            "msrp": msrp, "confirmed": bool(confirmed), "source": source, "signals": sig,
            "score": 0, "worth_it": False, "why": []}
    if note:
        drop["note"] = note
    return drop


def add_drop(data, drop, today, replace=False):
    ids = [d.get("id") for d in data["drops"]]
    if drop["id"] in ids:
        if not replace:
            raise ScoutError("drop %r is already in drops.json (use --replace to overwrite, "
                             "or --id for a different id)" % drop["id"])
        data["drops"][ids.index(drop["id"])] = drop
    else:
        data["drops"].append(drop)
    data["updated"] = today.isoformat()
    return data


def _money(x):
    return "${:,.2f}".format(x)


def score_drop(drop, today, worth_it_score=75, horizon_days=90):
    """(score, worth_it, why, days). Pure: the formula in the module docstring."""
    sig = dict(DEFAULT_SIGNALS)
    sig.update(drop.get("signals") or {})
    pts, why = 0, []

    def add(n, text):
        why.append("%+d %s" % (n, text))
        return n

    if sig.get("special_set"):
        pts += add(20, "special set")
    chase = float(sig.get("chase_usd") or 0)
    for floor, n in ((500, 20), (200, 15), (100, 10), (50, 5)):
        if chase >= floor:
            pts += add(n, "chase card %s" % _money(chase))
            break
    if sig.get("exclusive"):
        pts += add(10, "exclusive to one store")
    limit = int(sig.get("limit_per_customer") or 0)
    if 1 <= limit <= 2:
        pts += add(10, "limit %d per customer" % limit)
    elif 3 <= limit <= 4:
        pts += add(5, "limit %d per customer" % limit)
    if sig.get("preorders_sold_out"):
        pts += add(15, "pre-orders sold out")
    prem = sig.get("prior_premium_pct")
    if prem is not None:
        prem = float(prem)
        if prem < 0:
            pts += add(-10, "comparable product sells %.0f%% under MSRP" % -prem)
        else:
            for floor, n in ((100, 20), (50, 15), (25, 10), (10, 5)):
                if prem >= floor:
                    pts += add(n, "comparable product sells %.0f%% over MSRP" % prem)
                    break
    product = drop.get("product") or "other"
    if PRODUCT_POINTS.get(product, 0):
        pts += add(PRODUCT_POINTS[product], "product: %s" % product)
    if not drop.get("confirmed"):
        pts += add(-5, "rumour: not confirmed")
    score = max(0, min(100, pts))

    days = None
    try:
        days = (parse_date(drop.get("release"), "release") - today).days
    except ScoutError:
        days = None
    if days is None:
        gate = "no release date"
    elif days < 0:
        gate = "released %d days ago: in stores now (track it with /card-price)" % -days
    elif days > horizon_days:
        gate = "%d days out, past the %d-day horizon" % (days, horizon_days)
    else:
        gate = ""
    worth = score >= worth_it_score and not gate
    if gate:
        why.append("not worth_it: " + gate)
    elif not worth:
        why.append("under the %d-point bar" % worth_it_score)
    return score, worth, why, days


def missing_signals(drop):
    sig = drop.get("signals") or {}
    out = []
    if not sig.get("chase_usd"):
        out.append("chase_usd")
    if sig.get("prior_premium_pct") is None:
        out.append("prior_premium_pct")
    if drop.get("msrp") is None:
        out.append("msrp")
    return out


def score_all(data, today, cfg):
    ranked = []
    for d in data["drops"]:
        s, w, why, days = score_drop(d, today, int(cfg["worth_it_score"]), int(cfg["horizon_days"]))
        d["score"], d["worth_it"], d["why"] = s, w, why
        ranked.append((d, days))
    data["updated"] = today.isoformat()
    horizon = int(cfg["horizon_days"])

    def order(t):
        d, days = t
        in_window = days is not None and 0 <= days <= horizon
        return (not d["worth_it"], not in_window, -d["score"], days if days is not None else 99999)

    ranked.sort(key=order)    # worth it, then the rest of the window, then released / far out
    return ranked


def render_scores(ranked, today, cfg):
    lines = ["Drops scored %s (worth it: score >= %s and release within %s days)" % (
        today.isoformat(), cfg["worth_it_score"], cfg["horizon_days"]), ""]
    lines.append("  %2s  %5s  %-5s  %-10s  %5s  %-11s  %s" % (
        "#", "score", "worth", "release", "days", "product", "name"))
    for i, (d, days) in enumerate(ranked, 1):
        lines.append("  %2d  %5d  %-5s  %-10s  %5s  %-11s  %s%s" % (
            i, d["score"], "YES" if d["worth_it"] else "no", d.get("release") or "?",
            "" if days is None else days, d.get("product") or "", d.get("name"),
            "" if d.get("confirmed") else "  (rumour)"))
    lines.append("")
    for i, (d, _) in enumerate(ranked, 1):
        lines.append("  %d. %s" % (i, d.get("name")))
        for w in d["why"]:
            lines.append("       " + w)
        miss = missing_signals(d)
        if miss:
            lines.append("       to fill: " + ", ".join(miss))
        lines.append("       source: " + (d.get("source") or "MISSING"))
    if not ranked:
        lines.append("  no drops yet: add them with `scout.py add` (see SKILL.md).")
    lines.append("")
    lines.append("A score ranks attention. It is not a forecast and not financial advice.")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- main

def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--dir", default="cards", help="data folder (default cards)")
    common.add_argument("--today", help="pretend today is YYYY-MM-DD")
    common.add_argument("--json", action="store_true", help="machine output")
    ap = argparse.ArgumentParser(description="Drop Scout: upcoming Pokémon TCG drops, scored.")
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("sets", parents=[common], help="newest English sets on TCGdex, NEW ones flagged")
    p.add_argument("--since", help="every set released on or after YYYY-MM-DD")
    p.add_argument("--newest", type=int, default=8, help="how many sets (default 8)")
    p.add_argument("--pocket", action="store_true", help="include TCG Pocket (digital) sets")
    p.add_argument("--refresh", action="store_true", help="ignore the cache")
    p.add_argument("--no-record", action="store_true", help="do not update seen-sets.json")

    p = sub.add_parser("add", parents=[common], help="add a drop to drops.json")
    p.add_argument("--name", required=True)
    p.add_argument("--product", required=True, choices=PRODUCTS)
    p.add_argument("--release", required=True, help="YYYY-MM-DD")
    p.add_argument("--source", required=True, help="URL of the page that shows this drop")
    p.add_argument("--msrp", type=float)
    p.add_argument("--set", dest="set_name", default="")
    p.add_argument("--release-time", default="", help="e.g. 2027-02-06T09:00:00-05:00")
    p.add_argument("--confirmed", action="store_true", default=None,
                   help="an official or retailer page shows it (default: rumour)")
    p.add_argument("--rumour", dest="confirmed", action="store_false", help="with --replace: not confirmed after all")
    p.add_argument("--signal", action="append", default=[], metavar="KEY=VALUE")
    p.add_argument("--id", dest="drop_id")
    p.add_argument("--note", default="")
    p.add_argument("--replace", action="store_true",
                   help="update the drop with the same id; what you don't give again stays")

    sub.add_parser("score", parents=[common],
                   help="score every drop, write it back, print the ranking")
    return ap


def main(argv=None):
    args = build_parser().parse_args(argv)
    if not args.cmd:
        build_parser().print_help()
        return 2
    try:
        budget = None if args.cmd == "sets" else load_budget()
        with (budget.data_lock(args.dir) if budget else contextlib.nullcontext()):  # drops.json: one run at a time
            return run(args)
    except (ScoutError, ValueError, OSError) as exc:  # ValueError: card-budget's BudgetError
        sys.stderr.write("scout: %s\n" % exc)
        return 1


def run(args):
    today = today_from(args.today)
    cache_dir = os.path.join(args.dir, "cache")

    if args.cmd == "sets":
        since = parse_date(args.since, "--since") if args.since else None
        sets = recent_sets(cache_dir, newest=args.newest, since=since, pocket=args.pocket,
                           refresh=args.refresh)
        state_path = os.path.join(args.dir, "state", "seen-sets.json")
        state = read_json(state_path, None)
        first_run = state is None
        state = state or {"seen": {}}
        new = mark_new(sets, state.setdefault("seen", {}), today)
        if not args.no_record:
            state["checked"] = today.isoformat()
            write_json(state_path, state)
        if args.json:
            print(json.dumps({"checked": today.isoformat(), "first_run": first_run,
                              "new": new, "sets": sets}, indent=2, ensure_ascii=False))
        else:
            sys.stdout.write(render_sets(sets, new, first_run))
        return 0

    path = os.path.join(args.dir, "drops.json")
    data = load_drops(args.dir)

    if args.cmd == "add":
        old = next((d for d in data["drops"] if args.replace
                    and d.get("id") == (args.drop_id or slugify(args.name))), {})
        same_day = old.get("release") == args.release[:10]
        drop = dict(old, **make_drop(        # --replace keeps what you don't give again
            args.name, args.product, args.release, args.source,
            msrp=old.get("msrp") if args.msrp is None else args.msrp, set_name=args.set_name or old.get("set", ""),
            release_time=args.release_time or (old.get("release_time", "") if same_day else ""),
            confirmed=old.get("confirmed") if args.confirmed is None else args.confirmed,
            signals=dict(old.get("signals") or {}, **dict(parse_signal(s) for s in args.signal)),
            drop_id=args.drop_id, note=args.note or old.get("note", "")))
        add_drop(data, drop, today, replace=args.replace)
        write_json(path, data)
        if args.json:
            print(json.dumps(drop, indent=2, ensure_ascii=False))
        else:
            print("added %s (%s, %s, %s) to %s" % (drop["id"], drop["product"], drop["release"],
                                                   "confirmed" if drop["confirmed"] else "rumour",
                                                   path))
            miss = missing_signals(drop)
            if miss:
                print("still to fill: %s (see SKILL.md, step 3)" % ", ".join(miss))
        return 0

    # score
    cfg = load_scout_config(args.dir)
    ranked = score_all(data, today, cfg)
    write_json(path, data)
    if args.json:
        print(json.dumps({"updated": data["updated"], "worth_it_score": cfg["worth_it_score"],
                          "horizon_days": cfg["horizon_days"],
                          "drops": [dict(d, days_to_release=days) for d, days in ranked]},
                         indent=2, ensure_ascii=False))
    else:
        sys.stdout.write(render_scores(ranked, today, cfg))
    return 0


if __name__ == "__main__":
    sys.exit(main())
