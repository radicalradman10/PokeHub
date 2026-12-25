---
name: card-collect
description: >-
  Collection Keeper. Keeps your Pokémon card binder and its value: every card
  and sealed product you own in cards/collection.csv, with what you paid. Looks
  cards up on TCGdex (name, set, rarity), values the binder from the latest
  prices card-price recorded, shows gain and loss per item and in total, your
  top cards, and how much of a set you own. Unpriced items are listed, never
  guessed. Use when the user says "add this card", "what's my binder worth",
  "my collection", "how much am I up", "my top cards", "how much of
  Prismatic Evolutions do I have", or "export my collection".
argument-hint: "[add ITEM --cost N | value | top 10 | set SET_ID]"
---

# card-collect

The Collection Keeper is the record of what you own. card-snipe adds what it
buys as `incoming`; you add the rest. Everything else in the pack reads this
file: card-price tracks the prices of what is in it, card-resale checks it for
sell signals, card-ship looks up names from it.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/binder.py" add sv08.5-161 --cost 760 --bought-on 2026-04-18 --store eBay
python3 "${CLAUDE_SKILL_DIR}/binder.py" add sealed/delta-reign-etb --qty 2 --cost 53.99 --name "Delta Reign Elite Trainer Box"
python3 "${CLAUDE_SKILL_DIR}/binder.py" add sv08.5-161 --cost 1400 --grade "PSA 10"
python3 "${CLAUDE_SKILL_DIR}/binder.py" list [--status held]
python3 "${CLAUDE_SKILL_DIR}/binder.py" value
python3 "${CLAUDE_SKILL_DIR}/binder.py" top 10 [--by gain]
python3 "${CLAUDE_SKILL_DIR}/binder.py" set sv08.5 [--missing]
python3 "${CLAUDE_SKILL_DIR}/binder.py" export --csv binder.csv
```

Every command takes `--dir` (default `cards`), `--json` and `--today YYYY-MM-DD`.

## What it reads and writes

| file | what |
| --- | --- |
| `cards/collection.csv` | `item_id,name,kind,set,variant,qty,cost_each,bought_on,store,grade,status,sold_on,sold_price,note`; status `incoming`, `held`, `listed`, `sold` |
| `cards/prices.csv` | read only: the latest USD price per item (card-price writes it) |
| `cards/cache/collect-*.json` | TCGdex card and set responses, kept 7 days |

The user can edit `collection.csv` in Excel: the dates Excel writes
(`12/24/2026`) are read, and columns they add stay (give each one a title).
The column names must stay the first line; without them a command stops and
changes nothing. Close the file before a command that changes it.

## The rules

- **Ids.** A TCGdex card id for singles (`sv08.5-161`), `sealed/<slug>` for
  sealed product (`sealed/delta-reign-etb`). Find a card's id with /card-rarity
  or on tcgdex.dev.
- **Lookup.** `add` reads `https://api.tcgdex.net/v2/en/cards/{id}` (free, no
  key) for the name, set, rarity and variant. The variant is named the way
  TCGplayer prices it (`holofoil`, `normal`, `reverse-holofoil`), the same
  names card-price uses; when a card has several, it asks for `--variant`.
  Sealed product has no free lookup: give `--name`.
- **Cost** is what you paid each, tax and shipping included.
- **Value** is the newest USD price in `cards/prices.csv`. When one day has
  several sources: `tcgplayer-market`, then `ebay-sold`, then `user`. A graded
  card uses prices whose variant is its grade (`PSA 10`) and is flagged when it
  only has raw prices. Prices over 14 days old are flagged.
