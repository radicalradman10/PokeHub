#!/usr/bin/env python3
"""Stock Finder for card-skill: finds where they're available. Standard library only.

    python3 stock.py add --drop pokemon-day-2027-collection --store GameStop --url URL
    python3 stock.py check                    # every item in cards/watch.json, one GET each
    python3 stock.py check --force            # ignore the minimum interval (still one GET per URL)
    python3 stock.py show                     # the last results, no network
    python3 stock.py parse page.html --url URL   # read a saved page (tests, pages saved from the browser)
    python3 stock.py mark URL in_stock --price 14.99   # a status Claude read in your own browser

Every command takes --dir (the data folder, default cards) and --json.

How check reads a product page, in order:
  1. JSON-LD (<script type="application/ld+json">): a Product, ProductGroup (hasVariant) or a
     bare Offer, anywhere in the block or its @graph; "offers" as one Offer, a list, or an
     AggregateOffer with nested offers. availability is a schema.org ItemAvailability value.
  2. Microdata: the first itemprop="availability" (meta content, link href or text) and "price".
  Related products on the page never count, and a price that is not in US dollars is unknown.
  3. Nothing found: status unknown. Claude then reads the page in your own browser (mark).

  schema.org value                          status
  InStock, LimitedAvailability,
  OnlineOnly, InStoreOnly                   in_stock
  PreOrder, PreSale                         preorder
  BackOrder, MadeToOrder                    backorder
  OutOfStock, SoldOut, Discontinued,
  Reserved                                  out_of_stock
  (none)                                    unknown

When a product lists several offers, the best one counts (in_stock, then preorder, then
backorder, then out_of_stock) at its lowest price.

via (where a status came from): json-ld, microdata, text (the page had no schema.org
availability, or did not load: see the note; the status is unknown), blocked, browser (mark).

Politeness rules, all enforced:
  - ONE GET per URL per run, with a 2-second pause between requests, a clear User-Agent and
    a 20 s timeout. No retries.
  - HTTP 403 or 429, or a CAPTCHA / "Robot or human?" / challenge page (any code): via blocked, status
    unknown, and that store is skipped for the rest of the run. It never retries, rotates user
    agents or works around a block. A store that does not answer is skipped for the run too.
  - A URL checked less than stores.min_minutes_between_checks ago (cards/config.json, default 5)
    is not fetched again unless you pass --force.
  - A store whose page was blocked less than stores.blocked_cooldown_hours ago (default 6) is
    skipped for the run unless you pass --force.

Your price rules decide what is worth buying, at every store: the rule for the product's type
(cards/config.json, budget.max_price_by_type, set in PokeHub's Settings; a type with no rule uses
budget.per_item_max, "everything else"), read with card-budget's product_type and price_rule. The
type comes from the drop's product in cards/drops.json, else from the name. A NEW line ends with
"(within your $60.00 ETB rule)" or "(over your $60.00 ETB rule)"; the table has a RULE column, and
--json adds rule_type, rule_max and over_rule to each result (judged when shown, never stored). A page
has no max of its own: a max_price left in watch.json from before is ignored. Without
../card-budget/budget.py there is no rule and nothing is judged.

Files: reads cards/watch.json {"items": [{"drop_id","name","store","url"}]}, cards/drops.json and
cards/config.json; writes cards/stock.json {"checked", "results": [{"url","store","name",
"drop_id","status","price","checked_at","http","via", "availability", "note"}]}.
"""

