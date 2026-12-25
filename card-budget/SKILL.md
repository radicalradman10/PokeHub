---
name: card-budget
description: >-
  Budget Keeper. Never spends past your limit. Checks every planned Pokémon TCG
  purchase against your own rules before anything is bought: a monthly limit
  (buys minus refunds, sales tax included), a per-item max, a max quantity per
  product, a reserve you keep back, pre-orders on or off, and a blocked list.
  Keeps the ledger of buys, sales, fees, shipping and refunds, and shows spent,
  remaining and profit to date. Use when the user says "set my budget", "my
  limit is $300 a month", "can I afford this", "how much have I spent", "log
  this buy", "am I up", or before /card-snipe or /card-resale buys anything.
argument-hint: "[check | log | status]"
---

# card-budget

The Budget Keeper is the gate every purchase in this pack passes. card-snipe
and card-resale call the same check (`check_purchase` in `budget.py`) when an
order is planned, and again at checkout with the real total. A BLOCK is final
for that order: it is not shown to the user for a yes and nothing is bought.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/budget.py" check --name "Pokémon Day 2027 Collection" --qty 2 --price 14.99
python3 "${CLAUDE_SKILL_DIR}/budget.py" check --name "..." --item-id sealed/x --qty 1 --price 59.99 --preorder
python3 "${CLAUDE_SKILL_DIR}/budget.py" check --name "Flowing Fists Elite Trainer Box" --product etb --price 64.99
python3 "${CLAUDE_SKILL_DIR}/budget.py" log buy --name "..." --item-id sealed/x --qty 2 --price 14.99 --amount 32.38 --store "Pokémon Center"
python3 "${CLAUDE_SKILL_DIR}/budget.py" log sell --name "..." --item-id sealed/x --qty 1 --price 45 --store eBay
python3 "${CLAUDE_SKILL_DIR}/budget.py" log fee --name "eBay fees" --amount 6.12
python3 "${CLAUDE_SKILL_DIR}/budget.py" status
```

Every command takes `--dir` (the data folder, default `cards`), `--json` and
`--today YYYY-MM-DD`. `check` exits 0 on PASS and 1 on BLOCK.

## What it reads and writes

| file | what |
| --- | --- |
| `cards/config.json` | the rules, in the `budget` section (start from `config.example.json` in this folder) |
| `cards/ledger.csv` | every buy, sell, fee, ship and refund: `date,type,item_id,name,qty,unit_price,amount,store,note` |

Amounts are always positive. A buy's amount is the total paid, tax included.
A sell's amount is the gross sale price; fees and postage are their own rows.

## Step 1: set the rules once

If `cards/config.json` does not exist, copy `config.example.json` from this
folder to `cards/config.json`. Then ask the user for each budget value in
plain words. Only money they can afford to lose.

- **monthly_limit**: the most they spend in one calendar month (default 300).
- **per_item_max**: the most they pay for one unit, before tax (default 200).
- **max_price_by_type** (price rules): the most they pay for one unit, before
  tax, of each product type: booster box, ETB, bundle, Ultra-Premium
  Collection, Super-Premium Collection, poster collection, tech sticker
  collection, tin, mini tin, blister. Anything else (other collections, packs,
  singles) uses `per_item_max`, and so does a type left out. Over its rule, a
  product is never proposed, planned or bought.
- **max_qty_per_product**: the most units of one product in a month (default 2).
- **reserve**: dollars of the monthly limit they always keep back (default 0).
- **sales_tax_pct**: their local sales tax rate (default 8). It is only an
  estimate for planning; the real checkout total replaces it at the yes.
- **allow_preorders**: false if they never want to pay before release.
- **blocked**: products they never buy, by item id (`sealed/...`) or by name
  ("booster box" blocks every name that contains "booster box").

The user can also change every rule in PokeHub's Settings tab.
A key the user leaves out uses the default, and the tool prints
"Defaults used for: ..." so they can see it. Never change a limit yourself.

## Step 2: check before anything is bought

```bash
python3 "${CLAUDE_SKILL_DIR}/budget.py" check --name "..." --item-id sealed/... --qty 2 --price 14.99 --store "..."
```

| rule | blocks when |
| --- | --- |
| monthly limit | what this month already spent (buys minus refunds) plus this total is over `monthly_limit` |
| reserve | the buy would leave less than `reserve` of the month's limit |
| price rule | the price of one unit, before tax, is over its type's rule in `max_price_by_type`, else over `per_item_max`. The type is `--product`, else the item id (`sealed/...-etb`), else the name ("Elite Trainer Box" or "ETB", "Ultra-Premium Collection" or "UPC", "Super-Premium Collection", "Poster Collection", "Tech Sticker Collection", "Mini Tin", "Booster Box", "Bundle", "Blister", "Tin"). card-scout's broader `collection` and `tin` are narrowed by the name, so its "Mini Tin" uses the mini tin rule |
| quantity | this quantity plus the same product bought this month is over `max_qty_per_product` |
| pre-order | it is a pre-order and `allow_preorders` is false |
| blocked | the item id or name is on the `blocked` list |
| format | no name, a quantity under 1, or a price that is not a positive number |

The month is the calendar month of `--today` (card-snipe passes the day
the money moves: the release day, or today for a pre-order). Shipping can be added with `--shipping`, and a
known checkout total with `--total` replaces the tax estimate.

Tell the user the result in plain words. For a BLOCK give the reason and the
fix: a smaller quantity, a different product, or a rule they may decide to
change themselves.

## Step 3: log what happened

- After a buy: card-snipe's `bought` logs it for you. A buy made outside the
  pack: `log buy ... --amount <receipt total>`.
- After a sale: `log sell` with the gross price, then `log fee` for the
  marketplace fees and `log ship` for the label (card-resale and card-ship do
  this when they are used).
- A return: `log refund --amount <what came back>`.

`log` records what already happened. It never blocks, but it warns when a buy
takes the month over the limit.

## Step 4: status

`status` prints this month against the limit and, to date: bought, refunds,
sales, fees, shipping, profit on what was sold (sale price minus the average
cost of those units, fees and shipping) and net cash. Stock still held is not
counted as profit or loss: it is only worth what it sells for.

## Example

Planning two Pokémon Day 2027 Collections ($14.99 MSRP each, release January
29, 2027, per ICv2:
https://icv2.com/articles/markets/view/63870/pokemon-day-2027-collection-hits-preorder;
check current) with the example config, on 2 December 2026:

```
PASS  2 x Pokémon Day 2027 Collection at $14.99 each (Pokémon Center)
  total             $32.38 incl. 8% sales tax (estimate)
  spent this month  $0.00 of $300.00 in December 2026
  left after this   $267.62
