#!/usr/bin/env python3
"""Price Tracker for card-price: charts every card's price. Standard library only.

    python3 prices.py update                        # every card in cards/collection.csv + cards/watchlist.txt
    python3 prices.py update sv08.5-161 me06-141    # just these TCGdex card ids
    python3 prices.py add sealed/delta-reign-etb 77.52 --name "Delta Reign Elite Trainer Box" \\
        --kind sealed --source tcgplayer-market
    python3 prices.py show sv08.5-161               # history, a text sparkline, the quick trend
    python3 prices.py chart sv08.5-161 --svg umbreon.svg [--variant reverse-holofoil]
    python3 prices.py movers --days 7               # biggest % changes over a week

Common flags: --dir DIR (the data folder, default cards), --today YYYY-MM-DD
(pretend it is this day), --json (machine output).

cards/prices.csv, one row per printing per day per source:
    date,item_id,name,kind,variant,source,price_usd,price_eur
  kind      card (a TCGdex card id like sv08.5-161) or sealed (sealed/<slug>)
  variant   the TCGplayer variant priced: holofoil, normal, reverse-holofoil, ...
  source    tcgplayer-market   TCGplayer market price (USD) via TCGdex
            cardmarket-trend   only when TCGdex has no TCGplayer price (EUR only)
            ebay-sold, tcgplayer-sold, user, ...   rows you add yourself

update: fetches https://api.tcgdex.net/v2/en/cards/{id} for each card, takes the
TCGplayer market price of the holofoil variant if there is one, else normal,
else reverse holofoil, else any variant with a market price (a variant in
collection.csv or watchlist.txt wins, and each one you hold gets its own row),
and the Cardmarket trend in EUR for the same print (trend-holo for a reverse
holo). It skips a printing that already has today's TCGdex row, so running it
twice a day adds nothing. TCGdex refreshes prices about once a day; the tool
reuses a fetched card for up to 6 hours. A card that fails is listed and
skipped; three in a row, or a 403 or 429, end the run.

watchlist.txt: one TCGdex card id per line, an optional variant after it, # for
comments. Sealed items (sealed/...) are skipped by update: no free API prices
sealed product, so add those with `add` from sold listings you read.

show / chart / movers use the USD prices, one printing at a time. Several rows
for it on one day (three sold listings, say) are averaged into one point. show
and chart take the printing with the most prices, or --variant. With less than 7
days of history, show also prints Cardmarket's own 1-, 7- and 30-day averages
from TCGdex as a quick trend.

Prices are what recent sales averaged. They are not what you net after fees
and postage, and they do not predict tomorrow's price. Not financial advice.

Network: every call goes through http_get() (User-Agent card-skill/1.0, 20 s
timeout). On 403 or 429 the tool stops: no retries, no other user agents.
"""

import argparse
import contextlib
import csv
import datetime
import json
import math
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
HOUR = 3600
PRICE_TTL = 24 * HOUR     # show: a cached card is fine for a day
UPDATE_TTL = 6 * HOUR     # update: we want today's price

# same as card-collect/binder.py: one source per item, graded sales never mixed with raw prices
SOURCE_PREF = ["tcgplayer-market", "ebay-sold", "user"]
GRADED_RX = re.compile(r"^(PSA|BGS|CGC|SGC|TAG|ACE|BECKETT)\b", re.I)
HEADER = ["date", "item_id", "name", "kind", "variant", "source", "price_usd", "price_eur"]
VARIANT_ORDER = ("holofoil", "normal", "reverse-holofoil")
TCGDEX_SOURCES = ("tcgplayer-market", "cardmarket-trend")
SPARKS = u"▁▂▃▄▅▆▇█"


class PriceError(Exception):
    pass


class NotFound(PriceError):
    pass


