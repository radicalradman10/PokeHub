---
name: card-fake
description: >-
  Fake Spotter. Flags fake Pokémon card listings before you pay: scores a
  listing 0-100 with every red flag and its reason (price far under market,
  proxy / replica / orica words, resealed or weighed packs, Zelle or Friends
  & Family payment, brand-new sellers, stock photos, impossible collector
  numbers), checks a card number against the real set on TCGdex, and walks a
  card-in-hand checklist. Use when the user says "is this fake", "is this
  listing legit", "is this a scam", "check this listing", "is this card
  real", "does 161/131 exist", "the seller wants Zelle", or pastes a listing.
argument-hint: "[listing link, text or card number]"
---

# card-fake

The Fake Spotter reads a listing the way a careful buyer would, scores the
risk, and says why. It also checks whether a collector number can exist in the
set it claims, and walks the user through checking a card in their hand. It
flags risk. It never certifies a card as real.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/fakecheck.py" listing --title "..." --price 189.99 --seller-feedback 2 \
    --seller-age-days 9 --text "..." --set sv08.5 --name "Umbreon ex"
python3 "${CLAUDE_SKILL_DIR}/fakecheck.py" listing cards/check.json        # the same, from a JSON file
python3 "${CLAUDE_SKILL_DIR}/fakecheck.py" listing --title "... ETB" --price 54 --sealed --ships-from "Hong Kong"
python3 "${CLAUDE_SKILL_DIR}/fakecheck.py" number "161/131" --set sv08.5 --name "Umbreon ex"
python3 "${CLAUDE_SKILL_DIR}/fakecheck.py" number "TG05/TG30" --set swsh9tg
```

## What it reads and writes

| file | what |
| --- | --- |
| a listing (flags or a JSON file) | title, price, market, seller_feedback, seller_age_days or seller_since, seller_positive_pct, ships_from, sealed, text, stock_photo, set, number, name, cert |
| `cards/prices.csv` | the market price, if `/card-price` has one for that card |
| `cards/config.json` | `fake.home_country` (default `US`), for the overseas sealed flag |
| `cards/cache/` | TCGdex set data (7 days) and card data (24 hours) |

It writes only the cache. TCGdex is free and needs no key.

## Checking a listing

1. **Read the whole listing.** Title, price, condition, the description, the
   seller's feedback count, percent positive and join date, where it ships
   from, and every message the seller sent. In the browser, read the page;
   otherwise ask the user to paste it or send screenshots.
2. **Look at the photos yourself.** Are they of this exact copy, front and
   back, in the same place, with real light? Signs of borrowed photos: the
   official scan or a TCGdex image, a different background per photo,
   watermarks from another shop, the same photo in other listings. If they
   are stock or borrowed, pass `--stock-photo`. Compare the card in the photo
   with the TCGdex image the number check prints.
3. **Run the tool** with everything you found. Pass `--set` when the title has
   a collector number, so the number and the name are checked against the
   real set. Market comes from `--market`, `cards/prices.csv`, or the card's
   TCGplayer market on TCGdex, in that order. It compares like with like: raw
   with raw, a PSA 10 with PSA 10 prices. For a graded copy with no price for
   its grade it uses the raw price and says so: look up recent sales of the
   same grade and pass `--market`. When TCGdex does not answer, the listing is
   still scored and a note says the number was not checked.
4. **Report** the score, every flag with its reason, and the notes. "I don't
   sell fakes or proxies" is a note, not a flag: read that sentence yourself,
   the tool only looks at the words around it. Then give the next step:
   - **high (50+)**: walk away. If the user still wants it, only with real answers first.
   - **medium (20-49)**: ask the seller for photos of this copy next to a note with today's date and their username, a short video tilting the card under light, the back, and the cert number if it is graded.
   - **low (under 20)**: no strong red flags, which is not a guarantee.
5. **Payment, always:** pay through the platform's own checkout with its buyer
   protection (eBay's Money Back Guarantee, PayPal Goods and Services).
   Never Friends & Family, Zelle, Venmo, Cash App, wire, crypto or gift cards
   to a stranger: that money does not come back.

## Checking a card in hand

Compare it with the TCGdex image for that number (`number` prints the link)
and, best, with a card the user knows is real from the same set:

- **Text and symbols:** the font, its weight and spacing, the HP, attack text, energy symbols, set symbol, regulation mark, illustrator and copyright line. Fakes often get the font or the symbols slightly wrong.
- **Number:** the collector number and printed total must exist in that set (`number` checks it) and match the card's name.
- **Texture and holo:** modern full-art and illustration rare cards have a texture you can feel and see at an angle; many fakes are smooth and glossy. Holo patterns on fakes are often wrong or flat.
- **Colours and print:** washed-out or too-dark colours, a blue back that looks purple or pale, blurry print on the back.
- **Card stock:** under strong light or a loupe a real card's edge can show a thin dark middle layer. Hard to see, so it is a hint.
- **Light and weight:** shining a phone light through it, or weighing it on a jeweller's scale next to a known-real card, are hints, not proof. Sleeves, holo layers and damp change both.
- **Graded slabs:** look the cert number up on the grader's own site and check the grade, the card and the label match. Look for a cracked or re-glued case.

Never suggest tearing a card to look at its layers (the "rip test"). It
destroys the card, and the card might be real. If it still is not clear, a
grader's authentication or a trusted local card shop can look at it.

## Example: a too-good Umbreon ex

The number first. Prismatic Evolutions has 131 cards before secret rares, 180
in all, so 161/131 can exist:

```
$ fakecheck.py number "161/131" --set sv08.5 --name "Umbreon ex"
Prismatic Evolutions (sv08.5, released 2025-01-17): 131 official cards, 180 in total.
161/131: VALID (secret rare)
Card at that number: Umbreon ex (Special illustration rare, sv08.5-161)
TCGplayer market (holofoil): $1,077.81 on 2026-12-02
Compare the card in hand with: https://assets.tcgdex.net/en/sv/sv08.5/161/high.png
Name matches.
  - 161 is above the printed total 131: a secret rare (Prismatic Evolutions has 132 to 180)
