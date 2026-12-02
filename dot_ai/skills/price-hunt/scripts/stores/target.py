"""Target adapter for price-hunt (redsky JSON API, plain HTTP via curl_cffi; no browser).

DEPS = ["curl_cffi"]

Usage:
    uv run --with curl_cffi python3 stores/target.py search "large eggs" [--store ID] [--limit 24]
    uv run --with curl_cffi python3 stores/target.py item <tcin-or-url> [--store ID]
    uv run --with curl_cffi python3 stores/target.py stores ZIP

See ../notes/target.md for endpoints, params and failure modes.
"""
from __future__ import annotations

import html
import json
from pathlib import Path
import os
import re
import sys
import time
import uuid
from datetime import datetime, timezone
from urllib.parse import quote_plus

from curl_cffi import requests

_PREFS_FILE = Path.home() / ".config/price-hunt/prefs.json"  # private: home stores and ZIP live here, not in code
_PREFS = json.loads(_PREFS_FILE.read_text()) if _PREFS_FILE.exists() else {}
HOME_ZIP = str(_PREFS.get("zip") or "")
HOME_STORE_ID = (_PREFS.get("stores", {}).get("target") or {}).get("store_id")


HOME_STATE = str(_PREFS.get("state") or "")
FALLBACK_KEY = "9f36aeafbe60771e321a7cc95a78140772ab3e96"
REDSKY = "https://redsky.target.com/redsky_aggregations/v1/web/"
CACHE_DIR = os.path.expanduser("~/.cache/price-hunt")
KEY_CACHE = os.path.join(CACHE_DIR, "target_key.json")
KEY_TTL = 7 * 86400
AVAILABLE = {"IN_STOCK", "LIMITED_STOCK"}

_session = None
_visitor_id = uuid.uuid4().hex.upper()


def _s():
    """One shared session: the first redsky request on a new connection costs ~3 s, later ones ~0.2 s,
    so the follow-up lookups run sequentially on the warm connection (faster than parallel threads)."""
    global _session
    if _session is None:
        _session = requests.Session(impersonate="chrome", timeout=20)
    return _session


# ---------------------------------------------------------------- API key

def _key_from_homepage() -> str | None:
    try:
        r = _s().get("https://www.target.com/", headers={"Accept": "text/html"})
        keys = re.findall(r'apiKey\\?"\s*:\s*\\?"([0-9a-f]{40})', r.text)
        if keys:
            return max(set(keys), key=keys.count)
    except Exception:
        pass
    return None


def _get_key(refresh: bool = False) -> str:
    if not refresh:
        try:
            with open(KEY_CACHE) as f:
                c = json.load(f)
            if time.time() - c["t"] < KEY_TTL:
                return c["key"]
        except Exception:
            pass
        return FALLBACK_KEY  # no fresh cached key: use the known key; refresh only if the API rejects it
    key = _key_from_homepage() or FALLBACK_KEY
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        with open(KEY_CACHE, "w") as f:
            json.dump({"key": key, "t": time.time()}, f)
    except Exception:
        pass
    return key


def _api(endpoint: str, params: dict, referer: str = "https://www.target.com/") -> dict:
    """GET a redsky aggregation. On auth-type failure, re-scrape the key from the homepage once."""
    headers = {"Accept": "application/json", "Origin": "https://www.target.com", "Referer": referer}
    last = None
    for attempt in range(2):
        p = {"key": _get_key(refresh=attempt == 1), "channel": "WEB", "visitor_id": _visitor_id, **params}
        r = _s().get(REDSKY + endpoint, params=p, headers=headers)
        try:
            data = r.json()
        except Exception:
            data = None
        if r.status_code == 200 and isinstance(data, dict) and data.get("data"):
            return data["data"]
        last = f"HTTP {r.status_code}: {r.text[:200]!r}"
        key_err = isinstance(data, dict) and "key" in json.dumps(data.get("errors") or data.get("message") or "").lower()
        if r.status_code not in (401, 403) and not key_err:
            break
    raise RuntimeError(f"target {endpoint} failed: {last}")


# ---------------------------------------------------------------- parsing helpers

