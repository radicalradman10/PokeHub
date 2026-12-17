#!/usr/bin/env python3
"""Centering and grade-or-sell maths for card-grade. Standard library only, no network.

Two jobs:

  centering   the left/right and top/bottom ratios of a card's borders, front
              and back, and the highest grade the centering alone allows
  worth       the expected value of grading a card against selling it raw

    python3 grade.py centering --front 41 34 38 36 --back 40 32 37 35 --precision 1
    python3 grade.py centering --front 2.1 1.6 2.0 1.8 --grader CGC
    python3 grade.py worth --raw 977.96 --g10 3964.50 --g9 965 --g8 850 \\
        --p10 0.35 --p9 0.45 --p8 0.15 --rest 680 --ship 40
    python3 grade.py worth --raw 120 --g10 600 --g9 220 --p10 0.4 --p9 0.45 --fee 25 --ship 20
    python3 grade.py standards               # the centering limits per grader
    python3 grade.py fees                    # the grading fee table and when it was checked

Centering:
  Measure each border at the middle of its side: left, right, top, bottom
  (outer card edge to the edge of the printed frame). Any unit works, pixels
  from a photo or millimetres, as long as all four are the same unit.
  Left/right = the bigger border as a percent of both, written 55/45. The
  worse of the two axes counts. A grade is allowed when the front is within
  its front limit and the back within its back limit. Without --back the
  back is not checked, and the output says so.
  --precision P is the measuring error per border, in the same unit (1 for
  pixels read off a sharp photo). When that error could move the cap, the
  cap is shown as a range. A ratio within 1 point of a limit is "on the line".
  The limits live in standards.json next to this file (PSA and CGC, with the
  source URLs and the date they were checked; --standards FILE for your own).

  Centering only caps the grade. Graders judge corners, edges and surface
  too, they see the card under light and magnification, and the grade is
  theirs. This is an estimate from a measurement.

Worth:
  Expected graded value = sum of (chance x price) over the grades you give
  (--g10/--p10, --g9/--p9, --g8/--p8, --g7/--p7), plus whatever chance is
  left over x --rest. --rest defaults to the lower of the raw price and the
  lowest graded price you gave: a conservative value for "came back lower".
  Each outcome then pays the grading fee and --ship (postage and insurance,
  both ways), and the marketplace fee on the sale (--sell-fee-pct, applied to
  the raw sale too).
  The fee: --fee USD is a flat fee per card. Without it, the grader's fee
  table in standards.json is used: the expected graded value is declared,
  the cheapest service level that covers it is picked (or --service NAME),
  and an outcome worth more than that level's maximum is billed at the level
  that covers it (PSA moves the card up and bills the difference).
  It also prints the chance you end up with less than selling raw.
  The chances are an estimate (yours or Claude's), not a prediction. Not
  financial advice.

Config (cards/config.json, all optional): grade.grader (default "PSA"),
grade.ship_usd (default 0), grade.sell_fee_pct (default 0).
"""

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
STANDARDS = os.path.join(HERE, "standards.json")
DEFAULTS = {"grader": "PSA", "ship_usd": 0.0, "sell_fee_pct": 0.0}
LINE = 1.0     # points from a limit that count as "on the line"
EPS = 1e-9
GRADES = ("10", "9", "8", "7")


class GradeError(Exception):
    pass


# ---------------------------------------------------------------- files

def read_json(path, what):
    if not os.path.exists(path):
        raise GradeError("no %s at %s" % (what, path))
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except ValueError as e:
        raise GradeError("%s is not valid JSON: %s" % (path, e))


def load_standards(path=None):
    return read_json(path or STANDARDS, "standards file")


def load_config(data_dir):
    """The grade section of cards/config.json over the defaults."""
    cfg = dict(DEFAULTS)
    path = os.path.join(data_dir or "cards", "config.json")
    if os.path.exists(path):
        doc = read_json(path, "config")
        cfg.update((doc.get("grade") or {}) if isinstance(doc, dict) else {})
    return cfg


def grader_table(standards, grader):
    graders = standards.get("graders", {})
    key = str(grader or "").upper()
    for name in graders:
        if name.upper() == key:
            return name, graders[name]
    raise GradeError("no centering standards for %r in standards.json (have: %s)"
                     % (grader, ", ".join(sorted(graders))))


# ---------------------------------------------------------------- centering

def _num(x, what):
    try:
        v = float(x)
    except (TypeError, ValueError):
        raise GradeError("%s must be a number, got %r" % (what, x))
    if v < 0:
        raise GradeError("%s cannot be negative (%s)" % (what, x))
    return v