import argparse
import contextlib
import datetime
import html
import importlib.util
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
BUDGET_PATH = os.path.join(HERE, "..", "card-budget", "budget.py")
UA = "card-skill/1.0 (+https://github.com/Jakeschincariol/card-skill)"
TIMEOUT = 20
PAUSE = 2.0
STATUSES = ("in_stock", "out_of_stock", "preorder", "backorder", "unknown")
RANK = {"in_stock": 0, "preorder": 1, "backorder": 2, "out_of_stock": 3}
AVAIL = {
    "instock": "in_stock", "limitedavailability": "in_stock", "onlineonly": "in_stock",
    "instoreonly": "in_stock",
    "preorder": "preorder", "presale": "preorder",
    "backorder": "backorder", "madetoorder": "backorder",
    "outofstock": "out_of_stock", "soldout": "out_of_stock", "discontinued": "out_of_stock",
    "reserved": "out_of_stock",
}
PRODUCT_TYPES = ("product", "productgroup", "individualproduct", "productmodel", "someproducts")
DEFAULT_STORES = {"check_every_minutes": 10, "min_minutes_between_checks": 5, "blocked_cooldown_hours": 6}
BLOCK_TITLES = ("robot or human", "access denied", "just a moment", "attention required",
                "pardon our interruption", "are you a robot", "are you a human", "security check",
                "too many requests", "request blocked", "verify you are human", "captcha")
BLOCK_MARKERS = ('id="px-captcha"', "id='px-captcha'", 'class="g-recaptcha"', "cf-chl-", "cf_chl_opt",
                 "_incapsula_resource", "verify you are a human", "verify you are human",
                 "press &amp; hold", "press & hold", "please enable js and disable any ad blocker")


class StockError(Exception):
    pass


class HttpError(Exception):
    """A non-2xx answer. http_get raises it so check can tell a block from a missing page."""

    def __init__(self, code, body=b""):
        Exception.__init__(self, "HTTP %d" % code)
        self.code = code
        self.body = body or b""


