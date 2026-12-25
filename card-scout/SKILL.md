---
name: card-scout
description: >-
  Drop Scout. Finds the rarest upcoming Pokémon card drops and ranks them.
  Lists the newest English Pokémon TCG sets from TCGdex and flags new ones,
  researches upcoming products (official pokemon.com news, Pokémon Center and
  retailer pre-order pages first, community news second), records each one
  with its source URL in cards/drops.json, and scores it 0 to 100 with a
  formula anyone can read. Use when the user says "what's dropping", "upcoming
  Pokémon sets", "new Pokémon cards coming out", "which drops are worth it",
  "scout the next release", "add this pre-order", or on a weekly schedule.
argument-hint: "[sets | add | score]"
---

# card-scout

The Drop Scout keeps one list of upcoming Pokémon TCG products, each with the
page that proves it, and ranks them so the user spends attention on the few
that matter. It finds and ranks. It never buys or reserves anything: worth-it
drops go to `/card-stock`, and only `/card-snipe` can lead to a purchase, after
the user's yes.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/scout.py" sets                      # newest English sets, NEW ones flagged
python3 "${CLAUDE_SKILL_DIR}/scout.py" sets --since 2026-06-01   # everything released since a date
python3 "${CLAUDE_SKILL_DIR}/scout.py" add --name "..." --product etb --release 2027-02-06 \
    --source https://... [--msrp 49.99] [--confirmed] [--signal chase_usd=302.85 ...]
python3 "${CLAUDE_SKILL_DIR}/scout.py" score                     # score, write back, ranked table
```

Every command takes `--dir` (default `cards`), `--today YYYY-MM-DD` and `--json`.

## What it reads and writes

| file | what |
| --- | --- |
| `cards/drops.json` | the drops and their scores (start from `drops.example.json` in this folder) |
| `cards/state/seen-sets.json` | the sets already seen, so only new ones are flagged |
| `cards/config.json` | `scout.worth_it_score` (default 75) and `scout.horizon_days` (default 90) |
| `cards/cache/tcgdex/` | TCGdex responses: the list of sets kept 12 hours, the rest 7 days |

## Step 1: what is out

Run `sets`. It reads TCGdex's English set list, fetches the release date of the
newest sets only, leaves out Pokémon TCG Pocket (digital) and flags any set not
seen before as NEW. TCGdex lists released sets only. A NEW set means a release
just happened: run `/card-rarity` on it.

## Step 2: what is coming (the weekly research)

Search in this order, and open every page you cite:

1. **Official news.** pokemon.com news (`https://www.pokemon.com/us/pokemon-news`) and the press
   site (`https://press.pokemon.com`). Set names, release dates, prerelease dates. A date here is
   confirmed.
2. **Pokémon Center product pages** (`pokemoncenter.com`). Exclusive products, pre-order dates,
   the per-customer limit, sold-out status.
3. **Retailer pre-order pages.** Target, Walmart, Best Buy, GameStop, local game stores, online
   hobby shops. They prove a product exists and show its pre-order price and limit.
4. **Community news** (PokeBeach, PokeGuardian, ICv2 and the like). Early reveals. These stay
   rumours (`confirmed` false) until a page from 1 to 3 shows the product.

Rules:

- Every drop needs `--source`: the URL of a page you opened that shows it. Put any second source
  in `--note`.
- `--confirmed` only when an official or retailer page shows the product and its date.
- MSRP only from an official page, a store's own price or a trade publication. If nobody states
  it, leave `--msrp` out (it stays null). A reseller's pre-order price is not an MSRP: put it in
  the note.
- Never invent a set, a date, a price or a source. "Not announced" is a fine answer.
- A page that answers 403 or a CAPTCHA is closed to automated reading. Read it in the user's own
  browser with Claude in Chrome if they want, or skip it. Never work around a block.

## Step 3: fill the signals

| signal | what it means | where it comes from |
| --- | --- | --- |
| `special_set` | a special set (Prismatic Evolutions, Ascended Heroes): short print window | the official announcement |
| `chase_usd` | the top card's TCGplayer market price, USD | `/card-rarity`: `chase.py set <id> --top 1` on the set, or on the comparable previous set before release |
| `exclusive` | sold by one store only (a Pokémon Center ETB, a Target exclusive) | the product page |
| `limit_per_customer` | the store's per-customer limit (0 = none known) | the product page |
| `preorders_sold_out` | pre-orders sold out at the official store or most big retailers | the product pages, news |
| `prior_premium_pct` | how far over MSRP the comparable previous product sells now: (market or sold price minus MSRP) / MSRP x 100 | `/card-price`, plus that product's MSRP |

