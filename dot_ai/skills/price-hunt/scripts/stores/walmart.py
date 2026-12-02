"""Walmart adapter for price-hunt.

DEPS = ["curl_cffi"]

Reads Walmart's own embedded JSON (__NEXT_DATA__) from search and item pages with a plain
curl_cffi request that impersonates Chrome, plus one GraphQL read query for the store finder.
Read only: no cart, no login, no store-selection writes.

Store pricing: Walmart picks the store for a guest server-side (from the client IP; a guest's store
choice is saved through a cart mutation, which this adapter must not call). Cookies such as
assortmentStoreId / locDataV3 / locGuestData / xptc and URL params (stores=, storeId=) are ignored by
the server, so `store_id` can only be checked, not forced. Every row's `store_id` is the store Walmart
actually priced against (read from the response); a warning goes to stderr when it differs from the
requested one. See notes/walmart.md.

CLI:
  uv run --with curl_cffi python3 stores/walmart.py search "large eggs" [--store ID] [--in-store] [--limit 24]
  uv run --with curl_cffi python3 stores/walmart.py item https://www.walmart.com/ip/12443823 [--store ID]
  uv run --with curl_cffi python3 stores/walmart.py stores ZIP
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
from datetime import datetime, timezone

from curl_cffi import requests

_PREFS_FILE = Path.home() / ".config/price-hunt/prefs.json"  # private: home stores and ZIP live here, not in code
_PREFS = json.loads(_PREFS_FILE.read_text()) if _PREFS_FILE.exists() else {}
HOME_ZIP = str(_PREFS.get("zip") or "")
HOME_STORE_ID = (_PREFS.get("stores", {}).get("walmart") or {}).get("store_id")


STORE = "walmart"
BASE = "https://www.walmart.com"
NEXT_RE = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)
STORE_FINDER_HASH = "d99972cb2bebae830d3024353653c48d935f157bb846c0980e7ab0ab4b744e98"

_session: requests.Session | None = None


def _warn(msg: str) -> None:
    print(f"[walmart] {msg}", file=sys.stderr)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sess(fresh: bool = False) -> requests.Session:
    global _session
    if _session is None or fresh:
        _session = requests.Session(impersonate="chrome")
    return _session


def _is_blocked(status: int, text: str) -> bool:
    if status in (403, 412, 429) or status >= 500:
        return True
    head = text[:5000]
    return ("Robot or human" in head or "px-captcha" in head or "/blocked?" in head
            or "vpwaitingroom" in head)


def _fetch_next(url: str) -> tuple[dict, str]:
    """GET a Walmart page and return (__NEXT_DATA__ dict, method). Retries once, then webread."""
    for attempt in range(2):
        try:
            r = _sess(fresh=attempt > 0).get(url, timeout=25)
            text = r.text
            if not _is_blocked(r.status_code, text):
                m = NEXT_RE.search(text)
                if m:
                    return json.loads(m.group(1)), "http"
            _warn(f"blocked or no __NEXT_DATA__ (HTTP {r.status_code}) on attempt {attempt + 1}")
        except Exception as e:  # network error
            _warn(f"request error: {e}")
        time.sleep(2)
    wr = shutil.which("webread") or str(Path.home() / "bin/webread")
    try:
        p = subprocess.run([wr, url, "--raw", "--no-archive"], capture_output=True, text=True, timeout=90)
        m = NEXT_RE.search(p.stdout)
        if p.returncode == 0 and m:
            return json.loads(m.group(1)), "camoufox"
    except Exception as e:
        _warn(f"webread fallback failed: {e}")
    raise RuntimeError(f"Walmart blocked or changed layout: {url}")


# ---------- parsing helpers ----------

def _f(x) -> float | None:
    if x in (None, ""):
        return None
    try:
        return float(str(x).replace("$", "").replace(",", "").strip())
    except ValueError:
        return None


UNIT_ALIASES = {
    "fl oz": "fl oz", "floz": "fl oz", "fl. oz": "fl oz", "oz": "oz", "lb": "lb", "lbs": "lb",
    "ea": "each", "each": "each", "ct": "ct", "count": "ct", "g": "g", "kg": "kg", "ml": "ml",
    "l": "l", "gal": "gal", "qt": "qt", "pt": "pt", "load": "load", "loads": "load", "sq ft": "sq ft",
    "ft": "ft", "yd": "yd", "in": "in", "roll": "roll", "sheet": "sheet", "pack": "pack", "pk": "pack",
    "pair": "pair", "dozen": "dozen", "doz": "dozen", "serving": "serving",
}


def parse_unit_price(s: str | None) -> tuple[float | None, str | None]:
    """'9.3 ¢/fl oz' -> (0.093, 'fl oz'); '$1.11/oz' -> (1.11, 'oz'); '21.8 ¢/ea' -> (0.218, 'each')."""
    if not s:
        return None, None
    m = re.match(r"\s*(\$)?\s*([\d.,]+)\s*(¢)?\s*/\s*(.+?)\s*$", s)
    if not m:
        return None, None
    val = float(m.group(2).replace(",", ""))
    if m.group(3):
        val = round(val / 100, 5)
    unit = m.group(4).strip().lower().rstrip(".")
    return val, UNIT_ALIASES.get(unit, unit)


SIZE_UNITS = r"(fl\.?\s?oz|fluid\s+ounces?|oz|ounces?|lbs?|pounds?|g|grams?|kg|ml|l|liters?|litres?|gal(?:lons?)?|qt|quarts?|pt|pints?)"
_UNIT_NORM = [
    (r"^fl|^fluid", "fl oz"), (r"^oz|^ounce", "oz"), (r"^lb|^pound", "lb"), (r"^kg", "kg"),
    (r"^g", "g"), (r"^ml", "ml"), (r"^l", "l"), (r"^gal", "gal"), (r"^qt|^quart", "qt"), (r"^pt|^pint", "pt"),
]


def _norm_unit(u: str) -> str:
    u = u.lower().replace(".", "").strip()
    for pat, out in _UNIT_NORM:
        if re.match(pat, u):
            return out
    return u


_NUTRIENT_AFTER = re.compile(r"\s*(?:of\s+)?(?:protein|sugars?|fiber|carbs?|fat|caffeine|collagen|creatine|bcaa|net carbs)\b")
# conversion to a base unit per family: weight -> oz, volume -> fl oz
_TO_BASE = {"oz": ("w", 1.0), "lb": ("w", 16.0), "g": ("w", 0.035274), "kg": ("w", 35.274),
            "fl oz": ("v", 1.0), "ml": ("v", 0.033814), "l": ("v", 33.814), "gal": ("v", 128.0),
            "qt": ("v", 32.0), "pt": ("v", 16.0)}


def parse_size(title: str) -> dict:
    """Pull size, pack count and item count out of a title.

    Returns {size_text, pack_count, size_qty, size_unit, count, servings}. pack_count = separate
    containers ("2 pack", "pack of 3", "2 x 32 oz"); count = items ("12 Count" eggs, "60 ct");
    servings kept apart (used only when nothing else is known). Ignores nutrient amounts ("24g Protein").
    """
    low = title.replace("\u00a0", " ").lower()
    pack = None
    for pat in (r"\b(\d+)\s*[- ]?(?:pack|pk)\b", r"\bpack of\s*(\d+)\b",
                r"\b(\d+)\s*(?:bottles|cans|jugs|tubs|boxes|cartons|canisters)\b",
                r"\b(\d+)\s*[x\u00d7]\s*[\d.]+\s*" + SIZE_UNITS):
        m = re.search(pat, low)
        if m and int(m.group(1)) > 0:
            pack = int(m.group(1))
            break
    sizes = []
    for m in re.finditer(r"(?<![\d.])(\d+(?:\.\d+)?)\s*[- ]?" + SIZE_UNITS + r"(?![a-z])", low):
        if _NUTRIENT_AFTER.match(low, m.end()):
            continue
        sizes.append((float(m.group(1)), _norm_unit(m.group(2))))
    qty = unit = None
    if sizes:
        # prefer the largest container size (titles sometimes list "per serving" amounts first)
        qty, unit = max(sizes, key=lambda x: x[0] * _TO_BASE.get(x[1], ("", 1.0))[1])
    count = None
    m = re.search(r"\b(\d+)\s*[- ]?(?:count|ct|eggs|pods|tablets|capsules|caplets|softgels|wipes|bags|rolls|sheets|loads|bars|packets|k-cups)\b", low)
    if m:
        count = int(m.group(1))
    else:
        m = re.search(r"\b(\d+)?\s*dozen\b", low)
        if m:
            count = 12 * int(m.group(1) or 1)
    m = re.search(r"\b(\d+)\s*servings?\b", low)
    servings = int(m.group(1)) if m else None
    parts = []
    if pack and pack > 1:
        parts.append(f"{pack} x")
    if qty is not None:
        parts.append(f"{qty:g} {unit}")
    if count is not None:
        parts.append(f"{count} ct")
    if servings and qty is None and count is None:
        parts.append(f"{servings} servings")
    return {"size_text": " ".join(parts) or None, "pack_count": pack, "size_qty": qty,
            "size_unit": unit, "count": count, "servings": servings}


def calc_unit_price(price: float | None, sz: dict, prefer: str | None = None) -> tuple[float | None, str | None]:
    """Our own unit price from the title (price / total quantity).

    Uses the same unit family as the store's unit price when it can (store says per oz, title says 2 lb
    -> per oz). With no store unit: per ct if the title has a count, else per oz / fl oz, else per serving.
    """
    if price is None:
        return None, None
    n = sz.get("pack_count") or 1
    qty, unit = sz.get("size_qty"), sz.get("size_unit")
    if prefer in ("ct", "each") and sz.get("count"):
        return round(price / (sz["count"] * n), 4), "ct"
    if qty and unit in _TO_BASE:
        fam, k = _TO_BASE[unit]
        target = prefer if prefer in _TO_BASE and _TO_BASE[prefer][0] == fam else None
        if target is None and sz.get("count") and prefer not in _TO_BASE:
            return round(price / (sz["count"] * n), 4), "ct"
        target = target or ("oz" if fam == "w" else "fl oz")
        total = qty * k / _TO_BASE[target][1] * n
        return round(price / total, 4), target
    if sz.get("count"):
        return round(price / (sz["count"] * n), 4), "ct"
    if sz.get("servings"):
        return round(price / (sz["servings"] * n), 4), "serving"
    return None, None


def _price_lines(pi: dict) -> dict:
    out = {}
    for line in ((pi or {}).get("priceDetails") or {}).get("priceLines") or []:
        for v in line.get("values") or []:
            out[(line.get("lineType"), v.get("key"))] = v.get("value")
    return out


def _flags(item: dict) -> list[str]:
    b = item.get("badges") or {}
    out = []
    for f in (b.get("flags") or []) + (b.get("tags") or []):
        key = (f.get("key") or "").upper()
        if key.startswith("SOCIAL_PROOF") or key in ("BESTSELLER", "CUSTOMER_PICK", "POPULAR_PICK"):
            continue
        if f.get("text"):
            out.append(f["text"])
    return out


def _fulfillment(summary: list | None) -> tuple[list[str], str | None]:
    kinds, store = [], None
    for f in summary or []:
        kind, sid = f.get("fulfillment"), str(f.get("storeId") or "")
        if kind == "PICKUP":
            kinds.append("pickup")
            store = store or sid
        elif kind == "DELIVERY" and sid not in ("", "0"):
            kinds.append("delivery")
            store = store or sid
        elif kind in ("DELIVERY", "SHIPPING"):
            kinds.append("shipping")
    return sorted(set(kinds), key=["in-store", "pickup", "delivery", "shipping"].index), store


def _canon(url_path: str | None, us_item_id: str) -> str:
    if url_path:
        return BASE + url_path.split("?")[0]
    return f"{BASE}/ip/{us_item_id}"


def _row_from_search_item(i: dict, served_store: str | None, in_store_filter: bool, method: str) -> dict:
    pl = _price_lines(i.get("priceInfo"))
    price = _f(pl.get(("CURRENT_PRICE", "PRICE")) or pl.get(("DISCOUNTED_PRICE", "PRICE")))
    if price is None:
        price = _f((i.get("priceInfo") or {}).get("linePrice")) or _f((i.get("priceInfo") or {}).get("itemPrice"))
    was = _f(pl.get(("COMPARISON", "WAS_PRICE")))
    up_s = pl.get(("UNIT_PRICE", "UNIT_PRICE")) or (i.get("priceInfo") or {}).get("unitPrice")
    up, upu = parse_unit_price(up_s)
    sz = parse_size(i.get("name") or "")
    kinds, fstore = _fulfillment(i.get("fulfillmentSummary"))
    aisle = i.get("productLocationDisplayValue") or None
    sponsored = bool((i.get("sponsoredProduct") or {}).get("spQs"))
    # In-store = has an aisle at the served store, or came back as an organic hit under the In-store
    # facet (ads are injected regardless of the facet, so they need the aisle).
    if aisle or (in_store_filter and not sponsored):
        kinds = ["in-store"] + kinds
    notes = _flags(i)
    if (i.get("priceInfo") or {}).get("subscriptionPrice"):
        notes.append(f"Subscribe price {i['priceInfo']['subscriptionPrice']} (not used)")
    if pl.get(("OPTIONS_RANGE", "LOW_PRICE")):
        notes.append(f"options {pl.get(('OPTIONS_RANGE', 'LOW_PRICE'))}-{pl.get(('OPTIONS_RANGE', 'HIGH_PRICE'))}")
    if aisle:
        notes.append(f"aisle {aisle}")
    cup, cuu = calc_unit_price(price, sz, upu)
    seller = i.get("sellerName") or None
    return {
        "store": STORE,
        "store_id": fstore or served_store,
        "title": i.get("name"),
        "brand": i.get("brand") or None,
        "url": _canon(i.get("canonicalUrl"), i.get("usItemId")),
        "product_id": str(i.get("usItemId")),
        "price": price,
        "was_price": was,
        "unit_price": up,
        "unit_price_unit": upu,
        "size_text": sz["size_text"],
        "pack_count": sz["pack_count"],
        "in_stock": {"IN_STOCK": True, "OUT_OF_STOCK": False}.get(i.get("availabilityStatus")),
        "fulfillment": kinds,
        "sponsored": sponsored,
        "seller": seller,
        "deal_notes": "; ".join(notes) or None,
        "method": method,
        "fetched_at": _now(),
        # extras (not in the shared spec): our own unit price computed from the title
        "calc_unit_price": cup,
        "calc_unit": cuu,
        "marketplace": bool(seller and seller != "Walmart.com"),
    }


def _check_store(requested: str | None, served: str | None) -> None:
    if requested and served and str(requested) != str(served):
        _warn(f"requested store {requested} but Walmart priced against store {served} "
              "(guest store is chosen server-side from the IP; cannot be forced read-only)")


# ---------- public interface ----------

def search(query: str, store_id: str | None = None, limit: int = 24, in_store: bool = False) -> list[dict]:
    """One search page (~40 results). in_store=True applies Walmart's 'In-store' facet."""
    params = {"q": query}
    if in_store:
        params["facet"] = "fulfillment_method_in_store:In-store"
    url = f"{BASE}/search?" + urllib.parse.urlencode(params)
    data, method = _fetch_next(url)
    sr = (((data.get("props") or {}).get("pageProps") or {}).get("initialData") or {}).get("searchResult") or {}
    dbg = (sr.get("debug") or {}).get("sisUrl") or ""
    m = re.search(r"[?&]stores=(\d+)", dbg)
    served = m.group(1) if m else None
    rows, seen = [], set()
    stacks = sr.get("itemStacks") or []
    # Only the main "Results for ..." grids. With the In-store facet, Walmart appends "Other options to
    # consider" (loose matches) and "Available for shipping" stacks, which are not real in-store hits.
    grid = [s for s in stacks if s.get("titleKey") == "resultsFor"] or \
        [s for s in stacks if s.get("layoutEnum") == "GRID"] or stacks
    for st in grid:
        for i in st.get("items") or []:
            if i.get("__typename") != "Product" or not i.get("usItemId") or i["usItemId"] in seen:
                continue
            seen.add(i["usItemId"])
            row = _row_from_search_item(i, served, in_store, method)
            if row["price"] is None or (in_store and "in-store" not in row["fulfillment"]):
                continue
            rows.append(row)
    served = served or next((r["store_id"] for r in rows if r["store_id"]), None)
    _check_store(store_id, served)
    return rows[:limit]