class Blocked(PriceError):
    """TCGdex answered 403 or 429: the run ends here."""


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
    (5xx or no answer): retries once. Never on 403/429 (or 404)."""
    try:
        return http_get(url)
    except HttpError as exc:
        if exc.code and exc.code < 500:
            raise
        time.sleep(RETRY_WAIT)
        return http_get(url)


def fetch_json(url, cache_dir=None, ttl=PRICE_TTL, refresh=False):
    """GET JSON through the cache. Stops on 403/429; NotFound on 404."""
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
            raise Blocked("TCGdex answered %s for %s. Stopping here (no retries around a "
                          "block). Wait a while and run it again." % (exc.code, url))
        if exc.code == 404:
            raise NotFound("TCGdex has no card at %s (404). Check the id." % url)
        raise PriceError("TCGdex did not answer (%s). Try again later." % exc)
    try:
        data = json.loads(body.decode("utf-8"))
    except ValueError:
        raise PriceError("TCGdex sent something that is not JSON for %s" % url)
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


def card_url(card_id):
    return "%s/cards/%s" % (API, urllib.parse.quote(card_id))


# ---------------------------------------------------------------- prices from a card

def pricing_of(card):
    pricing = card.get("pricing") or {}
    if not pricing:
        for v in card.get("variants_detailed") or []:
            if v.get("pricing"):
                return v["pricing"]
    return pricing


def pick_price(card, prefer=None):
    """{"variant", "usd", "eur", "updated", "cardmarket"} for one TCGdex card. Pure."""
    pricing = pricing_of(card)
    tp = pricing.get("tcgplayer") or {}
    have = {}
    for k, v in tp.items():
        if isinstance(v, dict) and v.get("marketPrice"):
            have[k] = float(v["marketPrice"])
    variant = None
    for k in ([prefer] if prefer else []) + list(VARIANT_ORDER) + sorted(have):
        if k in have:
            variant = k
            break
    cm = pricing.get("cardmarket") or {}
    if variant == "reverse-holofoil":
        eur = cm.get("trend-holo") or cm.get("avg-holo")
    else:
        eur = cm.get("trend") or cm.get("avg")
    return {"variant": variant or "", "usd": have.get(variant) if variant else None,
            "eur": float(eur) if eur else None, "updated": (tp.get("updated") or "")[:10],
            "tcgplayer": tp.get(variant) if variant else None, "cardmarket": cm}


def row_for_card(card, today, prefer=None):
    """One prices.csv row for a TCGdex card, or None if TCGdex has no price for it."""
    p = pick_price(card, prefer)
    if p["usd"] is not None:
        source = "tcgplayer-market"
    elif p["eur"] is not None:
        source = "cardmarket-trend"
    else:
        return None
    return {"date": today.isoformat(), "item_id": card.get("id"), "name": card.get("name") or "",
            "kind": "card", "variant": p["variant"], "source": source,
            "price_usd": "" if p["usd"] is None else "%.2f" % p["usd"],
            "price_eur": "" if p["eur"] is None else "%.2f" % p["eur"]}


def quick_trend(card):
    """Cardmarket's own averages from TCGdex: a trend before you have history."""
    p = pick_price(card)
    cm = p["cardmarket"] or {}
    holo = "-holo" if p["variant"] == "reverse-holofoil" else ""
    vals = dict((k, cm.get(k + holo)) for k in ("avg1", "avg7", "avg30", "trend", "low"))
    out = {"eur": vals, "tcgplayer": p["tcgplayer"], "variant": p["variant"], "change_7_vs_30": None}
    if vals.get("avg7") and vals.get("avg30"):
        out["change_7_vs_30"] = 100.0 * (vals["avg7"] - vals["avg30"]) / vals["avg30"]
    return out


# ---------------------------------------------------------------- files

def parse_date(text, what="date"):
    try:
        return datetime.date.fromisoformat(str(text).strip()[:10])
    except ValueError:
        raise PriceError("%s must look like YYYY-MM-DD, got %r" % (what, text))


