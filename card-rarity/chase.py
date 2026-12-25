#!/usr/bin/env python3
"""Rarity Checker for card-rarity: spots the chase cards in a Pokémon TCG set.
Standard library only.

    python3 chase.py tiers sv08.5                     # how many cards in each rare tier (no prices)
    python3 chase.py set sv08.5 --top 10              # the chase cards, ranked by TCGplayer market price
    python3 chase.py set me06 --tiers "Special illustration rare" "Mega Hyper Rare"
    python3 chase.py ev sv08.5 --rates rates.json --pack-price 4.99   # expected value per pack

Common flags: --dir DIR (the data folder, default cards; the cache lives in
DIR/cache), --json (machine output), --refresh (ignore the cache).

Data: TCGdex (https://api.tcgdex.net, free, no key).
  /v2/en/sets/{id}                               name, release date, cardCount.official
  /v2/en/cards?set.id=eq:{id}&rarity=eq:{tier}   the cards in one rarity tier
  /v2/en/cards/{id}                              rarity and prices: TCGplayer (USD,
                                                 market price per variant) and
                                                 Cardmarket (EUR: avg, trend, avg1/7/30)
Rarity strings are TCGdex's own, case and all ("Special illustration rare",
"Hyper rare", "Ultra Rare", "Double rare", "ACE SPEC Rare", ...). The full list
is at https://api.tcgdex.net/v2/en/rarities. Set lists and tier lists are
cached 7 days, card prices 24 hours, in DIR/cache/tcgdex/. Pricing a set costs
one request per card the first time (about 80 for Prismatic Evolutions), with a
short pause between requests.

Secret rare: a card numbered above the set's official count (161/131).

Price: the TCGplayer market price of the holofoil variant if there is one,
else normal, else reverse holofoil, else any variant with a market price.
Market price is what recent sales averaged, not what you would net after
fees and postage.

Expected value per pack (ev): the sum over rarity tiers of
    (chance of that tier per pack) x (average market price of the cards in it).
Pull rates come from YOUR rates file. Nobody publishes official odds: the
example file holds community ESTIMATES with their source. EV counts only the
tiers in the file, so the commons, uncommons and reverse holos that fill the
rest of the pack are left out. Most packs hold none of the hits: the typical
pack is worth far less than the EV. Not financial advice.

Network: every call goes through http_get() (User-Agent card-skill/1.0, 20 s
timeout). On 403 or 429 the tool stops: no retries, no other user agents.
"""

import argparse
import contextlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.tcgdex.net/v2/en"
UA = "card-skill/1.0 (+https://github.com/Jakeschincariol/card-skill)"
TIMEOUT = 20
PAUSE = 0.3
RETRY_WAIT = 2.0   # one retry when TCGdex answers 5xx
DAY = 86400
SET_TTL = 7 * DAY
PRICE_TTL = DAY

# rarest first; the default tiers `set` looks at (modern and Mega Evolution sets)
CHASE_TIERS = ["Mega Hyper Rare", "Hyper rare", "Special illustration rare", "Mega Attack Rare",
               "Black White Rare", "Secret Rare", "Shiny Ultra Rare", "Illustration rare",
               "Ultra Rare", "Shiny rare", "ACE SPEC Rare", "Double rare"]
VARIANT_ORDER = ("holofoil", "normal", "reverse-holofoil")


class ChaseError(Exception):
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
    """api.tcgdex.net/v2/en/cards/sv08.5-161 -> en_cards_sv08.5-161.json (the same in every card tool)."""
    p = urllib.parse.urlparse(url)
    raw = p.path.replace("/v2/", "", 1)
    if p.query:
        raw += "_" + urllib.parse.unquote(p.query)
    return re.sub(r"[^A-Za-z0-9.=-]+", "_", raw).strip("_") + ".json"


def _get_once_more(url):
    """http_get, with ONE more try after RETRY_WAIT seconds when TCGdex is briefly down
    (5xx or no connection). Never for 403/429/404."""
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
            raise ChaseError("TCGdex answered %s for %s. Stopping here (no retries around a "
                             "block). Wait a while and run it again." % (exc.code, url))
        if exc.code == 404:
            raise ChaseError("TCGdex has nothing at %s (404). Check the id." % url)
        if have:
            try:
                with open(path, "rb") as fh:
                    data = json.loads(fh.read().decode("utf-8"))
                sys.stderr.write("TCGdex did not answer (%s); using the cached copy.\n" % exc)
                return data
            except (ValueError, OSError):
                pass
        raise ChaseError("TCGdex did not answer (%s). Try again later." % exc)
    try:
        data = json.loads(body.decode("utf-8"))
    except ValueError:
        raise ChaseError("TCGdex sent something that is not JSON for %s" % url)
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


