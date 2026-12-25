---
name: card-stock
description: >-
  Stock Finder. Finds where Pokémon TCG products are available: checks each
  product page on your watch list (Pokémon Center, Target, Walmart, Best Buy,
  GameStop, local game stores) once and politely, reads the store's own
  schema.org availability and price, and flags anything that just came in
  stock or opened for pre-order. Pages that block robots are read by Claude in
  your own browser, read only. Use when the user says "where can I buy it",
  "is it in stock", "check stock", "watch this product", "tell me when it
  drops", "find it in stores", or after /card-scout finds a drop.
argument-hint: "[check | add | mark]"
---

# card-stock

The Stock Finder answers one question per product page: can you buy it there
right now, and for how much. It asks each store once per run, reads what the
store itself publishes on the page, and never fights a store that says no.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/stock.py" add --drop ID --store "GameStop" --url URL
python3 "${CLAUDE_SKILL_DIR}/stock.py" check            # one GET per watched page -> cards/stock.json
python3 "${CLAUDE_SKILL_DIR}/stock.py" show             # the last results, no network
python3 "${CLAUDE_SKILL_DIR}/stock.py" mark URL in_stock --price 14.99   # what Claude read in your browser
python3 "${CLAUDE_SKILL_DIR}/stock.py" parse page.html --url URL         # a page saved from the browser
```

## What it reads and writes

| file | what |
| --- | --- |
| `cards/drops.json` | upcoming drops from card-scout (names, product type, MSRP) |
| `cards/watch.json` | the product pages to check: `drop_id, name, store, url` (a `max_price` left from before is ignored) |
| `cards/config.json` | `stores.min_minutes_between_checks` (default 5), `stores.check_every_minutes` (default 10), and your price rules: `budget.max_price_by_type`, `budget.per_item_max` |
| `cards/stock.json` | the results: `url, store, name, drop_id, status, price, checked_at, http, via` |

## Step 1: build the watch list from the drops

For each drop the user cares about in `cards/drops.json`, find its product
page at the stores they buy from: Pokémon Center, Target, Walmart, Best Buy,
GameStop, and local game stores (many run on Shopify and publish clean
availability). Search the store's site, or the web for the product name plus
the store. Use the product page itself, never a search or category page.
Before a product is listed, there is no page yet: add it when it appears.

```bash
python3 "${CLAUDE_SKILL_DIR}/stock.py" add --drop pokemon-day-2027-collection --store "Target" --url URL
```

A page has no max of its own. Your price rule for the product's type decides
at every store: `budget.max_price_by_type` in `cards/config.json` (the Price
rules in PokeHub's Settings), or `budget.per_item_max` ("everything else")
for a type with no rule. The type comes from the drop's `product`, else from
the name, read with card-budget the same way PokeHub and card-snipe read it
(`../card-budget/budget.py`; without it nothing is judged). Marketplace
listings (Walmart and others) often come from third-party sellers above the
rule: a NEW line ends with "(over your $60.00 ETB rule)" or "(within your
$60.00 ETB rule)", the table has a RULE column, and `--json` adds
`rule_type`, `rule_max` and `over_rule` to each result.

## Step 2: check

```bash
python3 "${CLAUDE_SKILL_DIR}/stock.py" check
```

For each page, in order: JSON-LD (`Product`, `ProductGroup` with
`hasVariant`, or a bare `Offer`; `offers` as one offer, a list or an
`AggregateOffer`, also inside `@graph`), then microdata
(`itemprop="availability"`), then nothing, which is `unknown`.

| schema.org says | status |
| --- | --- |
| InStock, LimitedAvailability, OnlineOnly, InStoreOnly | `in_stock` |
| PreOrder, PreSale | `preorder` |
| BackOrder, MadeToOrder | `backorder` |
| OutOfStock, SoldOut, Discontinued | `out_of_stock` |
| nothing readable, blocked, no answer | `unknown` |

`via` says where the status came from: `json-ld`, `microdata`, `text` (the
page had no schema.org availability, or did not load; see the note),
`blocked` (HTTP 403 or 429, or a CAPTCHA, "Robot or human?" or challenge
page) or `browser` (Claude read it in your browser).

Tell the user the table in plain words. Lead with any `NEW:` line: something
that just came in stock or opened for pre-order, and whether it is within
their price rule. Only a page within the rule is worth buying. Then hand over
to `/card-snipe` for anything they want to buy.

Only the product the page is about counts, not the related ones under it, and a
price that is not in US dollars is left out. `check` also drops the saved answers
of pages that are no longer in `cards/watch.json`.

## Step 3: unknown and blocked pages, in the user's own browser

A store that blocks scripts, or builds its page with JavaScript, gets
`unknown`. Claude never works around that: no retries, no other user agents,
no proxies, no CAPTCHA solving. Instead, with Claude in Chrome, Claude opens
the page in the user's own browser, reads it (the button says Add to cart,
Sold out, Pre-order or Coming soon, and the price), clicks nothing, and
records it:

```bash
python3 "${CLAUDE_SKILL_DIR}/stock.py" mark URL out_of_stock --price 49.99
```

If the page in the browser shows a CAPTCHA, leave it to the user.

## How often

`check` refuses to fetch a page again within `stores.min_minutes_between_checks`
(5 minutes in the example config) unless you pass `--force`, waits 2 seconds
between requests, and stops asking a store for the rest of the run after a
403, a 429, a robot check (whatever code it comes with) or no answer. After a
refusal none of that store's pages are asked for `stores.blocked_cooldown_hours`
(default 6) unless you pass `--force`. For a schedule, run `check` every
`stores.check_every_minutes` (10 by default) from a scheduled task, on a
short list of pages. Store terms of use vary and some forbid automated
access: read them, keep the list short and the interval sane, and use the
browser for any store that says no.

## Example

A real run on 2 December 2026 at 21:33 (US Eastern), six product pages, one
GET each:

```
STORE             ITEM                                              STATUS        PRICE    VIA        CHECKED
GameStop          Pokémon TCG: 30th Celebration Elite Trainer Box   out_of_stock  $99.99   json-ld    21:33
Walmart           Pokémon TCG: 30th Celebration Elite Trainer Box   in_stock      $115.95  json-ld    21:33
Best Buy          Pokémon TCG: 30th Celebration Elite Trainer Box   unknown                text       21:33
Target            Pokémon TCG: Phantasmal Flames Elite Trainer Box  unknown                text       21:33
Miniature Market  Pokémon TCG: Flowing Fists Elite Trainer Box      out_of_stock  $79.99   microdata  21:33
Total Cards       Pokémon Day 2027 Collection                       unknown                blocked    21:33
  Best Buy: no answer: The read operation timed out
  Target: no schema.org availability on the page: check it in your browser
  Total Cards: HTTP 429: the store refused this request; check it in your browser
