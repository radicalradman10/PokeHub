---
name: card-snipe
description: >-
  Release Sniper. Gets Pokémon TCG products on release for you, with your yes.
  Plans the order (store, quantity, price, release time), runs it through your
  budget, prints a run sheet with the countdown and a checklist, puts Claude on
  the product page early in your own signed-in browser, fills the cart and
  stops at the final Place order button until you type yes for that exact
  order. Records your words and the purchase. Use when the user says "get it on
  release", "snipe this drop", "buy it when it drops", "be ready at 9am",
  "set up the release", or after /card-stock or /card-resale.
argument-hint: "[drop id or order id]"
---

# card-snipe

The Release Sniper is the only skill in this pack that can lead to a
purchase at release, so it is the strictest. An order is placed only after
three gates, every time:

1. **card-budget passed this exact order** (item, quantity, total) when it
   was planned, and again at checkout with the real total.
2. **The plan is checked**: the quantity is within the store's per-customer
   limit when it is known, and the price is within the user's price rule
   for the product's type (card-budget checks it).
3. **The user typed yes in the chat for this one order**, at the final Place
   order button, with the real total on the screen. The tool records the
   words and the time.

No yes, no order. Claude clicks Place order once, only after the yes is recorded.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/snipe.py" plan --drop ID --store "Pokémon Center" --url URL --qty 2 --at 2027-01-29T09:00:00-05:00
python3 "${CLAUDE_SKILL_DIR}/snipe.py" plan --from-order ID          # a card-resale proposal
python3 "${CLAUDE_SKILL_DIR}/snipe.py" ready ID                      # the run sheet
python3 "${CLAUDE_SKILL_DIR}/snipe.py" countdown ID --wait           # exits when it is time to be on the page
python3 "${CLAUDE_SKILL_DIR}/snipe.py" confirm ID --total 32.38 --yes "<the user's reply, word for word>" [--price 14.99]
python3 "${CLAUDE_SKILL_DIR}/snipe.py" bought ID --total 32.38 --order-no N
python3 "${CLAUDE_SKILL_DIR}/snipe.py" missed ID --note "sold out"   # or: cancel ID, list
```

`snipe.py` never opens a store, never clicks and never pays. It keeps the
plan, the clock and the record of the yes. Claude does the clicking in the
user's own browser with Claude in Chrome.

## What it reads and writes

| file | what |
| --- | --- |
| `cards/config.json` | `snipe.arrive_minutes_early` (default 10), `snipe.refresh_seconds` (default 15), the `budget` rules |
| `cards/drops.json` | name, MSRP, release and per-customer limit of a drop (card-scout) |
| `cards/orders.json` | the orders: `proposed`, `ready`, `confirmed`, `bought`, `missed`, `cancelled` |
| `cards/ledger.csv` | `bought` appends the buy (card-budget reads it) |
| `cards/collection.csv` | `bought` adds the item as `incoming` (card-collect) |

card-budget must sit next to this folder (`../card-budget/budget.py`). If it
is missing, the tool says "run /card-budget" and plans nothing. The budget
check includes your price rules: an order over its product type's rule
(`budget.max_price_by_type`, the type from the drop) is not planned, and is
stopped at checkout if the store's price came in higher (`confirm --price`).

## Setup, by the user, once per store

- Sign in at the store in their own Chrome, the browser Claude in Chrome uses.
  One account, their own. Claude never types a password or a one-time code.
- Save their shipping address and payment method in that store account
  themselves. Claude never types card numbers, a CVV or bank details.
- Read the store's purchase limit for the product when it is shown.

## Steps

1. **Plan.** `plan` with the drop id, store, product page URL, quantity and
   release time with its offset. Stores rarely publish an exact time: use the
   time the user expects the listing to go live, or `--at now` for something
   in stock now. Price defaults to the drop's MSRP. Only a PASS becomes `ready`.
   `--preorder` is for one the store charges when it is placed: it counts in
   this month's budget. `--no-preorder` turns a proposed pre-order into a buy
   on release day.
2. **Run sheet.** `ready ID` and go through it with the user: release time in
   their timezone, T-minus, the checklist, and the exact question Claude will
   ask at the end.
3. **Wait.** `countdown ID --wait` in the background. It exits
   `arrive_minutes_early` before release.
4. **Be on the page early.** Open the product page in the user's browser.
   Read only until release. Refresh no faster than every `refresh_seconds`.
   If the store shows a queue or waiting room, wait in it once, in one tab,
   like a person.
5. **Add to cart.** When Add to cart appears, set the planned quantity, never
   more and never over the store's per-customer limit, and add it. Go to
   checkout. Check the cart: the item, the quantity, nothing else in it.
6. **Stop at the final button.** Read the total and the price each. Ask, in one
   message: "Place order: 2 x Pokémon Day 2027 Collection at Pokémon Center,
   $32.38 total. Yes?"
7. **Record the yes.** `confirm ID --total <screen total> --yes "<reply>"`.
   Add `--price <price each on the screen>` when it is not the planned price;
   a total above the plan needs it, so the price rule is checked at the real
   price, and a yes that names the new total. A yes that says anything beyond
   this one order ("yes once it drops", "yes, buy one") does not count.
   If it prints "Not recorded", do not click: ask again.
8. **Place it.** Only after "Recorded your yes", click Place order once.
   Read the order number on the confirmation page and run `bought`.
9. **If it sells out**, errors or the queue ends: `missed ID --note ...`
   and tell the user. Do not loop on the page.

If a CAPTCHA, a password prompt or a one-time code appears at any point,
stop and hand the browser to the user. They do it themselves, or the attempt ends.

## Example

Two Pokémon Day 2027 Collections ($14.99 MSRP, release January 29, 2027 per
ICv2; check current) at Pokémon Center, with the example config. The 9:00
Eastern time is the user's guess: Pokémon Center did not publish one. Planned
on 2 December 2026:

```
o-2027-01-29-1  READY
  2 x Pokémon Day 2027 Collection at Pokémon Center, $14.99 each
  release   Fri 29 Jan 2027 09:00 UTC-05:00
  budget    PASS: $32.38 incl. 8% tax, $267.62 left of $300.00 in January 2027