def axis(a, b, precision=0.0):
    """The bigger border as a percent of both, with its best and worst case
    when each border could be off by `precision`."""
    a, b = _num(a, "border"), _num(b, "border")
    total = a + b
    if total <= 0:
        raise GradeError("both borders on one axis are zero: measure again")
    big = max(a, b)
    p = _num(precision, "precision")
    return {
        "big": 100.0 * big / total,
        "lo": max(50.0, 100.0 * (big - p) / total),
        "hi": min(100.0, 100.0 * (big + p) / total),
        "miscut": min(a, b) == 0,
    }


def ratio(big):
    """55.0 -> '55/45', 54.73 -> '54.7/45.3'."""
    big = round(big, 1)
    small = round(100.0 - big, 1)
    fmt = lambda x: ("%d" % x) if x == int(x) else ("%.1f" % x)
    return "%s/%s" % (fmt(big), fmt(small))


def side(borders, precision=0.0):
    """borders = (left, right, top, bottom) -> both axes and the worse one."""
    if borders is None:
        return None
    if len(borders) != 4:
        raise GradeError("give four borders: left right top bottom")
    lr = axis(borders[0], borders[1], precision)
    tb = axis(borders[2], borders[3], precision)
    worst = lr if lr["big"] >= tb["big"] else tb
    return {
        "borders": [float(x) for x in borders],
        "lr": round(lr["big"], 2), "tb": round(tb["big"], 2),
        "lr_ratio": ratio(lr["big"]), "tb_ratio": ratio(tb["big"]),
        "worst": round(worst["big"], 2), "worst_ratio": ratio(worst["big"]),
        "worst_lo": round(max(lr["lo"], tb["lo"]), 2),
        "worst_hi": round(max(lr["hi"], tb["hi"]), 2),
        "miscut": lr["miscut"] or tb["miscut"],
    }


def fits(row, front, back):
    if row.get("front") is not None and front > row["front"] + EPS:
        return False
    if back is not None and row.get("back") is not None and back > row["back"] + EPS:
        return False
    return True


def cap(rows, front, back=None):
    """The best row whose limits the card meets (rows are best-first).
    Returns its index, or None when it misses every row."""
    for i, row in enumerate(rows):
        if fits(row, front, back):
            return i
    return None


def _limit(row):
    f = ("front up to " + ratio(row["front"])) if row.get("front") is not None else "no front figure"
    b = ("back up to " + ratio(row["back"])) if row.get("back") is not None else "no back figure"
    return "%s, %s" % (f, b)


def centering(front, back=None, grader="PSA", standards=None, precision=0.0):
    """Pure function. front/back = (left, right, top, bottom)."""
    standards = standards or load_standards()
    gname, g = grader_table(standards, grader)
    rows = g["centering"]
    f = side(front, precision)
    b = side(back, precision)
    fw = f["worst"]
    bw = b["worst"] if b else None
    i = cap(rows, fw, bw)
    best_i = cap(rows, f["worst_lo"], b["worst_lo"] if b else None)
    worst_i = cap(rows, f["worst_hi"], b["worst_hi"] if b else None)
    notes = []
    if i is None:
        notes.append("worse than every centering figure %s publishes: expect a low grade or "
                     "no grade on centering" % gname)
    else:
        row = rows[i]
        # on the line: close to this row's limit, or close to the next row up
        for j in ([i - 1] if i > 0 else []) + [i]:
            r = rows[j]
            for which, val in (("front", fw), ("back", bw)):
                lim = r.get(which)
                if val is not None and lim is not None and abs(val - lim) <= LINE + EPS:
                    notes.append("on the line: the %s measures %s and %s %s allows %s"
                                 % (which, ratio(val), gname, r["label"], ratio(lim)))
        if not row.get("stated", True):
            notes.append("%s states no full centering figure for %s; this limit is borrowed "
                         "from the grade below (see standards.json)" % (gname, row["label"]))
    if b is None:
        notes.append("back not measured: %s also limits the back, so this is the front only"
                     % gname)
    if f["miscut"] or (b and b["miscut"]):
        notes.append("a border measures zero: the print runs off the edge (miscut)")
    rng = None
    if precision and best_i != worst_i:
        lab = lambda k: rows[k]["label"] if k is not None else "below every figure"
        rng = {"best": lab(best_i), "worst": lab(worst_i)}
        notes.append("the measuring error (+/- %s per border) could move the cap: between %s "
                     "and %s" % (_n(precision), rng["worst"], rng["best"]))
    out = {
        "grader": gname,
        "checked": standards.get("checked"),
        "source": g.get("source"),
        "front": f, "back": b,
        "cap": rows[i]["label"] if i is not None else None,
        "cap_grade": rows[i]["grade"] if i is not None else None,
        "cap_limits": _limit(rows[i]) if i is not None else None,
        "range": rng,
        "notes": notes,
    }
    return out


