---
name: card-resale
description: >-
  Resale. Scans the upcoming Pokémon TCG drops every week and proposes the
  ones worth buying, sized to your budget, so /card-snipe can get the pack on
  release with your yes. Checks everything you hold against its price history
  with a trailing rule and says hold or sell now: it sells on the way down
  from the peak, after the high. Works out eBay and TCGplayer fees, drafts the
  listing and records the sale. Use when the user says "what should I buy this
  week", "is it time to sell", "resell this", "list my Umbreon", "what will I
  net", "set up the Monday run", or "it sold".
argument-hint: "[weekly | peak ITEM | fees --price N | list ITEM | sold ITEM]"
---

# card-resale

Resale is the loop: every Monday it reads the drops card-scout scored, writes
the ones worth buying into `cards/orders.json` as proposals, and checks each
thing you hold for a sell signal. It drafts the listing when it is time. It
never buys, lists or sells anything itself: /card-snipe asks your yes at the
store, and you press the last button on the marketplace.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/resale.py" weekly                    # the Monday run
python3 "${CLAUDE_SKILL_DIR}/resale.py" peak sv08.5-161           # hold or sell, with the numbers
python3 "${CLAUDE_SKILL_DIR}/resale.py" fees --price 1250 --cost 760 [--market tcgplayer]
python3 "${CLAUDE_SKILL_DIR}/resale.py" list sv08.5-161           # draft -> cards/listings/sv08-5-161.json
python3 "${CLAUDE_SKILL_DIR}/resale.py" posted sv08.5-161         # after the user posted it
python3 "${CLAUDE_SKILL_DIR}/resale.py" sold sv08.5-161 --price 1077.81 --order-ref N [--fees 143.21]
```

When the user holds two kinds of one card (two printings, or a raw and a
graded copy), `list` and `sold` ask which one: `--variant` and `--grade`
(`--grade raw` for the ungraded copy).

Every command takes `--dir` (default `cards`), `--json` and `--today YYYY-MM-DD`.

## What it reads and writes

| file | what |
| --- | --- |
| `cards/drops.json` | the drops and their `worth_it`, `score`, `why` (card-scout) |
| `cards/stock.json`, `cards/watch.json` | where a drop is sold and at what price (card-stock), if known |
| `cards/config.json` | `resale.*` (rule below), `budget.*`, `scout.horizon_days`, `scout.worth_it_score`, `ship.handling_days`; missing keys use the defaults shown |
| `cards/ledger.csv` | read for the budget; `sold` adds a `sell` and a `fee` row |
| `cards/orders.json` | `weekly` adds `proposed` orders, `from: card-resale` |
| `cards/collection.csv`, `cards/prices.csv` | what you hold and its price history (card-collect, card-price) |
| `cards/listings/<slug>.json` | `list` writes the draft; `posted` and `sold` update its status |
| `fees.json` (this folder) | the marketplace fees, with sources and the date checked |

It needs `../card-budget/budget.py` (folders side by side). If it is missing,
`weekly` says "run /card-budget" and stops before writing anything.

## The rules

**Weekly.** Drops with `worth_it` true that release between today and
today + `scout.horizon_days` (90). Quantity starts at
`budget.max_qty_per_product` (2), or the drop's `limit_per_customer` if lower,
and steps down until card-budget's `check_purchase` passes for the month the
money is spent (the release; this month for a pre-order), counting every open
order (proposed, ready, confirmed) as spent.
A drop that already has an order is never proposed twice. Drops under the bar
are listed as WATCHING with their score. A drop priced over your price rule
for its type (`budget.max_price_by_type`) is never proposed: it is listed
with the reason instead.

**Peak (the trailing rule).** From `cards/prices.csv`, one source (the one
with the most points) and only prices since you bought it. Each printing and
grade you hold is checked on its own cost and prices; another printing's
prices count only when yours has none. A raw card tagged with its condition
is checked at that share of the near-mint price (card-collect's Condition rule):

- SELL when the latest price is at least cost x (1 + `min_gain_pct`/100)
  (default +30%), AND it has fallen at least `trail_pct` (default 8%) from its
  running high, AND there are at least `min_points` (default 4) prices.
- Otherwise HOLD, with the high so far and the trigger price.
- Items held `max_hold_days` (default 365) or longer are flagged for review.

**The peak is only known afterwards.** Nobody knows a price was the top until
it falls. This rule sells on the way down, `trail_pct` under the high, so it
always sells below the top. A price that drops straight through your floor
does not trigger it: that call is yours.

**Fees** (`fees.json`, checked 2026-12-02, check current). eBay US, no Store,
trading cards: 13.25% of the total sale (item, shipping and the buyer's sales
tax) up to $7,500, 2.35% above, plus $0.40 per order ($0.30 at $10 or less),
https://www.ebay.com/help/selling/fees-credits-invoices/selling-fees?id=4822.
TCGplayer Level 1-4 seller: 10.75% of the subtotal, capped at $75 per
product, plus 2.5% of the order total + $0.30,
https://help.tcgplayer.com/hc/en-us/articles/201357836-TCGplayer-Fees.

## Schedule the Monday run

Set it up once as a recurring task: in the user's Claude app, a scheduled
task, or `/schedule` in Claude Code. Every Monday at 8:00 AM, with a prompt like:

> Run /card-scout to refresh the drops, /card-price to update prices, then
> /card-resale weekly. For each new proposal run /card-stock to find where it
> is sold and /card-snipe to plan it. Send me the report. Do not buy, list or
> sell anything.

A scheduled run has nobody to say yes, so it only proposes and reports.

## Steps

1. Run `weekly` and give the user the report in plain words: what is worth
   buying and why (the drop's `why`), what to hold, what to sell now.
2. For each proposal: /card-stock to find stores, then /card-snipe
   (`snipe.py plan --from-order ID`). Buying happens there, with a yes for
   that exact order.
3. For a SELL: `fees --price P --cost C` to show what they would net on eBay
   and TCGplayer. Ask whether they want to sell. Not a recommendation.
4. If yes: `list ITEM` and show the draft. The user adds their own photos and
   sets the condition. Claude may fill the listing form in the user's own
   browser and stops at the last button: the user presses it, or types yes
   for this exact listing (item, price, marketplace). Then `posted ITEM`.
5. When it sells: `sold ITEM --price P --order-ref N` (use `--fees` with the
   real invoice when known), then /card-ship with the `ship.py log` command it
   prints. If it says a file is in use, nothing was recorded: ask the user to
   close it (Excel, usually), then run `sold` again. An order number counts
   once per item: running `sold` again for the same sale changes nothing.

## Example

A real run on 2026-12-07 (Monday) with card-scout's real drops and an example
binder. The 2026-12-02 prices are real TCGplayer market prices (Umbreon ex
sv08.5-161 $1,077.81); every earlier Umbreon price is made-up example
history, and so are the costs. card-scout scored nothing over 75 this week:

```
WORTH BUYING: 0 new proposals in cards/orders.json (nothing is bought until you say yes)
  none this week