Leave a signal out when you do not know it. Unknown signals score nothing, and the
table lists them under "to fill".

## Step 4: score

```bash
python3 "${CLAUDE_SKILL_DIR}/scout.py" score
```

The score is the sum of these points, kept between 0 and 100:

| signal | points |
| --- | --- |
| special set | +20 |
| chase card | $500 or more +20, $200 +15, $100 +10, $50 +5 |
| exclusive to one store | +10 |
| limit per customer | 1 or 2: +10, 3 or 4: +5 |
| pre-orders sold out | +15 |
| comparable product over MSRP | 100% or more +20, 50% +15, 25% +10, 10% +5, under MSRP -10 |
| product | booster box +10, ETB +8, bundle or collection +5, tin or blister +2 |
| rumour (not confirmed) | -5 |

A drop is **worth it** when its score reaches `scout.worth_it_score` (75) and it
releases between today and `scout.horizon_days` (90) from now. Released drops and
drops further out are listed, never worth it. The tool writes `score`, `worth_it`
and `why` (the points that added up) back into `cards/drops.json`.

## Worked example (real output, 2 December 2026)

`sets`, first run in a new folder:

```
       id       name                         released    series             cards (official/total)
  NEW  me06     Delta Reign                  2026-11-06  Mega Evolution     103/141
  NEW  30th-c   30th Classic Collection      2026-09-16  Mega Evolution     30/30
  NEW  30th     30th Celebration             2026-09-16  Mega Evolution     128/161
  NEW  me05     Pitch Black                  2026-07-17  Mega Evolution     84/120
  ...
```

The research found four upcoming products and two recent ones (all in
`drops.example.json`, each with its source). The chase signal is Delta Reign's
top card, the Mega Rayquaza ex special illustration rare at $302.85 (from
`/card-rarity`). `score`:

```
   #  score  worth  release      days  product      name
   1     43  no     2027-02-06     66  etb          Mega Evolution: Flowing Fists Elite Trainer Box
   2     30  no     2027-02-06     66  booster-box  Mega Evolution: Flowing Fists Booster Box (36 packs)
   3      5  no     2027-02-12     72  collection   Mega Rayquaza ex Premium Tournament Collection
   4      0  no     2027-01-29     58  tin          Wonderful Waters Mini Tin (5 designs)  (rumour)
   5     58  no     2026-11-06    -26  etb          Delta Reign Pokémon Center Elite Trainer Box
   6     23  no     2026-11-06    -26  etb          Delta Reign Elite Trainer Box

  1. Mega Evolution: Flowing Fists Elite Trainer Box
       +15 chase card $302.85
       +5 limit 4 per customer
       +15 comparable product sells 55% over MSRP
       +8 product: etb
       under the 75-point bar
       to fill: msrp
```

Nothing is worth it yet. The Delta Reign Pokémon Center ETB (exclusive, limit 2,
sold out on pre-order) scored highest at 58 but is already released, and no
official page for a Flowing Fists Pokémon Center ETB was found on 2 December.
Say so plainly. When that page appears, add it with its limit and sold-out
status and score again.

## On a schedule

Weekly (Claude Code's scheduled tasks, or `/loop`): `sets`, then the research in
step 2 for anything new, `add` or `add --replace` for what changed (what you don't
give again stays: price, note, signals, set, confirmed; `--rumour` takes confirmed back), `score`, and a
short summary: new sets, new drops, anything worth it with its source link. Hand
worth-it drops to `/card-stock` to watch the stores.

## What it never does

- It never invents a set, a date, a price, a limit or a source, and never marks a rumour confirmed.
- It never buys, reserves or joins a queue. That path is `/card-stock` then `/card-snipe`, and
  nothing is bought without the user's yes for that exact order.
- It never works around a 403, a 429 or a CAPTCHA.
- When TCGdex answers 5xx or does not answer at all, it retries once after a short wait (never on 403/429).

## Fine print

- The score ranks attention. It is not a forecast. Sealed product can sell under MSRP, and a past
  premium does not repeat on cue. Not financial advice.
- TCGdex (https://tcgdex.dev) is a free community API. Release dates can differ by region; this
  skill uses the English data.
- Dates, prices and limits change. Open the source again before you act on a drop.
- Not affiliated with The Pokémon Company, Nintendo, TCGdex or any store. Pokémon and the
  Pokémon TCG are trademarks of their owners, named here only to say what the data is about.