def _n(x):
    x = float(x)
    return ("%d" % x) if x == int(x) else ("%g" % x)


def centering_report(res):
    lines = []
    for name in ("front", "back"):
        s = res[name]
        if s is None:
            lines.append("Back   not measured")
            continue
        lines.append("%-6s left/right %-9s top/bottom %-9s worse axis %s"
                     % (name.capitalize(), s["lr_ratio"], s["tb_ratio"], s["worst_ratio"]))
    lines.append("")
    if res["cap"]:
        lines.append("%s: centering allows up to %s (%s)." % (res["grader"], res["cap"], res["cap_limits"]))
    else:
        lines.append("%s: centering is worse than every published figure." % res["grader"])
    for n in res["notes"]:
        lines.append("  - " + n)
    lines.append("")
    lines.append("Centering only caps the grade. Corners, edges and surface decide the rest, and the")
    lines.append("grader sees things a photo does not. Standards: %s, checked %s." % (res["source"], res["checked"]))
    return "\n".join(lines)


# ---------------------------------------------------------------- worth

def money(x):
    s = "{:,.2f}".format(abs(float(x)))
    if s.endswith(".00"):
        s = s[:-3]
    return ("-$" if float(x) < -0.004 else "$") + s


def pick_level(levels, value):
    """Index of the cheapest level whose max covers value, or None."""
    for i, lv in enumerate(levels):
        if value <= float(lv["max_value"]) + EPS:
            return i
    return None


def worth(raw, prices, chances, rest=None, fee=None, ship=0.0, sell_fee_pct=0.0,
          grader="PSA", standards=None, service=None):
    """Pure function. prices/chances: {"10": 600, "9": 220} / {"10": 0.4, "9": 0.45}."""
    raw = _num(raw, "--raw")
    ship = _num(ship or 0, "--ship")
    sell = _num(sell_fee_pct or 0, "--sell-fee-pct") / 100.0
    if sell >= 1:
        raise GradeError("--sell-fee-pct must be under 100")
    grades = [g for g in GRADES if g in prices or g in chances]
    if not grades:
        raise GradeError("give at least one graded price and its chance (--g10 and --p10)")
    outcomes = []
    for g in grades:
        if g not in prices or prices[g] is None:
            raise GradeError("--p%s needs a price: add --g%s" % (g, g))
        if g not in chances or chances[g] is None:
            raise GradeError("--g%s needs a chance: add --p%s (0 to 1)" % (g, g))
        p = _num(chances[g], "--p%s" % g)
        if p > 1:
            raise GradeError("--p%s is a chance from 0 to 1, got %s" % (g, chances[g]))
        outcomes.append({"grade": g, "label": "grade %s" % g, "chance": p,
                         "price": _num(prices[g], "--g%s" % g)})
    total_p = sum(o["chance"] for o in outcomes)
    if total_p > 1 + 1e-6:
        raise GradeError("the chances add up to %.2f; they must add up to 1 or less" % total_p)
    left = max(0.0, 1.0 - total_p)
    if rest is None:
        rest = min([raw] + [o["price"] for o in outcomes])
        rest_how = "the lower of raw and your lowest graded price"
    else:
        rest = _num(rest, "--rest")
        rest_how = "your --rest"
    if left > 1e-9:
        outcomes.append({"grade": "lower", "label": "lower grade", "chance": left, "price": rest})

    declared = sum(o["chance"] * o["price"] for o in outcomes)
    fee_info = {"mode": "flat", "declared": round(declared, 2)}
    if fee is not None:
        flat = _num(fee, "--fee")
        for o in outcomes:
            o["fee"] = flat
            o["level"] = ""
    else:
        table = ((standards or load_standards()).get("fees") or {})
        tkey = None
        for k in table:
            if k.upper() == str(grader).upper():
                tkey = k
        if tkey is None:
            raise GradeError("no fee table for %s in standards.json: pass --fee with the price "
                             "per card" % grader)
        t = table[tkey]
        levels = t["levels"]
        if service:
            names = [lv["name"].lower() for lv in levels]
            if service.lower() not in names:
                raise GradeError("no %s service level %r (have: %s)"
                                 % (tkey, service, ", ".join(lv["name"] for lv in levels)))
            base = names.index(service.lower())
        else:
            base = pick_level(levels, declared)
            if base is None:
                raise GradeError("the expected graded value %s is over the top level's maximum: "
                                 "%s" % (money(declared), t.get("above_top", "pass --fee")))
        for o in outcomes:
            # a grade that cannot happen does not set the level
            need = pick_level(levels, o["price"]) if o["chance"] > 0 else base
            if need is None:
                raise GradeError("a %s worth %s is over the top level's maximum: %s"
                                 % (o["label"], money(o["price"]), t.get("above_top", "pass --fee")))
            lv = levels[max(base, need)]
            o["fee"] = float(lv["price"])
            o["level"] = lv["name"]
        fee_info = {"mode": "table", "grader": tkey, "declared": round(declared, 2),
                    "level": levels[base]["name"], "level_price": float(levels[base]["price"]),
                    "level_max": float(levels[base]["max_value"]), "checked": t.get("checked"),
                    "source": t.get("source"), "upcharge": t.get("upcharge", "")}

    raw_net = raw * (1 - sell)
    for o in outcomes:
        o["net"] = round(o["price"] * (1 - sell) - o["fee"] - ship, 2)
        o["vs_raw"] = round(o["net"] - raw_net, 2)
    ev = sum(o["chance"] * o["net"] for o in outcomes)
    exp_fee = sum(o["chance"] * o["fee"] for o in outcomes)
    below = sum(o["chance"] for o in outcomes if o["net"] < raw_net - 0.004)
    return {
        "raw": raw, "raw_net": round(raw_net, 2),
        "outcomes": outcomes,
        "rest": {"chance": round(left, 4), "value": rest, "how": rest_how},
        "fee": fee_info, "expected_fee": round(exp_fee, 2),
        "ship": ship, "sell_fee_pct": round(sell * 100, 4),
        "expected_graded_net": round(ev, 2),
        "edge": round(ev - raw_net, 2),
        "chance_below_raw": round(below, 4),
        "verdict": "grade" if ev > raw_net + 0.004 else "sell raw",
    }


