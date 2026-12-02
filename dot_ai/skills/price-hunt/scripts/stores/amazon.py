#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["camoufox[geoip]>=0.4.11"]
# ///
"""Amazon adapter for price-hunt (see ../SPEC.md).

DEPS = ["camoufox[geoip]"]

Route: headless Camoufox (anti-detect Firefox) with a persistent profile in
~/.cache/price-hunt/amazon-camoufox. Plain HTTP (curl_cffi) is not reliable from the Mac: Amazon answers
503 "Sorry! Something went wrong" to most requests, and the homepage serves an AWS WAF JavaScript challenge
(HTTP 202). Camoufox solves that challenge by just loading the homepage; the token and the delivery ZIP then
live in the profile, so later runs go straight to the search page. No window is shown.

The delivery ZIP (default ZIP) is set the way Amazon's own "Deliver to" popover does it, from inside the
page: GET /portal-migration/hz/glow/get-rendered-address-selections (with the anti-csrftoken from the location
link's data-a-modal) -> CSRF_TOKEN -> POST /portal-migration/hz/glow/address-change {zipCode}. No login.

Parsing happens in the page with CARD_EXTRACT_JS / ITEM_EXTRACT_JS, which return JSON rows. They are plain
console snippets, so an agent can also paste them into any browser tab on amazon.com if this route fails.

Logged out, Amazon shows non-member prices. "Join Prime to save 10%" discounts are reported as
`prime_price` (extra key) and in deal_notes; Subscribe & Save is only ever flagged, never used as `price`.

CLI:
  amazon.py search "query" ["query2" ...] [--store ZIP] [--limit N]   # several queries share one browser
  amazon.py item URL_OR_ASIN [...] [--store ZIP]
  amazon.py stores ZIP
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import re
import shutil
import sys
import tempfile
import time
import warnings
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote_plus

_PREFS_FILE = Path.home() / ".config/price-hunt/prefs.json"  # private: home stores and ZIP live here, not in code
_PREFS = json.loads(_PREFS_FILE.read_text()) if _PREFS_FILE.exists() else {}
HOME_ZIP = str(_PREFS.get("zip") or "")
HOME_STORE_ID = (_PREFS.get("stores", {}).get("amazon") or {}).get("store_id")


STORE = "amazon"
BASE = "https://www.amazon.com"
PROFILE = Path.home() / ".cache" / "price-hunt" / "amazon-camoufox"
FINGERPRINT = PROFILE.parent / "amazon-fingerprint.json"  # one identity per profile; see _fingerprint()
PAUSE_S = 1.5  # between page loads in one session: keep traffic light


class Blocked(RuntimeError):
    """Amazon served an error/robot page we could not get past without escalating."""


# ----------------------------------------------------------------------------------------------- page JS
# Shared helpers, inlined into both snippets so each runs alone in a console.
_JS_HELPERS = r"""
  const T = (el) => el ? el.textContent.replace(/\s+/g, ' ').trim() : '';
  const money = (s) => { if (!s) return null; const m = String(s).replace(/,/g, '').match(/\$\s*(\d+(?:\.\d+)?)/); return m ? parseFloat(m[1]) : null; };
  const priceOf = (el) => {
    if (!el) return null;
    const off = el.querySelector('.a-offscreen');
    let v = off ? money(off.textContent) : null;
    if (v == null) {
      const w = el.querySelector('.a-price-whole'), f = el.querySelector('.a-price-fraction');
      if (w) v = parseFloat(T(w).replace(/[^\d]/g, '') + '.' + (f ? T(f).replace(/[^\d]/g, '') : '00'));
    }
    return (v == null || isNaN(v)) ? null : v;
  };
  const UNITS = [
    [/^(fl\.?\s*oz|fluid\s*ounces?|fl\.?\s*ounces?)$/, 'fl oz'], [/^(oz|ounces?)$/, 'oz'], [/^(ct|counts?)$/, 'ct'],
    [/^(lbs?|pounds?)$/, 'lb'], [/^(g|grams?|gramm?e?s?)$/, 'g'], [/^(kg|kilograms?)$/, 'kg'], [/^(ml|milliliters?|millilitres?)$/, 'ml'],
    [/^(l|liters?|litres?)$/, 'l'], [/^(gal|gallons?)$/, 'gal'], [/^(each|items?|units?|pieces?|pcs?)$/, 'each'],
    [/^(loads?)$/, 'load'], [/^(sheets?)$/, 'sheet'], [/^(ft|foot|feet)$/, 'ft'], [/^(sq\.?\s*ft|square\s*feet|square\s*foot)$/, 'sq ft'],
    [/^(rolls?)$/, 'roll'], [/^(capsules?)$/, 'capsule'], [/^(tablets?)$/, 'tablet'], [/^(servings?)$/, 'serving'], [/^(packs?)$/, 'pack'],
  ];
  const normUnit = (u) => {
    if (!u) return null;
    let s = u.toLowerCase().replace(/\s+/g, ' ').trim(), n = '';
    const m = s.match(/^(\d+(?:\.\d+)?)\s+(.*)$/); if (m) { n = m[1] + ' '; s = m[2]; }
    for (const [re, v] of UNITS) if (re.test(s)) return n + v;
    return n + s;
  };
  const unitPrice = (txt) => {
    const m = (txt || '').replace(/,/g, '').match(/\(\s*\$\s*(\d+(?:\.\d+)?)(?:\s*\$\s*\d+(?:\.\d+)?)?\s*\/\s*([^)]+?)\s*\)/) ||
              (txt || '').replace(/,/g, '').match(/\$\s*(\d+(?:\.\d+)?)\s+per\s+([a-z][a-z .]*?)(?=\s*\(|$)/i);
    return m ? [parseFloat(m[1]), normUnit(m[2])] : [null, null];
  };
  const SIZE_RE = /(\d+(?:\.\d+)?)\s*-?\s*(fl\.?\s*oz\.?|fluid\s*ounces?|ounces?|oz\.?|lbs?\.?|pounds?|ct\.?|counts?|grams?|kg|g|ml|liters?|litres?|l|gallons?|gal|loads?|sheets?|rolls?|capsules?|tablets?|servings?)(?![a-z])/i;
  const packOf = (s) => {
    if (!s) return null;
    let m = s.match(/pack\s+of\s+(\d+)/i) || s.match(/(\d+)\s*-?\s*(?:pack|pk)\b/i) || s.match(/\b(\d+)\s*x\s*\d/i) || s.match(/case\s+of\s+(\d+)/i);
    return m ? parseInt(m[1], 10) : null;
  };
  // package size from free text: skip nutrient amounts ("25g Protein"); grams/servings rank below oz/lb/ct
  const sizeFrom = (...srcs) => {
    const hits = [];
    for (const s of srcs) {
      if (!s) continue;
      const re = new RegExp(SIZE_RE.source, 'gi'); let m;
      while ((m = re.exec(s))) {
        if (/^\s*(of\s+)?(protein|carbs?|sugars?|fat|fiber|collagen|bcaa|creatine)/i.test(s.slice(m.index + m[0].length))) continue;
        const weak = /^(g|grams?|servings?|capsules?|tablets?)$/i.test(m[2]);
        hits.push([weak ? 1 : 0, hits.length, m[0].replace(/\s+/g, ' ').trim()]);
      }
    }
    hits.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
    return hits.length ? hits[0][2] : null;
  };
  const deliverTo = T(document.querySelector('#glow-ingress-line2'));
  const zm = deliverTo.match(/\b(\d{5})\b/);
  const storeId = zm ? zm[1] : null;
  const now = new Date().toISOString();