_UNIT_MAP = {
    "fluid ounce": "fl oz", "fl oz": "fl oz", "ounce": "oz", "oz": "oz", "pound": "lb", "lb": "lb",
    "count": "ct", "each": "each", "gram": "g", "kilogram": "kg", "milliliter": "ml", "liter": "l",
    "gallon": "gal", "quart": "qt", "pint": "pt", "load": "load", "square foot": "sq ft", "foot": "ft",
    "yard": "yd", "sheet": "sheet", "roll": "roll",
}


def _norm_unit(suffix: str | None) -> str | None:
    if not suffix:
        return None
    s = suffix.strip().lstrip("/").strip().lower()
    m = re.match(r"(\d+(?:\.\d+)?)\s+(.*)", s)  # "/100 count" -> "100 ct"
    mult, s = (m.group(1) + " ", m.group(2)) if m else ("", s)
    s2 = s[:-1] if s.endswith("s") and s[:-1] in _UNIT_MAP else s
    return mult + _UNIT_MAP.get(s2, s)


def _money(s) -> float | None:
    if s is None:
        return None
    if isinstance(s, (int, float)):
        return float(s)
    m = re.search(r"\$?\s*([\d,]+(?:\.\d+)?)", str(s))
    return float(m.group(1).replace(",", "")) if m else None


_SIZE_RE = re.compile(
    r"\d+(?:\.\d+)?\s*(?:fl\.?\s?oz|oz|ounces?|lbs?|pounds?|ct|count|dz|doz|pk|pack|g|kg|mg|ml|l|liters?|gal|qt|"
    r"sheets?|rolls?|loads?|servings?)\b",
    re.I,
)


_MULTI_RE = re.compile(r"\d+\s*(?:pk|pack|ct)?\s*x\s*\d+(?:\.\d+)?\s*(?:fl\.?\s?oz|oz|lbs?|g|ml|l|ct)\b", re.I)


def _size_text(title: str) -> str | None:
    """Size tokens from the title's last segment that has any, e.g. '32 fl oz', '1dz/12ct', '5lb', '2 x 32 oz'."""
    parts = [p.strip() for p in re.split(r"\s+-\s*|\s*-\s+|,", title)]
    for part in reversed(parts[1:] if len(parts) > 1 else parts):
        part = part.split(":", 1)[0]  # "16 fl oz: Paraben-Free, ..." -> "16 fl oz"
        m = _MULTI_RE.findall(part) or _SIZE_RE.findall(part)
        m = [x for x in m if not re.search(r"\bg\b", x) or "protein" not in part.lower()]  # "25g Protein"
        if m:
            return "/".join(re.sub(r"\s+", " ", x).strip() for x in m)
    return None


def _bullet(item: dict, name: str) -> str | None:
    for b in (item.get("product_description") or {}).get("bullet_descriptions") or []:
        t = re.sub(r"<[^>]+>", "", b)
        if t.lower().startswith(name.lower() + ":"):
            return t.split(":", 1)[1].strip()
    return None


def _pack_count(item: dict, title: str, unit: str | None = None) -> int | None:
    """Number of retail units in a multipack. Count-based items (75ct wipes, 12ct eggs) are not packs."""
    m = re.search(r"\b(\d+)\s*-?\s*(?:pk|pack|packs)\b", title, re.I) or re.search(r"\b(\d+)\s*x\s*\d", title, re.I)
    if m:
        return int(m.group(1))
    v = _bullet(item, "Package Quantity")
    if v and v.isdigit():
        n = int(v)
        if n > 1 and (unit or "").endswith("ct"):  # "Package Quantity: 12" on a dozen eggs = 12 eggs, 1 pack
            return 1
        size = _size_text(title) or ""
        if re.search(rf"\b{n}\s*(?:ct|count|sheets?|rolls?)\b|\bdz\b|\bdozen\b", size + " " + title, re.I):
            return 1
        return n
    return None


def _promos(promotions: list | None) -> list[str]:
    out = []
    for p in promotions or []:
        msg = html.unescape(p.get("plp_message") or p.get("pdp_message") or p.get("legal_disclaimer_text") or "").strip()
        if not msg:
            continue
        if p.get("circle_offer"):
            out.append(f"Circle offer (needs Target Circle, not applied): {msg}")
        else:
            out.append(f"Promo: {msg}")
    return out