WATCHING (upcoming, scored under your 75-point bar by card-scout)
  Mega Evolution: Flowing Fists Elite Trainer Box, releases 2027-02-06: score 43
  Mega Evolution: Flowing Fists Booster Box (36 packs), releases 2027-02-06: score 30
  Mega Rayquaza ex Premium Tournament Collection, releases 2027-02-12: score 5
  Wonderful Waters Mini Tin (5 designs), releases 2027-01-29: score 0, not confirmed

SELL NOW (the trailing rule fired)
  sv08.5-161 Umbreon ex (holofoil): $1,077.81 on 2026-12-02, high $1,214.50 on 2026-10-20, down 11.3%; cost $760, +41.8%
     next: resale.py fees --price 1077.81, then resale.py list sv08.5-161
HOLD
  ... (Eevee ex and Mega Rayquaza ex: only 1 price point each, the rule needs 4)
  sealed/delta-reign-etb Delta Reign Elite Trainer Box: $77.52 on 2026-12-02 (+43.6%), high so far $77.52, trigger $71.32, floor $70.19
     high so far $77.52 (2026-12-02); it sells if the price falls to $71.32 (8% under the high)
CHECK
  sv08.5-167 Eevee ex (holofoil): held 645 days, past your 365-day max_hold_days: review it (sell, or keep it and say why)
```

The same run with the test drops file, where two scores are set by hand,
shows what a proposal looks like (it lands in `cards/orders.json` as `proposed`):

```
  1. Pokémon Day 2027 Collection, releases 2027-01-29 (o-2027-01-29-1)
     2 x $14.99 (store not checked yet: run /card-stock), budget PASS: $32.38 incl. tax, $267.62 left that month
```

What the Umbreon would net (`fees --price 1077.81 --cost 760`):

```
  final value fee, 13.25% of $1,077.81                          $142.81
  per-order fee (order over $10)                                  $0.40
  you get                                                       $934.60
  profit on $760 cost, before postage (+23.0%)                  $174.60
Same sale on TCGplayer: fees $102.25, you get $975.56.
```

The draft (`list sv08.5-161`): title (77/80) "Umbreon ex 161/131 Prismatic
Evolutions Special Illustration Rare Pokemon TCG", condition "Ungraded (set the
card condition after you look at it)", shipping "bubble mailer, tracked package
service, signature confirmation" (eBay protects orders of $750 or more only with
signature confirmation), status `draft`.

## What it never does

- Never buys, lists or sells. Proposals go through /card-snipe and a yes;
  listings go up only when the user presses the button or says yes for that listing.
- Never runs a purchase or a listing from a scheduled task.
- Never promises a price, a peak or a profit, and never calls a sale a recommendation.
- Never types passwords, card numbers or one-time codes.

## Fine print

Not financial advice. Prices fall too: sealed product can fall below retail,
and a card that ran up can fall back. The trailing rule cannot see the future;
it only reacts to prices already recorded. Market price is what copies traded
for, not what you will net: fees and postage come off, and your own invoice
wins over `fees.json`. Not affiliated with The Pokémon Company, eBay or TCGplayer.