NEW: in stock  Pokémon TCG: 30th Celebration Elite Trainer Box at Walmart, $115.95  https://www.walmart.com/ip/Pokemon-TCG-30th-Celebration-Elite-Trainer-Box/20640569221
3 unknown: Claude reads those pages in your own browser (read only), then stock.py mark.
```

GameStop and Walmart publish JSON-LD, Miniature Market publishes microdata.
Best Buy did not answer a script within 20 seconds, Target builds its page
with JavaScript, and the Shopify store answered 429: those three are for the
browser. The Walmart offer was in stock at $115.95: read the page before
calling that a deal (on 2 December 2026 the same box was $99.99 at GameStop).

This run is from before the RULE column. Today the table also has it, and with
a $60 ETB rule the Walmart line ends "(over your $60.00 ETB rule)".

## What it never does

- Never buys, adds to cart or clicks anything. It reads.
- Never retries around a block, rotates user agents or IPs, solves or skips a
  CAPTCHA, or hides who it is (User-Agent `card-skill/1.0`).
- Never checks a page more often than the interval allows.

## Fine print

- Not financial advice. In stock on a page is not a promise you will get one:
  popular drops sell out in seconds and pages can lag behind the store.
- Prices are what the page says at that moment, including third-party sellers.
- Nothing is bought or sold without the user's explicit yes in the chat for
  that exact order. Buying is `/card-snipe`, with `/card-budget`'s check first.