def read_rows(path):
    if not os.path.isfile(path):
        return []
    with open(path, encoding="utf-8-sig", newline="") as fh:
        rows = [dict((k, (v or "").strip()) for k, v in r.items() if k) for r in csv.DictReader(fh)]
    if rows and "item_id" not in rows[0]:
        raise PriceError("%s: the first line must hold the column names (item_id, ...); undo your last edit" % path)
    out = []
    for r in rows:
        if "/" in r.get("date", ""):           # Excel saves a CSV's dates as 12/24/2026
            try:
                r["date"] = datetime.datetime.strptime(r["date"], "%m/%d/%Y").date().isoformat()
            except ValueError:                  # one odd date must not stop the daily run
                sys.stderr.write("%s: left out a row, a date must look like YYYY-MM-DD: %r\n" % (path, r["date"]))
                continue
        out.append(r)
    return out


def append_rows(path, rows):
    if not rows:
        return
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    new = not os.path.isfile(path) or os.path.getsize(path) == 0
    if not new:
        with open(path, "rb") as fh:
            fh.seek(-1, os.SEEK_END)
            missing_nl = fh.read(1) not in (b"\n", b"\r")
    with open(path, "a", encoding="utf-8", newline="") as fh:
        if not new and missing_nl:
            fh.write("\n")
        w = csv.DictWriter(fh, fieldnames=HEADER, extrasaction="ignore")
        if new:
            w.writeheader()
        for r in rows:
            w.writerow(r)


def tracked_ids(data_dir):
    """[(item_id, printing)]: each printing in collection.csv (cards not sold), then watchlist.txt."""
    out = []
    for r in read_rows(os.path.join(data_dir, "collection.csv")):
        iid = r.get("item_id", "")
        if not iid or iid.startswith("sealed/") or r.get("kind", "card") not in ("", "card"):
            continue
        if r.get("status") == "sold":
            continue
        held = (iid, r.get("variant", "").lower() or None)
        if held not in out:
            out.append(held)
    seen = set(iid for iid, _ in out)
    wl = os.path.join(data_dir, "watchlist.txt")
    if os.path.isfile(wl):
        with open(wl, encoding="utf-8") as fh:
            for line in fh:
                parts = line.split("#", 1)[0].split()
                if not parts or parts[0] in seen:
                    continue
                seen.add(parts[0])
                out.append((parts[0], parts[1] if len(parts) > 1 else None))
    return out


# ---------------------------------------------------------------- series

def _num(text):
    try:
        return float(text) if text not in (None, "") else None
    except ValueError:
        return None


def series(rows, item_id, source=None, days=None, today=None):
    """[(date, usd)] one point per day (several rows on a day are averaged). Pure."""
    by_day = {}
    for r in rows:
        if r.get("item_id") != item_id or (source and r.get("source") != source):
            continue
        usd = _num(r.get("price_usd"))
        if usd is None:
            continue
        by_day.setdefault(r["date"], []).append(usd)
    pts = sorted((d, sum(v) / len(v)) for d, v in by_day.items())
    if today is not None:
        pts = [p for p in pts if p[0] <= today.isoformat()]
    if days and pts:
        end = parse_date(pts[-1][0]) if today is None else today
        start = (end - datetime.timedelta(days=days)).isoformat()
        pts = [p for p in pts if p[0] >= start]
    return pts


def one_printing(rows, item_id, variant=None):
    """The rows of one printing: `variant`, else the raw one with the most prices plus rows that name none.
    Two printings averaged into one day would show a move that never happened."""
    rows = [r for r in rows if r.get("item_id") == item_id]
    if variant is not None:
        return [r for r in rows if r.get("variant", "").lower() == variant.strip().lower()]
    raw = [r["variant"].lower() for r in rows if r.get("variant") and not GRADED_RX.match(r["variant"])]
    return [r for r in rows if r.get("variant", "").lower() in ("", max(raw, key=raw.count, default=""))] or rows