Ready. Next: snipe.py ready o-2027-01-29-1 for the run sheet.
```

The run sheet:

```
RELEASE RUN SHEET  o-2027-01-29-1  READY
  2 x Pokémon Day 2027 Collection at Pokémon Center, $14.99 each
  https://www.pokemoncenter.com/
  release    Fri 29 Jan 2027 09:00 UTC-05:00 (store time as planned)
             Fri 29 Jan 2027 09:00 EST (your time)
  T-minus    57d 11h 30m 55s
  be there   08:50 your time, 10 min early; refresh no faster than every 15 s

Checklist
  [ ] you are signed in at Pokémon Center in your own browser (the one Claude in Chrome uses)
  [ ] your shipping address and payment are saved at Pokémon Center, by you (Claude never types them)
  [ ] your Pokémon Center cart is empty
  [x] budget PASS: $32.38 incl. 8% tax, $267.62 left of $300.00 in January 2027
  [ ] per-customer limit: not known yet; read it on the product page, you plan 2

At the final Place order button Claude stops and asks:
  Place order: 2 x Pokémon Day 2027 Collection at Pokémon Center, $32.38 total. Yes?
The yes it needs from you, typed in the chat:
  yes, buy 2 for $32.38
```

At checkout the user first replies "sure, go for it":

```
Not recorded: only a reply that starts with "yes" counts (not ok, sure, go, do it).
Ask again: Place order: 2 x Pokémon Day 2027 Collection at Pokémon Center, $32.38 total. Yes?
```

Then "yes, buy 2 for $32.38":

```
Recorded your yes for o-2027-01-29-1: "yes, buy 2 for $32.38" at 2027-01-29T09:01:40-05:00.
2 x Pokémon Day 2027 Collection at Pokémon Center, $32.38 total. Budget PASS, $267.62 left of $300.00 in January 2027.
Claude may click Place order once. Then: snipe.py bought o-2027-01-29-1 --total 32.38 --order-no N
```

## What it never does

- Never places an order without all three gates, and never two orders on one yes.
- Never solves or skips a CAPTCHA, jumps or multiplies a queue, opens extra
  tabs or sessions, uses more than one account or address, or refreshes
  faster than `snipe.refresh_seconds`.
- Never buys more than the planned quantity or the store's per-customer limit.
- Never types a password, a card number, a CVV or a one-time code.
- Never buys from a scheduled or background task with nobody there to say yes.

## Fine print

- Be honest with the user: big drops sell out in seconds, stores use queues
  and bot protection, and this is one person in one browser. It may miss.
- Not financial advice. Buying to resell can lose money; prices fall too.
- Store terms vary. Respect per-customer limits and the store's rules.
- Nothing is bought or sold without the user's explicit yes in the chat for
  that exact order (item, quantity, store, total).