Within your budget. This is a rules check, not a yes: nothing is bought until you say yes.
```

A third box is blocked by the quantity rule:

```
BLOCK  3 x Pokémon Day 2027 Collection at $14.99 each (Pokémon Center)
  total             $48.57 incl. 8% sales tax (estimate)
  spent this month  $0.00 of $300.00 in December 2026
  left after this   $251.43
  - quantity: 3 is over your max of 2 per product
Blocked. Nothing over your limits gets bought. Change the plan or, if you decide to, your rules.
```

## For the other skills

```python
load_config(data_dir) -> dict           # cards/config.json over the defaults; missing file -> defaults
read_ledger(path) -> list of dict       # ledger.csv rows, numbers as floats; missing file -> []
check_purchase(config, ledger, item, today) -> {"verdict", "reasons", "total",
                                               "spent_this_month", "remaining_after", ...}
```

`item` is `{"name", "item_id", "qty", "price_each", "store", "preorder"}`,
optionally `"shipping"` and `"total"` (the real checkout total).

## What it never does

It never buys, sells or lists anything, never raises a limit on its own,
never treats a PASS as the user's yes, and never asks for card numbers or
bank details. A PASS only means the purchase may be shown to the user.

## Fine print

- Not financial advice. This is arithmetic on the user's own numbers. Prices
  fall too, and sealed product does not always sell for more than it cost.
- Sales tax here is an estimate from one rate in the config. The total on the
  store's checkout screen is the one that counts.
- Nothing is bought or sold without the user's explicit yes in the chat for
  that exact order (item, quantity, store, total).