- **Condition**: TCGplayer's market price is for a near-mint copy. A raw card
  with `Condition: Heavily Played` in its note (`--note`; or NM, LP, MP, HP,
  DMG) counts at a share of it: near mint 100%, lightly played 75%, moderately
  played 50%, heavily played 30%, damaged 15%. There is no official figure:
  these are the rounded middles of the ranges in guides by
  [Rare Candy](https://rarecandy.com/blog/pokemon-card-condition-guide),
  [Pokex](https://scanpokemon.com/guides/pokemon-card-conditions) (two guides),
  [PokeScope](https://pokescope.app/condition-guide/) and
  [Eyevo](https://eyevotcg.com/blog/pokemon-card-condition-guide/), read on
  2026-12-24. A graded card, a Collectr price and a sold price you added are
  left alone: they are already for a copy like yours. No tag counts as near mint.
- **Gain** = (price - cost each) x qty. Sold rows count as realized gain
  (`sold_price` is per unit), before fees and postage.
- **Set completion** compares what you own (not sold) with TCGdex's card list
  for the set (`/sets/{id}`), including secret rares past the official count.
- **Network**: one door, a card-skill User-Agent, 20 s timeout, cached; it
  stops on HTTP 403 or 429 and never retries around a block. A failed fetch
  falls back to the cache when there is one.

## Steps

1. Adding: run `add` with the id and the cost. Read back what TCGdex says the
   card is and check it with the user (name, set, number, variant). Ask for
   the grade if it is slabbed.
2. Prices: run /card-price (`prices.py update`) so every card has a price
   today. Sealed product is priced by hand there, from sold listings.
3. `value` for the whole binder, `top 10` for the highlights. Say plainly what
   is unpriced and what is stale.
4. For a set the user is chasing: `set SET_ID --missing`.

## Example

A real run on 2026-12-02: four `add` commands looked the cards up on TCGdex,
then card-price recorded that day's real TCGplayer market prices. The costs and
purchase dates are made up for the example; the Delta Reign ETB price ($77.52)
is the TCGplayer market price card-scout found that day.

```
$ binder.py add sv08.5-161 --cost 760 --bought-on 2026-04-18 --store eBay
Added 1 x Umbreon ex (Prismatic Evolutions, sv08.5-161, Special illustration rare, holofoil) at $760 each, held, bought 2026-04-18.

$ binder.py value
item                     name                            qty  cost each      price  (date, source)                     value                   gain
sv08.5-161               Umbreon ex                        1       $760  $1,077.81  2026-12-02 tcgplayer-market    $1,077.81      +$317.81 (+41.8%)
sv08.5-167               Eevee ex                          1        $95    $140.20  2026-12-02 tcgplayer-market      $140.20       +$45.20 (+47.6%)
me06-138                 Mega Rayquaza ex                  1       $280    $302.85  2026-12-02 tcgplayer-market      $302.85        +$22.85 (+8.2%)
sealed/delta-reign-etb   Delta Reign Elite Trainer Box     2     $53.99     $77.52  2026-12-02 tcgplayer-market      $155.04       +$47.06 (+43.6%)

Priced: 4 rows, cost $1,242.98, value $1,675.90, gain +$432.92 (+34.8%)
Market prices are what copies trade for, not what you would get: fees and postage come off (resale.py fees). Not financial advice.

$ binder.py set sv08.5
Prismatic Evolutions (sv08.5), released 2025-01-17: you own 2 of 180 cards (1.1%), 0 of the 131-card main set.
Owned: 161 Umbreon ex, 167 Eevee ex
Missing: 178 cards, first 20 (--missing for all):
  001 Exeggcute, 002 Exeggutor, 003 Pinsir, 004 Budew, 005 Leafeon, 006 Leafeon ex, ...
```

Both cards are numbered past 131, the official count, so neither counts toward
the main set: they are secret rares.

## What it never does

- Never guesses a price: no price in `cards/prices.csv` means "unpriced".
- Never marks anything sold: sales go through /card-resale (`resale.py sold`),
  which also writes the ledger.
- Never treats a raw card's price as a graded card's value without saying so.

## Fine print

Values are market prices from TCGplayer via TCGdex, or what you entered: what
copies traded for, not an offer and not what you would net. Prices move every
day. Not financial advice. Pokémon card data from TCGdex (tcgdex.dev). Not
affiliated with The Pokémon Company, TCGdex or TCGplayer.