def set_url(set_id):
    return "%s/sets/%s" % (API, urllib.parse.quote(set_id))


def tier_url(set_id, tier):
    return "%s/cards?set.id=eq:%s&rarity=eq:%s" % (API, urllib.parse.quote(set_id),
                                                   urllib.parse.quote(tier))


def card_url(card_id):
    return "%s/cards/%s" % (API, urllib.parse.quote(card_id))


# ---------------------------------------------------------------- logic

def pick_price(card):
    """The card's price: {"variant", "usd", "eur", "updated"}. Holofoil first, then normal,
    then reverse holofoil, then any variant with a TCGplayer market price."""
    pricing = card.get("pricing") or {}
    if not pricing:
        for v in card.get("variants_detailed") or []:
            if v.get("pricing"):
                pricing = v["pricing"]
                break
    tp = pricing.get("tcgplayer") or {}
    have = {}
    for k, v in tp.items():
        if isinstance(v, dict) and v.get("marketPrice"):
            have[k] = float(v["marketPrice"])
    variant = None
    for k in list(VARIANT_ORDER) + sorted(have):
        if k in have:
            variant = k
            break
    cm = pricing.get("cardmarket") or {}
    if variant == "reverse-holofoil":
        eur = cm.get("trend-holo") or cm.get("avg-holo")
    else:
        eur = cm.get("trend") or cm.get("avg")
    return {"variant": variant or "", "usd": have.get(variant) if variant else None,
            "eur": float(eur) if eur else None, "updated": (tp.get("updated") or "")[:10]}


def local_number(local_id):
    m = re.match(r"^0*(\d+)$", str(local_id or ""))
    return int(m.group(1)) if m else None


def is_secret(local_id, official):
    """True when the card number is above the set's official count (161/131)."""
    n = local_number(local_id)
    return bool(n is not None and official and n > int(official))


def rank_cards(cards, top=None):
    """Highest TCGplayer market price first; cards without a price go last."""
    out = sorted(cards, key=lambda c: (c.get("usd") is None, -(c.get("usd") or 0), c.get("id")))
    return out[:top] if top else out


def tier_average(cards):
    prices = [c["usd"] for c in cards if c.get("usd") is not None]
    if not prices:
        return None, 0
    return sum(prices) / len(prices), len(prices)


def chance_per_pack(rate):
    """A rates-file entry -> chance per pack (0..1) or None. {"one_in": 45} or {"per_pack": 0.022}."""
    if rate is None:
        return None
    if isinstance(rate, (int, float)):
        return float(rate) if rate < 1 else 1.0 / float(rate)
    if rate.get("per_pack") is not None:
        p = float(rate["per_pack"])
        if not 0 < p <= 1:
            raise ChaseError("per_pack must be above 0 and at most 1, not %s" % rate["per_pack"])
        return p
    if rate.get("one_in"):
        if float(rate["one_in"]) < 1:
            raise ChaseError("one_in must be 1 or more, not %s" % rate["one_in"])
        return 1.0 / float(rate["one_in"])
    return None


def expected_value(tiers, rates):
    """tiers: {tier: [priced card dicts]}; rates: {tier: entry}. Pure.
    -> {"rows": [...], "ev": float, "left_out": [tier names without a rate or a price]}"""
    rows, total, left = [], 0.0, []
    for tier, rate in rates.items():
        p = chance_per_pack(rate)
        cards = tiers.get(tier) or []
        avg, priced = tier_average(cards)
        row = {"tier": tier, "cards": len(cards), "priced": priced, "avg_usd": avg,
               "chance": p, "one_in": (1.0 / p) if p else None, "ev_usd": None}
        if p is None:
            left.append("%s (no published rate)" % tier)
        elif avg is None:
            left.append("%s (no cards with a price)" % tier)
        else:
            row["ev_usd"] = p * avg
            total += row["ev_usd"]
        rows.append(row)
    return {"rows": rows, "ev": total, "left_out": left}


# ---------------------------------------------------------------- fetching a set

