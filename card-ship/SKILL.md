---
name: card-ship
description: >-
  Shipper. Packs and ships every sale. Picks the method for each Pokémon card
  or sealed product you sold (eBay standard envelope for a cheap raw card,
  tracked bubble mailer, a padded box for sealed, signature confirmation when
  eBay or TCGplayer needs it for seller protection), prints the packing
  checklist and a weight estimate, logs every sale to ship and flags anything
  late. It never buys postage. Use when the user says "how do I ship this",
  "pack this card", "it sold, now what", "what do I need to ship", "did I ship
  everything", or after /card-resale records a sale.
argument-hint: "[pack --value N | log ITEM | shipped ITEM | due]"
---

# card-ship

The Shipper takes over when something sells. It works out how to send it,
what to pack it in and what the marketplace needs (tracking, signature
confirmation) for the seller to stay protected, and keeps the list of sales
still to ship. The user buys the label on the marketplace or a label service;
this skill never buys postage and never touches money.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/ship.py" pack --value 1077.81                     # a raw card on eBay
python3 "${CLAUDE_SKILL_DIR}/ship.py" pack --value 77.52 --kind sealed --product etb
python3 "${CLAUDE_SKILL_DIR}/ship.py" pack --value 300 --graded --marketplace tcgplayer
python3 "${CLAUDE_SKILL_DIR}/ship.py" log sv08.5-161 --value 1077.81 --order-ref N
python3 "${CLAUDE_SKILL_DIR}/ship.py" shipped sv08.5-161 --tracking NUMBER [--postage 6.45]
python3 "${CLAUDE_SKILL_DIR}/ship.py" due
python3 "${CLAUDE_SKILL_DIR}/ship.py" list
```

Every command takes `--dir` (default `cards`), `--json` and `--today YYYY-MM-DD`.

## What it reads and writes

| file | what |
| --- | --- |
| `rules.json` (this folder) | the marketplace rules, with source URLs and the date checked |
| `cards/config.json` | `ship.handling_days` (default 2), `resale.marketplace` (default ebay) |
| `cards/collection.csv` | name, kind and grade of the item (card-collect) |
| `cards/shipments.csv` | `sold_on,item_id,name,order_ref,value,method,signature,insured,tracking,shipped_on,status`; status `to_ship` or `shipped` |
| `cards/ledger.csv` | `shipped --postage` adds a `ship` row with what the label cost |

## The rules

Checked 2026-12-02 on the official help pages. They change: check current.

- **eBay standard envelope**: raw trading cards only, a selling price of $20
  or less per item (before tax), up to 3 oz, no larger than 6.125 x 11.5 in,
  under 0.25 in thick, at most 2 cards in toploaders, no graded cards. The
  label is bought on eBay ($0.82 for 1 oz that day) and has tracking built in.
  https://www.ebay.com/help/selling/shipping-items/setting-shipping-options/ebay-standard-envelope?id=5308
- **eBay signature confirmation**: an order of $750 or more (the total the
  buyer paid, shipping and tax included) needs it for seller protection if the
  buyer says it never arrived or opens a payment dispute (not needed with eBay
  International Shipping).
  https://www.ebay.com/help/policies/member-behavior-policies/signature-confirmation-policy?id=5154
- **TCGplayer**: tracking recommended over $20, required over $49.99;
  signature confirmation required for orders of $250 or more. Its free tracked
  packing slip covers eligible orders of $49.99 or less in a windowed envelope.
  https://help.tcgplayer.com/hc/en-us/articles/202366108-How-should-I-ship-my-TCGplayer-orders
- **Everything else**: a tracked package. Cards: penny sleeve, toploader, team
  bag, cardboard both sides, bubble mailer. Graded: slab bag, cardboard, mailer.
  Sealed: factory seal left on, bubble wrap, a box with padding (a booster box
  goes box-in-a-box).
- **Weights** are rough estimates to pick the label weight (an ETB ships at
  about 1.5 lb per retailer listings). Weigh the packed parcel.
- **Due**: a sale must ship within `ship.handling_days` business days
  (Mon-Fri; public holidays are not skipped). Match it to the handling time
  on your listing.
- `--value` is the order total the buyer paid; the signature rules use it.
  `--item-price` (one item, before shipping and tax) is what the $20 envelope
  rule uses, and `--cards` is how many cards are in the order.

## Steps

1. When /card-resale records a sale, run the `log` command it prints, with the
   buyer's sales tax added to `--value` when it is known.
2. Run the `pack` command `log` prints and walk the user through the checklist.
3. The user buys the label themselves, on the marketplace or a label
   service, with signature confirmation when the tool says so. If they want
   help, Claude can fill the label form in their own browser and stops at the
   pay button: the user presses it. Even a yes in the chat does not make
   Claude pay for postage. Claude never enters payment details.
4. `shipped ITEM --tracking NUMBER --postage COST`. Remind the user to add the
   tracking number to the order on the marketplace.
5. Daily or weekly: `due`. Anything OVERDUE goes to the top of the user's list.

## Example

A real run: the example Umbreon ex sold on eBay for $1,077.81 on 2026-12-09
(card-resale). The order number, tracking number and the $6.45 label are made up.

```
$ ship.py pack --value 1077.81
Pack: card, order total $1,077.81, selling on eBay
Method: bubble mailer, tracked package service (for example USPS Ground Advantage), signature confirmation
  signature confirmation: eBay protects orders of $750 or more (total incl. shipping and tax) only with signature confirmation
  eBay standard envelope: no (over the $20 item price limit)