def _item_id(url_or_id: str) -> str:
    s = str(url_or_id).strip()
    if s.isdigit():
        return s
    m = re.search(r"/ip/(?:[^/?#]+/)?(\d+)", s)
    if not m:
        raise ValueError(f"not a Walmart item URL or id: {s}")
    return m.group(1)


def item(url_or_id: str, store_id: str | None = None) -> dict:
    iid = _item_id(url_or_id)
    data, method = _fetch_next(f"{BASE}/ip/{iid}")
    d = (((data.get("props") or {}).get("pageProps") or {}).get("initialData") or {}).get("data") or {}
    p = d.get("product")
    if not p:
        raise RuntimeError(f"no product data for item {iid}")
    pi = p.get("priceInfo") or {}
    price = _f((pi.get("currentPrice") or {}).get("price"))
    was = _f((pi.get("wasPrice") or {}).get("price"))
    up_s = (pi.get("unitPrice") or {}).get("priceString")
    up, upu = parse_unit_price(up_s)
    sz = parse_size(p.get("name") or "")
    loc = p.get("location") or {}
    served = ((loc.get("pickupLocation") or {}).get("storeId")) or next(iter(loc.get("storeIds") or []), None)
    kinds, fstore = _fulfillment(p.get("fulfillmentSummary"))
    served = served or fstore
    opts = {o.get("type"): o for o in p.get("fulfillmentOptions") or []}
    pickup = opts.get("PICKUP") or {}
    aisle = ", ".join(x.get("displayValue") for x in (p.get("productLocation") or []) if x.get("displayValue")) or None
    # In-store stock at the served store: Walmart exposes it through the pickup option for that
    # store (same inventory) and the aisle location. Online-only/marketplace items have neither.
    store_status = pickup.get("availabilityStatus")
    in_store_stock = None
    if store_status:
        in_store_stock = store_status in ("IN_STOCK", "LIMITED_STOCK")
    elif p.get("offerType") == "ONLINE_ONLY":
        in_store_stock = False
    if in_store_stock or aisle:
        kinds = ["in-store"] + [k for k in kinds if k != "in-store"]
    if opts.get("SHIPPING", {}).get("availabilityStatus") == "IN_STOCK" and "shipping" not in kinds:
        kinds.append("shipping")
    notes = []
    pdc = pi.get("priceDisplayCodes") or {}
    for k, label in (("rollback", "Rollback"), ("clearance", "Clearance"), ("reducedPrice", "Reduced price")):
        if pdc.get(k):
            notes.append(label)
    if pi.get("subscriptionPrice"):
        notes.append("Subscribe price exists (not used)")
    if aisle:
        notes.append(f"aisle {aisle}")
    if store_status:
        notes.append(f"store stock: {store_status}" + (" (low)" if pickup.get("isLowInStock") else ""))
    seller = p.get("sellerDisplayName") or p.get("sellerName") or None
    cup, cuu = calc_unit_price(price, sz, upu)
    _check_store(store_id, served)
    return {
        "store": STORE,
        "store_id": served,
        "title": p.get("name"),
        "brand": p.get("brand") or None,
        "url": _canon(p.get("canonicalUrl"), iid),
        "product_id": str(p.get("usItemId") or iid),
        "price": price,
        "was_price": was,
        "unit_price": up,
        "unit_price_unit": upu,
        "size_text": sz["size_text"],
        "pack_count": sz["pack_count"],
        "in_stock": in_store_stock if in_store_stock is not None else
                    {"IN_STOCK": True, "OUT_OF_STOCK": False}.get(p.get("availabilityStatus")),
        "fulfillment": kinds,
        "sponsored": False,
        "seller": seller,
        "deal_notes": "; ".join(notes) or None,
        "method": method,
        "fetched_at": _now(),
        "calc_unit_price": cup,
        "calc_unit": cuu,
        "marketplace": bool(seller and seller != "Walmart.com"),
        "store_name": pickup.get("locationText"),
        "online_status": p.get("availabilityStatus"),
    }