"""

CARD_EXTRACT_JS = r"""(() => {
""" + _JS_HELPERS + r"""
  const rows = [], seen = new Set();
  for (const card of document.querySelectorAll('div[data-component-type="s-search-result"][data-asin]')) {
    const asin = card.getAttribute('data-asin');
    if (!asin || seen.has(asin)) continue;
    seen.add(asin);
    const all = T(card);
    // title: the linked h2; some layouts put the brand in a separate small h2 above it
    const tr = card.querySelector('[data-cy="title-recipe"]') || card;
    let main = null, brand = null;
    for (const h of tr.querySelectorAll('h2')) { if (h.closest('a') || h.classList.contains('a-text-normal')) main = h; else if (!brand) brand = T(h) || null; }
    if (!main) main = card.querySelector('h2');
    let title = main ? (T(main.querySelector('span')) || T(main)) : '';
    title = title.replace(/^Sponsored Ad\s*-\s*/i, '');
    if (brand && !title.toLowerCase().startsWith(brand.toLowerCase())) title = brand + ' ' + title;
    const diff = T(card.querySelector('.title-differentiators'));
    // price block
    const pr = card.querySelector('[data-cy="price-recipe"]');
    const prT = T(pr);
    let price = null;
    if (pr) for (const p of pr.querySelectorAll('.a-price:not(.a-text-price)')) { if (p.getAttribute('data-a-strike') === 'true') continue; price = priceOf(p); if (price != null) break; }
    let [up, upu] = unitPrice(prT);
    const strike = pr && pr.querySelector('.a-price[data-a-strike="true"]');
    const was = strike ? priceOf(strike) : null;
    const wasLabel = /Typical/i.test(prT) ? 'Typical' : (/List/i.test(prT) ? 'List' : null);
    const wasShown = was;
    if (was != null && price != null && was <= price) was = null;
    const notes = [];
    // Subscribe & Save: flag it; if the only price shown is an S&S price, price = null
    const snsInPrice = /Subscribe\s*&(amp;)?\s*Save|with\s+S&S|subscribe\s+&/i.test(prT);
    if (snsInPrice && price != null) { notes.push('S&S-only price shown ($' + price.toFixed(2) + '); one-time price unknown, check item()'); price = null; up = null; upu = null; }
    const snsM = all.match(/((?:Extra|Save)\s+[\d.$%]+\s*(?:off)?)\s*when you subscribe/i) || all.match(/Subscribe\s*&\s*Save[^.|]{0,40}/i);
    if (snsM && !snsInPrice) notes.push('S&S: ' + snsM[0].replace(/\s+/g, ' ').trim() + ' (ignored)');
    // coupons (not the S&S "coupon" row)
    for (const c of card.querySelectorAll('.s-coupon-unclipped, .s-coupon-highlight-color')) {
      const ct = T(c.closest('.s-coupon-unclipped') || c);
      if (ct && !/subscribe/i.test(ct) && !notes.some(n => n.includes(ct))) notes.push('coupon: ' + ct);
    }
    const cpM = all.match(/Save\s+(\d+%|\$[\d.]+)\s+with\s+coupon/i);
    if (cpM && !notes.some(n => n.startsWith('coupon'))) notes.push('coupon: ' + cpM[0]);
    // Prime-member discount (logged out we see the non-member price)
    let primePrice = null;
    const pm = all.match(/Join Prime to save\s+(\d+(?:\.\d+)?%|\$\s*[\d.]+)/i);
    if (pm) {
      if (price != null) primePrice = pm[1].endsWith('%') ? Math.round(price * (1 - parseFloat(pm[1]) / 100) * 100) / 100 : Math.round((price - money(pm[1])) * 100) / 100;
      notes.push('Prime price: save ' + pm[1] + (primePrice != null ? ' (~$' + primePrice.toFixed(2) + ')' : ''));
    }
    for (const b of card.querySelectorAll('.a-badge-text, .a-badge-label-inner')) { const bt = T(b); if (/deal|sale|save|lowest/i.test(bt) && !notes.includes(bt)) notes.push(bt); }
    if (wasShown != null && wasLabel) notes.push(wasLabel + ' $' + wasShown.toFixed(2));
    // no buy box: other sellers only
    const sec = T(card.querySelector('[data-cy="secondary-offer-recipe"]'));
    if (price == null && /No featured offers/i.test(sec)) {
      const om = sec.match(/\$[\d,.]+/), on = sec.match(/\((\d+)\s+(?:new|used)?\s*offers?\)/i);
      notes.push('no featured offer' + (om ? '; other sellers from ' + om[0] : '') + (on ? ' (' + on[1] + ' offers)' : ''));
    }
    // fulfilment: Whole Foods / Amazon Fresh grocery vs normal shipping
    const del = T(card.querySelector('[data-cy="delivery-recipe"]'));
    const alts = Array.from(card.querySelectorAll('img[alt]')).map(i => i.alt).join(' | ');
    const link = card.querySelector('a[href*="/dp/"]');
    const href = link ? link.getAttribute('href') : '';
    const wf = /Whole Foods Market/.test(alts) || /_wf(\b|\?|&|$)/.test(href);
    const fresh = !wf && (/Amazon Fresh/i.test(alts) || /_fs(\b|\?|&|$)|fpw=fresh/.test(href));
    let fulfillment = [], seller = null;
    if (wf || fresh) {
      seller = wf ? 'Whole Foods Market' : 'Amazon Fresh';
      fulfillment.push('delivery'); if (/pickup/i.test(del)) fulfillment.push('pickup');
      const dm = del.match(/\$[\d.]+\s+delivery/i);
      notes.push(seller + ' grocery' + (dm ? ': ' + dm[0] + ' with Prime' : '') + (/FREE pickup/i.test(del) ? ', free pickup' : ''));
    } else if (price != null || del) fulfillment.push('shipping');
    const primeEligible = /Join Prime|with Prime|Prime members/i.test(del) || !!card.querySelector('i.a-icon-prime');
    let inStock = null;
    if (/Currently unavailable|out of stock/i.test(all)) inStock = false;
    else if (price != null) inStock = true;
    if (/Only \d+ left in stock|Low stock/i.test(all)) { inStock = true; const lm = all.match(/Only \d+ left in stock|Low stock/i); notes.push(lm[0]); }
    // grey chips hold the selected variant: size ("32 Fl Oz (Pack of 3)") but also form/scent ("Liquid")
    const chips = Array.from(card.querySelectorAll('.s-background-color-platinum')).map(T);
    const plat = chips.find(c => SIZE_RE.test(c) || /pack of/i.test(c)) || '';
    const sizeText = plat || sizeFrom(title, diff);
    const sponsored = card.classList.contains('AdHolder') || !!card.querySelector('.puis-sponsored-label-text, .s-sponsored-label-text') || /^Sponsored\b/.test(all);
    rows.push({
      store: 'amazon', store_id: storeId, title, brand: brand || null,
      url: 'https://www.amazon.com/dp/' + asin, product_id: asin,
      price, was_price: was, unit_price: up, unit_price_unit: upu,
      size_text: sizeText || null, pack_count: packOf(plat) ?? packOf(title),
      in_stock: inStock, fulfillment, sponsored, seller,
      deal_notes: notes.length ? notes.join('; ') : null,
      prime_price: primePrice, prime_eligible: primeEligible,
      method: 'browser-js', fetched_at: now,
    });
  }
  return JSON.stringify(rows);
})()"""

ITEM_EXTRACT_JS = r"""(() => {
""" + _JS_HELPERS + r"""
  const q = (s) => document.querySelector(s);
  const asinEl = q('input#ASIN, input[name="ASIN"]');
  const um = location.pathname.match(/\/(?:dp|gp\/product)\/([A-Z0-9]{10})/);
  const asin = (asinEl && asinEl.value) || (um && um[1]) || null;
  const title = T(q('#productTitle'));
  const by = T(q('#bylineInfo'));
  let brand = null, bm = by.match(/^Visit the (.+?) Store$/i) || by.match(/^Brand:\s*(.+)$/i);
  if (bm) brand = bm[1].trim();
  const notes = [];
  const oneTime = q('#newAccordionRow_0, #newAccordionRow');
  const sns = q('#snsAccordionRowMiddle, #snsAccordionRow');
  const snsOnly = !!sns && !oneTime && !!q('#buyBoxAccordion');
  // one-time price: the one-time row if Amazon shows both, else the core price block
  const scopes = [oneTime, q('#corePrice_feature_div'), q('#corePriceDisplay_desktop_feature_div'), q('#apex_desktop'), q('#buybox')].filter(Boolean);
  let price = null, scopeText = '';
  for (const sc of scopes) {
    for (const p of sc.querySelectorAll('.priceToPay, .apex-pricetopay-value, .a-price:not(.a-text-price)')) {
      if (p.getAttribute('data-a-strike') === 'true' || p.closest('#snsAccordionRowMiddle, #snsAccordionRow, .basisPrice')) continue;
      price = priceOf(p); if (price != null) break;
    }
    if (price != null) { scopeText = T(sc); break; }
  }
  if (snsOnly && price != null) { notes.push('S&S-only offer ($' + price.toFixed(2) + '); no one-time price'); price = null; }
  let [up, upu] = unitPrice(scopeText);
  const pu = q('#corePrice_feature_div .pricePerUnit, #apex_desktop .pricePerUnit');
  if (up == null && pu) [up, upu] = unitPrice(T(pu.parentElement));
  let was = priceOf(q('#corePriceDisplay_desktop_feature_div .basisPrice, #apex_desktop .basisPrice'));
  const lm = T(q('#corePriceDisplay_desktop_feature_div, #apex_desktop')).match(/(List Price|Typical price|Was):?\s*\$([\d,.]+)/i);
  if (was == null && lm) was = money('$' + lm[2]);
  if (was != null && price != null && was <= price) was = null;  // a "Typical" price below today's is not a sale
  if (was != null && lm) notes.push(lm[1] + ' $' + was.toFixed(2));
  // grocery items can carry several offers (Amazon Now / Whole Foods / Fresh), each with its own price block
  const others = [];
  for (const blk of document.querySelectorAll('[id="corePriceDisplay_desktop_feature_div"]')) {
    const p = priceOf(blk.querySelector('.priceToPay, .a-price:not(.a-text-price)'));
    if (p != null && p !== price && !others.includes(p)) others.push(p);
  }
  if (others.length) notes.push('other offer(s) on this page: ' + others.map(p => '$' + p.toFixed(2)).join(', ') + ' (another seller/fulfilment; the search card may show that one)');
  if (sns) { const sp = priceOf(sns.querySelector('#sns-base-price') || sns); notes.push('S&S' + (sp != null ? ' $' + sp.toFixed(2) : '') + ' (ignored)'); }
  // seller / ships from (first match = one-time offer)
  const feat = (name) => { const el = q('[offer-display-feature-name="' + name + '"] .offer-display-feature-text'); return el ? T(el) : null; };
  let soldBy = feat('desktop-merchant-info'), shipsFrom = feat('desktop-ships-from');
  const mlabel = T(q('[offer-display-feature-name="desktop-merchant-info"] .offer-display-feature-label, [offer-display-feature-name="desktop-merchant-info"]'));
  if (soldBy && !shipsFrom && /Shipper\s*\/\s*Seller/i.test(mlabel)) shipsFrom = soldBy;
  const bbT = T(q('#fresh-merchant-info')) + ' ' + T(oneTime || q('#buybox'));
  if (!soldBy) { const m = bbT.match(/Sold by:?\s+(.+?)(?=\s+(?:Ships from|Returns|Payment|Get Fast|Add to|Gift|FREE|Or |$))/i); if (m) soldBy = m[1]; }
  if (!shipsFrom) { const m = bbT.match(/Ships from:?\s+(.+?)(?=\s+(?:Sold by|Returns|Payment|Get Fast|Add to|FREE|Or |$))/i); if (m) shipsFrom = m[1]; }
  if (soldBy) soldBy = soldBy.replace(/\s+/g, ' ').trim();
  // availability
  const av = T(q('#availability')) || T(q('#outOfStock'));
  let inStock = null;
  if (/unavailable|out of stock|no featured offers/i.test(av) || q('#outOfStock')) inStock = false;
  else if (/in stock|left in stock|usually ships|available to ship/i.test(av)) inStock = true;
  else if (price != null && /In Stock/i.test(T(q('#buybox')))) inStock = true;
  if (/Only \d+ left/i.test(av)) notes.push(av.match(/Only \d+ left[^.]*/i)[0]);
  // Prime discount, coupons, deal badges
  const prT = T(q('#apex_desktop')) + ' ' + T(q('#buybox')) + ' ' + T(q('#pep_feature_div'));
  let primePrice = null;
  const pm = prT.match(/Join Prime to save\s+(\d+(?:\.\d+)?%|\$\s*[\d.]+)/i);
  if (pm && price != null) { primePrice = pm[1].endsWith('%') ? Math.round(price * (1 - parseFloat(pm[1]) / 100) * 100) / 100 : Math.round((price - money(pm[1])) * 100) / 100; notes.push('Prime price: save ' + pm[1] + ' (~$' + primePrice.toFixed(2) + ')'); }
  const pmp = prT.match(/Prime (?:Member )?Price:?\s*\$([\d,.]+)/i);
  if (pmp && primePrice == null) { primePrice = money('$' + pmp[1]); notes.push('Prime price $' + primePrice.toFixed(2)); }
  const cp = T(q('#promoPriceBlockMessage_feature_div, #couponBadgeRegularVpc, #vpcButton'));
  const cpm = cp.match(/(Save|Apply)\s+(\d+%|\$[\d.]+)[^.]{0,30}coupon/i);
  if (cpm) notes.push('coupon: ' + cpm[0]);
  const deal = T(q('#dealBadge_feature_div, #apex_desktop .dealBadge, #corePriceDisplay_desktop_feature_div .a-badge-text'));
  if (deal) notes.push(deal);
  const wf = /Whole Foods Market/.test(bbT + ' ' + (soldBy || '')), fresh = !wf && /Amazon (Fresh|Now)/i.test(bbT + ' ' + (soldBy || ''));
  const fulfillment = [];
  if (wf || fresh) {
    fulfillment.push('delivery'); if (/Pickup/i.test(T(q('#buybox')))) fulfillment.push('pickup');
    const dm = T(q('#almLogoAndDeliveryMessage_feature_div'));
    const dm2 = dm || (T(q('#buybox')).match(/\$[\d.]+ delivery[^.]{0,40}/i) || [''])[0];
    if (dm2) notes.push((wf ? 'Whole Foods' : soldBy || 'Amazon Fresh') + ': ' + dm2);
  } else if (price != null) fulfillment.push('shipping');
  if (shipsFrom && soldBy && shipsFrom !== soldBy) notes.push('sold by ' + soldBy + ', ships from ' + shipsFrom);
  const sizeSel = T(q('[id^="inline-twister-expanded-dimension-text-size"], #variation_size_name .selection'));
  const sizeText = sizeSel || sizeFrom(title);
  return JSON.stringify({
    store: 'amazon', store_id: storeId, title, brand,
    url: asin ? 'https://www.amazon.com/dp/' + asin : location.href.split('?')[0], product_id: asin,
    price, was_price: was, unit_price: up, unit_price_unit: upu,
    size_text: sizeText || null, pack_count: packOf(sizeSel) ?? packOf(title),
    in_stock: inStock, fulfillment, sponsored: false, seller: soldBy || null, ships_from: shipsFrom || null,
    deal_notes: notes.length ? notes.join('; ') : null,
    prime_price: primePrice, deliver_to: deliverTo || null,
    method: 'browser-js', fetched_at: now,
  });
})()"""

# Sets the delivery ZIP the way the "Deliver to" popover does. Run on any amazon.com page (needs the nav bar).
ZIP_JS = r"""async (zip) => {
  const el = document.querySelector('#nav-global-location-data-modal-action');
  if (!el) return {ok: false, err: 'no location link on page'};
  const modal = JSON.parse(el.getAttribute('data-a-modal'));
  const r1 = await fetch(modal.url, {credentials: 'include', headers: Object.assign({'X-Requested-With': 'XMLHttpRequest'}, modal.ajaxHeaders || {})});
  const m = (await r1.text()).match(/CSRF_TOKEN\s*:\s*"([^"]+)"/);
  if (!m) return {ok: false, err: 'no CSRF_TOKEN', status: r1.status};
  const r2 = await fetch('/portal-migration/hz/glow/address-change?actionSource=glow', {method: 'POST', credentials: 'include',
    headers: {'Content-Type': 'application/json', 'anti-csrftoken-a2z': m[1], 'X-Requested-With': 'XMLHttpRequest'},
    body: JSON.stringify({locationType: 'LOCATION_INPUT', zipCode: zip, deviceType: 'web', storeContext: 'generic', pageType: 'Search', actionSource: 'glow'})});
  let j = null; try { j = await r2.json(); } catch (e) {}
  return {ok: !!(j && j.successful), status: r2.status, city: j && j.address && j.address.city};
}"""

_READY_JS = "() => !!document.querySelector('#nav-logo-sprites, #nav-belt, #navbar-main, #navbar')"


# ----------------------------------------------------------------------------------------------- session
def _log(*a):
    print("[amazon]", *a, file=sys.stderr, flush=True)


class Session:
    """One headless Camoufox for any number of searches/items. Use as a context manager."""

    def __init__(self, zip_code: str = HOME_ZIP):
        self.zip = zip_code or HOME_ZIP
        self._cm = self.ctx = self.page = None
        self._lock = None
        self._tmp = None
        self._loads = 0
        self.timings: dict[str, float] = {}

    def __enter__(self):
        warnings.filterwarnings("ignore")
        from camoufox.sync_api import Camoufox

        profile = PROFILE
        PROFILE.parent.mkdir(parents=True, exist_ok=True)
        self._lock = open(PROFILE.parent / "amazon-camoufox.lock", "w")
        try:
            fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:  # another run owns the shared profile: use a throwaway one (costs a homepage visit)
            self._lock.close(); self._lock = None
            self._tmp = profile = Path(tempfile.mkdtemp(prefix="amazon-camoufox-"))
            _log("profile busy, using a temporary one")
        t0 = time.time()
        fp = _fingerprint() if self._tmp is None else None
        # canvas_noise=True skips Camoufox's host-GPU probe, which launches the browser an extra time (~20 s).
        kw = dict(fingerprint=fp, i_know_what_im_doing=True) if fp else {}
        self._cm = Camoufox(headless=True, canvas_noise=True, persistent_context=True, user_data_dir=str(profile), **kw)
        self.ctx = self._cm.__enter__()
        self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()
        self.timings["launch_s"] = round(time.time() - t0, 1)
        return self

    def __exit__(self, *exc):
        try:
            if self._cm:
                self._cm.__exit__(*exc)
        finally:
            if self._lock:
                self._lock.close()
            if self._tmp:
                shutil.rmtree(self._tmp, ignore_errors=True)

    # -- navigation ------------------------------------------------------------------------------------
    def _goto(self, url: str):
        if self._loads:
            time.sleep(PAUSE_S)
        self._loads += 1
        r = self.page.goto(url, wait_until="domcontentloaded", timeout=30000)
        return r.status if r else None

    def _page_state(self, status) -> str:
        title = (self.page.title() or "").lower()
        url = self.page.url
        if "validatecaptcha" in url or "robot check" in title or self.page.query_selector("form[action*='validateCaptcha']"):
            return "captcha"
        if "/checkpoint/" in url and self.page.query_selector("#checkpointForm"):
            return "checkpoint"
        if status == 503 or "something went wrong" in title or status == 202 or not self.page.evaluate(_READY_JS):
            return "blocked"
        return "ok"

    def _warm(self):
        """Homepage visit: lets the AWS WAF JavaScript challenge run and set its token cookie."""
        _log("warming up via homepage (WAF challenge)")
        self._goto(BASE + "/")
        try:
            self.page.wait_for_function(_READY_JS, timeout=20000)
        except Exception:
            pass

    def get(self, url: str, check_zip: bool = True):
        """Load an amazon.com page, getting past the WAF challenge if needed, with the delivery ZIP set."""
        status = self._goto(url)
        state = self._page_state(status)
        if state == "checkpoint":
            # A bot-check interstitial ("click Continue shopping"). By design we don't click through bot checks.
            raise Blocked("Amazon showed its 'Continue shopping' check page; not clicking through bot checks. "
                          "Retry later, or read Amazon another way.")
        if state == "blocked":
            self._warm()
            status = self._goto(url)
            state = self._page_state(status)
        if state == "captcha":
            raise Blocked("Amazon showed a CAPTCHA (not solved by design)")
        if state != "ok":
            raise Blocked(f"Amazon served an error page (HTTP {status}) even after the homepage visit")
        if check_zip and self.zip not in self.deliver_to():
            t = time.time()
            res = self.page.evaluate(ZIP_JS, self.zip)
            if not res.get("ok"):
                raise Blocked(f"could not set delivery ZIP {self.zip}: {res}")
            _log(f"delivery ZIP set to {self.zip} ({res.get('city')})")
            self.page.reload(wait_until="domcontentloaded")
            self.timings["zip_s"] = round(time.time() - t, 1)
            if self.zip not in self.deliver_to():
                raise Blocked(f"ZIP change did not stick: header says {self.deliver_to()!r}")

    def deliver_to(self) -> str:
        el = self.page.query_selector("#glow-ingress-line2")
        return re.sub(r"[\s‌]+", " ", el.inner_text()).strip() if el else ""

    # -- store operations ------------------------------------------------------------------------------
    def search(self, query: str, limit: int = 24) -> list[dict]:
        t = time.time()
        self.get(f"{BASE}/s?k={quote_plus(query)}")
        try:
            self.page.wait_for_selector('div[data-component-type="s-search-result"]', timeout=8000)
        except Exception:
            pass
        rows = json.loads(self.page.evaluate(CARD_EXTRACT_JS))
        if not rows and os.environ.get("AMAZON_DEBUG"):
            Path(os.environ["AMAZON_DEBUG"]).write_text(self.page.content())
            _log("0 rows; page saved to", os.environ["AMAZON_DEBUG"], "title:", self.page.title(), "url:", self.page.url)
        self.timings[f"search:{query}"] = round(time.time() - t, 1)
        return [_finish(r) for r in rows[:limit]]

    def item(self, url_or_id: str) -> dict:
        t = time.time()
        self.get(_product_url(url_or_id))
        try:
            self.page.wait_for_selector("#productTitle", timeout=8000)
        except Exception:
            pass
        row = _finish(json.loads(self.page.evaluate(ITEM_EXTRACT_JS)))
        self.timings[f"item:{url_or_id}"] = round(time.time() - t, 1)
        return row


def _fingerprint() -> dict | None:
    """Camoufox draws a new random identity on every launch. With a persistent profile that means the same
    cookies arrive from a "different browser" each run, which Amazon answers with a /checkpoint interstitial.
    So draw one macOS identity, keep it next to the profile, and reuse it."""
    try:
        if FINGERPRINT.exists():
            return json.loads(FINGERPRINT.read_text())
        from camoufox.fingerprints import generate_fingerprint
        fp = generate_fingerprint(os="macos")
        FINGERPRINT.write_text(json.dumps(fp))
        return fp
    except Exception as e:  # fall back to a fresh random identity
        _log("fingerprint cache unusable:", e)
        return None


def _finish(row: dict) -> dict:
    row["method"] = "camoufox"
    row["fetched_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return row


def _product_url(url_or_id: str) -> str:
    s = url_or_id.strip()
    m = re.search(r"/(?:dp|gp/product|gp/aw/d)/([A-Z0-9]{10})", s) or re.fullmatch(r"([A-Z0-9]{10})", s)
    if not m:
        raise ValueError(f"not an ASIN or Amazon product URL: {url_or_id}")
    return f"{BASE}/dp/{m.group(1)}"


# ----------------------------------------------------------------------------------------------- interface
def search(query: str, store_id: str | None = None, limit: int = 24) -> list[dict]:
    """store_id = delivery ZIP (default ZIP)."""
    with Session(store_id or HOME_ZIP) as s:
        return s.search(query, limit)


def item(url_or_id: str, store_id: str | None = None) -> dict:
    with Session(store_id or HOME_ZIP) as s:
        return s.item(url_or_id)


def stores_near(zip_code: str = HOME_ZIP, limit: int = 10) -> list[dict]:
    """Amazon has no store locations here: the 'store' is the delivery ZIP. Whole Foods / Amazon Fresh grocery
    items show up in search() for that ZIP on their own."""
    return [{"store_id": zip_code, "name": f"Amazon.com delivery to {zip_code}", "address": None, "distance_mi": None}][:limit]


# ----------------------------------------------------------------------------------------------- CLI
def main(argv=None):
    ap = argparse.ArgumentParser(description="Amazon adapter for price-hunt")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("search"); a.add_argument("query", nargs="+"); a.add_argument("--store"); a.add_argument("--limit", type=int, default=24)
    b = sub.add_parser("item"); b.add_argument("url", nargs="+"); b.add_argument("--store")
    c = sub.add_parser("stores"); c.add_argument("zip", nargs="?", default=HOME_ZIP); c.add_argument("--limit", type=int, default=10)
    ap.add_argument("--timings", action="store_true", help="print timings to stderr")
    args = ap.parse_args(argv)

    if args.cmd == "stores":
        out = stores_near(args.zip, args.limit)
    else:
        t0 = time.time()
        try:
            with Session(args.store or HOME_ZIP) as s:
                if args.cmd == "search":
                    res = {q: s.search(q, args.limit) for q in args.query}
                    out = res[args.query[0]] if len(args.query) == 1 else res
                else:
                    res = [s.item(u) for u in args.url]
                    out = res[0] if len(res) == 1 else res
                timings = dict(s.timings, total_s=round(time.time() - t0, 1), deliver_to=s.deliver_to())
        except Blocked as e:
            print(json.dumps({"error": "blocked", "detail": str(e)}), file=sys.stderr)
            return 2
        if args.timings:
            _log(json.dumps(timings))
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