def _pct(x):
    return "%d%%" % round(100 * x)


def worth_report(res):
    lines = ["%-12s %7s %11s %9s %11s %11s  %s" % ("outcome", "chance", "sells for", "fee", "you net",
                                                  "vs raw", "level" if res["fee"]["mode"] == "table" else "")]
    for o in res["outcomes"]:
        lines.append("%-12s %7s %11s %9s %11s %11s  %s"
                     % (o["label"], _pct(o["chance"]), money(o["price"]), money(o["fee"]),
                        money(o["net"]), money(o["vs_raw"]), o.get("level", "")))
    lines.append("")
    f = res["fee"]
    if f["mode"] == "table":
        lines.append("Fee: %s %s level (%s, up to %s declared), declared value %s. Outcomes worth more"
                     % (f["grader"], f["level"], money(f["level_price"]), money(f["level_max"]),
                        money(f["declared"])))
        lines.append("than that are billed at the level that covers them. Fees checked %s: check current."
                     % f["checked"])
    else:
        lines.append("Fee: %s per card (yours)." % money(res["outcomes"][0]["fee"]))
    extra = []
    extra.append("shipping and insurance %s" % money(res["ship"]) if res["ship"] else "no shipping counted")
    if res["sell_fee_pct"]:
        extra.append("%s%% selling fee on both sides" % _n(res["sell_fee_pct"]))
    lines.append("Costs: %s. Expected fee %s." % (", ".join(extra), money(res["expected_fee"])))
    if res["rest"]["chance"] > 0:
        lines.append("The %s left over is valued at %s (%s)."
                     % (_pct(res["rest"]["chance"]), money(res["rest"]["value"]), res["rest"]["how"]))
    lines.append("")
    lines.append("Sell raw: %s. Grade: %s expected." % (money(res["raw_net"]), money(res["expected_graded_net"])))
    if res["verdict"] == "grade":
        lines.append("Grading comes out ahead by %s on average," % money(res["edge"]))
    else:
        lines.append("Selling raw comes out ahead by %s on average," % money(-res["edge"]))
    lines.append("and %s of the time you end up with less than selling raw."
                 % _pct(res["chance_below_raw"]))
    lines.append("The chances are an estimate, not a prediction. Prices move while the card is away.")
    lines.append("Not financial advice.")
    return "\n".join(lines)


# ---------------------------------------------------------------- tables

