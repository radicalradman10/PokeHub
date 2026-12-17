#!/usr/bin/env python3
"""Fake listing check for card-fake. Standard library only.

Two jobs:

  listing   scores a listing 0-100 for fake / scam risk and lists every red
            flag with its weight and the reason
  number    checks a collector number against the real set on TCGdex: is
            that number possible, is it a secret rare, and is the card at
            that number the one the listing names

    python3 fakecheck.py listing cards/listing.json
    python3 fakecheck.py listing --title "Umbreon ex 161/131 Prismatic Evolutions" --price 189.99 \\
        --market 1077.81 --seller-feedback 2 --seller-age-days 9 --text "Zelle only" --set sv08.5
    python3 fakecheck.py listing --title "Prismatic Evolutions ETB" --price 54 --sealed \\
        --ships-from "Hong Kong" --offline
    python3 fakecheck.py number "161/131" --set sv08.5 --name "Umbreon ex"
    python3 fakecheck.py number "TG05/TG30" --set swsh9tg
    python3 fakecheck.py number 161 --set "Prismatic Evolutions" --json

Listing JSON (every key optional except title): title, price, market,
seller_feedback, seller_age_days or seller_since (YYYY-MM-DD, with --today),
seller_positive_pct, ships_from, sealed (true/false), text (the description
and any messages), stock_photo (true when Claude looked at the photos and
found stock or borrowed images), set, number, name, cert, url, platform.
Flags on the command line override the file.

Red flags and weights (each counted once; the score is the sum, capped at 100):

  price       price / market under 0.30: +45, under 0.50: +35,
              under 0.70: +20, under 0.85: +8. No market: a note, no flag.
              Market comes from --market, the listing, cards/prices.csv
              (card-price), or the card's TCGplayer market on TCGdex.
  fake words  proxy, replica / reproduction, orica, fan art / fan made,
              "not original" / unofficial / non-authentic, fake / counterfeit
              (+40); novelty, "art card" (+30); custom, metal / gold card
              (+25); reprint (+20). A word after "not" / "no" ("not a proxy")
              is a note, not a flag.
  sealed      resealed (+35); weighed / searched / mapped / heavy or light
              packs (+25); repack / mystery pack (+20); no shrink wrap on
              sealed product (+15); "unsearched" (+5).
  payment     Friends & Family, Zelle, Venmo, Cash App, wire, Western Union,
              crypto, gift cards, paying off the platform (+35); moving the
              chat to WhatsApp / Telegram / text (+15).
  seller      feedback 0: +20, under 10: +15, under 50: +6; account under
              30 days: +15, under 90 days: +8; positive under 95%: +15,
              under 98%: +8; an item priced or worth over $250 from a
              seller under 10 feedback or 30 days old: +10 more.
  photos      stock or borrowed photos (+20), set by Claude after looking,
              or "stock photo" / "for reference" in the text.
  overseas    English sealed product shipping from outside your country
              (fake.home_country in cards/config.json, default US): +10, soft.
  graded      a graded card with no cert number in the listing: +8, soft.
  number      impossible number (above the set's total, or 0): +40; the card
              at that number has another name: +35; no such number in the
              set: +20; the printed total does not match the set: +15.

Exit codes: 0 done (whatever the score), 1 an error, or for `number` a flag
was raised (impossible number, wrong name, wrong printed total).

Score bands: 0-19 low, 20-49 medium, 50-100 high. A high score is a reason to
walk away. A low score is not a guarantee. Buy through a platform with buyer
protection, and never pay a stranger with Friends & Family.

TCGdex (free, no key): https://api.tcgdex.net/v2/en/sets/{id} gives
cardCount.official (the printed total, the number after the slash) and
cardCount.total (with secret rares). Numbers above official and up to total
are secret rares; above total cannot exist. Trainer Gallery and Galarian
Gallery cards (TG05/TG30, GG01/GG70) are their own sets on TCGdex (swsh9tg,
swsh12.5gg). Set data is cached in cards/cache/ for 7 days, cards for 24 h.
Every request goes through http_get; a 403 or 429 stops the run.
"""

import argparse
import csv
import datetime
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
SET_TTL = 7 * 24 * 3600
CARD_TTL = 24 * 3600
HOME = "US"


class FakeError(Exception):
    pass


class Blocked(FakeError):
    pass


class NotFound(FakeError):
    pass


