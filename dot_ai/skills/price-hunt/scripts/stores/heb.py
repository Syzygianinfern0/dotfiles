"""H-E-B adapter for price-hunt (see ../SPEC.md).

DEPS = ["curl_cffi>=0.15", "camoufox[geoip]>=0.4.11"]

heb.com is a Next.js site behind Imperva/Incapsula. Every page we need (search, product detail, store
locator) carries its data in the page's `__NEXT_DATA__` JSON, so no GraphQL calls are needed.

How a fetch works:
  1. warm: curl_cffi impersonating Firefox, with the Imperva cookies saved by an earlier browser session
     (~/.cache/price-hunt/heb-cookies.json; the `reese84` cookie lasts ~30 days). ~0.5 s per page.
  2. cold: headless Camoufox (anti-detect Firefox) loads the page once, passes the Imperva JavaScript check
     (~10 s including launch), saves the cookies, and later pages in the same run are fetched with curl_cffi,
     or with fetch() inside the browser page if curl_cffi is still refused.

The store is chosen by the `SHOPPING_STORE_ID` cookie (a store number, e.g. 123). Every product in the page
JSON carries `storeId`, which is checked against the requested store.

CLI:
  heb.py search "large eggs" ["more queries" ...] [--store ID [--store ID2 ...]] [--limit 24]
  heb.py item <url-or-product-id> [--store ID]
  heb.py stores [ZIP] [--limit 10]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import warnings
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote_plus

_PREFS_FILE = Path.home() / ".config/price-hunt/prefs.json"  # private: home stores and ZIP live here, not in code
_PREFS = json.loads(_PREFS_FILE.read_text()) if _PREFS_FILE.exists() else {}
HOME_ZIP = str(_PREFS.get("zip") or "")
HOME_STORE_ID = (_PREFS.get("stores", {}).get("heb") or {}).get("store_id")


BASE = "https://www.heb.com"
CACHE_DIR = Path.home() / ".cache" / "price-hunt"
COOKIE_FILE = CACHE_DIR / "heb-cookies.json"
STORE_COOKIE = "SHOPPING_STORE_ID"
ND_RE = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)
FULFILLMENT = {"IN_STORE": "in-store", "CURBSIDE_PICKUP": "pickup", "CURBSIDE_DELIVERY": "delivery",
               "SHIP_TO_HOME": "shipping"}
UNIT_ALIASES = {"oz": "oz", "fl oz": "fl oz", "floz": "fl oz", "lb": "lb", "lbs": "lb", "ct": "ct", "count": "ct",
                "each": "each", "ea": "each", "g": "g", "kg": "kg", "ml": "ml", "l": "l", "liter": "l",
                "gal": "gal", "qt": "qt", "pt": "pt", "sq ft": "sq ft", "ft": "ft", "load": "load", "sheet": "sheet"}


def log(msg: str) -> None:
    print(f"heb: {msg}", file=sys.stderr, flush=True)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Blocked(RuntimeError):
    pass


# ---------------------------------------------------------------- fetching

class Session:
    """One H-E-B session: reuses saved Imperva cookies, and starts Camoufox only when they don't work.

    Use as a context manager so the browser (if one was started) is closed."""

    def __init__(self) -> None:
        self.cookies: dict[str, str] = {}
        self.http = None
        self._cm = None      # Camoufox context manager
        self.browser = None
        self.page = None
        self.method = "http"
        self._load_cookies()

    # cookies ------------------------------------------------------
    def _load_cookies(self) -> None:
        try:
            saved = json.loads(COOKIE_FILE.read_text())
            now = time.time()
            self.cookies = {c["name"]: c["value"] for c in saved
                            if c.get("expires", -1) in (-1, 0) or c["expires"] > now}
        except Exception:
            self.cookies = {}

    def _save_cookies(self, cookies: list[dict]) -> None:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        keep = [c for c in cookies if "heb.com" in c.get("domain", "") and c["name"] != STORE_COOKIE]
        COOKIE_FILE.write_text(json.dumps(keep, indent=1))
        self.cookies = {c["name"]: c["value"] for c in keep}

    # fetch paths --------------------------------------------------
    def _http_get(self, url: str, store_id: str | None) -> str | None:
        if not self.cookies:
            return None
        from curl_cffi import requests

        if self.http is None:
            # Firefox TLS fingerprint: the cookies were issued to Camoufox (Firefox), and a Chrome fingerprint
            # with them is refused.
            self.http = requests.Session(impersonate="firefox")
        cookies = dict(self.cookies)
        if store_id:
            cookies[STORE_COOKIE] = str(store_id)
        try:
            r = self.http.get(url, cookies=cookies, timeout=25)
        except Exception as e:
            log(f"http error: {e}")
            return None
        if r.status_code == 200 and "__NEXT_DATA__" in r.text:
            return r.text
        log(f"http fetch refused ({r.status_code}, {len(r.text)} bytes); using the browser")
        return None

    def _start_browser(self, url: str, store_id: str | None) -> str:
        from camoufox.sync_api import Camoufox

        warnings.filterwarnings("ignore")
        t0 = time.time()
        # canvas_noise=True skips Camoufox's host-GPU probe, which launches a second Firefox and costs 30-50 s
        # on this Mac; the Imperva check passes with it.
        self._cm = Camoufox(headless=True, os="macos", canvas_noise=True, i_know_what_im_doing=True)
        self.browser = self._cm.__enter__()
        ctx = self.browser.new_context()
        if store_id:
            ctx.add_cookies([{"name": STORE_COOKIE, "value": str(store_id), "domain": "www.heb.com", "path": "/"}])
        self.page = ctx.new_page()
        self.page.goto(url, wait_until="domcontentloaded", timeout=60_000)
        deadline = time.time() + 40
        html = ""
        while time.time() < deadline:
            try:
                html = self.page.content()
            except Exception:  # navigation in progress after the challenge
                html = ""
            if ND_RE.search(html):
                break
            time.sleep(0.5)
        else:
            raise Blocked("H-E-B page never got past the Imperva check in the browser")
        self._save_cookies(ctx.cookies())
        log(f"browser passed the check in {time.time() - t0:.1f}s; cookies saved to {COOKIE_FILE}")
        self.method = "camoufox"
        return html

    def _browser_fetch(self, url: str, store_id: str | None) -> str | None:
        if store_id:
            self.page.context.add_cookies([{"name": STORE_COOKIE, "value": str(store_id),
                                            "domain": "www.heb.com", "path": "/"}])
        status, text = self.page.evaluate(
            "async (u) => { const r = await fetch(u, {credentials: 'include'}); return [r.status, await r.text()]; }",
            url)
        return text if status == 200 and "__NEXT_DATA__" in text else None

    def get(self, url: str, store_id: str | None = None) -> dict:
        """Fetch a heb.com page and return its __NEXT_DATA__ JSON."""
        # Once a browser is open its in-page fetch is ~0.4 s, quicker than curl_cffi's first connection (~3 s).
        html = None if self.page is not None else self._http_get(url, store_id)
        if html is not None:
            self.method = "http"
        elif self.page is not None:
            html = self._browser_fetch(url, store_id)
            if html is None:  # in-page fetch refused: navigate instead
                self.page.goto(url, wait_until="domcontentloaded", timeout=60_000)
                time.sleep(2)
                html = self.page.content()
            self.method = "camoufox"
        else:
            html = self._start_browser(url, store_id)
        m = ND_RE.search(html or "")
        if not m:
            raise Blocked(f"no __NEXT_DATA__ in {url}")
        return json.loads(m.group(1))

    def close(self) -> None:
        if self._cm is not None:
            try:
                self._cm.__exit__(None, None, None)
            except Exception:
                pass
            self._cm = self.browser = self.page = None

    def __enter__(self) -> "Session":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


# ---------------------------------------------------------------- parsing

def _money(text: str | None) -> float | None:
    m = re.search(r"\$?\s*([\d,]+(?:\.\d+)?)", text or "")
    return float(m.group(1).replace(",", "")) if m else None


def _norm_unit(unit: str | None) -> str | None:
    if not unit:
        return None
    u = unit.strip().lower().rstrip(".")
    return UNIT_ALIASES.get(u, u)


def _pack_count(title: str, size: str | None) -> int | None:
    for text in (size or "", title):
        m = re.search(r"\b(\d+)\s*(?:pk|pack|-pack|ct pack)\b", text, re.I) or \
            re.search(r"\b(\d+)\s*x\s*\d", text, re.I)
        if m and int(m.group(1)) > 1:
            return int(m.group(1))
    return None


def _row(p: dict, store_id: str | None, method: str, sponsored: bool | None = None) -> dict:
    sku = (p.get("SKUs") or [{}])[0]
    prices = {cp.get("context"): cp for cp in sku.get("contextPrices") or []}
    # ONLINE is the shelf price shown on heb.com for the selected store (in-store); CURBSIDE is the higher
    # pickup/delivery price.
    cp = prices.get("ONLINE") or prices.get("CURBSIDE") or {}
    notes = []
    sale, lst = cp.get("salePrice") or {}, cp.get("listPrice") or {}
    price, was = sale.get("amount"), None
    if cp.get("priceType") == "X_FOR_QUANTITY":
        m = re.match(r"\s*(\d+)\s*for\s*\$([\d.,]+)", sale.get("formattedAmount") or "")
        if m:
            price = round(float(m.group(2).replace(",", "")) / int(m.group(1)), 2)
            notes.append(sale["formattedAmount"])
    elif lst.get("amount") and price is not None and lst["amount"] > price:
        was = lst["amount"]
    if cp.get("isOnSale"):
        notes.append("On sale")
    if cp.get("isPriceCut"):
        notes.append("Price cut")
    if p.get("pricedByWeight") or cp.get("priceType") == "WEIGHT":
        notes.append(f"priced by weight (price is per {sale.get('unit') or 'lb'})")
    if p.get("showCouponFlag") or p.get("coupons"):
        notes.append("Coupon available")
    ap = p.get("analyticsProductProperties") or {}
    if ap.get("isLimitedTimeOffer"):
        notes.append("Limited-time offer")
    curb = (prices.get("CURBSIDE") or {}).get("salePrice") or {}
    if curb.get("amount") and curb.get("amount") != sale.get("amount"):
        notes.append(f"pickup/delivery price {curb.get('formattedAmount')}")

    unit = cp.get("unitSalePrice") or cp.get("unitListPrice") or {}
    unit_price, unit_name = unit.get("amount"), _norm_unit(unit.get("unit"))
    if unit_name in ("dozen", "dz", "doz") and unit_price is not None:
        unit_price, unit_name = round(unit_price / 12, 4), "ct"

    # H-E-B's size field is sometimes wrong (Clorox 32 oz sprays listed as "288 oz"); flag it when the size
    # disagrees with the store's own unit price, so the agent doesn't trust the size for arithmetic.
    size = sku.get("customerFriendlySize")
    sm = re.match(r"\s*([\d.]+)\s*([a-z ]+?)\s*$", (size or "").lower())
    if sm and price and unit_price and _norm_unit(sm.group(2)) == unit_name:
        implied = price / float(sm.group(1))
        if abs(implied - unit_price) > max(0.015, 0.25 * unit_price):
            notes.append(f"size_text disagrees with unit price (implies ~{price / unit_price:.0f} {unit_name})")

    inv = ((p.get("inventory") or {}).get("inventoryState") or "").upper()
    in_stock = True if inv == "IN_STOCK" else False if inv in ("OUT_OF_STOCK", "UNAVAILABLE") else None
    if p.get("inAssortment") is False:
        in_stock = False
    url = p.get("productPageURL") or ""
    if url and not url.startswith("http"):
        url = BASE + url
    title = p.get("fullDisplayName") or ""
    return {
        "store": "heb",
        "store_id": str(p.get("storeId") or store_id) if (p.get("storeId") or store_id) else None,
        "title": title,
        "brand": (p.get("brand") or {}).get("name"),
        "url": url,
        "product_id": str(p.get("id")),
        "price": price,
        "was_price": was,
        "unit_price": unit_price,
        "unit_price_unit": unit_name,
        "size_text": size,
        "pack_count": _pack_count(title, size),
        "in_stock": in_stock,
        "fulfillment": [FULFILLMENT[a] for a in sku.get("productAvailability") or [] if a in FULFILLMENT],
        "sponsored": bool(p.get("onAd") if sponsored is None else sponsored),
        "seller": None,
        "deal_notes": "; ".join(notes) or None,
        "method": method,
        "fetched_at": now_iso(),
        # extras (not in the spec's row table)
        "own_brand": (p.get("brand") or {}).get("isOwnBrand"),
        "aisle": (p.get("productLocation") or {}).get("location"),
    }


def _check_store(rows: list[dict], store_id: str | None) -> None:
    if store_id and rows:
        got = {r["store_id"] for r in rows}
        if got != {str(store_id)}:
            log(f"WARNING: asked for store {store_id} but the page priced items for {sorted(got)}")


# ---------------------------------------------------------------- public interface

BRAND_FILTERS = {"own": "HEBOB", "all": "HEBOB", "heb": "H-E-B", "h-e-b": "H-E-B"}


def brand_param(brand: str | None) -> str:
    """The site's own brand filter: "own" = "All H-E-B brands" (H-E-B, Hill Country Fare, Central Market,
    H-E-B Organics, Meal Simple...), "heb" = the H-E-B brand only, or any brand name as shown in the filter."""
    if not brand:
        return ""
    vals = [BRAND_FILTERS.get(b.strip().lower(), b.strip()) for b in brand.split(",") if b.strip()]
    return "".join(f"&filter={quote_plus('brand:' + v)}" for v in vals)


def search_many(queries: list[str], store_ids: list[str] | None = None, limit: int = 24,
                session: Session | None = None, brand: str | None = None) -> list[dict]:
    """All queries x all stores in one session (one browser start at most). brand: see brand_param()."""
    store_ids = store_ids or [HOME_STORE_ID]
    own = session is None
    s = session or Session()
    rows: list[dict] = []
    try:
        for sid in store_ids:
            for q in queries:
                t = time.time()
                data = s.get(f"{BASE}/search?q={quote_plus(q)}{brand_param(brand)}", sid)
                grid = next((vc for vc in data["props"]["pageProps"].get("layout", {}).get("visualComponents", [])
                             if vc.get("items")), None)
                items = (grid or {}).get("items") or []
                part = [_row(p, sid, s.method) for p in items if p.get("__typename", "Product") == "Product"][:limit]
                for r in part:
                    r["query"] = q
                _check_store(part, sid)
                log(f"{q!r} @ store {sid}: {len(part)} rows in {time.time() - t:.1f}s ({s.method})")
                rows += part
    finally:
        if own:
            s.close()
    return rows


def search(query: str, store_id: str | None = None, limit: int = 24, brand: str | None = None) -> list[dict]:
    return search_many([query], [store_id or HOME_STORE_ID], limit, brand=brand)


def item(url_or_id: str, store_id: str | None = None, session: Session | None = None) -> dict:
    sid = store_id or HOME_STORE_ID
    m = re.search(r"(\d{3,})/?(?:[?#].*)?$", url_or_id.strip())
    if not m:
        raise ValueError(f"can't find an H-E-B product id in {url_or_id!r}")
    pid = m.group(1)
    url = url_or_id if url_or_id.startswith("http") else f"{BASE}/product-detail/{pid}"
    own = session is None
    s = session or Session()
    try:
        data = s.get(url, sid)
    finally:
        if own:
            s.close()
    p = data["props"]["pageProps"].get("product")
    if not p:
        raise LookupError(f"no product data at {url}")
    row = _row(p, sid, s.method)
    loc = p.get("productLocation") or {}
    if loc.get("availability") and loc["availability"] != "AVAILABLE" and row["in_stock"] is None:
        row["in_stock"] = False
    st = p.get("store") or {}
    row["store_name"] = st.get("name")
    row["description"] = re.sub(r"<[^>]+>", " ", p.get("productDescription") or "").strip() or None
    _check_store([row], sid)
    return row


def stores_near(zip_code: str = HOME_ZIP, limit: int = 10, session: Session | None = None) -> list[dict]:
    out: list[dict] = []
    own = session is None
    s = session or Session()
    try:
        page = 1
        while len(out) < limit:
            data = s.get(f"{BASE}/store-locations?address={quote_plus(zip_code)}&page={page}")
            pp = data["props"]["pageProps"]
            batch = pp.get("currentPageStores") or []
            for res in batch:
                st = res.get("store") or {}
                a = st.get("address") or {}
                out.append({
                    "store_id": str(st.get("storeNumber")),
                    "name": st.get("name"),
                    "address": ", ".join(x for x in [a.get("streetAddress"), a.get("locality"), a.get("region"),
                                                       (a.get("postalCode") or "")[:5]] if x) or None,
                    "distance_mi": round(res["distanceMiles"], 2) if res.get("distanceMiles") is not None else None,
                    "phone": st.get("phoneNumber"),
                })
            if not batch or len(out) >= (pp.get("totalStoresCount") or 0):
                break
            page += 1
    finally:
        if own:
            s.close()
    return out[:limit]


# ---------------------------------------------------------------- CLI

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="heb.py", description="H-E-B listings for price-hunt (JSON on stdout)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("search")
    a.add_argument("queries", nargs="+")
    a.add_argument("--store", action="append", help=f"store number, repeatable (default {HOME_STORE_ID})")
    a.add_argument("--limit", type=int, default=24)
    a = sub.add_parser("item")
    a.add_argument("url")
    a.add_argument("--store")
    a = sub.add_parser("stores")
    a.add_argument("zip", nargs="?", default=HOME_ZIP)
    a.add_argument("--limit", type=int, default=10)
    args = ap.parse_args(argv)

    t0 = time.time()
    try:
        if args.cmd == "search":
            out = search_many(args.queries, args.store, args.limit)
        elif args.cmd == "item":
            out = item(args.url, args.store)
        else:
            out = stores_near(args.zip, args.limit)
    except Blocked as e:
        log(f"blocked: {e}")
        return 2
    print(json.dumps(out, indent=1))
    log(f"done in {time.time() - t0:.1f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