def load_set(set_id, cache_dir, refresh=False):
    s = fetch_json(set_url(set_id), cache_dir, SET_TTL, refresh)
    count = s.get("cardCount") or {}
    return {"id": s.get("id") or set_id, "name": s.get("name") or set_id,
            "release": s.get("releaseDate") or "", "official": count.get("official"),
            "total": count.get("total")}


def tier_members(set_id, tier, cache_dir, refresh=False):
    data = fetch_json(tier_url(set_id, tier), cache_dir, SET_TTL, refresh)
    return data if isinstance(data, list) else []


def price_cards(members, tier, official, cache_dir, refresh=False):
    out = []
    for m in members:
        card = fetch_json(card_url(m["id"]), cache_dir, PRICE_TTL, refresh)
        price = pick_price(card)
        out.append({"id": m["id"], "name": card.get("name") or m.get("name"),
                    "local_id": m.get("localId") or card.get("localId"),
                    "rarity": card.get("rarity") or tier,
                    "secret": is_secret(m.get("localId") or card.get("localId"), official),
                    "variant": price["variant"], "usd": price["usd"], "eur": price["eur"],
                    "updated": price["updated"]})
    return out


def scan_set(set_id, tiers, cache_dir, refresh=False, prices=True):
    info = load_set(set_id, cache_dir, refresh)
    found = {}
    for tier in tiers:
        members = tier_members(set_id, tier, cache_dir, refresh)
        if not members:
            continue
        if prices:
            found[tier] = price_cards(members, tier, info["official"], cache_dir, refresh)
        else:
            found[tier] = [{"id": m["id"], "name": m.get("name"), "local_id": m.get("localId"),
                            "secret": is_secret(m.get("localId"), info["official"])}
                           for m in members]
    return info, found


# ---------------------------------------------------------------- output

def _money(x):
    return "" if x is None else "{:,.2f}".format(x)


def header(info):
    secret = (info["total"] or 0) - (info["official"] or 0)
    return "%s (%s), released %s: %s official cards + %d numbered above (%s in all)" % (
        info["name"], info["id"], info["release"] or "?", info["official"], secret, info["total"])


def render_set(info, found, top):
    cards = [c for cs in found.values() for c in cs]
    ranked = rank_cards(cards, top)
    dates = sorted(set(c["updated"] for c in cards if c.get("updated")))
    lines = [header(info),
             "Rare tiers on TCGdex: " + (", ".join("%s %d" % (t, len(c)) for t, c in found.items())
                                         or "none of the tiers asked for"),
             "Top %d by TCGplayer market price (USD), via TCGdex%s" % (
                 len(ranked), ", prices updated %s" % dates[-1] if dates else ""), ""]
    lines.append("  %2s  %-13s %-26s %-26s %-8s %10s  %s" % ("#", "card", "name", "rarity",
                                                              "number", "market $", ""))
    for i, c in enumerate(ranked, 1):
        lines.append("  %2d  %-13s %-26s %-26s %-8s %10s  %s" % (
            i, c["id"], (c["name"] or "")[:26], (c["rarity"] or "")[:26],
            "%s/%s" % (c["local_id"], info["official"]), _money(c["usd"]) or "no price",
            "SECRET" if c["secret"] else ""))
    lines.append("")
    lines.append("Market price is the recent sales average on TCGplayer, not what you net after "
                 "fees. Check the live listing before you buy or sell.")
    return "\n".join(lines) + "\n"


def render_ev(info, result, rates_doc, pack_price):
    lines = ["Expected value per pack: %s (%s)" % (info["name"], info["id"]),
             "Pull rates: %s" % (rates_doc.get("label") or "from your rates file"),
             "Source: %s" % (rates_doc.get("source") or "not given"),
             "Prices: TCGplayer market via TCGdex (average of every card in the tier)", ""]
    lines.append("  %-26s %5s %6s %10s %7s %10s" % ("tier", "cards", "priced", "avg $", "1 in",
                                                    "EV $/pack"))
    for r in result["rows"]:
        lines.append("  %-26s %5d %6d %10s %7s %10s" % (
            r["tier"][:26], r["cards"], r["priced"], _money(r["avg_usd"]),
            "%.0f" % r["one_in"] if r["one_in"] else "?",
            "%.3f" % r["ev_usd"] if r["ev_usd"] is not None else "left out"))
    lines.append("  %-26s %41s" % ("total (these tiers only)", "%.2f" % result["ev"]))
    lines.append("")
    if pack_price:
        lines.append("Pack price %s: the hits average $%.2f a pack, %.0f%% of what you pay." % (
            "$%.2f" % pack_price, result["ev"], 100.0 * result["ev"] / pack_price))
    if result["left_out"]:
        lines.append("Left out: " + "; ".join(result["left_out"]))
    lines.append("This is an average over many packs. Most packs hold none of these cards, and "
                 "market price is not what you net after fees. Not financial advice.")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- main

