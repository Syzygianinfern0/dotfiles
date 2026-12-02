---
name: price-hunt
description: Find the cheapest way to buy a product across the user's stores (H-E-B, Walmart, Target, Amazon) through the pricehunt CLI, which fetches live listings at the user's home stores and ranks them by price, unit price or total for a target quantity, after card rewards. Use when the user wants the cheapest place to buy something, asks whether a store brand or generic is cheaper, wants a product sorted by price per unit (per egg, per oz, per load, per gram of protein) inside one store, or wants the best multipack or bulk size for an amount. Mac only for now. Not for electronics or camera gear (MPB and similar), restaurants, or placing orders.
---

# Price hunt

The CLI fetches and does arithmetic. The agent decides what counts as the same product or an acceptable
substitute, picks the comparison unit, and checks the winners. Never guess a price from memory; every price in
the answer comes from a fetch made in this session.

CLI: `~/bin/pricehunt` (a uv script; code in `scripts/` next to this file). Preferences (home stores, ZIP,
cards, memberships): `~/.config/price-hunt/prefs.json`, private and not in the dotfiles. If it's missing, copy
`prefs.example.json` from this folder, fill in store ids from `pricehunt stores <store> <ZIP>`, and ask the user
for their cards and memberships.

**Mac only for now.** On the Linux servers it is untested: H-E-B and Amazon need the headless Camoufox browser,
and Walmart prices for whichever store matches the server's IP.

## 1. Work out what is being asked

From the request, settle these without asking unless one really changes the result:

- **Mode:** exact product across stores, equivalents allowed (store brands, other brands of the same kind),
  one store sorted by unit price, or a target quantity (e.g. "about 5 lb", "a month of eggs").
- **Comparison unit:** what the user actually consumes. Cleaner: fl oz. Eggs: per egg. Detergent: per load.
  Protein powder: per gram of protein (or per lb if they only care about the tub). Paper towels: per sheet.
- **Equivalence rule:** what must match. Bleach cleaner: contains bleach, all-purpose spray (a bleach-free
  "disinfecting" spray or a powder cleanser is not the same thing). Eggs: size and grade, cage-free or not.
  Protein: same protein type (whey vs isolate) and similar protein per serving.
- Defaults from prefs: in-store at the home stores; Amazon with Prime shipping; never Subscribe & Save prices.

If the user gave a product link, read it first: `pricehunt item <url>` for the four supported stores, or
`~/bin/webread <url>` for any other store (CVS, Walgreens, Costco...). Get the exact size, price and, for
medicines, the active ingredients. Include that reference price in the answer so the savings are concrete.

### Medicines and other OTC health products

- **Equivalence = same active ingredients at the same strength per dose.** Brand, flavor and "compare to" claims
  don't decide it; the Drug Facts do. Check each finalist with `pricehunt text <url> --grep "<ingredient>|..."`
  (works for Amazon too) and say in the answer which ones you confirmed.
- **Several strengths** (olopatadine 0.1% twice daily / 0.2% once daily / 0.7% extra strength): group the table by
  strength, since they aren't interchangeable, and say which matches what the user had. Compare by price per mL,
  and per day of use when dosing differs (pass days of supply per item with `--units` and `--unit day`).
- "Day and night" products: check both versions and any combo pack.

## 2. Search

```bash
P=pricehunt; S=<session scratchpad>
$P search "clorox clean-up cleaner with bleach" --out $S/q1.json          # all four stores, ~5-20 s
$P search "all purpose cleaner with bleach spray" --out $S/q2.json        # generic query for equivalents
$P search "eggs" --stores heb --limit 40 --out $S/eggs.json                # one store
```

Put output files in the session scratchpad. Run an exact query (brand + product) and, when equivalents are
allowed, a generic one, since store brands rarely show up for a brand-name query. A store that fails is reported
on stderr: say so in the answer instead of leaving it out silently. `--in-store` limits Walmart to items stocked
at the store.

**H-E-B brand filter** (the site's own "Brand" checkboxes): `--heb-brand own` = "All H-E-B brands" (H-E-B,
Hill Country Fare, Central Market, H-E-B Organics, Mi Tienda, Meal Simple, Higher Harvest), `--heb-brand heb` =
the H-E-B brand only, or brand names comma-separated (`--heb-brand "Hill Country Fare,Central Market"`). Use it
when the user wants only H-E-B's own products; it returns all of them, not just those in the unfiltered top
results. The filter is by brand, not product type, so still drop unrelated items (egg bites and burritos under
"eggs").

## 3. Pick the rows that qualify