def sparkline(values):
    if not values:
        return ""
    lo, hi = min(values), max(values)
    if hi == lo:
        return SPARKS[3] * len(values)
    return "".join(SPARKS[int(round((v - lo) / (hi - lo) * (len(SPARKS) - 1)))] for v in values)


def stats(pts):
    vals = [v for _, v in pts]
    if not vals:
        return {}
    hi = max(vals)
    out = {"first": vals[0], "last": vals[-1], "high": hi, "low": min(vals), "points": len(vals),
           "from": pts[0][0], "to": pts[-1][0],
           "high_on": [d for d, v in pts if v == hi][-1],
           "change_pct": 100.0 * (vals[-1] - vals[0]) / vals[0] if vals[0] else None,
           "off_high_pct": 100.0 * (vals[-1] - hi) / hi if hi else None}
    return out


def movers(rows, days, today, top=10, min_price=0.0):
    """Biggest % changes, each printing on its own: latest price on or before today vs the last price on or
    before today - days. Items without a price that old are left out. Pure."""
    target = (today - datetime.timedelta(days=days)).isoformat()
    names, by_item, out, short = {}, {}, [], []
    for r in rows:
        names.setdefault(r.get("item_id"), r.get("name") or "")
        if r.get("source") and not GRADED_RX.match((r.get("variant") or "").strip()):
            by_item.setdefault(r.get("item_id"), []).append(r)
    for iid in sorted(k for k in by_item if k):
        src = min((r["source"] for r in by_item[iid]),
                  key=lambda s: (SOURCE_PREF.index(s) if s in SOURCE_PREF else len(SOURCE_PREF), s))
        by_variant = {}
        for r in by_item[iid]:
            by_variant.setdefault((r.get("variant") or "").lower(), []).append(r)
        for variant, mine in sorted(by_variant.items()):
            pts = series(mine, iid, source=src, today=today)
            if not pts:
                continue
            before = [p for p in pts if p[0] <= target]
            if not before:
                if iid not in short:
                    short.append(iid)
                continue
            base, last = before[-1], pts[-1]
            if last[0] == base[0] or not base[1] or last[1] < min_price:
                continue
            pct = 100.0 * (last[1] - base[1]) / base[1]
            out.append({"item_id": iid, "name": names[iid], "variant": variant, "from_date": base[0], "from": base[1],
                        "to_date": last[0], "to": last[1], "change_pct": pct})
    out.sort(key=lambda m: -abs(m["change_pct"]))
    return out[:top] if top else out, short


# ---------------------------------------------------------------- the SVG chart

def nice_ticks(lo, hi, n=5):
    """Round axis values that cover lo..hi."""
    if hi == lo:
        pad = abs(hi) * 0.1 or 1.0
        lo, hi = lo - pad, hi + pad
    raw = (hi - lo) / max(1, n - 1)
    mag = 10 ** math.floor(math.log10(raw))
    step = mag * 10
    for m in (1, 2, 5, 10):
        if m * mag >= raw:
            step = m * mag
            break
    start = math.floor(lo / step) * step
    ticks, v = [], start
    while v < hi + step * 0.999:
        ticks.append(round(v, 10))
        v += step
    return ticks


