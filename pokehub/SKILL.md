---
name: pokehub
description: >-
  PokeHub. One page for the whole pack, and an app that opens it: your binder
  value over time, your most valuable cards with pictures, the week's biggest
  price moves, stock pages, upcoming drops with their scores, sell signals and
  your budget, with a "Needs you" list up front, and a Settings tab for every
  rule, including a price rule per product type. Builds a single offline HTML
  file from cards/ with the other skills' own code, and installs a PokeHub app
  (Start menu, Applications or app launcher) that rebuilds it each time it
  opens. It changes only your settings, and only when you press Save in the
  app. Use when the user says "open PokeHub", "show my dashboard", "rebuild
  PokeHub", "make it an app", "one page for everything", "change my settings
  in the app", or "how is my collection doing".
argument-hint: "[build | open | install | uninstall]"
---

# PokeHub

PokeHub puts what the other eleven skills write into one page you can look
at. It reads `cards/` with the pack's own code (card-collect values the binder,
card-resale runs the sell rule, card-budget sums the month), so the numbers on
the page are the numbers the skills report. Nothing is bought, listed or sold
from it. The one thing it writes is your rules: the Settings tab saves them to
`cards/config.json` when you press Save.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/pokehub.py" build                 # write pokehub.html next to cards/
python3 "${CLAUDE_SKILL_DIR}/pokehub.py" build --phone         # write pokehub-phone/ for iPhone and iPad
python3 "${CLAUDE_SKILL_DIR}/pokehub.py" open                  # build, then open it in its own window
python3 "${CLAUDE_SKILL_DIR}/pokehub.py" install [--dry-run]   # add the PokeHub app to this computer
python3 "${CLAUDE_SKILL_DIR}/pokehub.py" uninstall             # take that app away again
python3 "${CLAUDE_SKILL_DIR}/pokehub.py" serve                 # the helper `open` starts, so Settings can save
```

Every command takes `--dir` (default `cards`). `build` also takes `--out PATH`,
`--today YYYY-MM-DD` and `--json` (print the page's data instead of a summary).
`build --phone` writes the phone folder instead (`--out` names the folder;
`--json` prints the files in it).
On Windows run Python as `python` (or `py`) if `python3` is not found.

## What it reads and writes

| file | what |
| --- | --- |
| `cards/collection.csv`, `cards/prices.csv` | the binder and its price history (card-collect, card-price); required |
| `cards/drops.json` | upcoming drops and their scores (card-scout) |
| `cards/stock.json`, `cards/watch.json` | the last stock check and the pages it checks (card-stock) |
| `cards/config.json.bak` | the file as it was before the last save from Settings |
| `cards/config.json.bak-YYYYmmdd-HHMMSS-micro` | a dated copy before each save; the newest 10 are kept |
| `cards/ledger.csv`, `cards/config.json` | the budget and the rules (card-budget, card-resale); Settings writes `config.json` |
| `cards/orders.json`, `cards/listings/*.json` | proposed orders and listing drafts (card-resale, card-snipe) |
| `cards/cache/collect-card-*.json` | the card pictures' addresses, from card-collect's TCGdex lookups |
| `pokehub.html` (next to `cards/`) | the page it writes; it holds your data, so keep it out of anything you share |
| `pokehub-phone/` (next to `cards/`) | `build --phone`: `index.html` and `pics/`, the same data, for a private Claude page |
| `cards/cache/pokehub-pic-*.webp` | card pictures `build --phone` fetched from TCGdex, kept so each is fetched once |
| `cards/state/pokehub-app.log` | a line for each open, helper start and stop, and save (the last 200) |

It needs the other skills next to it (`../card-collect/binder.py`,
`../card-resale/resale.py`, `../card-budget/budget.py`). If one is missing it
says "install the whole PokeHub pack" and writes nothing.

Config (optional): `pokehub.sell_signal_floor` in `cards/config.json`
(default 50). The sell-signal list starts filtered to items worth at least
that much, so a $2 card's signal does not bury a $1,000 one.

## What the page shows

One tab at a time: Overview, Collection, Stock, Drops, Sell signals, Budget,
Settings and How it works. The address ends in the tab's name (`#collection`), so a
bookmark opens that tab; printing prints every tab.

- **Overview**: four numbers first, each a link to its tab: binder value, with
  its change since about a week ago and the gain on what you bought; budget left
  this month; store pages within your price rules (an open page that shows no
  price counts as unknown); sell signals, with the cards' names ("—" with the day
  they can start while there are too few daily prices). Then Needs you. From the
  second day of prices: the binder's value over time (what you hold today, at each
  day's prices) and the biggest moves since about a week ago (items at $5 or
  more). Value by set, and your 12 most valuable items with their TCGdex pictures
  and the same week's change; an item with no picture shows two blank cards.
- **Needs you** (on Overview, under the numbers): what to act on, each row a link:
  a store page open within your price rule for its type, worth-buying drops in the
  release window, sell signals, items past `max_hold_days` (one row per card),
  stale prices (Collectr prices need a new export from you).
  With none of those it says "Nothing needs you right now." After those, what is
  only worth knowing: pages open over your rule, with the closest one, and
  unpriced items.
- **Collection**: 50 rows, then "Show all"; search, filters (cards, graded,
  sealed, bought, pack pulls, stale, unpriced, sold), sorting and a price
  sparkline. A price cut for the card's condition says "30% of near mint".
- **Stock**: one block per product with your price rule for its type, the best
  offer first. A page over the rule says by how much ("Pre-order · $2.99 over"),
  one your rules never buy says "blocked" or "not allowed" (pre-orders are off),
  and one card-stock can't read says why in plain words; its own note is in the
  tooltip. A page has no max of its own: the same rule decides at every store.
- **Drops, Sell signals, Budget**: the same numbers the skills print.
  The rule behind each one is behind its "i" button, so the tables stay short.
  A drop whose MSRP is over its type's price rule says "Over your rule", one on
  your blocked list says "Blocked", and neither is ever worth buying. A sell
  signal's full reason is in its tooltip, and what card-resale doubts about its
  price (it is old, or for ungraded copies) is under it. A sell or
  review row, there and in Needs you, also says what one copy nets: the latest
  price less the fees of the marketplace under Settings, "Fees for", before
  postage (the number `resale.py fees` prints). Profit on what sold takes a
  card's cost from the ledger, or from your collection if you never logged the buy.
- **Settings**: every rule in `cards/config.json`, in groups: the price rules
  (booster box, ETB, bundle, Ultra-Premium Collection, Super-Premium
  Collection, poster collection, tech sticker collection, tin, mini tin,
  blister and everything else, each a max per item before tax), the budget, the sell rule, drops and store checks, release
  day, shipping and grading. Values are
  checked as you type, with the reason above the field. Save writes only what
  changed and keeps the old file as `.bak` (plus a dated `.bak-YYYYmmdd-HHMMSS-micro`, newest 10 kept); if the file changed since the page
  loaded (a run, another window) it says so and saves nothing. Opened as a file
  instead of from the app, the tab shows the same values and changes nothing.

A value a tab can't show gives an error in that tab; the others still work.
When the tools themselves can't read a file or a rule, `build` says which one
and the last page stays.

The page is one file with no scripts from the web. It loads card pictures
from TCGdex when it is opened, and works offline without them. Light and dark
follow your system.

It fits the screen it is on, from a 320-point iPhone to a 6K display: one
column on phones (the four numbers two by two), four tiles and six pictures on
a desktop, wider on big screens. A tap shows what a mouse shows on hover. On narrow screens a table's smaller columns fold into a
second line under the name, so nothing scrolls sideways. Touch screens get
44-point tap targets, and the page keeps clear of the iPhone's notch and home
bar. The layout was checked at iPhone, iPad and Mac screen sizes in a
Chromium browser, not yet in Safari on a real device.

## The rules

- **Same numbers as the skills.** The binder is valued with card-collect's own
  rule (newest price, source order, grades). If the page's totals differ from
  `binder.py value` by more than a cent, `build` stops and writes nothing.
- **Gain is on what you bought.** A row with no cost (a pack pull) counts in
  the value but not in the gain on the binder tile, so a $300 pull does not
  read as $300 of profit. `binder.py value` counts a pull's whole price as
  gain, so its gain is higher; the value is the same.
- **Adding a card is not a gain.** The value over time counts a card at its first
  price on the days before it had one, so a new row moves no day more than another.
- **Same sell rule.** Sell signals come from card-resale's `check_holdings`,
  the trailing rule `resale.py weekly` reports. When a fall of `trail_pct`
  from today's high would land under your floor, the page says the price it
  has to reach first ("once it tops $395.65"), not a sell price under the
  floor.
- **Worth buying** means card-scout's `worth_it` and a release between today and
  `scout.horizon_days`, the same window `resale.py weekly` uses.
- **Only Settings writes.** It never fetches, never runs another skill's
  command that writes, and changes no card file except `config.json`, from
  Settings, when you press Save.
- **Price rules stop a buy.** A product over its type's max is not worth
  buying: card-budget's check fails it, so the Monday run never proposes it
  and /card-snipe never lines it up. The rules are card-budget's
  (`budget.max_price_by_type`); a type with no rule of its own uses
  `per_item_max`, "everything else".

## The app

`install` adds an app called PokeHub that runs `pokehub.py open` with the data
folder you installed it from:

| system | what install adds | tested |
| --- | --- | --- |
| Windows | a Start menu shortcut (runs `pythonw`, no console window) with its own icon | yes |
| macOS | `~/Applications/PokeHub.app`, a small app bundle | not yet |
| Linux | `~/.local/share/applications/pokehub.desktop` | not yet |

`open` rebuilds the page and starts PokeHub's helper, then opens the page in
its own window (Chrome, Edge, Chromium or Brave in app mode: no tabs, no
address bar). With none of those it opens a normal browser tab. If the rebuild
fails it opens the last page it built and says why (on Windows in a message
box).

The helper is what lets Settings save. It serves the page on 127.0.0.1 (this
computer only, a free port), with a key made fresh each time that only that
window gets, and accepts nothing without it. It stops 90 seconds after the
window closes, or after 12 hours. If it can't start, `open` opens the file
instead and Settings is read only. Run `install` again after
moving the pack or the data folder; `uninstall` removes only what `install`
added.

## Steps

1. "Open PokeHub" or "show my dashboard": run `open`. If it says there is no
   `collection.csv`, start with /card-collect.
2. "Make it an app": run `install --dry-run`, tell the user what it will add
   and where, then `install`. Say they can pin it to the taskbar or Dock.
3. On a schedule: add `pokehub.py build` as the last step of the daily
   /card-price run or the Monday /card-resale run, so the page is fresh when
   they open it. A scheduled run never buys, lists or sells.
4. "PokeHub on my phone": see "On iPhone and iPad" below.
5. Explain what the page shows in plain words when asked. To act on anything
   it shows, use the skill that owns it: /card-snipe to plan a buy, /card-resale
   to check a sale, /card-collect to add a card.

## Example

A real run with the test binder in `tests/fixtures/card-resale` (an example
binder; the 2026-12-02 prices are real TCGplayer market prices, earlier ones
are made-up history):

```
$ pokehub.py build --dir cards --today 2026-12-07
Wrote pokehub.html: 4 priced rows, value $1,675.90, 0 unpriced, 0 stock pages, 5 drops, 4 sell checks

$ pokehub.py install --dry-run
Would create C:\Users\you\AppData\Roaming\Microsoft\Windows\Start Menu\Programs\PokeHub.lnk
  runs: C:\...\pythonw.exe -I -X utf8 "C:\...\pokehub\pokehub.py" open --dir "C:\...\cards"
```

The page's Needs you list for that binder: two worth-buying drops (Pokémon Day
2027 Collection, score 76; Mega Rayquaza ex Premium Tournament Collection,
score 78), a sell signal on Umbreon ex ($1,077.81, down 11.3% from its high of
$1,214.50) and a review for Eevee ex (held 645 days). The Delta Reign Pokémon
Center ETB is marked worth it in the file but released on 2026-11-06, so it is
listed under Drops as released and not as worth buying.

## On iPhone and iPad

The app needs Python, so it runs on a computer. For an iPhone or iPad,
`build --phone` writes `pokehub-phone/`: the same page, read only, with the
card pictures it shows in `pics/` (the 12 most valuable, the movers, the sell
signals, then by value, 240 at most: a binder of a couple hundred cards gets
them all; the rest show a blank card), in every list as well as the gallery. A Claude page
loads no outside pictures, so they travel with it: each one is fetched from
TCGdex once, with a pause between fetches, and an HTTP 403 or 429 stops the
fetching (no retries). Settings is at `#rules` there, because claude.ai keeps
`#settings`.

Only with the user's yes, Claude publishes the folder as a private page on
their own Claude account (`index.html` plus the `pics/` files), which they open
in the Claude app or at claude.ai. To keep it fresh, a scheduled run can rebuild
the folder and republish it. Publishing is Claude's step, never this script's,
and Claude never changes who can see the page: sharing it is the user's choice.

## What it never does

- Never buys, lists, sells or reserves anything, and never asks for a yes.
  The only buttons that write are Settings' Save and Discard, and they change
  only your rules. Buying goes through /card-snipe and your yes.
- Never fetches prices or stock. It shows what the other skills recorded.
- Never sends your data anywhere. The page and its helper stay on your
  computer (127.0.0.1); only the card pictures are loaded from TCGdex. The
  phone folder goes only where you tell Claude to publish it.

## Fine print

Not financial advice. Values are market prices you or /card-price recorded:
what copies traded for, not what you would net after fees and postage. A sell
signal is a rule firing, not a recommendation. Card pictures and data from
TCGdex (tcgdex.dev). PokeHub is a fan-made tool, not affiliated with or
endorsed by Nintendo, The Pokémon Company, TCGdex, TCGplayer or any store.