def _fulfillment(f: dict | None, store_id: str) -> tuple[list[str], bool | None, dict]:
    if not f:
        return [], None, {}
    fl, detail = [], {}
    so = next((o for o in f.get("store_options") or [] if str(o.get("location_id")) == str(store_id)), None)
    if so is None and f.get("store_options"):
        so = f["store_options"][0]
    in_store = None
    if so:
        ins = (so.get("in_store_only") or {}).get("availability_status")
        pick = (so.get("order_pickup") or {}).get("availability_status")
        detail.update(in_store=ins, pickup=pick, store_qty=so.get("location_available_to_promise_quantity"))
        if ins in AVAILABLE:
            fl.append("in-store")
        if pick in AVAILABLE:
            fl.append("pickup")
        if ins is not None:
            in_store = ins in AVAILABLE
    sd = (f.get("scheduled_delivery") or {}).get("availability_status")
    if sd in AVAILABLE:
        fl.append("delivery")
    sh = (f.get("shipping_options") or {}).get("availability_status")
    if sh in AVAILABLE:
        fl.append("shipping")
    detail.update(delivery=sd, shipping=sh)
    in_stock = in_store if in_store is not None else (bool(fl) if (sd or sh) else None)
    return fl, in_stock, detail


def _circle_notes(offers: list | None) -> list[str]:
    out = []
    for o in offers or []:
        v = o.get("value") or (o.get("message") or {}).get("subtitle")
        if not v:
            continue
        where = "in store + online" if o.get("in_store") and o.get("online") else ("in store only" if o.get("in_store") else "online only")
        exp = f", until {o['expiration_date']}" if o.get("expiration_date") else ""
        out.append(f"Target Circle coupon {html.unescape(v)} ({html.unescape(o.get('title') or '')}; {where}{exp}; "
                   f"needs free Circle account + clip, not applied to price)")
    return out