def standards_report(standards):
    lines = []
    for name, g in standards.get("graders", {}).items():
        lines.append("%s  (%s, checked %s)" % (name, g.get("source"), standards.get("checked")))
        for r in g["centering"]:
            lines.append("  %-16s %s%s" % (r["label"], _limit(r), "" if r.get("stated", True) else "  *"))
        lines.append("")
    lines.append("* not stated by the grader: borrowed from the grade below (see standards.json).")
    lines.append("Centering only caps the grade.")
    return "\n".join(lines)


def fees_report(standards):
    lines = []
    for name, t in (standards.get("fees") or {}).items():
        lines.append("%s trading card grading, per card (checked %s: check current)" % (name, t.get("checked")))
        for lv in t["levels"]:
            lines.append("  %-14s %9s   declared value up to %s" % (lv["name"], money(lv["price"]), money(lv["max_value"])))
        lines.append("  " + t.get("upcharge", ""))
        lines.append("  " + t.get("excludes", ""))
        lines.append("  Source: %s" % t.get("source"))
        lines.append("")
    return "\n".join(lines).rstrip()


# ---------------------------------------------------------------- cli

def main(argv=None):
    ap = argparse.ArgumentParser(description="Centering and grade-or-sell maths (card-grade).")
    ap.add_argument("--dir", default="cards", help="data folder with config.json (default cards)")
    ap.add_argument("--standards", help="standards file (default: standards.json next to this tool)")
    ap.add_argument("--json", action="store_true")
    sub = ap.add_subparsers(dest="cmd")

    c = sub.add_parser("centering", help="border ratios and the grade centering allows")
    c.add_argument("--front", nargs=4, metavar=("L", "R", "T", "B"), required=True)
    c.add_argument("--back", nargs=4, metavar=("L", "R", "T", "B"))
    c.add_argument("--grader", help="PSA, CGC or all (default: grade.grader in config, else PSA)")
    c.add_argument("--precision", default="0", help="measuring error per border, same unit (default 0)")

    w = sub.add_parser("worth", help="expected value of grading vs selling raw")
    w.add_argument("--raw", required=True, help="what it sells for raw, USD")
    for g in GRADES:
        w.add_argument("--g" + g, help="what a grade %s sells for, USD" % g)
        w.add_argument("--p" + g, help="the chance of a %s, 0 to 1" % g)
    w.add_argument("--rest", help="value if it grades lower than every grade you gave")
    w.add_argument("--fee", help="flat grading fee per card, USD (default: the fee table)")
    w.add_argument("--service", help="force a service level from the fee table")
    w.add_argument("--ship", help="postage and insurance both ways, USD (default grade.ship_usd)")
    w.add_argument("--sell-fee-pct", help="marketplace fee on the sale, %% (default grade.sell_fee_pct)")
    w.add_argument("--grader", help="whose fee table (default: grade.grader in config, else PSA)")

    sub.add_parser("standards", help="print the centering limits")
    sub.add_parser("fees", help="print the fee table")

    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 2
    try:
        std = load_standards(a.standards)
        cfg = load_config(a.dir)
        if a.cmd == "centering":
            grader = a.grader or cfg.get("grader") or "PSA"
            names = list(std["graders"]) if grader.lower() == "all" else [grader]
            res = [centering(a.front, a.back, g, std, _num(a.precision, "--precision")) for g in names]
            if a.json:
                print(json.dumps(res if len(res) > 1 else res[0], indent=2))
            else:
                print("\n\n".join(centering_report(r) for r in res))
        elif a.cmd == "worth":
            prices = {g: getattr(a, "g" + g) for g in GRADES if getattr(a, "g" + g) is not None}
            chances = {g: getattr(a, "p" + g) for g in GRADES if getattr(a, "p" + g) is not None}
            res = worth(a.raw, prices, chances, rest=a.rest, fee=a.fee,
                        ship=a.ship if a.ship is not None else cfg.get("ship_usd", 0),
                        sell_fee_pct=a.sell_fee_pct if a.sell_fee_pct is not None else cfg.get("sell_fee_pct", 0),
                        grader=a.grader or cfg.get("grader") or "PSA", standards=std, service=a.service)
            print(json.dumps(res, indent=2) if a.json else worth_report(res))
        elif a.cmd == "standards":
            print(json.dumps(std["graders"], indent=2) if a.json else standards_report(std))
        elif a.cmd == "fees":
            print(json.dumps(std.get("fees", {}), indent=2) if a.json else fees_report(std))
    except GradeError as e:
        print("grade.py: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