```

`191/131` in the same set prints `IMPOSSIBLE` (+40): the set stops at 180.
The same number with `--name "Sylveon ex"` flags +35: 161 is Umbreon ex.

Then a listing: $189.99, a seller with 2 feedback who joined 9 days ago,
"Zelle or PayPal friends and family only, text me":

```
$ fakecheck.py listing listing.json
Risk 100/100: HIGH. Walk away, or get real answers and real photos first.

  +45  price                $189.99 is 18% of the $1,077.81 market (TCGplayer market holofoil via TCGdex, 2026-12-02). Real cards almost never sell this far under market: the most common sign of a fake or a scam.
  +35  payment              asks for "zelle", "friends and family": payment off the platform has no buyer protection
  +15  contact              moves the chat to "text me": off the platform its protection is gone
  +15  seller               the seller has only 2 feedback
  +15  new account          the seller's account is 9 days old
  +10  new seller, big item a $1,077.81 item from a brand-new seller is the classic scam pattern
  (flags add up to 135; the score stops at 100)
```

## What it never does

It never calls a listing or a card genuine, never accuses a seller in public,
never messages or reports a seller without the user's yes, never pays or
buys anything, and never suggests a test that damages a card.

## Fine print

- The weights and price thresholds are judgement calls, written out in the tool's docstring so anyone can check them. A high score is a reason to walk away. A low score is not a guarantee: a good fake in a clean listing scores low.
- TCGdex is a free community database. Its card counts and names were right for the sets checked here; for a big purchase, check the number against the official card list too.
- Overseas and graded-without-cert flags are soft: plenty of honest sellers ship from abroad or forget the cert number.
- Not financial advice. Buy through a platform with buyer protection, and keep every message.
