#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["curl_cffi>=0.15", "camoufox[geoip]>=0.4.11"]
# ///
"""pricehunt: fetch product listings from H-E-B, Walmart, Target and Amazon and rank them by price.

  pricehunt search "all purpose cleaner with bleach" [--stores heb,walmart,target,amazon] [--limit 20]
                   [--store-id heb=123] [--heb-brand own|heb|"Brand"] [--out rows.json]
  pricehunt item <product-url> [--store-id ID]          # verify one product page (price, unit price, stock)
  pricehunt text <product-url> [--grep "acetaminophen|guaifenesin"]  # full page text (Amazon too), e.g. drug facts
  pricehunt stores <heb|walmart|target|amazon> [ZIP]    # nearby store ids
  pricehunt rank rows.json [rows2.json ...] [--unit "fl oz"] [--want 64] [--match RE] [--exclude RE] [--keep IDS]
                   [--units FILE]
                   [--sort unit|price|total] [--top 15] [--json]

`search` prints/saves rows (one JSON object per listing, see SPEC.md). The agent reads them, decides which
listings are the same or an acceptable equivalent, then `rank` does the arithmetic:
  - unit price normalized to a base unit (volume -> fl oz, weight -> oz, count -> each); computed from the
    size text when the store didn't show one
  - --units FILE: JSON {product_id: units} when the comparison unit isn't on the label (e.g. grams of protein,
    loads of detergent); then pass --unit "g protein"
  - --want N: buy at least N units; total = packs needed x price
  - effective price after the best card reward at that store (prefs.json "cards")
Prefs (private, not in the dotfiles): ~/.config/price-hunt/prefs.json; template: ../prefs.example.json.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import math
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
STORES = ["heb", "walmart", "target", "amazon"]


# ---------- prefs ----------
PREFS = Path.home() / ".config/price-hunt/prefs.json"


def load_prefs() -> dict:
    if PREFS.exists():
        return json.loads(PREFS.read_text())
    print(f"note: no {PREFS}; using no home stores or card rewards. Start from "
          f"{HERE.parent / 'prefs.example.json'} (store ids: `pricehunt stores <store> <ZIP>`).", file=sys.stderr)
    return {}


def card_pct(store: str, prefs: dict) -> tuple[float, str]:
    best, name = 0.0, ""
    today = date.today().isoformat()
    for c in prefs.get("cards", []):
        pct, label = c.get("default_pct", 0), c["name"]
        for r in c.get("rewards", []):
            if store in r["where"] and (not r.get("until") or today <= r["until"]):
                pct = max(pct, r["pct"])
        if pct > best:
            best, name = pct, label
    return best, name


# ---------- units ----------
UNIT_ALIASES = {
    "fl oz": ("fl oz", 1), "floz": ("fl oz", 1), "fluid ounce": ("fl oz", 1), "fluid ounces": ("fl oz", 1),
    "fl. oz": ("fl oz", 1), "fl.oz": ("fl oz", 1),
    "ml": ("fl oz", 1 / 29.5735), "milliliter": ("fl oz", 1 / 29.5735), "l": ("fl oz", 33.814),
    "liter": ("fl oz", 33.814), "litre": ("fl oz", 33.814), "gal": ("fl oz", 128), "gallon": ("fl oz", 128),
    "qt": ("fl oz", 32), "quart": ("fl oz", 32), "pt": ("fl oz", 16), "pint": ("fl oz", 16),
    "oz": ("oz", 1), "ounce": ("oz", 1), "ounces": ("oz", 1), "lb": ("oz", 16), "lbs": ("oz", 16),
    "pound": ("oz", 16), "g": ("oz", 1 / 28.3495), "gram": ("oz", 1 / 28.3495), "kg": ("oz", 35.274),
    "ct": ("each", 1), "count": ("each", 1), "each": ("each", 1), "ea": ("each", 1), "pk": ("each", 1),
    "egg": ("each", 1), "eggs": ("each", 1), "dozen": ("each", 12), "dz": ("each", 12),
    "load": ("load", 1), "loads": ("load", 1), "sheet": ("sheet", 1), "sheets": ("sheet", 1),
    "roll": ("roll", 1), "rolls": ("roll", 1), "serving": ("serving", 1), "servings": ("serving", 1),
}


def norm_unit(u: str | None) -> tuple[str, float] | None:
    if not u:
        return None
    k = u.strip().lower().rstrip(".").replace("fluid oz", "fl oz")
    k = re.sub(r"^(per|/)\s*", "", k).strip()
    if k in UNIT_ALIASES:
        return UNIT_ALIASES[k]
    if k.endswith("s") and k[:-1] in UNIT_ALIASES:
        return UNIT_ALIASES[k[:-1]]
    return None


SIZE_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(fl\.?\s*oz|fluid\s+ounces?|ounces?|oz|lbs?|pounds?|kg|g|grams?|ml|l|liters?|gal(?:lons?)?|"
    r"qt|quarts?|ct|count|eggs?|dozen|loads?|sheets?|rolls?|servings?|pk)\b", re.I)
PACK_RE = re.compile(r"(?:(\d+)\s*(?:-|\s)?\s*(?:pack|pk)\b|pack\s+of\s+(\d+)|(\d+)\s*[x×]\s*\d)", re.I)


def parse_size(text: str | None, want: str | None = None) -> tuple[float, str, int] | None:
    """'2 pack, 32 fl oz' -> (64.0, 'fl oz', 2) total quantity in base unit. With `want` (a base unit such as
    "load"), a size in that unit wins over others in the same text ("125 fl oz, 100 Loads" -> 100 load)."""
    if not text:
        return None
    pack = 1
    m = PACK_RE.search(text)
    if m:
        pack = int(next(g for g in m.groups() if g))
    elif re.search(r"\btwin\b", text, re.I):
        pack = 2
    elif re.search(r"\btriple\b", text, re.I):
        pack = 3
    if re.search(r"\d\s*(?:ml|oz|fl\s*oz)\s*/\s*\d+\s*(?:pk|pack)", text, re.I):
        pack = 1  # Target-style "5ml/2pk": the size is the total across the pack
    best = None
    found = []
    for qty, unit in SIZE_RE.findall(text):
        nu = norm_unit(re.sub(r"\s+", " ", unit.lower()).replace("fl. oz", "fl oz"))
        if nu:
            found.append((float(qty) * nu[1], nu[0]))
    wanted = [f for f in found if want and f[1] == want]
    if wanted:
        best = wanted[0]
    else:
        for f in found:
            best = f
            if f[1] != "each":  # prefer volume/weight over a count in the same title
                break
    if text and re.search(r"\bdozen\b", text, re.I) and not best:
        best = (12.0, "each")
    if not best:
        return None
    # "12 ct" with "pack" usually already means total count; only multiply volume/weight
    total = best[0] * (pack if best[1] != "each" or pack == 1 else 1)
    return total, best[1], pack


def units_in_item(row: dict, want_base: str | None, overrides: dict) -> tuple[float | None, str | None]:
    pid = str(row.get("product_id"))
    if pid in overrides:
        return float(overrides[pid]), want_base
    st, title = row.get("size_text") or "", row.get("title") or ""
    ps = parse_size(st) or parse_size(title)
    if want_base and (not ps or ps[1] != want_base):  # a size in the asked-for unit anywhere beats another unit
        alt = parse_size(st, want_base)
        alt = alt if alt and alt[1] == want_base else parse_size(title, want_base)
        if alt and alt[1] == want_base:
            ps = alt
    if ps and ps[2] == 1:  # pack count may be only in the other field ("Twin Pack, 2.5 mL" / size "2 pk")
        both = parse_size(f"{title} | {st}")
        if both and both[2] > 1 and both[1] == ps[1]:
            ps = (ps[0] * both[2], ps[1], both[2])
    pc = row.get("pack_count") or 1
    if re.search(r"\d\s*(?:ml|oz|fl\s*oz)\s*/\s*\d+\s*(?:pk|pack)", f"{title} {st}", re.I):
        pc = 1  # "5ml/2pk": size is already the pack total
    if ps and ps[2] == 1 and pc > 1 and ps[1] != "each":  # size field gave one unit; the store knows the pack count
        ps = (ps[0] * pc, ps[1], pc)
    nu = norm_unit(row.get("unit_price_unit"))
    if ps and nu and nu[0] == ps[1] and row.get("unit_price") and row.get("price"):
        from_unit = row["price"] / (row["unit_price"] / nu[1])
        k = round(from_unit / ps[0])
        if ps[2] > 1 and abs(from_unit * ps[2] - ps[0]) / ps[0] < 0.06:
            pass  # store's unit price counts one bottle of a multipack (H-E-B twin packs): keep the pack total
        elif from_unit < ps[0] * 0.75:  # label size inflated (H-E-B lists 32 oz sprays as "288 oz"): trust unit price
            ps = (round(from_unit, 1), ps[1], ps[2])
        elif 2 <= k <= 24 and abs(k * ps[0] - from_unit) / from_unit < 0.06:  # multipack count missing from title
            ps = (k * ps[0], ps[1], k)
        # otherwise keep the parsed size: store unit prices are sometimes nonsense for tiny items
    if ps and (want_base is None or ps[1] == want_base):
        return ps[0], ps[1]
    # labels often say "32 oz" for liquids (and vice versa): treat oz and fl oz as interchangeable
    if ps and {ps[1], want_base} == {"oz", "fl oz"}:
        return ps[0], want_base
    # fall back to price / unit_price
    nu = norm_unit(row.get("unit_price_unit"))
    if row.get("unit_price") and row.get("price") and nu and (want_base is None or nu[0] == want_base):
        if (row.get("pack_count") or 1) > 1:
            row["deal_notes"] = ((row.get("deal_notes") or "") + "; SIZE UNCERTAIN: multipack with no size in title, "
                                 "size from store unit price (may be one bottle)").lstrip("; ")
        return row["price"] / (row["unit_price"] / nu[1]), nu[0]
    return None, None


# ---------- adapters ----------
def load_store(name: str):
    path = HERE / "stores" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"pricehunt_{name}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run_search(store: str, query: str, store_id: str | None, limit: int, in_store: bool = False,
               heb_brand: str | None = None) -> dict:
    t0 = time.time()
    try:
        kw = {"in_store": True} if (in_store and store == "walmart") else {}
        if heb_brand and store == "heb":
            kw["brand"] = heb_brand
        rows = load_store(store).search(query, store_id=store_id, limit=limit, **kw)
        return {"store": store, "ok": True, "rows": rows, "secs": round(time.time() - t0, 1)}
    except Exception as e:  # report, never crash the whole run
        return {"store": store, "ok": False, "error": f"{type(e).__name__}: {e}", "rows": [],
                "secs": round(time.time() - t0, 1)}


def store_for_url(url: str) -> str:
    for s, dom in (("heb", "heb.com"), ("walmart", "walmart.com"), ("target", "target.com"), ("amazon", "amazon.")):
        if dom in url:
            return s
    raise SystemExit(f"unknown store for {url}")


def cmd_search(a, prefs):
    stores = a.stores.split(",")
    ids = dict(kv.split("=", 1) for kv in a.store_id)
    for s in stores:
        ids.setdefault(s, (prefs.get("stores", {}).get(s) or {}).get("store_id"))
    with ThreadPoolExecutor(len(stores)) as ex:
        results = list(ex.map(lambda s: run_search(s, a.query, ids.get(s), a.limit, a.in_store, a.heb_brand), stores))
    rows = [r for res in results for r in res["rows"]]
    for r in rows:  # stores use non-breaking spaces etc. in titles; normalize so text filters work
        for k in ("title", "brand", "size_text"):
            if isinstance(r.get(k), str):
                r[k] = " ".join(r[k].split())
    for res in results:
        msg = f"{res['store']}: {len(res['rows'])} rows in {res['secs']}s" if res["ok"] else \
              f"{res['store']}: FAILED in {res['secs']}s ({res['error']})"
        print(msg, file=sys.stderr)
    out = {"query": a.query, "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "status": [{k: v for k, v in r.items() if k != "rows"} for r in results], "rows": rows}
    if a.out:
        Path(a.out).write_text(json.dumps(out, indent=1))
        print(f"saved {len(rows)} rows to {a.out}", file=sys.stderr)
    else:
        print(json.dumps(out, indent=1))


def cmd_item(a, prefs):
    s = store_for_url(a.url) if a.store is None else a.store
    sid = a.store_id or (prefs.get("stores", {}).get(s) or {}).get("store_id")
    print(json.dumps(load_store(s).item(a.url, store_id=sid), indent=1))


def cmd_text(a, prefs):
    """Full page text of a product page, for checking ingredients, strengths, pack contents."""
    import subprocess
    if store_for_url(a.url) == "amazon":  # webread can't get Amazon; the adapter's browser session can
        amz = load_store("amazon")
        with amz.Session() as sess:
            sess.get(a.url)
            text = sess.page.inner_text("body")
    else:
        r = subprocess.run([str(Path.home() / "bin/webread"), a.url, "--no-archive"], capture_output=True, text=True)
        if r.returncode != 0:
            raise SystemExit(f"could not read {a.url}: {r.stderr.strip()[-300:]}")
        text = r.stdout
    if a.grep:
        pat = re.compile(rf".{{0,80}}(?:{a.grep}).{{0,120}}", re.I)
        text = "\n".join(dict.fromkeys(m.group(0).strip() for m in pat.finditer(text))) or "(no match)"
    print(text[: a.max_chars])


def cmd_stores(a, prefs):
    print(json.dumps(load_store(a.store).stores_near(a.zip or prefs.get("zip", "")), indent=1))


# ---------- rank ----------
def cmd_rank(a, prefs):
    rows = []
    for f in a.files:
        d = json.loads(Path(f).read_text())
        rows += d["rows"] if isinstance(d, dict) else d
    if a.keep or a.match or a.exclude:
        keep = set(a.keep.split(",")) if a.keep else set()
        mat = re.compile(a.match, re.I) if a.match else None
        exc = re.compile(a.exclude, re.I) if a.exclude else None
        text = lambda r: f"{r.get('brand') or ''} {r.get('title') or ''}"
        kept, dropped = [], []
        for r in rows:
            pid = str(r.get("product_id"))
            if pid in keep:  # an explicit id always stays
                kept.append(r)
            elif (mat is None and not keep or mat and mat.search(text(r))) and not (exc and exc.search(text(r))):
                kept.append(r)
            elif mat and mat.search(text(r)):
                dropped.append(r)  # matched but excluded: listed so the agent can check nothing real was lost
        if dropped:
            seen_t = list(dict.fromkeys(f"{r['store']} {r.get('product_id')}: {r.get('title', '')[:70]}" for r in dropped))
            print(f"--exclude dropped {len(seen_t)} matching rows (check none belong):\n  " + "\n  ".join(seen_t[:20])
                  + ("\n  ..." if len(seen_t) > 20 else ""), file=sys.stderr)
        rows = kept
    overrides = json.loads(Path(a.units).read_text()) if a.units else {}
    want_base = None
    if a.unit and overrides:
        want_base = a.unit  # --units values are already in this unit (mL, g protein, days): no conversion
    elif a.unit:
        nu = norm_unit(a.unit)
        want_base = nu[0] if nu else a.unit
    conv = norm_unit(a.unit) if (a.unit and not overrides) else None
    want = a.want * (conv[1] if conv else 1) if a.want else None

    seen, out = set(), []
    # the same product can come back from two searches at different prices (Walmart's in-store search shows stale
    # prices for marketplace-only items): look at in-stock rows first so they win the dedupe
    rows = sorted(rows, key=lambda r: 0 if r.get("in_stock") is True else 1)
    for r in rows:
        key = (r.get("store"), str(r.get("product_id")), r.get("store_id"))
        if key in seen or r.get("price") in (None, 0):
            continue
        seen.add(key)
        n_units, base = units_in_item(r, want_base, overrides)
        pct, card = card_pct(r["store"], prefs)
        eff = r["price"] * (1 - pct / 100)
        rec = dict(r, units=n_units, base_unit=base, card=card, card_pct=pct, eff_price=round(eff, 2))
        rec["eff_unit_price"] = round(eff / n_units, 4) if n_units else None
        if want and n_units:
            k = math.ceil(want / n_units - 1e-9)
            rec.update(qty_to_buy=k, total=round(k * r["price"], 2), eff_total=round(k * eff, 2),
                       units_bought=round(k * n_units, 2))
        out.append(rec)

    def key(x):
        if a.sort == "price":
            return x["eff_price"]
        if a.sort == "total" or (want and a.sort == "auto"):
            return x.get("eff_total") or math.inf
        return x["eff_unit_price"] if x["eff_unit_price"] is not None else math.inf
    out.sort(key=key)
    if a.keep:
        got = {str(x.get("product_id")) for x in out}
        missing = [k for k in a.keep.split(",") if k not in got]
        if missing:
            print(f"warning: --keep ids not ranked (not in files or no price): {','.join(missing)}", file=sys.stderr)
    hidden = [x for x in out if a.unit and x["units"] is None]
    if hidden and not a.show_all:
        out = [x for x in out if x not in hidden]
        ids = ",".join(str(x.get("product_id")) for x in hidden[:12])
        print(f"({len(hidden)} rows hidden, no size in {a.unit}: {ids}{' ...' if len(hidden) > 12 else ''}; "
              "--show-all to list them, or give their sizes with --units)", file=sys.stderr)
    if a.json:
        print(json.dumps(out[: a.top], indent=1))
        return
    nu_disp = conv
    factor = nu_disp[1] if nu_disp else 1  # show per the unit asked for (per lb, per dozen), not the base unit
    unit_label = (a.unit if a.unit else "unit")
    hdr = f"{'#':>2} {'store':8} {'title':44} {'size':>9} {'price':>7} {'w/card':>7} {'per ' + unit_label:>12}"
    if want:
        hdr += f" {'buy':>4} {'total':>8}"
    print(hdr)
    for i, x in enumerate(out[: a.top], 1):
        su = (a.unit if conv else (x["base_unit"] or "")).replace("each", "ct")
        size = f"{x['units'] / factor:.3g} {su}".strip() if x["units"] else "?"
        per = f"${x['eff_unit_price'] * factor:.3f}" if x["eff_unit_price"] is not None else "?"
        flags = "".join([" [ad]" if x.get("sponsored") else "", " [oos]" if x.get("in_stock") is False else "",
                         f" [{x['deal_notes']}]" if x.get("deal_notes") else ""])
        line = f"{i:>2} {x['store']:8} {x['title'][:44]:44} {size[:9]:>9} ${x['price']:>6.2f} ${x['eff_price']:>6.2f} {per:>12}"
        if want:
            line += f" {x.get('qty_to_buy', '?'):>4} " + (f"${x['eff_total']:>7.2f}" if x.get("eff_total") else f"{'?':>8}")
        print(line + flags)
        print(f"   {x['url']}")
    cards = sorted({(x['store'], x['card'], x['card_pct']) for x in out})
    print("\nw/card = after card rewards: " + "; ".join(f"{s} {p:g}% ({c})" for s, c, p in cards), file=sys.stderr)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("search"); s.add_argument("query"); s.add_argument("--stores", default=",".join(STORES))
    s.add_argument("--limit", type=int, default=20); s.add_argument("--store-id", action="append", default=[])
    s.add_argument("--out")
    s.add_argument("--in-store", action="store_true", help="Walmart: only items sold at the store")
    s.add_argument("--heb-brand", help='H-E-B brand filter: "own" (All H-E-B brands), "heb" (H-E-B only), '
                                       'or brand names, comma-separated (e.g. "Hill Country Fare")')
    i = sub.add_parser("item"); i.add_argument("url"); i.add_argument("--store"); i.add_argument("--store-id")
    tx = sub.add_parser("text"); tx.add_argument("url"); tx.add_argument("--grep")
    tx.add_argument("--max-chars", type=int, default=30000)
    st = sub.add_parser("stores"); st.add_argument("store", choices=STORES); st.add_argument("zip", nargs="?")
    r = sub.add_parser("rank"); r.add_argument("files", nargs="+"); r.add_argument("--unit"); r.add_argument("--want", type=float)
    r.add_argument("--keep", help="comma-separated product ids to rank (always kept)")
    r.add_argument("--match", help="regex on brand+title (case-insensitive): keep every row that matches")
    r.add_argument("--exclude", help="regex on brand+title: drop matching rows (dropped ones are listed on stderr)")
    r.add_argument("--units"); r.add_argument("--sort", default="auto",
                                                                         choices=["auto", "unit", "price", "total"])
    r.add_argument("--top", type=int, default=15); r.add_argument("--json", action="store_true")
    r.add_argument("--show-all", action="store_true")
    a = p.parse_args()
    prefs = load_prefs()
    {"search": cmd_search, "item": cmd_item, "text": cmd_text, "stores": cmd_stores, "rank": cmd_rank}[a.cmd](a, prefs)


if __name__ == "__main__":
    main()
