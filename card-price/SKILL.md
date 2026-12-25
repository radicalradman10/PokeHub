---
name: card-price
description: >-
  Price Tracker. Charts every card's price over time. Once a day it records
  the TCGplayer market price, and the Cardmarket trend in euros, for every
  card in your collection and watchlist into cards/prices.csv; it takes sealed
  product prices you read from sold listings; it shows the history with a
  sparkline, draws a clean SVG chart and lists the biggest movers. Use when the
  user says "track my cards", "what's my Umbreon worth now", "price history",
  "chart this card", "what moved this week", "add this sold price", "how much
  is a Delta Reign ETB going for", or on a daily schedule.
argument-hint: "[update | add | show | chart | movers] [item id]"
---

# card-price

The Price Tracker keeps one price history for everything the user owns or
watches, in `cards/prices.csv`, so other skills can read it: `/card-resale`
uses it for its trailing sell rule, `/card-collect` for what the binder is
worth, `/card-scout` for the premium a product sells at over MSRP.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/prices.py" update                     # every card in collection + watchlist
python3 "${CLAUDE_SKILL_DIR}/prices.py" update sv08.5-161 me06-138 # just these
python3 "${CLAUDE_SKILL_DIR}/prices.py" add sealed/delta-reign-etb 77.52 --name "Delta Reign Elite Trainer Box" \
    --kind sealed --source ebay-sold [--date 2026-12-01]
python3 "${CLAUDE_SKILL_DIR}/prices.py" show sv08.5-161
python3 "${CLAUDE_SKILL_DIR}/prices.py" chart sv08.5-161 --svg umbreon.svg
python3 "${CLAUDE_SKILL_DIR}/prices.py" movers --days 7
```

Every command takes `--dir` (default `cards`), `--today YYYY-MM-DD` and `--json`.

## What it reads and writes

| file | what |
| --- | --- |
| `cards/prices.csv` | `date,item_id,name,kind,variant,source,price_usd,price_eur`, one row per printing per day per source |
| `cards/collection.csv` | the cards to track (`/card-collect` keeps it; sold ones are skipped) |
| `cards/watchlist.txt` | more card ids, one per line, an optional variant after it, `#` for notes |
| `cards/cache/tcgdex/` | TCGdex card responses (reused for 6 hours by `update`, 24 by `show`) |

Item ids: a TCGdex card id for a single (`sv08.5-161`), `sealed/<slug>` for
sealed product (`sealed/delta-reign-etb`). Sources: `tcgplayer-market` and
`cardmarket-trend` come from TCGdex; anything you add yourself says where it came
from (`ebay-sold`, `tcgplayer-sold`, `user`).

## Setup

Nothing to install. To watch cards you do not own, create `cards/watchlist.txt`:

```
# cards I want
sv08.5-161
me06-138          # Mega Rayquaza ex special illustration rare
me06-001 reverse-holofoil
```

Card ids come from `/card-rarity` or `https://api.tcgdex.net/v2/en/cards?name=umbreon`.

## Steps

1. **Daily: `update`.** For each card it takes the TCGplayer market price of the holofoil print
   if there is one, else normal, else reverse holo (a variant named in the collection or the
   watchlist wins, and each printing you hold gets its own row), plus the Cardmarket trend in euros
   for the same print. A printing that already has today's row is skipped, so running it twice adds
   nothing. A card that fails is listed as FAILED and skipped. If TCGdex answers 429 or 403, or three
   cards in a row fail, it stops, keeps the rows it already has, and says so.
2. **Sealed product: `add`.** No free API prices sealed boxes. Read sold listings in the user's
   browser (Claude in Chrome): eBay sold listings or TCGplayer's sales history for that exact
   product, in English, sealed. Use three or more recent sales, leave out lots and damaged boxes,
   and add the median with `--source ebay-sold` (or `tcgplayer-sold`) and `--date` of the sales.
   Several rows on one day are averaged into one point.
3. **`show ITEM`.** The rows, a sparkline, first, last, high, low and how far it sits under its
   high. With under 7 days of history it also prints Cardmarket's own 1-, 7- and 30-day averages
   from TCGdex as a quick trend. A card with prices for two printings is followed in the one with
   the most prices; `--variant reverse-holofoil` picks another (`chart` takes it too).
4. **`chart ITEM --svg file.svg`.** A plain line chart with dollar and date labels. Needs two
   days or more.
5. **`movers --days 7`.** The biggest percent changes, each printing on its own: the latest price
   against the last price on or before seven days ago. Items without a price that old are listed
   separately.

## Worked example (real output, 2 December 2026)

`update`, with the watchlist above:

```
  sv08.5-161    Umbreon ex                 holofoil          $1,077.81  EUR 1289.68
  me06-138      Mega Rayquaza ex           holofoil            $302.85  EUR 227.35
  me06-141      Mega Rayquaza ex           holofoil            $210.92  EUR 145.87
  me06-001      Heracross                  reverse-holofoil      $0.22  EUR 0.05
4 row(s) added to cards/prices.csv for 2026-12-02.
```

`show sv08.5-161` on day one:

```
  Quick trend (Cardmarket via TCGdex, EUR, holofoil):
    1-day avg 950.00   7-day avg 981.41   30-day avg 1121.12   trend 1289.68
    7-day vs 30-day average: -12.5% (falling)
    TCGplayer today: market $1,077.81, low $919.90, mid $1,176.00
```

Sealed: the Delta Reign Pokémon Center ETB ($59.99 MSRP) had a TCGplayer market
price of $527.97 the morning after Pokémon Center pre-orders sold out
(2026-10-01) and $140.45 on 2026-12-02. Added with `add ... --source
tcgplayer-market --date`, then `movers --days 30`:

```
    -73.4%  sealed/delta-reign-pc-etb  Delta Reign Pokémon Center ETB $527.97 (2026-10-01) -> $140.45 (2026-12-02)
```

and `chart sealed/delta-reign-pc-etb --svg pc-etb.svg` draws that line from
$527.97 down to $140.45. Say what it shows: still more than twice MSRP, and
73% under where it started.

## What it never does

- It never makes up a price. No price on TCGdex means no row, and sealed prices come only from
  listings the user or Claude actually read, with the source named.
- It never edits or deletes past rows. A wrong row is fixed by hand in the CSV, with the user.
- It never sells, lists or buys. Selling is `/card-resale`, and only after the user's yes.
- It never works around a 403 or 429.
- When TCGdex answers 5xx or does not answer at all, it retries once after a short wait (never on 403/429).

## Fine print

- Prices are recent sales averages. They are not what you net after marketplace fees, postage and
  grading, and they do not predict the next price. Not financial advice.
- TCGdex (https://tcgdex.dev) passes on TCGplayer (USD) and Cardmarket (EUR) prices, refreshed
  about once a day. Cardmarket is a European market: its euro prices are not converted.
- Not affiliated with The Pokémon Company, Nintendo, TCGdex, TCGplayer, Cardmarket or eBay.
  Pokémon and the Pokémon TCG are trademarks of their owners, named here only to say what the
  data is about.