def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--dir", default="cards", help="data folder (default cards)")
    common.add_argument("--json", action="store_true", help="machine output")
    common.add_argument("--refresh", action="store_true", help="ignore the cache")
    ap = argparse.ArgumentParser(description="Rarity Checker: the chase cards in a set.")
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("tiers", parents=[common], help="cards per rare tier, no prices")
    p.add_argument("set_id")
    p.add_argument("--tiers", nargs="+", default=CHASE_TIERS)

    p = sub.add_parser("set", parents=[common], help="the chase cards ranked by market price")
    p.add_argument("set_id")
    p.add_argument("--top", type=int, default=10)
    p.add_argument("--tiers", nargs="+", default=CHASE_TIERS,
                   help="TCGdex rarity names (default: every tier above Rare)")

    p = sub.add_parser("ev", parents=[common], help="expected value per pack")
    p.add_argument("set_id")
    p.add_argument("--rates", required=True, help="pull-rate file (see rates.example.json)")
    p.add_argument("--pack-price", type=float, default=None, help="what one pack costs you")
    return ap


def main(argv=None):
    ap = build_parser()
    args = ap.parse_args(argv)
    if not args.cmd:
        ap.print_help()
        return 2
    try:
        return run(args)
    except ChaseError as exc:
        sys.stderr.write("chase: %s\n" % exc)
        return 1


def run(args):
    cache_dir = os.path.join(args.dir, "cache")
    if args.cmd == "tiers":
        info, found = scan_set(args.set_id, args.tiers, cache_dir, args.refresh, prices=False)
        counts = dict((t, len(c)) for t, c in found.items())
        if args.json:
            print(json.dumps({"set": info, "tiers": counts}, indent=2, ensure_ascii=False))
        else:
            print(header(info))
            for t, n in counts.items():
                secret = sum(1 for c in found[t] if c["secret"])
                print("  %-26s %3d cards%s" % (t, n, ("  (%d numbered above %s)" % (
                    secret, info["official"])) if secret else ""))
        return 0

    if args.cmd == "set":
        info, found = scan_set(args.set_id, args.tiers, cache_dir, args.refresh)
        if args.json:
            cards = [c for cs in found.values() for c in cs]
            print(json.dumps({"set": info, "tiers": dict((t, len(c)) for t, c in found.items()),
                              "top": rank_cards(cards, args.top)}, indent=2, ensure_ascii=False))
        else:
            sys.stdout.write(render_set(info, found, args.top))
        return 0

    # ev
    if not os.path.isfile(args.rates):
        raise ChaseError("no rates file at %s (see rates.example.json)" % args.rates)
    with open(args.rates, encoding="utf-8") as fh:
        try:
            rates_doc = json.load(fh)
        except ValueError as exc:
            raise ChaseError("%s is not valid JSON: %s" % (args.rates, exc))
    rates = rates_doc.get("rates") or {}
    if not rates:
        raise ChaseError("%s has no \"rates\" (see rates.example.json)" % args.rates)
    if rates_doc.get("set") and rates_doc["set"] != args.set_id:
        sys.stderr.write("note: %s holds rates for %s, not %s. Pull rates differ by set.\n" % (
            args.rates, rates_doc["set"], args.set_id))
    info, found = scan_set(args.set_id, list(rates), cache_dir, args.refresh)
    result = expected_value(found, rates)
    if args.json:
        out = dict(result, set=info, pack_price=args.pack_price, source=rates_doc.get("source"))
        if args.pack_price:
            out["ev_pct_of_pack_price"] = 100.0 * result["ev"] / args.pack_price
        print(json.dumps(out, indent=2, ensure_ascii=False))
    else:
        sys.stdout.write(render_ev(info, result, rates_doc, args.pack_price))
    return 0


if __name__ == "__main__":
    sys.exit(main())