def _row(prod: dict, store_id: str, method: str, fulfill: dict | None = None, sponsored: bool = False,
         circle: list | None = None) -> dict:
    item = prod.get("item") or {}
    tcin = str(prod.get("tcin"))
    title = html.unescape((item.get("product_description") or {}).get("title") or "")
    price = prod.get("price") or {}
    cur = price.get("current_retail")
    if cur is None:  # ranges like "$5.29 - $8.99" on variation parents
        cur = price.get("current_retail_min")
    reg = price.get("reg_retail")
    was = _money(price.get("formatted_comparison_price")) if price.get("formatted_comparison_price") else None
    if was is None and reg is not None and cur is not None and reg > cur:
        was = float(reg)
    notes = []
    ptype = price.get("formatted_current_price_type")
    if ptype and ptype != "reg":
        notes.append(ptype.capitalize())
    if price.get("display_was_now") and was:
        notes.append(f"was {price.get('formatted_comparison_price')}")
    if price.get("save_dollar"):
        notes.append(f"save ${price['save_dollar']:.2f}")
    if price.get("price_handle"):
        notes.append(price["price_handle"])
    loc = str(price.get("location_id")) if price.get("location_id") is not None else None
    if loc and loc != str(store_id):
        notes.append(f"online price (location {loc}), not store {store_id}")
    notes += _promos(prod.get("promotions"))
    notes += _circle_notes(circle if circle is not None else (prod.get("circle_offers") or {}).get("circle_offer_details"))
    fl, in_stock, _ = _fulfillment(fulfill, store_id)
    brand = (item.get("primary_brand") or {}).get("name")
    return {
        "store": "target",
        "store_id": loc or str(store_id),
        "title": title,
        "brand": html.unescape(brand) if brand else None,
        "url": (item.get("enrichment") or {}).get("buy_url") or f"https://www.target.com/p/-/A-{tcin}",
        "product_id": tcin,
        "price": float(cur) if cur is not None else None,
        "was_price": was,
        "unit_price": _money(price.get("formatted_unit_price")),
        "unit_price_unit": _norm_unit(price.get("formatted_unit_price_suffix")),
        "size_text": _size_text(title),
        "pack_count": _pack_count(item, title, _norm_unit(price.get("formatted_unit_price_suffix"))),
        "in_stock": in_stock,
        "fulfillment": fl,
        "sponsored": bool(sponsored),
        "seller": "Target" if not (item.get("fulfillment") or {}).get("is_marketplace") else None,
        "deal_notes": "; ".join(notes) or None,
        "method": method,
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def _fulfillment_map(tcins: list[str], store_id: str, page: str) -> dict[str, dict]:
    out = {}
    for i in range(0, len(tcins), 28):
        chunk = tcins[i:i + 28]
        d = _api("product_summary_with_fulfillment_v1", {
            "tcins": ",".join(chunk), "store_id": store_id, "zip": HOME_ZIP, "state": HOME_STATE,
            "scheduled_delivery_store_id": store_id, "required_store_id": store_id,
            "has_required_store_id": "true", "skip_price_promo": "true", "page": page,
        })
        for p in d.get("product_summaries") or []:
            out[str(p.get("tcin"))] = p.get("fulfillment") or {}
            mp = (p.get("item") or {}).get("fulfillment") or {}
            if mp.get("is_marketplace"):
                out[str(p.get("tcin"))]["_marketplace"] = True
    return out


def _circle_map(tcins: list[str], store_id: str, page: str) -> dict[str, list]:
    """Target Circle coupons per TCIN (the site's own batch endpoint; read-only despite the name)."""
    out = {}
    for i in range(0, len(tcins), 28):
        d = _api("bulk_add_to_cart_circle_offers_v1", {"tcins": ",".join(tcins[i:i + 28]), "store_id": store_id, "page": page})
        for p in d.get("product_summaries") or []:
            out[str(p.get("tcin"))] = (p.get("circle_offers") or {}).get("circle_offer_details") or []
    return out


def _safe(fn, *a):
    try:
        return fn(*a)
    except Exception as e:  # prices are still useful without stock / coupon info
        print(f"warning: {fn.__name__} failed: {e}", file=sys.stderr)
        return {}


# ---------------------------------------------------------------- public interface

def search(query: str, store_id: str | None = None, limit: int = 24) -> list[dict]:
    store_id = str(store_id or HOME_STORE_ID)
    page = "/s/" + query
    d = _api("plp_search_v2", {
        "count": min(max(limit, 1), 28), "offset": 0, "default_purchasability_filter": "true",
        "include_sponsored": "true", "keyword": query, "new_search": "true", "page": page,
        "platform": "desktop", "pricing_store_id": store_id, "scheduled_delivery_store_id": store_id,
        "store_ids": store_id, "zip": HOME_ZIP, "useragent": "Mozilla/5.0",
    }, referer="https://www.target.com/s?searchTerm=" + quote_plus(query))
    prods = (d.get("search") or {}).get("products") or []
    sc = ((d.get("search") or {}).get("search_response") or {}).get("spellcheck")
    if sc:  # gibberish/misspelled queries still return ~200 loosely related products
        print(f"warning: Target spellcheck on {query!r}: {json.dumps(sc)}; results may be unrelated", file=sys.stderr)
    # Sponsored placements repeat organic items; keep first position, sponsored only if never organic.
    seen: dict[str, dict] = {}
    order: list[str] = []
    organic: set[str] = set()
    for p in prods:
        t = str(p.get("tcin"))
        if not p.get("is_sponsored_sku"):
            organic.add(t)
        if t not in seen:
            seen[t] = p
            order.append(t)
    order = order[:limit]
    ful = _safe(_fulfillment_map, order, store_id, page)
    circ = _safe(_circle_map, order, store_id, page)
    rows = []
    for t in order:
        r = _row(seen[t], store_id, "api", ful.get(t), sponsored=t not in organic, circle=circ.get(t))
        if ful.get(t, {}).get("_marketplace"):
            r["seller"] = None
            r["deal_notes"] = "; ".join(filter(None, [r["deal_notes"], "Target Plus marketplace seller"]))
        rows.append(r)
    return rows


def _tcin(url_or_id: str) -> str:
    s = str(url_or_id).strip()
    m = re.search(r"A-(\d+)", s) or re.search(r"preselect=(\d+)", s) or re.fullmatch(r"(\d+)", s)
    if not m:
        raise ValueError(f"cannot find a TCIN in {url_or_id!r}")
    if "preselect=" in s:
        return re.search(r"preselect=(\d+)", s).group(1)
    return m.group(1)


def item(url_or_id: str, store_id: str | None = None) -> dict:
    store_id = str(store_id or HOME_STORE_ID)
    tcin = _tcin(url_or_id)
    d = _api("pdp_client_v1", {
        "tcin": tcin, "store_id": store_id, "pricing_store_id": store_id, "has_pricing_store_id": "true",
        "zip": HOME_ZIP, "state": HOME_STATE, "has_financing_options": "false", "page": f"/p/A-{tcin}",
    }, referer=f"https://www.target.com/p/-/A-{tcin}")
    prod = d.get("product") or {}
    if not prod:
        raise RuntimeError(f"target: no product for TCIN {tcin}")
    # A child TCIN comes back wrapped in its parent; use the matching child's price and item data.
    children = prod.get("children") or []
    is_parent = bool(children) and str(prod.get("tcin")) == tcin
    for c in children:
        if str(c.get("tcin")) == tcin:
            prod = {**c, "item": {**(prod.get("item") or {}), **(c.get("item") or {})}}
    page = f"/p/A-{tcin}"
    ful = _safe(_fulfillment_map, [tcin], store_id, page).get(tcin)
    pco = (_safe(_api, "pdp_circle_offers_v1", {"tcin": tcin, "store_id": store_id, "page": page}) or {}).get("product") or {}
    if str(pco.get("tcin")) != tcin:  # also wrapped in the parent for child TCINs
        pco = next((c for c in pco.get("children") or [] if str(c.get("tcin")) == tcin), {})
    circ = (pco.get("circle_offers") or {}).get("circle_offer_details")
    r = _row(prod, store_id, "api", ful, circle=circ)
    if is_parent:
        opts = ", ".join(f"{c['tcin']}=${(c.get('price') or {}).get('current_retail')}" for c in children)
        r["deal_notes"] = "; ".join(filter(None, [r["deal_notes"],
            f"variation parent: price is the lowest of {(prod.get('price') or {}).get('formatted_current_price')}; "
            f"children (TCIN=price): {opts}"]))
    if ful and ful.get("_marketplace"):
        r["seller"] = None
        r["deal_notes"] = "; ".join(filter(None, [r["deal_notes"], "Target Plus marketplace seller"]))
    _, _, detail = _fulfillment(ful, store_id)
    r["availability_detail"] = detail or None
    return r


def stores_near(zip_code: str = HOME_ZIP, limit: int = 10) -> list[dict]:
    d = _api("nearby_stores_v1", {"limit": limit, "within": 100, "place": zip_code, "page": "/store-locator"})
    out = []
    for s in (d.get("nearby_stores") or {}).get("stores") or []:
        a = s.get("mailing_address") or {}
        out.append({
            "store_id": str(s.get("store_id")),
            "name": "Target " + (s.get("location_name") or ""),
            "address": f"{a.get('address_line1', '')}, {a.get('city', '')}, {a.get('region', '')} {a.get('postal_code', '')}".strip(", "),
            "distance_mi": s.get("distance"),
            "status": s.get("status"),
        })
    return out


# ---------------------------------------------------------------- CLI

def _main(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="target.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("search"); a.add_argument("query"); a.add_argument("--store"); a.add_argument("--limit", type=int, default=24)
    b = sub.add_parser("item"); b.add_argument("url_or_id"); b.add_argument("--store")
    c = sub.add_parser("stores"); c.add_argument("zip", nargs="?", default=HOME_ZIP); c.add_argument("--limit", type=int, default=10)
    args = ap.parse_args(argv)
    t = time.time()
    try:
        if args.cmd == "search":
            res = search(args.query, args.store, args.limit)
        elif args.cmd == "item":
            res = item(args.url_or_id, args.store)
        else:
            res = stores_near(args.zip, args.limit)
    except Exception as e:
        print(json.dumps({"store": "target", "error": str(e)}))
        print(f"# {time.time() - t:.1f}s", file=sys.stderr)
        return 1
    print(json.dumps(res, indent=2, ensure_ascii=False))
    print(f"# {time.time() - t:.1f}s", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