def stores_near(zip_code: str = HOME_ZIP, limit: int = 10, radius: int = 50) -> list[dict]:
    """Walmart's store-finder GraphQL read query (the /orchestra/hw/ gateway answers plain requests)."""
    s = _sess()
    v = {"input": {"postalCode": str(zip_code), "nodeTypes": ["STORE"],
                   "accessTypes": ["PICKUP_INSTORE", "PICKUP_CURBSIDE", "DELIVERY_ADDRESS", "DELIVERY_IN_HOME",
                                   "DELIVERY_SPECIAL_EVENT", "PICKUP_SPOKE", "PICKUP_BAKERY", "ACC"],
                   "radius": radius}}
    url = (f"{BASE}/orchestra/hw/graphql/storeFinderNearbyNodesQuery/{STORE_FINDER_HASH}?variables="
           + urllib.parse.quote(json.dumps(v, separators=(",", ":"))))
    h = {"x-apollo-operation-name": "storeFinderNearbyNodesQuery", "x-o-bu": "WALMART-US", "x-o-mart": "B2C",
         "x-o-platform": "rweb", "accept": "application/json", "content-type": "application/json",
         "referer": f"{BASE}/store-finder", "x-o-segment": "oaoh", "wm_mp": "true", "x-o-ccm": "server",
         # without x-o-gql-query the gateway answers 200 with nearByNodes: null
         "x-o-gql-query": "query storeFinderNearbyNodesQuery", "x-o-correlation-id": "pricehunt"}
    nodes = None
    for attempt in range(2):
        r = s.get(url, headers=h, timeout=20)
        if r.status_code == 200:
            try:
                nodes = ((r.json().get("data") or {}).get("nearByNodes") or {}).get("nodes")
            except ValueError:
                nodes = None
        if nodes:
            break
        if attempt == 0:  # get cookies from a normal page first, then retry
            s.get(f"{BASE}/store-finder", timeout=20)
    if not nodes:
        raise RuntimeError(f"store finder failed (HTTP {r.status_code})")
    out = []
    for n in nodes[:limit]:
        a = n.get("address") or {}
        out.append({
            "store_id": str(n.get("id")),
            "name": n.get("displayName") or n.get("name"),
            "address": ", ".join(x for x in [a.get("addressLineOne"), a.get("city"),
                                             f"{a.get('state', '')} {a.get('postalCode', '')}".strip()] if x),
            "distance_mi": _f(n.get("distance")),
        })
    return out


def _main(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="walmart.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("search"); a.add_argument("query"); a.add_argument("--store")
    a.add_argument("--limit", type=int, default=24); a.add_argument("--in-store", action="store_true")
    b = sub.add_parser("item"); b.add_argument("url"); b.add_argument("--store")
    c = sub.add_parser("stores"); c.add_argument("zip", nargs="?", default=HOME_ZIP); c.add_argument("--limit", type=int, default=10)
    args = ap.parse_args(argv)
    t = time.time()
    if args.cmd == "search":
        out = search(args.query, args.store, args.limit, in_store=args.in_store)
    elif args.cmd == "item":
        out = item(args.url, args.store)
    else:
        out = stores_near(args.zip, args.limit)
    print(json.dumps(out, indent=2, ensure_ascii=False))
    _warn(f"{args.cmd} took {time.time() - t:.1f}s")
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