# ---------------------------------------------------------------- network

def http_get(url, headers=None):
    """The one place this tool touches the network. Tests replace it."""
    h = {"User-Agent": UA, "Accept": "application/json"}
    h.update(headers or {})
    req = urllib.request.Request(url, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return resp.read()
    except urllib.error.HTTPError as e:
        if e.code in (403, 429):
            raise Blocked("%s answered %d (blocked or rate limited): stopping. Try again later; "
                          "never work around a block." % (urllib.parse.urlsplit(url).netloc, e.code))
        if e.code == 404:
            raise NotFound("not found: %s" % url)
        if e.code >= 500:
            raise FakeError("%s is having trouble (HTTP %d): try again in a few minutes"
                            % (urllib.parse.urlsplit(url).netloc, e.code))
        raise FakeError("HTTP %d from %s" % (e.code, url))
    except urllib.error.URLError as e:
        raise FakeError("network error for %s: %s" % (url, e.reason))


def cache_key(url):
    """api.tcgdex.net/v2/en/cards/sv08.5-161 -> en_cards_sv08.5-161.json (the same in every card tool)."""
    p = urllib.parse.urlparse(url)
    raw = p.path.replace("/v2/", "", 1)
    if p.query:
        raw += "_" + urllib.parse.unquote(p.query)
    return re.sub(r"[^A-Za-z0-9.=-]+", "_", raw).strip("_") + ".json"


def get_json(url, cache_dir, ttl, now=None):
    """Cached GET (cache/tcgdex/<key>.json). A fresh cache file is used as is; a stale one
    only when the network fails (never on a block). An unreadable cache file is a miss."""
    now = time.time() if now is None else now
    path = os.path.join(cache_dir, "tcgdex", cache_key(url)) if cache_dir else None
    old = None
    if path and os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as fh:
                old = json.load(fh)
        except ValueError:
            pass
    if old is not None and now - os.path.getmtime(path) < ttl:
        return old, None
    try:
        body = http_get(url)
    except FakeError as e:
        if old is None or isinstance(e, (Blocked, NotFound)):
            raise
        return old, "using an old cached copy (%s)" % e
    try:
        doc = json.loads(body.decode("utf-8"))
    except ValueError:
        raise FakeError("TCGdex sent something that is not JSON for %s" % url)
    if path:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".%d.tmp" % os.getpid()
        with open(tmp, "wb") as fh:
            fh.write(body)
        os.replace(tmp, path)
    return doc, None


# ---------------------------------------------------------------- numbers

NUM = re.compile(r"^#?\s*([A-Za-z]{0,5})\s*0*(\d{1,4})\s*(?:/\s*([A-Za-z]{0,5})\s*0*(\d{1,4}))?$")
NUM_IN_TEXT = re.compile(r"(?<![\w/])#?([A-Za-z]{0,4}\d{1,4})\s?/\s?([A-Za-z]{0,4}\d{1,4})(?![\w/])")


def parse_number(text):
    """'161/131' -> {"prefix": "", "n": 161, "dprefix": "", "d": 131, "raw": "161/131"}."""
    m = NUM.match(str(text or "").strip())
    if not m:
        raise FakeError("not a collector number: %r (examples: 161/131, 161, TG05/TG30)" % text)
    prefix, n, dprefix, d = m.groups()
    return {"prefix": prefix.upper(), "n": int(n), "dprefix": (dprefix or "").upper(),
            "d": int(d) if d else None, "raw": str(text).strip()}


def find_number(text):
    """The first 'nnn/nnn' in a title, or None."""
    m = NUM_IN_TEXT.search(text or "")
    return (m.group(1) + "/" + m.group(2)) if m else None


def local_key(local_id):
    """'161' -> ('', 161); 'TG05' -> ('TG', 5); anything else -> (text, None)."""
    m = re.match(r"^([A-Za-z]*)0*(\d+)$", str(local_id or ""))
    if not m:
        return (str(local_id).upper(), None)
    return (m.group(1).upper(), int(m.group(2)))


def norm_name(s):
    s = unicodedata.normalize("NFKD", str(s or ""))
    s = "".join(ch for ch in s if not unicodedata.combining(ch)).lower()
    s = s.replace("’", "'")
    s = re.sub(r"[^a-z0-9']+", " ", s)
    return " ".join(s.split())


def names_match(listing_name, card_name):
    a, b = norm_name(listing_name), norm_name(card_name)
    if not a or not b:
        return None
    return a == b or (" " + b + " ") in (" " + a + " ")


def judge_number(parsed, set_doc, name=None, card=None):
    """Pure function: one collector number against a TCGdex set document."""
    count = set_doc.get("cardCount") or {}
    official = count.get("official")
    total = count.get("total") or official
    sname = set_doc.get("name") or set_doc.get("id")
    n, prefix = parsed["n"], parsed["prefix"]
    res = {"number": parsed["raw"], "set_id": set_doc.get("id"), "set_name": sname,
           "release": set_doc.get("releaseDate"), "official": official, "total": total,
           "status": "valid", "secret": False, "card": None, "name_match": None,
           "flags": [], "notes": []}

    def flag(code, weight, reason):
        res["flags"].append({"code": code, "weight": weight, "reason": reason})

    cards = {}
    for c in set_doc.get("cards") or []:
        cards[local_key(c.get("localId"))] = c
    prefixes = {k[0] for k in cards}
    abbrev = ((set_doc.get("abbreviation") or {}).get("official") or "").upper()
    if prefix and prefix not in prefixes and "" in prefixes and prefix in (str(set_doc.get("id")).upper(), abbrev):
        prefix = ""   # "SVP085" in the SVP promo set is card 085
    hit = cards.get((prefix, n))

    if n < 1:
        res["status"] = "impossible"
        flag("number", 40, "number %s: card numbers start at 1" % parsed["raw"])
    elif prefix and prefix not in prefixes:
        res["status"] = "not-in-set"
        flag("number", 20, "%s has no %s-numbered cards. Trainer Gallery and Galarian Gallery "
                           "cards are their own sets on TCGdex (for example swsh9tg, swsh12.5gg)"
             % (sname, prefix))
    elif not prefix and total and n > total:
        res["status"] = "impossible"
        flag("number", 40, "%s has %s cards in total (%s official plus secret rares): number %d "
                           "cannot exist" % (sname, total, official, n))
    elif not prefix and official and n > official:
        res["secret"] = True
        res["notes"].append("%d is above the printed total %s: a secret rare (%s has %d to %s)"
                            % (n, official, sname, official + 1, total))
    if res["status"] == "valid" and prefix and hit is None and cards:
        res["status"] = "not-in-set"
        flag("number", 20, "no card %s in %s on TCGdex" % (parsed["raw"], sname))

    if parsed["d"] is not None and not parsed["dprefix"] and not prefix and official \
            and parsed["d"] != official:
        flag("printed total", 15, "the listing says /%d but %s's printed total is /%s"
             % (parsed["d"], sname, official))

    if res["status"] == "valid":
        if hit is not None:
            res["card"] = {"id": hit.get("id"), "name": hit.get("name"), "localId": hit.get("localId"),
                           "image": hit.get("image")}
            if card and card.get("id") == hit.get("id"):
                res["card"]["rarity"] = card.get("rarity")
        elif cards:
            res["notes"].append("TCGdex's card list for %s has no entry for %s" % (sname, parsed["raw"]))
        if name:
            if res["card"]:
                ok = names_match(name, res["card"]["name"])
                res["name_match"] = ok
                if ok is False:
                    flag("name", 35, "number %s in %s is %s, not %s"
                         % (parsed["raw"], sname, res["card"]["name"], name))
            else:
                res["notes"].append("name not checked: no card list for this number")
    return res


def resolve_set(query, data_dir, now=None):
    """A TCGdex set document from an id ('sv08.5') or a name ('Prismatic Evolutions')."""
    cache = os.path.join(data_dir or "cards", "cache")
    q = str(query or "").strip()
    if not q:
        raise FakeError("give the set: --set sv08.5 (TCGdex id) or --set \"Prismatic Evolutions\"")
    warns = []
    if re.match(r"^[A-Za-z0-9.\-]+$", q):
        try:
            doc, w = get_json("%s/sets/%s" % (API, urllib.parse.quote(q)), cache, SET_TTL, now)
            if w:
                warns.append(w)
            return doc, warns
        except NotFound:
            pass
    sets, w = get_json("%s/sets" % API, cache, SET_TTL, now)
    if w:
        warns.append(w)
    nq = norm_name(q)
    exact = [s for s in sets if norm_name(s.get("name")) == nq or str(s.get("id")).lower() == q.lower()]
    found = exact or [s for s in sets if nq and nq in norm_name(s.get("name"))]
    if not found:
        raise FakeError("no set called %r on TCGdex (English). List them: %s/sets" % (q, API))
    if len(found) > 1:
        raise FakeError("%r matches %d sets: %s. Pass the id." % (
            q, len(found), ", ".join("%s (%s)" % (s.get("name"), s.get("id")) for s in found[:8])))
    doc, w = get_json("%s/sets/%s" % (API, urllib.parse.quote(found[0]["id"])), cache, SET_TTL, now)
    if w:
        warns.append(w)
    return doc, warns


def check_number(number, set_query, name=None, data_dir="cards", now=None, with_card=True):
    """Network wrapper around judge_number. Fetches the card for its rarity
    and TCGplayer market price when the number exists (failure is a note)."""
    parsed = parse_number(number)
    set_doc, warns = resolve_set(set_query, data_dir, now)
    res = judge_number(parsed, set_doc, name)
    res["notes"].extend(warns)
    if with_card and res["card"] and res["card"].get("id"):
        try:
            card, w = get_json("%s/cards/%s" % (API, urllib.parse.quote(res["card"]["id"])),
                               os.path.join(data_dir or "cards", "cache"), CARD_TTL, now)
            if w:
                res["notes"].append(w)
            res["card"]["rarity"] = card.get("rarity")
            mk = tcgplayer_market(card)
            if mk:
                res["card"]["market"] = mk
        except Blocked:
            raise
        except FakeError as e:
            res["notes"].append("card details not fetched: %s" % e)
    return res


def tcgplayer_market(card):
    """{"price", "variant", "updated"} from a TCGdex card, or None."""
    tp = ((card or {}).get("pricing") or {}).get("tcgplayer") or {}
    for variant in ("holofoil", "normal", "reverse-holofoil"):
        v = tp.get(variant) or {}
        if v.get("marketPrice"):
            return {"price": float(v["marketPrice"]), "variant": variant,
                    "updated": str(tp.get("updated", ""))[:10], "source": "tcgdex-tcgplayer-market"}
    return None


def number_report(res, show_flags=True):
    lines = ["%s (%s, released %s): %s official cards, %s in total."
             % (res["set_name"], res["set_id"], res["release"] or "?", res["official"], res["total"])]
    verdict = {"valid": "VALID", "impossible": "IMPOSSIBLE", "not-in-set": "NOT IN THIS SET"}[res["status"]]
    lines.append("%s: %s%s" % (res["number"], verdict, " (secret rare)" if res["secret"] else ""))
    c = res.get("card")
    if c:
        extra = ", ".join(x for x in (c.get("rarity"), c.get("id")) if x)
        lines.append("Card at that number: %s (%s)" % (c["name"], extra))
        if c.get("market"):
            m = c["market"]
            lines.append("TCGplayer market (%s): %s on %s" % (m["variant"], money(m["price"]), m["updated"]))
        if c.get("image"):
            lines.append("Compare the card in hand with: %s/high.png" % c["image"])
    if res["name_match"] is True:
        lines.append("Name matches.")
    if show_flags:
        for f in res["flags"]:
            lines.append("  +%-3d %-13s %s" % (f["weight"], f["code"], f["reason"]))
    for n in res["notes"]:
        lines.append("  - " + n)
    return "\n".join(lines)


# ---------------------------------------------------------------- listing

def _rx(*parts):
    return re.compile("|".join(parts), re.I)


NEGATORS = {"not", "no", "never", "non", "isnt", "isn't", "nor", "without", "zero", "0"}

# (code, weight, pattern, reason, negatable)
WORDS = [
    ("not official", 40, _rx(r"\bnot (an? )?(original|authentic|official|genuine|real)\b",
                             r"\bnon[\s-]?(authentic|official|original)\b", r"\bunofficial\b"),
     "the listing says it is not an official card", False),
    ("fake word", 40, _rx(r"\bfakes?\b", r"\bcounterfeits?\b", r"\bknock[\s-]?offs?\b"),
     "the listing itself calls it fake or counterfeit", True),
    ("proxy", 40, _rx(r"\bprox(y|ies)\b"), "a proxy is a printed copy, not a real card", True),
    ("replica", 40, _rx(r"\breplicas?\b", r"\brepro(duction)?s?\b"),
     "a replica or reproduction is not a real card", True),
    ("orica", 40, _rx(r"\boricas?\b"), "'orica' is the name for fan-made custom cards", True),
    ("fan made", 40, _rx(r"\bfan[\s-]?(art|made)\b"), "fan art and fan-made cards are not official", True),
    ("novelty", 30, _rx(r"\bnovelty\b"), "'novelty' means it is not a playable official card", True),
    ("art card", 30, _rx(r"\bart cards?\b"), "an 'art card' is usually a print of card art, not the card", True),
    ("custom", 25, _rx(r"\bcustom(ised|ized)?\b"),
     "custom cards are not official (check it is not just a custom case or display)", True),
    ("metal/gold", 25, _rx(r"\b(metal|gold(en)?|gold[\s-]?(plated|foil))\s+cards?\b",
                           r"\b(24k|24 karat)\b"),
     "official metal cards came only in a few premium collections; most 'metal' or 'gold' cards "
     "for sale are novelty prints", True),
    ("reprint", 20, _rx(r"\bre-?prints?\b"),
     "'reprint' can mean an unofficial copy; official reprints exist too, so ask which", True),
]
SEALED = [
    ("resealed", 35, _rx(r"\bre[\s-]?seal(ed|s)?\b"), "resealed product has been opened", False),
    ("weighed", 25, _rx(r"\bweigh(ed|ted)?\b", r"\b(heavy|light) packs?\b", r"\bsearched\b", r"\bmapped\b"),
     "weighed or searched packs have had the hits taken out", True),
    ("repack", 20, _rx(r"\brepack(ed|s)?\b", r"\bmystery (packs?|box(es)?|bundles?)\b"),
     "a repack or mystery pack is put together by the seller, not sealed by the maker", True),
    ("unsearched", 5, _rx(r"\bunsearched\b"),
     "'unsearched' is said about loose packs, which can be weighed or searched", False),
]
NO_SHRINK = _rx(r"\bno shrink", r"\bwithout (the )?shrink", r"\bshrink[\s-]?(wrap)? ?(missing|removed|torn|off)\b",
                r"\bunshrunk\b", r"\bopened (box|case)\b")
PAYMENT = _rx(r"\bfriends? ?(and|&|n) ?family\b", r"\bf ?& ?f\b", r"\bfnf\b", r"\bzelle\b", r"\bvenmo\b",
              r"\bcash ?app\b", r"\bwire( transfer| only| payment)\b", r"\bbank (wire|transfer)\b",
              r"\bwestern union\b", r"\bcrypto\b", r"\bbitcoin\b", r"\bbtc\b", r"\busdt\b",
              r"\bgift ?cards?\b", r"\bpay(ment)? (off|outside)( of)? (the )?(ebay|platform|site|app)\b",
              r"\boff[\s-]?platform\b")
CONTACT = _rx(r"\bwhats ?app\b", r"\btelegram\b", r"\btext me\b", r"\bcontact me (at|on)\b")
STOCK = _rx(r"\bstock (photo|image|picture)s?\b", r"\bfor reference only\b", r"\bphotos? (is |are )?for reference\b",
            r"\bimages? (is |are )?for illustration\b", r"\brepresentative (photo|image|picture)s?\b",
            r"\bnot (the )?actual (photo|image|item|card)s?\b")
GRADED = _rx(r"\b(psa|cgc|bgs|beckett|sgc|tag)\s?(10|9\.5|9|8\.5|8|7\.5|7|6|5|4|3|2|1)\b",
             r"\bgraded\b", r"\bslab(bed)?\b")
CERT = re.compile(r"\b\d{7,12}\b")
FOREIGN = _rx(r"\bjapanese\b", r"\bjapan\b", r"\bjpn?\b", r"\bkorean\b", r"\bchinese\b", r"\bs-?chinese\b",
              r"\bt-?chinese\b", r"\bthai\b", r"\bindonesian\b")
US = {"us", "usa", "u s", "u s a", "united states", "united states of america", "america"}

PRICE_BANDS = [
    (0.30, 45, "Real cards almost never sell this far under market: the most common sign of a fake or a scam."),
    (0.50, 35, "Half price or less is a strong fake or scam sign."),
    (0.70, 20, "Well under market: ask why."),
    (0.85, 8, "A little under market: fine on its own, but count it with the rest."),
]


def money(x):
    s = "{:,.2f}".format(float(x))
    return "$" + (s[:-3] if s.endswith(".00") else s)


def _f(x):
    if x is None or x == "":
        return None
    try:
        return float(str(x).replace("$", "").replace(",", ""))
    except ValueError:
        return None


def _negated(text, start):
    clause = re.split(r"[.!?;]", text[max(0, start - 30):start])[-1]
    before = re.findall(r"[\w']+", clause.lower())
    return any(w in NEGATORS for w in before[-3:])


def _search(rx, text, negatable):
    """(hit, negated_hit): the first plain match, and the first negated one."""
    neg = None
    for m in rx.finditer(text):
        if negatable and _negated(text, m.start()):
            neg = neg or m.group(0)
            continue
        return m.group(0), neg
    return None, neg


def _all(rx, text):
    """Every distinct match, in order."""
    seen = []
    for m in rx.finditer(text):
        if m.group(0) not in seen:
            seen.append(m.group(0))
    return seen


def country(s):
    s = norm_name(str(s).split(",")[-1]).replace(".", " ")
    return "US" if s in US else s.upper()


def score_listing(listing, number_result=None, home=HOME, today=None):
    """Pure function. Returns {"score", "band", "flags": [{code, weight, reason}], "notes"}."""
    L = dict(listing or {})
    title = str(L.get("title") or "")
    body = " ".join([title, str(L.get("text") or ""), str(L.get("description") or "")])
    text = " ".join(body.replace("’", "'").split())
    low = text.lower()
    flags, notes = [], []

    def flag(code, weight, reason):
        flags.append({"code": code, "weight": int(weight), "reason": reason})

    # price
    price, market = _f(L.get("price")), _f(L.get("market"))
    if price is not None and market:
        r = price / market
        for limit, w, why in PRICE_BANDS:
            if r < limit:
                flag("price", w, "%s is %d%% of the %s market%s. %s"
                     % (money(price), round(100 * r), money(market),
                        (" (%s)" % L["market_source"]) if L.get("market_source") else "", why))
                break
    elif price is not None:
        notes.append("no market price to compare with: run /card-price or pass --market")

    # words
    for code, w, rx, why, negatable in WORDS:
        hit, neg = _search(rx, low, negatable)
        if hit:
            flag(code, w, "says \"%s\": %s" % (hit, why))
        elif neg:
            notes.append("mentions \"%s\" after a 'not' or 'no': read that sentence yourself" % neg)
    sealed = L.get("sealed") is True
    for code, w, rx, why, negatable in SEALED:
        hit, neg = _search(rx, low, negatable)
        if hit:
            flag(code, w, "says \"%s\": %s" % (hit, why))
    if sealed:
        hit, _ = _search(NO_SHRINK, low, False)
        if hit:
            flag("no shrink", 15, "says \"%s\": sealed product should arrive in its factory wrap" % hit)

    # payment and contact
    hits = _all(PAYMENT, low)
    if hits:
        flag("payment", 35, "asks for %s: payment off the platform has no buyer protection"
             % ", ".join('"%s"' % h for h in hits))
    hits = _all(CONTACT, low)
    if hits:
        flag("contact", 15, "moves the chat to %s: off the platform its protection is gone"
             % ", ".join('"%s"' % h for h in hits))

    # seller
    fb = _f(L.get("seller_feedback"))
    age = _f(L.get("seller_age_days"))
    if age is None and L.get("seller_since"):
        try:
            since = datetime.date.fromisoformat(str(L["seller_since"])[:10])
            ref = datetime.date.fromisoformat(today) if today else datetime.date.today()
            age = float((ref - since).days)
        except ValueError:
            notes.append("seller_since is not a YYYY-MM-DD date: %r" % L["seller_since"])
    pos = _f(L.get("seller_positive_pct"))
    if fb is None:
        notes.append("seller feedback not given: check it")
    elif fb <= 0:
        flag("seller", 20, "the seller has no feedback")
    elif fb < 10:
        flag("seller", 15, "the seller has only %d feedback" % fb)
    elif fb < 50:
        flag("seller", 6, "the seller has %d feedback (thin)" % fb)
    if age is not None:
        if age < 30:
            flag("new account", 15, "the seller's account is %d days old" % age)
        elif age < 90:
            flag("new account", 8, "the seller's account is %d days old" % age)
    if pos is not None:
        if pos < 95:
            flag("feedback", 15, "%s%% positive feedback" % _num(pos))
        elif pos < 98:
            flag("feedback", 8, "%s%% positive feedback" % _num(pos))
    value = max([v for v in (price, market) if v is not None] or [0])
    if value is not None and value > 250 and ((fb is not None and fb < 10) or (age is not None and age < 30)):
        flag("new seller, big item", 10, "a %s item from a brand-new seller is the classic scam pattern"
             % money(value))

    # photos
    if L.get("stock_photo"):
        flag("photos", 20, "the photos are stock or borrowed (Claude checked): you are not seeing the card "
                           "you would get")
    else:
        hit, _ = _search(STOCK, low, False)
        if hit:
            flag("photos", 20, "says \"%s\": you are not seeing the card you would get" % hit)
        else:
            notes.append("photos: Claude should look for real photos of this exact copy, front and back, "
                         "and set stock_photo if they are stock or taken from elsewhere")

    # overseas English sealed
    ships = L.get("ships_from")
    if sealed and ships:
        foreign_lang = FOREIGN.search(low)
        if country(ships) != country(home) and not foreign_lang:
            flag("overseas", 10, "English sealed product shipping from %s: harder to return and a common "
                                 "pattern in resealed and fake sealed listings (soft flag)" % ships)

    # graded without a cert
    graded, _ = _search(GRADED, low, True)
    if graded and not L.get("cert") and not CERT.search(text):
        flag("graded", 8, "a graded card with no cert number: ask for it and look it up on the grader's "
                          "site (fake slabs exist) (soft flag)")
    elif L.get("cert") or graded:
        notes.append("look the cert number up on the grader's own site and compare the photos and grade")

    # number
    if number_result:
        for f in number_result.get("flags", []):
            flag(f["code"], f["weight"], f["reason"])
    elif find_number(title) or L.get("number"):
        notes.append("collector number not checked against the set: add --set (or run the number command)")

    total = sum(f["weight"] for f in flags)
    score = min(100, total)
    band = "high" if score >= 50 else ("medium" if score >= 20 else "low")
    return {"title": title, "price": price, "market": market, "score": score, "band": band,
            "raw_total": total, "flags": flags, "notes": notes}


def _num(x):
    x = float(x)
    return ("%d" % x) if x == int(x) else ("%g" % x)


ADVICE = {
    "high": "HIGH. Walk away, or get real answers and real photos first.",
    "medium": "MEDIUM. Ask questions and ask for more photos before you pay.",
    "low": "LOW. No strong red flags found. That is not a guarantee.",
}


def listing_report(res):
    head = res["title"] or "(no title)"
    if res["price"] is not None:
        head += "  " + money(res["price"])
    lines = [head, "Risk %d/100: %s" % (res["score"], ADVICE[res["band"]]), ""]
    for f in res["flags"]:
        lines.append("  +%-3d %-20s %s" % (f["weight"], f["code"], f["reason"]))
    if not res["flags"]:
        lines.append("  no red flags")
    if res["raw_total"] > 100:
        lines.append("  (flags add up to %d; the score stops at 100)" % res["raw_total"])
    if res["notes"]:
        lines.append("")
        lines.append("Notes:")
        for n in res["notes"]:
            lines.append("  - " + n)
    lines.append("")
    lines.append("A high score is a reason to walk away. A low score is not a guarantee.")
    lines.append("Pay through the platform's checkout with buyer protection; never Friends & Family.")
    return "\n".join(lines)


def market_from_prices(path, item_id):
    """Latest price_usd for item_id in cards/prices.csv (card-price), or None."""
    if not item_id or not os.path.exists(path):
        return None
    best = None
    with open(path, encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            if row.get("item_id") != item_id or not _f(row.get("price_usd")):
                continue
            if best is None or (row.get("date") or "") >= (best.get("date") or ""):
                best = row
    if not best:
        return None
    return {"price": _f(best["price_usd"]), "source": "%s, %s, cards/prices.csv"
            % (best.get("source") or "card-price", best.get("date") or "?")}


def load_config(data_dir):
    path = os.path.join(data_dir or "cards", "config.json")
    if not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except ValueError as e:
        raise FakeError("%s is not valid JSON: %s" % (path, e))
    return doc if isinstance(doc, dict) else {}


def run_listing(listing, data_dir="cards", offline=False, today=None, now=None):
    """Listing + optional number check + market lookup, then the score."""
    if not isinstance(listing, dict):
        raise FakeError("the listing must be a JSON object ({\"title\": ...}), not %s"
                        % type(listing).__name__)
    L = dict(listing)
    cfg = load_config(data_dir)
    home = ((cfg.get("fake") or {}).get("home_country")) or HOME
    number = L.get("number") or find_number(L.get("title"))
    nres = None
    if number and L.get("set") and not offline:
        nres = check_number(number, L["set"], L.get("name"), data_dir, now)
    card_id = ((nres or {}).get("card") or {}).get("id")
    if _f(L.get("market")) is None:
        mk = market_from_prices(os.path.join(data_dir or "cards", "prices.csv"), L.get("item_id") or card_id)
        if mk:
            L["market"], L["market_source"] = mk["price"], mk["source"]
        elif nres and (nres.get("card") or {}).get("market"):
            m = nres["card"]["market"]
            L["market"] = m["price"]
            L["market_source"] = "TCGplayer market %s via TCGdex, %s" % (m["variant"], m["updated"])
    res = score_listing(L, nres, home, today)
    if nres:
        res["number_check"] = nres
    return res


# ---------------------------------------------------------------- cli

def main(argv=None):
    ap = argparse.ArgumentParser(description="Flag fake Pokémon card listings (card-fake).")
    ap.add_argument("--dir", default="cards", help="data folder (config.json, prices.csv, cache/)")
    ap.add_argument("--json", action="store_true")
    sub = ap.add_subparsers(dest="cmd")

    l = sub.add_parser("listing", help="score a listing for fake / scam risk")
    l.add_argument("file", nargs="?", help="listing JSON file")
    l.add_argument("--title")
    l.add_argument("--price")
    l.add_argument("--market")
    l.add_argument("--seller-feedback")
    l.add_argument("--seller-age-days")
    l.add_argument("--seller-since", help="YYYY-MM-DD the seller joined")
    l.add_argument("--seller-positive", help="percent positive feedback")
    l.add_argument("--ships-from")
    l.add_argument("--sealed", action="store_true")
    l.add_argument("--text", help="the description and any messages")
    l.add_argument("--stock-photo", action="store_true", help="Claude found stock or borrowed photos")
    l.add_argument("--set", help="TCGdex set id or name, to check the collector number")
    l.add_argument("--number", help="collector number (default: found in the title)")
    l.add_argument("--name", help="card name, checked against the number")
    l.add_argument("--cert", help="grading cert number")
    l.add_argument("--offline", action="store_true", help="no TCGdex lookups")
    l.add_argument("--today", help="YYYY-MM-DD (for --seller-since)")

    n = sub.add_parser("number", help="check a collector number against the set on TCGdex")
    n.add_argument("number")
    n.add_argument("--set", required=True, help="TCGdex set id (sv08.5) or name")
    n.add_argument("--name", help="the card name the listing gives")

    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 2
    try:
        if a.cmd == "number":
            res = check_number(a.number, a.set, a.name, a.dir)
            print(json.dumps(res, indent=2) if a.json else number_report(res))
            return 1 if res["flags"] else 0
        listing = {}
        if a.file:
            if not os.path.exists(a.file):
                raise FakeError("no listing file at %s" % a.file)
            with open(a.file, encoding="utf-8") as fh:
                try:
                    listing = json.load(fh)
                except ValueError as e:
                    raise FakeError("%s is not valid JSON: %s" % (a.file, e))
        over = {"title": a.title, "price": a.price, "market": a.market, "seller_feedback": a.seller_feedback,
                "seller_age_days": a.seller_age_days, "seller_since": a.seller_since,
                "seller_positive_pct": a.seller_positive, "ships_from": a.ships_from, "text": a.text,
                "set": a.set, "number": a.number, "name": a.name, "cert": a.cert}
        listing.update({k: v for k, v in over.items() if v is not None})
        if a.sealed:
            listing["sealed"] = True
        if a.stock_photo:
            listing["stock_photo"] = True
        if not listing.get("title"):
            raise FakeError("give a listing file or at least --title")
        res = run_listing(listing, a.dir, a.offline, a.today)
        if a.json:
            print(json.dumps(res, indent=2))
        else:
            out = listing_report(res)
            if res.get("number_check"):
                out = number_report(res["number_check"], show_flags=False) + "\n\n" + out
            print(out)
        return 0
    except FakeError as e:
        print("fakecheck.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