Checklist:
  [ ] penny sleeve
  [ ] toploader
  [ ] team bag over the toploader (no tape on the card or sleeve)
  [ ] cardboard on both sides
  [ ] bubble mailer
  [ ] packing slip inside
  [ ] signature confirmation added to the label
  [ ] no value written on the outside
Weight estimate: about 1.5 oz packed (label weight 2 oz). Weigh it before you buy the label.
Insurance: optional, your call.
You buy the label on the marketplace or a label service; this tool never buys postage.

$ ship.py log sv08.5-161 --value 1077.81 --order-ref 27-14052-88731
Logged: sv08.5-161 Umbreon ex, order 27-14052-88731, $1,077.81, sold 2026-12-09. Ship by 2026-12-11 (2 business days).

$ ship.py due --today 2026-12-10
To ship, as of 2026-12-10 (handling time 2 business days):
  [due] sv08.5-161 Umbreon ex, order 27-14052-88731, sold 2026-12-09, ship by 2026-12-11
      bubble mailer, tracked package service (for example USPS Ground Advantage), signature confirmation

$ ship.py shipped sv08.5-161 --tracking EXAMPLE-TRACKING-1 --postage 6.45
Shipped: sv08.5-161, order 27-14052-88731, tracking EXAMPLE-TRACKING-1, on 2026-12-10.
This one needs signature confirmation: check the label has it.
Logged postage $6.45 to cards/ledger.csv.
```

Left unshipped, `due --today 2026-12-14` would have shown
`[OVERDUE, 1 business day late]` for it.

A $1.60 Pikachu ex (sv08.5-028, TCGplayer market on 2026-12-02) instead fits
the eBay standard envelope: 1 oz, label $0.82 on eBay's page that day.

## What it never does

- Never buys postage, never prints or pays for a label, never enters payment details.
- Never suggests writing the value on the outside of the parcel.
- Never marks a tracked sale shipped without a tracking number.
- Never tells the user to skip signature confirmation the marketplace requires.

## Fine print

The rules are the marketplaces' own, read on 2026-12-02; they change, so check
current. Seller protection is decided by the marketplace, not by this tool.
Insurance is the user's call. Not financial advice. Not affiliated with eBay,
TCGplayer, USPS or The Pokémon Company.
