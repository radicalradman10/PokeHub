# PokeHub

12 Claude skills that find the rarest Pokémon card drops, track where they're in stock, line up your order the second they release, resell at the peak, and show it all on one dashboard. Nothing is bought or sold without your yes.

PokeHub is built on [The Card skill](https://github.com/Jakeschincariol/card-skill)
by Jake Schincariol, with a dashboard app added on top.

Free, MIT, no signup, no API key. The tools are plain Python that read public
data: card prices from TCGdex (TCGplayer and Cardmarket), store pages, and your
own files.

One finds the rarest upcoming Pokémon card drops. Another finds where they're
available. One gets them on release for you: it is on the page before the drop,
fills the cart, and stops at the last button for your yes. And the craziest one
is the resale skill. Every week it scans the upcoming drops, lines up the ones
worth buying, watches what you hold, and tells you when to sell: on the way
down from the peak, with the listing already drafted. And when you just want
to look, PokeHub puts it all on one page, with its own app: what your
binder is worth and how it moved, your best cards, stock, drops, sell signals
and your budget, with whatever needs you on top.

And nothing is bought, listed or sold until you say yes. No bots: no CAPTCHA
tricks, no queue tricks, one account, the store's limits.

## Install

Paste this into Claude:

```
https://github.com/radicalradman10/PokeHub

install skill
```

Or as a plugin, in Claude Code:

```
/plugin marketplace add radicalradman10/PokeHub
/plugin install pokehub@pokehub
```

Claude Code namespaces plugin skills, so installed as a plugin they show up as
`/pokehub:card-scout`, `/pokehub:pokehub` and so on. Copy the folders instead if
you want plain `/card-scout` and `/pokehub`:

```bash
git clone https://github.com/radicalradman10/PokeHub.git
cp -r PokeHub/card-* PokeHub/pokehub ~/.claude/skills/
```

Project-local instead of global: copy the same folders into your repo's
`.claude/skills/`. No Claude Code at all? Paste any single `SKILL.md` at the
top of a chat and it runs as a mode. You lose the Python tools, but the method
works.

The tools need Python 3.8 or newer. Nothing to pip install. Your rules live in
`cards/config.json`: copy `card-budget/config.example.json` there and make every
number yours. Buying and selling in a store happens in your own browser, signed
in by you, through Claude in Chrome.

## The twelve

| command | job | what it does |
| --- | --- | --- |
| `/card-scout` | Drop Scout | Researches the upcoming drops (official news first, every drop with a source), scores each 0-100 on what makes sealed product scarce, and flags the ones worth it. Spots new sets on TCGdex. |
| `/card-stock` | Stock Finder | Checks every store page you watch, one polite request each, and reads the store's own availability and price. Pages it can't read, Claude checks in your browser. |
| `/card-snipe` | Release Sniper | Plans the order, has you on the page before the drop, fills the cart, and stops at "Place order" until you type yes for that exact order and total. |
| `/card-resale` | Resale | The Monday run: proposes this week's buys inside your budget, checks everything you hold against its price history, says hold or sell, drafts the listing, works out the fees. |
| `/card-price` | Price Tracker | Logs TCGplayer and Cardmarket prices for every card you watch, once a day, plus sealed and sold prices you add. Sparklines, SVG charts, biggest movers. |
| `/card-grade` | Grader | Measures centering from a photo against PSA's and CGC's published limits, walks corners, edges and surface, and works out whether grading is worth the fee. |
| `/card-rarity` | Rarity Checker | Ranks a set's chase cards by market price, flags secret rares, and works out the expected value of a pack. |
| `/card-collect` | Collection Keeper | Your binder: what you own, what you paid, what it's worth today, gain or loss, set completion. |
| `/card-fake` | Fake Spotter | Scores a listing's risk with every red flag and why, checks whether a collector number can exist in its set, and walks the card-in-hand checks. |
| `/card-ship` | Shipper | Picks the right way to ship each sale (envelope, bubble mailer, box, signature), prints the packing checklist, and tracks what's due. |
| `/card-budget` | Budget Keeper | Your monthly limit, a price rule for each product type (booster box, ETB, bundle, Ultra-Premium and Super-Premium Collections, poster and tech sticker collections, tin, mini tin, blister, everything else) and per-product quantity. Every buy is checked before it is lined up. |
| `/pokehub` | PokeHub | One page for all of it, and a PokeHub app that opens it: binder value over time, top cards with pictures, movers, stock, drops, sell signals, budget, and a Settings tab where you change every rule, including a price rule per product type. It writes nothing but your settings, and only when you press Save. |

## How to use it

Everything lands in a `cards/` folder in your project, and each skill reads
what the last one wrote:

```
scout -> stock -> budget -> snipe                    (get it on release)
resale weekly = scout + budget -> proposals -> snipe (the Monday run)
price -> resale peak -> resale list -> ship          (sell at the peak)
rarity / grade / fake / collect                      (know what you hold)
pokehub                                              (see it all on one page)
```

An example, with real data from 2 December 2026:

1. **`/card-scout`** "what's dropping?" It reads the announcements and writes
   `cards/drops.json`: the Flowing Fists Elite Trainer Box, out 6 February 2027
   (confirmed on pokemon.com), scores 43. The Delta Reign Pokémon Center ETB
   scores 58 but has already released. Nothing clears your bar of 75, so
   nothing is worth buying this week. Most weeks the answer is no. That is the
   point.
2. **`/card-rarity`** "what are the chase cards in Prismatic Evolutions?"
   Umbreon ex (Special Illustration Rare, 161/131) at $1,077.81 market, then
   Sylveon ex $340.32, Leafeon ex $236.42, Glaceon ex $206.79 and Espeon ex
   $206.00, all secret rares. A $4.99 pack is worth $2.53 on average on
   community pull-rate estimates, about half its price.
3. **`/card-stock`** checks the pages you watch, one request each: GameStop out
   of stock at $99.99, Walmart in stock at $115.95 (probably a third-party
   seller), Miniature Market out of stock. Target builds its page in
   JavaScript and another store answered "too many requests", so those two
   are marked unknown and Claude looks at them in your browser instead.
4. **`/card-budget`** and **`/card-snipe`** for the Pokémon Day 2027 Collection
   ($14.99, out 29 January 2027): two boxes PASS at $32.38 with 8 % tax,
   $267.62 left of a $300 month. Three are blocked: "quantity: 3 is over your
   max of 2 per product". The order is READY and your yes line is
   "yes, buy 2 for $32.38". "sure, go for it" is not a yes for that order and
   is refused.
5. **`/card-price`** logs prices every day. The Delta Reign Pokémon Center ETB
   ($59.99 at Pokémon Center) traded at $527.97 the morning after its
   pre-orders sold out and at $140.45 two months later: down 73.4 %, and still
   over twice its price.
6. **`/card-resale`** on a held Umbreon ex bought at $760 (the price history
   before today is an example): it peaked at $1,214.50 and is now $1,077.81,
   down 11.3 % from the high, past your 8 % trail and over your 30 % minimum
   gain. SELL. On eBay the fees are $143.21, you get $934.60, $174.60 profit.
   It drafts the listing; you say yes before anything is posted.
7. **`/card-ship`** for that sale: over $750, so eBay wants signature
   confirmation. Penny sleeve, toploader, team bag, cardboard, bubble mailer,
   tracked.

Set the Monday run once, as a scheduled task in your Claude app (or `/schedule`
in Claude Code). A scheduled run has nobody to say yes, so it only proposes
and reports. You approve the buys and the listings when you read it.

## The PokeHub app

Tell Claude "make PokeHub an app", or run it yourself from the
folder that holds `cards/`:

```bash
python3 pokehub/pokehub.py install --dry-run   # what it would add, and where
python3 pokehub/pokehub.py install             # add the PokeHub app
```

On Windows that is a Start menu shortcut with its own icon (pin it to the
taskbar); on macOS an app in `~/Applications`; on Linux an entry in your app
launcher. Each time you open it, it rebuilds the page from `cards/` and opens
it in its own window (Chrome or Edge in app mode, or your default browser).
Windows is tested; macOS and Linux are written but not tested yet. The page
is one HTML file on your computer, `pokehub.html` next to `cards/`: it holds
your data, so leave it out of anything you share. `uninstall` takes the app
away again.

The page fits any screen, from an iPhone to a 6K display: tabs for each part,
one column on phones, more columns on wide screens, and no sideways scrolling.
Its layout was checked at iPhone, iPad and Mac screen sizes, though not yet in
Safari on a real device.

## The tools

All standard-library Python. The network tools are polite about it: one
honest user agent, a cache, and they stop on "too many requests" instead of
working around it.

```bash
python3 card-scout/scout.py sets                                   # newest sets on TCGdex, NEW ones flagged
python3 card-scout/scout.py score                                  # score every drop in cards/drops.json
python3 card-stock/stock.py check                                  # every page in cards/watch.json
python3 card-snipe/snipe.py ready                                  # release time, T-minus, checklist, yes line
python3 card-resale/resale.py weekly                               # the Monday run
python3 card-resale/resale.py peak sv08.5-161                      # hold or sell
python3 card-resale/resale.py fees --price 1250 --market tcgplayer # what you keep
python3 card-price/prices.py update                                # today's prices for everything you watch
python3 card-price/prices.py chart sv08.5-161 --svg umbreon.svg    # a price chart
python3 card-grade/grade.py centering --front 41 34 38 36          # 55/45? which grade it allows
python3 card-rarity/chase.py set sv08.5 --top 10                   # the chase cards
python3 card-rarity/chase.py ev sv08.5 --rates card-rarity/rates.example.json --pack-price 4.99
python3 card-collect/binder.py value                               # what your binder is worth
python3 card-fake/fakecheck.py number "161/131" --set sv08.5       # can this card exist?
python3 card-ship/ship.py pack --value 1250                        # how to ship it
python3 card-budget/budget.py status                               # spent, left, profit
python3 pokehub/pokehub.py open                                    # build the page, open it in its own window
python3 pokehub/pokehub.py build --phone                           # a copy for a private Claude page on iPhone and iPad
```

```bash
python3 -m unittest discover -s tests -v
```

The tests run offline, on small fixtures cut from real TCGdex responses and
real store pages.

## Fine print

**Not financial advice.** This is software that reads public data and does
arithmetic. Sealed product and cards can fall below what you paid, and many
do. The peak is only known afterwards: the resale rule sells on the way down
from the high, by a trailing rule you set. It cannot see the future. Only
spend money you can afford to lose.

**Nothing is bought, listed or sold without your yes.** Claude can fill a cart
or a listing form in your own browser, then it stops at the last button and
asks: the item, the quantity, the store and the total. Your yes is recorded
word for word. You sign in and save your own payment and address at the store.
Claude never types card numbers, passwords or one-time codes.

**No bots.** It never solves or skips a CAPTCHA, never jumps or multiplies a
queue, uses one account and one address, keeps to each store's per-customer
limit, and refreshes no faster than your setting. Big drops sell out in
seconds; sometimes it will miss. Check each store's terms.

**The data comes from free public sources.** Card prices come from TCGdex,
which carries TCGplayer and Cardmarket prices. No free source has sealed
prices, so those come from you or from sold listings Claude reads with you.
Release dates move. Check anything that matters before you act on it.

**Fees and postage change.** The eBay and TCGplayer fee and shipping rules in
`card-resale/fees.json` and `card-ship/rules.json` were checked on 2 December
2026, with their sources. Check them again before you rely on them.

**Grades and fakes are estimates.** Centering only caps a grade; the grader
judges the whole card. A high fake-risk score is a reason to walk away; a low
one is not a guarantee. Buy where there is buyer protection.

Pokémon and the Pokémon TCG are trademarks of Nintendo, Creatures and GAME
FREAK. PokeHub is a fan-made project, not affiliated with or endorsed by them or by The
Pokémon Company, TCGplayer, Cardmarket or any store named here.

## Files

```
card-scout/    SKILL.md, scout.py, drops.example.json
card-stock/    SKILL.md, stock.py
card-snipe/    SKILL.md, snipe.py
card-resale/   SKILL.md, resale.py, fees.json
card-price/    SKILL.md, prices.py
card-grade/    SKILL.md, grade.py, standards.json
card-rarity/   SKILL.md, chase.py, rates.example.json
card-collect/  SKILL.md, binder.py
card-fake/     SKILL.md, fakecheck.py
card-ship/     SKILL.md, ship.py, rules.json
card-budget/   SKILL.md, budget.py, config.example.json
pokehub/       SKILL.md, pokehub.py, template.html, pokehub.ico
tests/         unittest suite + offline fixtures
```

## What PokeHub adds

PokeHub is a fork of [Jakeschincariol/card-skill](https://github.com/Jakeschincariol/card-skill).
It adds `/pokehub` and fixes three things:

- `/card-collect` accepts TCGdex set ids that hold a hyphen, like
  `30th-c-006` (30th Celebration: Classic Collection).
- `/card-resale` no longer stops on an item that cost $0 (a pack pull): the
  gain shows as n/a and the trailing rule still runs.
- The card-grade test fixture `tests/fixtures/card-grade/cards/config.json` is
  back in the repo; `.gitignore` had left it out.

MIT. Made by [Jake Schincariol](https://opusjake.ai). PokeHub and the
fixes in this fork by [radicalradman10](https://github.com/radicalradman10).