def _esc(text):
    return (str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def money(v):
    return "$" + "{:,.2f}".format(v)


def _label(v):
    if v >= 1000:
        return "$" + "{:,.0f}".format(v)
    if v >= 10:
        return "$" + ("%.0f" % v if v == int(v) else "%.1f" % v)
    return "$%.2f" % v


def svg_chart(pts, title="", width=720, height=360):
    """A line chart as an SVG string: y axis in USD, dates along the bottom. Pure."""
    if len(pts) < 2:
        raise PriceError("a chart needs at least 2 days of prices (have %d). Run update daily, "
                         "or add sold prices with `add`." % len(pts))
    left, right, top, bottom = 72, 24, 48, 48
    w, h = width - left - right, height - top - bottom
    d0 = parse_date(pts[0][0])
    xs = [(parse_date(d) - d0).days for d, _ in pts]
    span = max(1, xs[-1])
    vals = [v for _, v in pts]
    ticks = nice_ticks(min(vals), max(vals))
    y_lo, y_hi = ticks[0], ticks[-1]

    def X(x):
        return left + w * x / float(span)

    def Y(v):
        return top + h - h * (v - y_lo) / float(y_hi - y_lo)

    out = ['<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d" '
           'font-family="-apple-system, Segoe UI, Helvetica, Arial, sans-serif">' % (
               width, height, width, height),
           '<rect width="100%" height="100%" fill="#ffffff"/>']
    if title:
        out.append('<text x="%d" y="28" font-size="16" font-weight="600" fill="#111827">%s</text>'
                   % (left, _esc(title)))
    for t in ticks:
        y = Y(t)
        out.append('<line x1="%d" y1="%.1f" x2="%d" y2="%.1f" stroke="#e5e7eb" stroke-width="1"/>'
                   % (left, y, left + w, y))
        out.append('<text x="%d" y="%.1f" font-size="12" fill="#6b7280" text-anchor="end">%s</text>'
                   % (left - 8, y + 4, _esc(_label(t))))
    out.append('<line x1="%d" y1="%d" x2="%d" y2="%d" stroke="#9ca3af" stroke-width="1"/>' % (
        left, top + h, left + w, top + h))
    idx = sorted(set([0, len(pts) // 2, len(pts) - 1]))
    for i in idx:
        anchor = "start" if i == 0 else ("end" if i == len(pts) - 1 else "middle")
        out.append('<text x="%.1f" y="%d" font-size="12" fill="#6b7280" text-anchor="%s">%s</text>'
                   % (X(xs[i]), top + h + 20, anchor, pts[i][0]))
    path = " ".join("%s%.1f,%.1f" % ("M" if i == 0 else "L", X(x), Y(v))
                    for i, (x, v) in enumerate(zip(xs, vals)))
    out.append('<path d="%s" fill="none" stroke="#2563eb" stroke-width="2.5" '
               'stroke-linejoin="round" stroke-linecap="round"/>' % path)
    if len(pts) <= 60:
        for x, v in zip(xs, vals):
            out.append('<circle cx="%.1f" cy="%.1f" r="3" fill="#2563eb"/>' % (X(x), Y(v)))
    last_x, last_v = X(xs[-1]), vals[-1]
    out.append('<text x="%.1f" y="%.1f" font-size="12" font-weight="600" fill="#111827" '
               'text-anchor="end">%s</text>' % (last_x, Y(last_v) - 10, _esc(money(last_v))))
    out.append("</svg>")
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- commands

def do_update(data_dir, ids, today, refresh=False):
    """Fetch and append today's rows. Returns {"added", "skipped", "failed"}. A card that fails is noted and
    skipped; a refusal (Blocked) or three failures in a row end the run."""
    path = os.path.join(data_dir, "prices.csv")
    done = set((r["item_id"], r.get("variant", "").lower()) for r in read_rows(path)
               if r.get("date") == today.isoformat() and r.get("source") in TCGDEX_SOURCES)
    cache_dir = os.path.join(data_dir, "cache")
    added, skipped, failed, in_a_row, cards, bad = [], [], [], 0, {}, set()    # each card is asked for once a run
    try:
        for iid, prefer in ids:
            if iid.startswith("sealed/"):
                skipped.append((iid, "sealed: add its price with `add`"))
                continue
            if (iid, prefer) in done or (not prefer and any(i == iid for i, _ in done)):
                skipped.append((iid, "already has today's row"))
                continue
            if iid in bad:
                continue
            try:
                if iid not in cards:
                    cards[iid] = fetch_json(card_url(iid), cache_dir, UPDATE_TTL, refresh)
                row = row_for_card(cards[iid], today, prefer)
            except Blocked:
                raise
            except (PriceError, ValueError, AttributeError, TypeError) as exc:
                bad.add(iid)
                failed.append((iid, str(exc) if isinstance(exc, PriceError)
                               else "TCGdex sent something this tool can't read (%s)" % exc))
                in_a_row = 0 if isinstance(exc, NotFound) else in_a_row + 1
                if in_a_row == 3:
                    raise PriceError("3 cards in a row failed (the last: %s). Stopping here: run it again later." % exc)
                continue
            in_a_row = 0
            if row is None:
                failed.append((iid, "TCGdex has no price for it"))
            elif (iid, row["variant"]) in done:      # TCGdex lacks your printing, and the one it has is saved
                skipped.append((iid, "already has today's row"))
            else:
                added.append(row)
                done.add((iid, row["variant"]))
    finally:
        append_rows(path, added)    # keep what we got even if TCGdex stops us halfway
    return {"added": added, "skipped": skipped, "failed": failed}


def make_manual_row(item_id, price, name, kind, source, date, eur=None, variant=""):
    if kind not in ("card", "sealed"):
        raise PriceError("--kind is card or sealed")
    if kind == "sealed" and not item_id.startswith("sealed/"):
        raise PriceError("sealed item ids look like sealed/<slug>, e.g. sealed/delta-reign-etb")
    if price is None or price <= 0:
        raise PriceError("the price must be above 0")
    if not source or "," in source:
        raise PriceError("--source is one word like ebay-sold, tcgplayer-sold or user")
    return {"date": date.isoformat(), "item_id": item_id, "name": name or "", "kind": kind,
            "variant": variant or "", "source": source, "price_usd": "%.2f" % price,
            "price_eur": "" if eur is None else "%.2f" % eur}


def render_show(item_id, rows, pts, trend, only=""):
    lines = []
    name = next((r["name"] for r in reversed(rows) if r.get("name")), "")
    lines.append("%s%s" % (item_id, "  " + name if name else ""))
    if rows:
        lines.append("")
        lines.append("  %-10s %-17s %-16s %10s %10s" % ("date", "source", "variant", "USD", "EUR"))
        for r in rows[-30:]:
            lines.append("  %-10s %-17s %-16s %10s %10s" % (
                r["date"], r.get("source", "")[:17], r.get("variant", "")[:16],
                r.get("price_usd", ""), r.get("price_eur", "")))
        if len(rows) > 30:
            lines.append("  (%d older rows not shown)" % (len(rows) - 30))
    else:
        lines.append("  no rows in prices.csv yet")
    if pts:
        st = stats(pts)
        lines.append("")
        lines.append("  %s  %s to %s, %d day(s)%s" % (sparkline([v for _, v in pts]), st["from"],
                                                      st["to"], st["points"], only))
        msg = "  first %s, last %s, high %s (%s), low %s" % (
            money(st["first"]), money(st["last"]), money(st["high"]), st["high_on"],
            money(st["low"]))
        if st["change_pct"] is not None and st["points"] > 1:
            msg += ", change %+.1f%%" % st["change_pct"]
        lines.append(msg)
        if st["off_high_pct"]:
            lines.append("  %.1f%% under its high" % -st["off_high_pct"])
    if trend:
        e = trend["eur"]
        lines.append("")
        lines.append("  Quick trend (Cardmarket via TCGdex, EUR, %s):" % (trend["variant"] or "card"))
        lines.append("    1-day avg %s   7-day avg %s   30-day avg %s   trend %s" % tuple(
            "%.2f" % e[k] if e.get(k) else "n/a" for k in ("avg1", "avg7", "avg30", "trend")))
        if trend["change_7_vs_30"] is not None:
            lines.append("    7-day vs 30-day average: %+.1f%% (%s)" % (
                trend["change_7_vs_30"], "rising" if trend["change_7_vs_30"] > 0 else "falling"))
        tp = trend.get("tcgplayer") or {}
        if tp:
            lines.append("    TCGplayer today: market %s, low %s, mid %s" % tuple(
                money(tp[k]) if tp.get(k) else "n/a" for k in ("marketPrice", "lowPrice",
                                                               "midPrice")))
    lines.append("")
    lines.append("Past prices do not predict the next one. Not financial advice.")
    return "\n".join(lines) + "\n"


def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--dir", default="cards", help="data folder (default cards)")
    common.add_argument("--today", help="pretend today is YYYY-MM-DD")
    common.add_argument("--json", action="store_true", help="machine output")
    ap = argparse.ArgumentParser(description="Price Tracker: every card's price, charted.")
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("update", parents=[common], help="today's TCGdex prices -> prices.csv")
    p.add_argument("ids", nargs="*", help="TCGdex card ids (default: collection + watchlist)")
    p.add_argument("--refresh", action="store_true", help="ignore the cache")

    p = sub.add_parser("add", parents=[common], help="add a price you read yourself")
    p.add_argument("item_id")
    p.add_argument("price", type=float, help="USD")
    p.add_argument("--name", default="")
    p.add_argument("--kind", choices=["card", "sealed"])
    p.add_argument("--source", default="user", help="ebay-sold, tcgplayer-sold, user, ...")
    p.add_argument("--date", help="the day of the sale (default today)")
    p.add_argument("--eur", type=float)
    p.add_argument("--variant", default="")

    p = sub.add_parser("show", parents=[common], help="history + sparkline + quick trend")
    p.add_argument("item_id")
    p.add_argument("--days", type=int)
    p.add_argument("--source")
    p.add_argument("--variant", help="one printing (default: the one with the most prices)")
    p.add_argument("--no-fetch", action="store_true", help="do not ask TCGdex for the quick trend")

    p = sub.add_parser("chart", parents=[common], help="an SVG line chart")
    p.add_argument("item_id")
    p.add_argument("--svg", required=True, help="output file")
    p.add_argument("--days", type=int)
    p.add_argument("--source")
    p.add_argument("--variant", help="one printing (default: the one with the most prices)")
    p.add_argument("--title")

    p = sub.add_parser("movers", parents=[common], help="biggest percent changes")
    p.add_argument("--days", type=int, default=7)
    p.add_argument("--top", type=int, default=10)
    p.add_argument("--min-price", type=float, default=0.0, help="ignore items under this USD")
    return ap


def main(argv=None):
    ap = build_parser()
    args = ap.parse_args(argv)
    if not args.cmd:
        ap.print_help()
        return 2
    try:
        return run(args)
    except (PriceError, OSError) as exc:
        sys.stderr.write("prices: %s%s\n" % (exc, " (close the file if it is open in Excel, then run this again)"
                                             if isinstance(exc, OSError) else ""))
        return 1


def run(args):
    today = parse_date(args.today, "--today") if args.today else datetime.date.today()
    path = os.path.join(args.dir, "prices.csv")

    if args.cmd == "update":
        ids = tracked_ids(args.dir)
        if args.ids:       # the printings you hold of each, else the one TCGdex prices first
            ids = sum(([t for t in ids if t[0] == i] or [(i, None)] for i in args.ids), [])
        if not ids:
            raise PriceError("nothing to update: give card ids, or list them in %s/watchlist.txt "
                             "or %s/collection.csv" % (args.dir, args.dir))
        res = do_update(args.dir, ids, today, args.refresh)
        if args.json:
            print(json.dumps(res, indent=2, ensure_ascii=False))
            return 0
        for r in res["added"]:
            print("  %-13s %-26s %-16s %10s  %s" % (
                r["item_id"], r["name"][:26], r["variant"],
                money(float(r["price_usd"])) if r["price_usd"] else "EUR " + r["price_eur"],
                ("EUR " + r["price_eur"]) if r["price_usd"] and r["price_eur"] else ""))
        for iid, why in res["skipped"]:
            print("  %-13s skipped: %s" % (iid, why))
        for iid, why in res["failed"]:
            print("  %-13s FAILED: %s" % (iid, why))
        print("%d row(s) added to %s for %s." % (len(res["added"]), path, today.isoformat()))
        return 0

    rows = read_rows(path)

    if args.cmd == "add":
        kind = args.kind or ("sealed" if args.item_id.startswith("sealed/") else "card")
        date = parse_date(args.date, "--date") if args.date else today
        name = args.name or next((r["name"] for r in rows if r["item_id"] == args.item_id), "")
        row = make_manual_row(args.item_id, args.price, name, kind, args.source, date,
                              eur=args.eur, variant=args.variant)
        append_rows(path, [row])
        if args.json:
            print(json.dumps(row, indent=2, ensure_ascii=False))
        else:
            print("added %s %s $%s (%s) to %s" % (row["date"], row["item_id"], row["price_usd"],
                                                 row["source"], path))
        return 0

    if args.cmd in ("show", "chart"):
        of = [r for r in rows if not args.source or r.get("source") == args.source]
        held = next((v for i, v in tracked_ids(args.dir) if i == args.item_id and v and one_printing(of, i, v)), None)
        one = one_printing(of, args.item_id, held if args.variant is None else args.variant)
        named = set(r.get("variant", "").lower() for r in rows if r["item_id"] == args.item_id) - {""}
        which = next((r["variant"] for r in one if r.get("variant")), "") if len(named) > 1 else ""
        pts = series(one, args.item_id, args.source, args.days, today)

    if args.cmd == "show":
        mine = sorted((r for r in rows if r["item_id"] == args.item_id
                       and (not args.source or r.get("source") == args.source)),
                      key=lambda r: r["date"])
        trend = None
        if len(pts) < 7 and not args.no_fetch and not args.item_id.startswith("sealed/"):
            try:
                card = fetch_json(card_url(args.item_id), os.path.join(args.dir, "cache"), PRICE_TTL)
                trend = quick_trend(card)
            except PriceError as exc:
                sys.stderr.write("quick trend unavailable: %s\n" % exc)
        if args.json:
            print(json.dumps({"item_id": args.item_id, "rows": mine, "series": pts,
                              "stats": stats(pts), "sparkline": sparkline([v for _, v in pts]),
                              "quick_trend": trend}, indent=2, ensure_ascii=False))
        else:
            sys.stdout.write(render_show(args.item_id, mine, pts, trend, which and " of %s" % which))
        return 0

    if args.cmd == "chart":
        name = next((r["name"] for r in rows if r["item_id"] == args.item_id and r["name"]), "")
        title = args.title or "%s%s%s, USD" % (name + " " if name else "", "(" + args.item_id + ")", which and " " + which)
        svg = svg_chart(pts, title)
        folder = os.path.dirname(args.svg)
        if folder:
            os.makedirs(folder, exist_ok=True)
        with open(args.svg, "w", encoding="utf-8") as fh:
            fh.write(svg)
        if args.json:
            print(json.dumps({"svg": args.svg, "points": len(pts)}))
        else:
            print("wrote %s (%d points, %s to %s)" % (args.svg, len(pts), pts[0][0], pts[-1][0]))
        return 0

    # movers
    found, short = movers(rows, args.days, today, args.top, args.min_price)
    if args.json:
        print(json.dumps({"days": args.days, "today": today.isoformat(), "movers": found,
                          "not_enough_history": short}, indent=2, ensure_ascii=False))
        return 0
    print("Biggest moves over %d days, to %s (USD)" % (args.days, today.isoformat()))
    print("")
    for m in found:
        print("  %+7.1f%%  %-26s %-30s %s (%s) -> %s (%s)" % (
            m["change_pct"], m["item_id"][:26], (m["name"][:30] + " " + m["variant"]).strip(), money(m["from"]), m["from_date"],
            money(m["to"]), m["to_date"]))
    if not found:
        print("  nothing to compare yet")
    if short:
        print("")
        print("  %d item(s) have no price from %d days ago yet: %s" % (
            len(short), args.days, ", ".join(short[:8]) + (" ..." if len(short) > 8 else "")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