Read the rows (title, size_text, price, fulfillment, in_stock, deal_notes, sponsored) and choose the product ids
that meet the equivalence rule. Drop ads that don't match, other product types, out-of-stock items (unless
nothing else exists), and marketplace sellers with odd prices. Note real differences the user may care about
(scent, foam vs spray, refill without a trigger, pickup-only).

## 4. Rank

```bash
$P rank q1.json q2.json --unit "fl oz" --keep ID1,ID2,...            # by unit price after card rewards
$P rank q1.json --unit "fl oz" --keep ... --want 96                   # cheapest way to get >= 96 fl oz
$P rank eggs.json --unit egg                                          # single-store sort
$P rank whey.json --unit "g protein" --units units.json --keep ...    # unit not on the label
$P rank drops.json --unit mL --keep ...                                # small volumes: sizes shown in mL
```

- `--units FILE` is `{product_id: units_per_item}` that the agent fills in from the label, e.g. grams of protein
  per container = servings × protein per serving (read it from `item` or `text`). Values are taken as already in
  the `--unit` you name (mL, days, g protein): no conversion. Also use it to correct any size the rank got wrong.
- Rows whose size can't be found are hidden and their ids printed on stderr; a `--keep` id that isn't ranked
  is warned about. Fix them with `--units` rather than dropping them.
- `--sort price` for the lowest entry price; the default is unit price, or total when `--want` is given.
- "w/card" applies the best card at each store from prefs (e.g. 5% at Amazon, a quarterly 5% grocery category
  at H-E-B); the footer says which. Mention when the card flips the winner.
- The rank fixes obviously wrong label sizes from the store's own unit price (H-E-B sometimes lists 32 oz
  sprays as "288 oz"); still eyeball the size column.

## 5. Check the finalists

For the top 2-3, run `$P item <url>` to confirm price, size and stock at the home store (search cards can be
stale, sponsored or for a different size). For H-E-B, Walmart and Target finalists, other nearby stores are
worth a look only when the user asked or the margin is small: `$P stores heb` lists nearby store ids, then
`$P search "<query>" --stores heb --store-id heb=<id>`. Mention another store only when it is clearly cheaper
(roughly 10%, or a dollar or more), since it costs a separate trip.

## 6. Answer

A short ranked table (store, product, size, price, price after card, unit price, link), then a one-line pick.
**Every product row must carry its link**: make the product name a Markdown link to the row's `url`
(`[Great Value Tilapia 4 lb](https://...)`). The rank output prints each URL on the line under its row — when
trimming CLI output for your own reading, don't drop those lines, or the links get lost from the answer.
When useful, give the best name-brand option and the best store-brand option separately, and the cheapest entry
price if it differs from the best unit price. Say what was excluded and why in a sentence, flag in-store-only vs
online-only, and say if a store couldn't be checked.

## Store notes

- **H-E-B:** for multipacks ("Twin Pack", "2 pk") H-E-B's unit price counts one bottle; the rank uses the title
  when it has a size and marks "SIZE UNCERTAIN" when it doesn't — check those with `item`/`text`.
  Prices are for the store set in prefs; in-store price is the default (pickup/delivery is ~5% more and
  shown in deal_notes). First run of the day may open a headless browser for ~10 s; then cookies make searches
  fast. Unit prices are rounded to the cent.
- **Walmart:** search rows often lack "in-store" in `fulfillment` even for items on the shelf; `item` shows
  real store stock and aisle. With `--in-store`, rows marked `in_stock: false` can carry stale low prices for
  bottles that are only sold by marketplace sellers: trust `item`, not the search card. Brand-name queries sometimes return very few Walmart rows; a generic query helps.
  Walmart picks the store from the IP address and can't be overridden, so check each row's
  `store_id` matches prefs (it will at home; not on a VPN or away). Eggs come with a per-oz unit price; the rank
  recomputes per egg from the title.
- **Target:** `size_text` is parsed from the title and is sometimes a dose ("325 mg") rather than a size; sizes
  like "5ml/2pk" mean 5 mL in total. Rows with store_id 3991 are online-only (often marketplace sellers), not stocked at the store.
  Circle coupons are noted in deal_notes but not subtracted.
- **Amazon:** `webread` can't read Amazon; use `pricehunt text <url>` for full page text. When a price sits
  next to a Subscribe & Save offer, confirm the one-time price with `item`. Prices are logged out with ZIP set; Prime-member discounts beyond "Join Prime to save" aren't
  visible. Subscribe & Save prices are noted and ignored. Grocery results (eggs, milk) come from Whole Foods
  or Amazon Fresh with delivery fees. If Amazon shows a bot check, the CLI stops and reports it: don't click
  through it.

## Limits

Read only: no carts, logins, coupons clipped or orders. A few searches per request, not crawls. No CAPTCHA
solving or proxies. Amazon and Walmart prices change often, so give the time checked for big purchases.