def http_get(url, headers=None):
    """The only network call in this tool (tests replace it). Returns the body as bytes."""
    h = {"User-Agent": UA, "Accept": "text/html,application/xhtml+xml"}
    h.update(headers or {})
    req = urllib.request.Request(url, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        try:
            body = e.read()
        except Exception:
            body = b""
        raise HttpError(e.code, body)


# ---------------------------------------------------------------- parsing

def norm_availability(value):
    """'https://schema.org/InStock' / 'schema:InStock' / 'InStock' / 'in stock' -> 'in_stock' or None."""
    if value is None:
        return None
    if isinstance(value, dict):
        value = value.get("@id") or value.get("name") or ""
    if isinstance(value, list):
        value = value[0] if value else ""
    s = str(value).strip().rstrip("/")
    s = re.split(r"[/:#]", s)[-1]
    return AVAIL.get(re.sub(r"[^a-z]", "", s.lower()))


def to_price(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return round(float(value), 2) if value > 0 else None
    if re.search(r"\d,\d{2}(?!\d)|\d \d{3}\b", str(value)):
        return None  # "1.299,99 €" or "1 299.00": decimal comma or space groups, too ambiguous to guess
    m = re.search(r"\d[\d,]*(?:\.\d+)?", str(value))
    if not m:
        return None
    try:
        v = float(m.group(0).replace(",", ""))
    except ValueError:
        return None
    return round(v, 2) if v > 0 else None


def _types(node):
    t = node.get("@type", "")
    t = t if isinstance(t, list) else [t]
    return [str(x).split("/")[-1].split(":")[-1].lower() for x in t]


def _offer_price(o):
    """The offer's price in US dollars, as your price rules are, or None."""
    spec = o.get("priceSpecification")
    for s in [o] + (spec if isinstance(spec, list) else [spec]):
        if isinstance(s, dict) and _is_usd(s.get("priceCurrency") or o.get("priceCurrency")):
            p = to_price(s.get("price")) or to_price(s.get("lowPrice"))
            if p:
                return p
    return None


def _is_usd(currency):
    return str(currency or "USD").strip().upper() in ("USD", "US$", "$")


def flatten_offers(offers):
    """One Offer, a list, or an AggregateOffer (with or without nested offers) -> list of dicts."""
    out = []
    if isinstance(offers, list):
        for o in offers:
            out.extend(flatten_offers(o))
    elif isinstance(offers, dict):
        if "offers" in offers:
            out.extend(dict({"priceCurrency": offers.get("priceCurrency")}, **o)
                       for o in flatten_offers(offers.get("offers")))
        if "availability" in offers or ("offers" not in offers and _offer_price(offers)):
            out.append(offers)
    return out


def _walk(node, found, top=True):
    """Collect (node, top) for product nodes and bare offers, in document order, through lists and
    @graph. top is False inside an ItemList (itemListElement/item)."""
    if isinstance(node, list):
        for n in node:
            _walk(n, found, top)
        return
    if not isinstance(node, dict):
        return
    types = _types(node)
    if any(t in PRODUCT_TYPES for t in types):
        found["products"].append((node, top))
    elif any(t in ("offer", "aggregateoffer") for t in types):
        found["offers"].append((node, top))
    for k in ("@graph", "mainEntity", "itemListElement", "item"):
        if k in node:
            _walk(node[k], found, top and k in ("@graph", "mainEntity"))


def _product_offers(p):
    offers = flatten_offers(p.get("offers"))
    variants = p.get("hasVariant")
    for v in (variants if isinstance(variants, list) else [variants]):
        if isinstance(v, dict):
            offers.extend(_product_offers(v))
    return offers


def _best(offers):
    """(status, price, raw availability) of the best offer, or None if none has availability."""
    best = None
    for o in offers:
        st = norm_availability(o.get("availability"))
        if st is None:
            continue
        price = _offer_price(o)
        raw = o.get("availability")
        raw = str(raw.get("@id") if isinstance(raw, dict) else raw).rstrip("/")
        raw = re.split(r"[/:#]", raw)[-1]
        cand = (RANK[st], price if price is not None else 1e12, st, price, raw)
        if best is None or cand[:2] < best[:2]:
            best = cand
    if best is None:
        return None
    return best[2], best[3], best[4]


def _ld_blocks(text):
    pat = re.compile(r"<script\b[^>]*type\s*=\s*[\"']?application/ld\+json[\"']?[^>]*>(.*?)</script\s*>", re.S | re.I)
    out, bad = [], 0
    for m in pat.finditer(text):
        raw = m.group(1).strip()
        if raw.startswith("<!--"):
            raw = raw[4:]
        if raw.endswith("-->"):
            raw = raw[:-3]
        data = None
        for cand in (raw, html.unescape(raw)):
            try:
                data = json.loads(cand, strict=False)
                break
            except ValueError:
                continue
        if data is None:
            bad += 1
        else:
            out.append(data)
    return out, bad


def parse_jsonld(text):
    blocks, bad = _ld_blocks(text)
    found = {"products": [], "offers": []}
    for b in blocks:
        _walk(b, found, top=True)
    for kind in ("products", "offers"):  # a list of related products never counts
        found[kind] = [n for n, t in found[kind] if t]
    name, price_only = None, None
    for i, p in enumerate(found["products"]):         # the first is the page's own, even when it says nothing about stock
        if i and (not name or p.get("name") != name):
            continue                    # (a review widget may describe that same product once more)
        offers = _product_offers(p)
        name = name or p.get("name")
        best = _best(offers)
        if best:
            st, price, raw = best
            return {"status": st, "price": price, "availability": raw, "name": p.get("name"), "bad_blocks": bad}
        if price_only is None:
            prices = [x for x in (_offer_price(o) for o in offers) if x]
            price_only = min(prices) if prices else None
    best = _best(flatten_offers(found["offers"]))
    if best:
        st, price, raw = best
        return {"status": st, "price": price, "availability": raw, "name": name, "bad_blocks": bad}
    return {"status": None, "price": price_only, "availability": None, "name": name, "bad_blocks": bad}


def _attr(tag, name):
    m = re.search(r"\b%s\s*=\s*(\"([^\"]*)\"|'([^']*)'|([^\s>]+))" % name, tag, re.I)
    if not m:
        return None
    return html.unescape(next(g for g in m.groups()[1:] if g is not None))


def _itemprops(text, name):
    """Each itemprop=name on the page, in order: its content or href, else the text after the tag."""
    for m in re.finditer(r"<[a-z][^>]*\bitemprop\s*=\s*[\"']?%s(?!\w)[^>]*>" % name, text, re.I):
        val = _attr(m.group(0), "content") or _attr(m.group(0), "href")
        yield html.unescape(text[m.end():m.end() + 200].split("<", 1)[0]).strip() if val is None else val.strip()


def parse_microdata(text):
    """The first product on the page, at its best offer: the products after it are related ones."""
    starts = lambda kind: [m.start() for m in re.finditer(
        r"<[^>]*\bitemtype\s*=\s*[\"']?https?://schema\.org/%s\b" % kind, text, re.I)]
    text = text[:(starts("Product")[1:] or [len(text)])[0]]
    cuts, currency = [0] + starts("Offer")[1:] + [len(text)], next(_itemprops(text, "priceCurrency"), "")
    best = _best([{"availability": next((v for v in _itemprops(part, "availability") if norm_availability(v)), None),
                   "price": next((p for p in map(to_price, _itemprops(part, "price")) if p), None),
                   "priceCurrency": next(_itemprops(part, "priceCurrency"), currency)}
                  for part in (text[a:b] for a, b in zip(cuts, cuts[1:]))])
    if best:
        return dict(zip(("status", "price", "availability"), best))
    price = next((p for p in map(to_price, _itemprops(text, "price")) if p), None)
    return {"status": None, "price": price if _is_usd(currency) else None, "availability": None}


def title_of(text):
    m = re.search(r"<title[^>]*>(.*?)</title>", text, re.S | re.I)
    return " ".join(html.unescape(m.group(1)).split()) if m else ""


def looks_blocked(text, found_status=False):
    """A robot check, CAPTCHA or challenge page instead of the product. Real product pages mention
    'captcha' in scripts all the time, so body markers only count when no availability was found."""
    t = title_of(text).lower()
    if any(b in t for b in BLOCK_TITLES):
        return True
    if found_status:
        return False
    low = text.lower()
    return any(m in low for m in BLOCK_MARKERS)


def parse_page(body, url=None):
    """Pure function: the page (bytes or str) -> {status, price, via, availability, name, note}."""
    text = body.decode("utf-8", "replace") if isinstance(body, bytes) else str(body)
    ld = parse_jsonld(text)
    note = ""
    if ld["bad_blocks"]:
        note = "%d JSON-LD block(s) did not parse" % ld["bad_blocks"]
    if ld["status"]:
        res = {"status": ld["status"], "price": ld["price"], "via": "json-ld",
               "availability": ld["availability"], "name": ld["name"] or "", "note": note}
        if looks_blocked(text, True):
            res.update(status="unknown", via="blocked", note="the page title looks like a robot check")
        return res
    md = parse_microdata(text)
    if md["status"]:
        return {"status": md["status"], "price": md["price"] or ld["price"], "via": "microdata",
                "availability": md["availability"], "name": ld["name"] or "", "note": note}
    if looks_blocked(text):
        return {"status": "unknown", "price": None, "via": "blocked", "availability": None, "name": "",
                "note": "a robot check or CAPTCHA page, not the product (%s)" % (title_of(text) or "no title")}
    return {"status": "unknown", "price": ld["price"] or md["price"], "via": "text", "availability": None,
            "name": ld["name"] or "", "note": (note + "; " if note else "") +
            "no schema.org availability on the page: check it in your browser"}


# ---------------------------------------------------------------- files

def read_json(path, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except ValueError as e:
        raise StockError("%s is not valid JSON: %s" % (path, e))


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


def load_budget(path=BUDGET_PATH):
    """card-budget's budget.py (load_config, product_type, price_rule), or None when it is not there."""
    path = os.path.abspath(path)
    if not os.path.exists(path):
        return None
    spec = importlib.util.spec_from_file_location("card_budget", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def data_lock(data_dir):
    """card-budget's lock (one run at a time on the data folder, read -> write), or none when it is not there."""
    budget = load_budget()
    return budget.data_lock(data_dir) if budget else contextlib.nullcontext()


def rule_finder(data_dir, budget=None):
    """A function: watch item or result -> its price rule {"type", "max", "words", "short"}, or None.
    The rule for its type decides at every store; a page's own max_price is not read."""
    budget = budget or load_budget()
    if budget is None:
        return lambda item: None
    cfg = budget.load_config(data_dir)
    drops = (read_json(os.path.join(data_dir, "drops.json"), {}) or {}).get("drops", [])
    product = dict((d.get("id"), d.get("product")) for d in drops if isinstance(d, dict))

    def find(item):
        ptype = budget.product_type({"product": product.get(item.get("drop_id")), "name": item.get("name") or ""})
        most, label = budget.price_rule(cfg, ptype)
        if most is None:
            return None
        if label == "per-item":                       # Settings calls it "Everything else"
            return {"type": ptype, "max": most, "words": "your %s everything-else rule" % money(most),
                    "short": "%s everything else" % money(most)}
        return {"type": ptype, "max": most, "words": "your %s %s rule" % (money(most), label),
                "short": "%s %s" % (money(most), label)}
    return find


def judge(r, rule):
    """"over" or "within" the rule, or None (no rule, or no price to judge)."""
    if not rule or not r.get("price"):
        return None
    return "over" if float(r["price"]) > float(rule["max"]) + 0.005 else "within"


def with_rule(r, find):
    rule = find(r) if find else None
    verdict = judge(r, rule)
    return dict(r, rule_type=rule["type"] if rule else None, rule_max=rule["max"] if rule else None,
                over_rule=None if verdict is None else verdict == "over")


def store_config(data_dir):
    cfg = read_json(os.path.join(data_dir, "config.json"), {})
    s = dict(DEFAULT_STORES)
    s.update((cfg or {}).get("stores") or {})
    return s


def _now(now=None):
    if now:
        return parse_time(now)
    return datetime.datetime.now().astimezone().replace(microsecond=0)


def parse_time(s):
    if isinstance(s, datetime.datetime):
        dt = s
    else:
        s = str(s).strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt


def store_name(item):
    if item.get("store"):
        return str(item["store"])
    host = urllib.parse.urlparse(item.get("url", "")).netloc.lower()
    return host[4:] if host.startswith("www.") else host


def site(r):
    """The page's site, whatever name its store has: a refusal rests the site."""
    return store_name({"url": str(r.get("url") or "")})


def money(p):
    return "" if p is None else "$" + "{:,.2f}".format(float(p))


# ---------------------------------------------------------------- the check

def check_items(items, previous, stores_cfg, now=None, force=False, pause=None, sleep=None, rule=None):
    """Check each watched URL once. Returns (results, new_lines, notes). Network only via http_get.
    rule: item -> its price rule (rule_finder), for the NEW lines."""
    now = _now(now)
    pause = PAUSE if pause is None else pause
    sleep = sleep or time.sleep
    prev = dict((r.get("url"), r) for r in (previous or {}).get("results", []) if r.get("url"))
    min_gap = float(stores_cfg.get("min_minutes_between_checks") or 0)
    cooldown = float(stores_cfg.get("blocked_cooldown_hours") or 0)

    def minutes(at):
        return (now - parse_time(at)).total_seconds() / 60.0
    results, new, notes = [], [], []
    fetched, stopped = 0, {}                      # stopped: store -> (why it is not asked, since when)
    for r in list(prev.values()) + (previous or {}).get("refused", []):     # a refusal by one page rests the whole store
        at, key = refused_at(r), site(r)
        if at and not force and key not in stopped and minutes(at) < cooldown * 60:
            stopped[key] = ("was blocked %d min ago" % minutes(at), parse_time(at))
            notes.append("skipped: %s was blocked %d min ago (cooldown %s h; --force to override)"
                         % (r["store"], minutes(at), _n(cooldown)))
    for item in items:
        url = str(item.get("url") or "").strip()
        if not url.lower().startswith(("http://", "https://")):
            notes.append("skipped %r: no http(s) url" % (item.get("name") or url))
            continue
        store = store_name(item)
        base = {"url": url, "store": store, "name": item.get("name", ""), "drop_id": item.get("drop_id", "")}
        old = prev.get(url)
        if old and old.get("checked_at") and not force and minutes(old["checked_at"]) < min_gap:
            results.append(dict(old))
            notes.append("not fetched: %s at %s, checked %d min ago (minimum %s min; --force to override)"
                         % (item.get("name") or url, store, minutes(old["checked_at"]), _n(min_gap)))
            continue
        key = site(item)
        if key in stopped:
            why, since = stopped[key]
            if old and old.get("checked_at") and parse_time(old["checked_at"]) >= since:
                results.append(dict(old))         # the refusal itself, or what you read in your browser after it
            else:                                 # since, not now: a skipped page must not make the rest longer
                results.append(dict(base, status="unknown", price=None, checked_at=since.isoformat(), http=None,
                                    via="text" if why.startswith("did not answer") else "blocked", availability=None,
                                    note="skipped: %s %s" % (store, why)))
            continue
        if fetched and pause:
            sleep(pause)
        fetched += 1
        try:
            body = http_get(url)
            res = parse_page(body, url)
            code = 200
            if res["via"] == "blocked":
                stopped[key] = ("showed a robot check earlier this run", now)
        except HttpError as e:
            code = e.code
            # on a "not found" page only the title counts: a sign-up form there can have a CAPTCHA too
            if e.code in (403, 429) or looks_blocked(e.body.decode("utf-8", "replace"), e.code in (404, 410)):
                res = {"status": "unknown", "price": None, "via": "blocked", "availability": None,
                       "note": "HTTP %d: the store refused this request; check it in your browser" % e.code}
                stopped[key] = ("refused a request (HTTP %d) earlier this run" % e.code, now)
            else:
                res = {"status": "unknown", "price": None, "via": "text", "availability": None,
                       "note": "HTTP %d%s" % (e.code, ": the page is not there (not listed yet?)"
                                              if e.code in (404, 410) else "")}
        except Exception as e:  # timeouts, DNS, resets: one try only
            code = None
            res = {"status": "unknown", "price": None, "via": "text", "availability": None,
                   "note": "no answer: %s" % (getattr(e, "reason", None) or e)}
            stopped[key] = ("did not answer earlier this run", now)
        r = dict(base)
        if not r["name"] and res.get("name"):
            r["name"] = res["name"]
        r.update(status=res["status"], price=res.get("price"), checked_at=now.isoformat(), http=code,
                 via=res["via"], availability=res.get("availability"), note=res.get("note", ""))
        results.append(r)
        line = new_line(r, old, rule(item) if rule else None)
        if line:
            new.append(line)
    return results, new, notes


def refused_at(r):
    """When the store refused this page, or None. r: a result, or one of merge's "refused"."""
    return r.get("checked_at") if r.get("via") == "blocked" else r.get("blocked_at")


def new_line(r, old, rule=None):
    if r["status"] not in ("in_stock", "preorder"):
        return None
    if old and old.get("status") == r["status"]:
        return None
    what = "in stock" if r["status"] == "in_stock" else "preorder"
    line = "NEW: %s  %s at %s%s  %s" % (what, r.get("name") or r["url"], r["store"],
                                        (", " + money(r["price"])) if r.get("price") else "", r["url"])
    verdict = judge(r, rule)
    if verdict:
        line += "  (%s %s)" % (verdict, rule["words"])
    return line


def _n(x):
    x = float(x)
    return str(int(x)) if x == int(x) else str(x)


def merge(previous, results, now):
    """Previous results with these replaced in place (by URL), unless the previous one is newer; new URLs go at
    the end."""
    out = [dict(r) for r in (previous or {}).get("results", [])]
    where = dict((r.get("url"), i) for i, r in enumerate(out))
    for r in results:
        if r["url"] in where:
            have = out[where[r["url"]]].get("checked_at")
            if not have or parse_time(have) <= parse_time(r["checked_at"]):
                out[where[r["url"]]] = r
        else:
            where[r["url"]] = len(out)
            out.append(r)
    refused = {}                      # kept apart: a page you stop watching, or read yourself, ends no rest
    for r in (previous or {}).get("refused", []) + (previous or {}).get("results", []) + list(results):
        at, key = refused_at(r), site(r)
        if at and (key not in refused or parse_time(at) > parse_time(refused[key]["blocked_at"])):
            refused[key] = {"url": r["url"], "store": r.get("store", ""), "blocked_at": at}
    return {"checked": _now(now).isoformat(), "results": out, "refused": list(refused.values())}


def table(results, find=None):
    rows = [("STORE", "ITEM", "STATUS", "PRICE", "RULE", "VIA", "CHECKED")]
    for r in results:
        when = str(r.get("checked_at") or "")[11:16]
        rule = find(r) if find else None
        verdict = judge(r, rule)
        rows.append((str(r.get("store", ""))[:16], str(r.get("name") or r.get("url"))[:48], r.get("status", ""),
                     money(r.get("price")), ("%s %s" % (verdict, rule["short"])) if verdict else "",
                     r.get("via", ""), when))
    w = [max(len(x[i]) for x in rows) for i in range(7)]
    out = ["  ".join(c.ljust(w[i]) for i, c in enumerate(row)).rstrip() for row in rows]
    for r in results:
        if r.get("note"):
            out.append("  %s: %s" % (str(r.get("store", "")), r["note"]))
    return "\n".join(out)


# ---------------------------------------------------------------- commands

def cmd_check(a):
    watch = read_json(os.path.join(a.dir, "watch.json"), None)
    if not watch or not watch.get("items"):
        raise StockError("no items in %s: add some with stock.py add (or from cards/drops.json)"
                         % os.path.join(a.dir, "watch.json"))
    path = os.path.join(a.dir, "stock.json")
    previous = read_json(path, {"results": []})
    find = rule_finder(a.dir)
    results, new, notes = check_items(watch["items"], previous, store_config(a.dir), a.now, a.force, rule=find)
    with data_lock(a.dir):        # not while fetching, so read again: another run may have saved in the meantime
        watch = read_json(os.path.join(a.dir, "watch.json"), {})
        urls = set(str(i.get("url") or "").strip() for i in watch.get("items", []))
        doc = merge(read_json(path, {}), results, a.now)
        doc["results"] = [r for r in doc["results"] if r.get("url") in urls]    # not the pages you stopped watching
        write_json(path, doc)
    if a.json:
        print(json.dumps({"checked": doc["checked"], "results": [with_rule(r, find) for r in results], "new": new,
                          "notes": notes}, indent=2, ensure_ascii=False))
    else:
        print(table(results, find))
        for n in notes:
            print(n)
        for line in new:
            print(line)
        unknown = [r for r in results if r["status"] == "unknown"]
        if unknown:
            print("%d unknown: Claude reads those pages in your own browser (read only), then stock.py mark."
                  % len(unknown))
    return 0


def cmd_show(a):
    doc = read_json(os.path.join(a.dir, "stock.json"), None)
    if not doc or not doc.get("results"):
        raise StockError("no results yet: run stock.py check")
    find = rule_finder(a.dir)
    if a.json:
        print(json.dumps(dict(doc, results=[with_rule(r, find) for r in doc["results"]]), indent=2,
                         ensure_ascii=False))
    else:
        print("Last check: %s" % doc.get("checked"))
        print(table(doc["results"], find))
    return 0


def cmd_parse(a):
    with open(a.file, "rb") as fh:
        body = fh.read()
    res = parse_page(body, a.url)
    if a.json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
    else:
        print("%s  %s  via %s%s" % (res["status"], money(res["price"]) or "no price", res["via"],
                                    ("  (%s)" % res["availability"]) if res.get("availability") else ""))
        if res.get("name"):
            print("  " + res["name"])
        if res.get("note"):
            print("  note: " + res["note"])
    return 0 if res["status"] != "unknown" else 1


def cmd_mark(a):
    if a.status not in STATUSES:
        raise StockError("status must be one of %s" % ", ".join(STATUSES))
    path = os.path.join(a.dir, "stock.json")
    previous = read_json(path, {"results": []})
    watch = read_json(os.path.join(a.dir, "watch.json"), {"items": []})
    item = next((i for i in watch.get("items", []) if i.get("url") == a.url), {"url": a.url})
    old = next((r for r in previous.get("results", []) if r.get("url") == a.url), None)
    now = _now(a.now)
    r = {"url": a.url, "store": a.store or store_name(item), "name": a.name or item.get("name", ""),
         "drop_id": item.get("drop_id", ""), "status": a.status, "price": a.price, "checked_at": now.isoformat(),
         "http": None, "via": "browser", "availability": None,
         "note": a.note or "read in your browser by Claude"}
    write_json(path, merge(previous, [r], a.now))
    find = rule_finder(a.dir)
    if a.json:
        print(json.dumps(with_rule(r, find), indent=2, ensure_ascii=False))
        return 0
    print("Marked %s at %s: %s%s (via browser)." % (r["name"] or a.url, r["store"], a.status,
                                                     (" " + money(a.price)) if a.price else ""))
    line = new_line(r, old, find(r))
    if line:
        print(line)
    return 0


def cmd_add(a):
    drops = read_json(os.path.join(a.dir, "drops.json"), {"drops": []})
    drop = next((d for d in drops.get("drops", []) if d.get("id") == a.drop), None) if a.drop else None
    name = a.name or (drop or {}).get("name") or ""
    if not name:
        raise StockError("give --name (or a --drop that is in cards/drops.json)")
    if not a.url.lower().startswith(("http://", "https://")):
        raise StockError("--url must be the product page (http or https)")
    path = os.path.join(a.dir, "watch.json")
    watch = read_json(path, {"items": []})
    items = watch.setdefault("items", [])
    item = {"drop_id": a.drop or "", "name": name, "store": a.store, "url": a.url}
    for i, old in enumerate(items):
        if old.get("url") == a.url:
            items[i] = item
            break
    else:
        items.append(item)
    write_json(path, watch)
    if a.json:
        print(json.dumps(item, indent=2, ensure_ascii=False))
    else:
        rule = rule_finder(a.dir)(item)
        print("Watching %s at %s (%s). %d item(s) in %s." % (
            name, a.store, (rule["words"] + " decides") if rule else "no price rule: card-budget is not installed",
            len(items), path))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Stock Finder (card-stock): where Pokemon TCG products are available.")
    sub = ap.add_subparsers(dest="cmd")

    def common(p):
        p.add_argument("--dir", default="cards", help="the data folder (default cards)")
        p.add_argument("--json", action="store_true")

    p = sub.add_parser("check", help="one polite GET per watched URL; writes cards/stock.json")
    common(p)
    p.add_argument("--force", action="store_true", help="ignore stores.min_minutes_between_checks")
    p.add_argument("--now", help=argparse.SUPPRESS)
    p = sub.add_parser("show", help="print the last results (no network)")
    common(p)
    p = sub.add_parser("parse", help="read a saved product page")
    common(p)
    p.add_argument("file")
    p.add_argument("--url")
    p = sub.add_parser("mark", help="record a status Claude read in your browser")
    common(p)
    p.add_argument("url")
    p.add_argument("status")
    p.add_argument("--price", type=float)
    p.add_argument("--name")
    p.add_argument("--store")
    p.add_argument("--note")
    p.add_argument("--now", help=argparse.SUPPRESS)
    p = sub.add_parser("add", help="add or replace a product page in cards/watch.json")
    common(p)
    p.add_argument("--drop", help="the drop id from cards/drops.json")
    p.add_argument("--name")
    p.add_argument("--store", required=True)
    p.add_argument("--url", required=True)
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        with data_lock(a.dir) if a.cmd in ("mark", "add") else contextlib.nullcontext():
            return {"check": cmd_check, "show": cmd_show, "parse": cmd_parse, "mark": cmd_mark,
                    "add": cmd_add}[a.cmd](a)
    except (StockError, ValueError, OSError) as e:  # ValueError: card-budget's BudgetError
        print("stock.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
