"""Wildberries (wildberries.ru) — read-only client for public/unofficial API.

This module wraps the JSON endpoints used by WB's own web frontend. They are
NOT officially documented and the schema/path mix has shifted multiple times
in 2024–2025; what is verified here is the layout as of May 2026.

What works without auth / cookies
---------------------------------

* **Card detail (price, rating, stocks, supplier):**
  ``GET https://card.wb.ru/cards/v4/detail?nm=<ID>[;ID;ID;...]&dest=-1257786&...``
  Returns the same product payload the SPA renders on the product page —
  including ``sizes[].price.{basic,product}`` (prices in kopecks×100, i.e.
  ``13550`` means ``135.50 ₽``) and ``sizes[].stocks[]`` per warehouse.
  Supports up to ~100 IDs per call.

* **Search metadata (preset routing):**
  ``GET https://search.wb.ru/exactmatch/ru/common/v9/search?query=<TEXT>&...``
  As of 2025, for popular text queries this endpoint NO LONGER returns
  ``data.products`` inline — it returns only a ``shardKey`` + ``preset=N``
  redirect pointer. The actual product list is rendered server-side into
  the HTML at ``wildberries.ru/catalog/0/search.aspx?search=...``. Use
  :meth:`WildberriesClient.search_via_browser` to scrape that page (it
  loads with Playwright and extracts ``data-nm-id`` from rendered cards).

What requires Playwright
------------------------

* :meth:`WildberriesClient.search_via_browser` — for getting actual product
  article numbers from a text query.

Anti-bot notes
--------------

* Direct JSON hits to ``card.wb.ru`` work from non-residential IPs without
  any cookies or tokens, provided a realistic browser ``User-Agent`` /
  ``Origin`` / ``Referer`` are sent. We retry once on HTTP 429 after a
  short backoff.
* Hitting ``wildberries.ru`` HTML pages directly (``urllib`` / ``requests``)
  WILL get blocked by the antibot challenge (HTTP 498). That's why search
  fallback uses Playwright — it carries the JS challenge cookies the
  antibot expects.

Usage
-----

    >>> from claude_agent.integrations.wildberries import WildberriesClient
    >>> wb = WildberriesClient()
    >>>
    >>> # 1) Fetch a single product by article number (nm)
    >>> p = wb.get_product(220745754)
    >>> if p:
    ...     print(p.name, p.price_sale_rub, "₽,", p.total_quantity, "in stock")
    Хлорофилл жидкий натуральный для похудения 616.0 ₽, 44 in stock
    >>>
    >>> # 2) Bulk fetch (one request)
    >>> products = wb.get_products([220745754, 305466884])
    >>>
    >>> # 3) Search by text (Playwright-based)
    >>> # results = wb.search_via_browser("чайник электрический", max_products=20)
    >>> # for r in results:
    >>> #     print(r.id, r.name, r.price_sale_rub, "₽")
    >>>
    >>> # 4) Per-warehouse stock breakdown
    >>> for s in p.stocks:
    ...     print(f"  wh={s.warehouse_id}: {s.quantity} pcs, ETA {s.delivery_hours_min}-{s.delivery_hours_max}h")

CLI demo (``python -m claude_agent.integrations.wildberries``)
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "WildberriesClient",
    "Product",
    "Stock",
    "SearchResponse",
    "DEFAULT_DEST",
    "DEFAULT_USER_AGENT",
    "basket_number",
]


# ── Constants ─────────────────────────────────────────────────────────────

# ``dest`` is WB's region code; ``-1257786`` corresponds to the Moscow
# region price grid. Different ``dest`` values can yield different prices
# (regional logistics surcharges) and slightly different stock availability.
DEFAULT_DEST = -1257786

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


# ── Data shapes ───────────────────────────────────────────────────────────


@dataclass(slots=True)
class Stock:
    """Per-warehouse availability snapshot.

    ``warehouse_id`` is WB's internal warehouse identifier; the mapping
    from id to physical city is not published, but you can group by id
    to see in how many distinct warehouses the item is held.
    """
    warehouse_id: int
    quantity: int
    delivery_hours_min: int
    delivery_hours_max: int

    @classmethod
    def from_api(cls, raw: dict[str, Any]) -> "Stock":
        return cls(
            warehouse_id=int(raw.get("wh", 0)),
            quantity=int(raw.get("qty", 0)),
            delivery_hours_min=int(raw.get("time1", 0)),
            delivery_hours_max=int(raw.get("time2", 0)),
        )


@dataclass(slots=True)
class Product:
    """Single product snapshot from ``card.wb.ru``.

    Prices are stored both in WB's native kopecks×100 integer (``*_kop``,
    matches what the API returns) and converted to floats in rubles for
    convenience (``*_rub``). The conversion divides by 100.
    """
    id: int                       # nm article number
    name: str
    brand: str
    supplier: str | None
    supplier_id: int | None
    supplier_rating: float | None
    rating: float | None          # 0..5, legacy aggregate
    review_rating: float | None   # 0..5, current
    feedbacks: int                # number of reviews
    price_basic_kop: int          # MSRP (after seller discount, before WB-promo)
    price_sale_kop: int           # final price after all promos / wallet
    total_quantity: int
    stocks: list[Stock] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def price_basic_rub(self) -> float:
        return self.price_basic_kop / 100

    @property
    def price_sale_rub(self) -> float:
        return self.price_sale_kop / 100

    @property
    def discount_pct(self) -> float:
        """Percent off ``price_basic`` after all promos."""
        if self.price_basic_kop <= 0:
            return 0.0
        return round(100.0 * (1 - self.price_sale_kop / self.price_basic_kop), 1)

    @property
    def url(self) -> str:
        return f"https://www.wildberries.ru/catalog/{self.id}/detail.aspx"

    @classmethod
    def from_api(cls, raw: dict[str, Any]) -> "Product":
        sizes = raw.get("sizes") or []
        # ``priceU``/``salePriceU`` were the old top-level fields; v4 moved
        # them under ``sizes[].price.{basic,product}``. Aggregate stocks
        # from all sizes to get a true per-warehouse picture.
        price_basic = 0
        price_sale = 0
        if sizes:
            p = sizes[0].get("price") or {}
            price_basic = int(p.get("basic", 0) or 0)
            price_sale = int(p.get("product", 0) or 0)
        stocks: list[Stock] = []
        for size in sizes:
            for raw_stock in size.get("stocks") or []:
                stocks.append(Stock.from_api(raw_stock))
        return cls(
            id=int(raw.get("id", 0)),
            name=str(raw.get("name") or ""),
            brand=str(raw.get("brand") or ""),
            supplier=raw.get("supplier") or None,
            supplier_id=raw.get("supplierId"),
            supplier_rating=_to_float(raw.get("supplierRating")),
            rating=_to_float(raw.get("rating")),
            review_rating=_to_float(raw.get("reviewRating")),
            feedbacks=int(raw.get("feedbacks") or 0),
            price_basic_kop=price_basic,
            price_sale_kop=price_sale,
            total_quantity=int(raw.get("totalQuantity") or 0),
            stocks=stocks,
            raw=raw,
        )


@dataclass(slots=True)
class SearchResponse:
    """Result of calling ``search.wb.ru/exactmatch/.../v9/search``.

    For popular queries WB returns only ``shard_key`` + ``preset_query``
    instead of the product list; ``products`` will be empty and the caller
    should fall back to :meth:`WildberriesClient.search_via_browser`.
    """
    query: str
    norm_query: str
    shard_key: str | None
    preset_query: str | None       # e.g. ``"preset=500086098"``
    products: list[Product] = field(default_factory=list)


def _to_float(v: Any) -> float | None:
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def basket_number(nm_id: int) -> str:
    """Return the two-digit basket number for WB's CDN host.

    WB partitions its CDN across numbered hosts
    (``basket-01.wbbasket.ru`` … ``basket-23.wbbasket.ru``).
    The correct host is determined by ``vol = nm_id // 100_000``.
    Thresholds verified against live WB data as of May 2026.
    """
    vol = nm_id // 100_000
    if vol <= 143:
        return "01"
    elif vol <= 287:
        return "02"
    elif vol <= 431:
        return "03"
    elif vol <= 719:
        return "04"
    elif vol <= 1007:
        return "05"
    elif vol <= 1061:
        return "06"
    elif vol <= 1115:
        return "07"
    elif vol <= 1169:
        return "08"
    elif vol <= 1313:
        return "09"
    elif vol <= 1601:
        return "10"
    elif vol <= 1655:
        return "11"
    elif vol <= 1919:
        return "12"
    elif vol <= 2045:
        return "13"
    elif vol <= 2189:
        return "14"
    elif vol <= 2405:
        return "15"
    elif vol <= 2621:
        return "16"
    elif vol <= 2837:
        return "17"
    elif vol <= 3053:
        return "18"
    elif vol <= 3269:
        return "19"
    elif vol <= 3485:
        return "20"
    elif vol <= 3701:
        return "21"
    elif vol <= 3917:
        return "22"
    else:
        return "23"  # upper bound grows with new products


# ── Client ────────────────────────────────────────────────────────────────


class WildberriesClient:
    """Stateless wrapper around WB's public JSON endpoints + browser fallback.

    The class holds shared defaults (``dest``, ``timeout``, headers) but
    every method is a fresh request — there is no session / cookie store.
    Construct once per process and reuse, or per task.
    """

    SEARCH_URL = "https://search.wb.ru/exactmatch/ru/common/v9/search"
    DETAIL_URL = "https://card.wb.ru/cards/v4/detail"
    SEARCH_PAGE_URL = "https://www.wildberries.ru/catalog/0/search.aspx"

    def __init__(
        self,
        *,
        dest: int = DEFAULT_DEST,
        timeout: int = 15,
        user_agent: str = DEFAULT_USER_AGENT,
        retry_on_429: bool = True,
        retry_backoff_sec: float = 8.0,
    ) -> None:
        self.dest = dest
        self.timeout = timeout
        self.user_agent = user_agent
        self.retry_on_429 = retry_on_429
        self.retry_backoff_sec = retry_backoff_sec

    # ── Shared HTTP helpers ──────────────────────────────────────────────

    def _headers(self) -> dict[str, str]:
        """Browser-mimicking headers. WB rejects API calls that look like
        bare ``urllib`` (no Origin/Referer) much more aggressively.
        """
        return {
            "User-Agent": self.user_agent,
            "Accept": "*/*",
            "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
            "Origin": "https://www.wildberries.ru",
            "Referer": "https://www.wildberries.ru/",
        }

    def _get_json(self, url: str) -> dict[str, Any]:
        req = urllib.request.Request(url, headers=self._headers())
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as e:
            if e.code == 429 and self.retry_on_429:
                time.sleep(self.retry_backoff_sec)
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    return json.loads(resp.read())
            raise

    # ── Basket CDN helpers ───────────────────────────────────────────────

    @staticmethod
    def _basket_base(nm_id: int) -> str:
        """Build the CDN prefix for a product's static assets.

        Pattern: ``https://basket-NN.wbbasket.ru/volVVV/partPPP/<nm_id>``
        where ``NN`` is the shard determined by :func:`basket_number`.
        """
        bn = basket_number(nm_id)
        vol = nm_id // 100_000
        part = nm_id // 1_000
        return f"https://basket-{bn}.wbbasket.ru/vol{vol}/part{part}/{nm_id}"

    def get_description(self, nm_id: int) -> str | None:
        """Fetch the full product description from WB's basket CDN.

        Returns the raw description string or ``None`` if the asset is
        absent (basket 404) or the product has no textual description.
        """
        url = f"{self._basket_base(nm_id)}/info/ru/description.json"
        try:
            data = self._get_json(url)
            if isinstance(data, str):
                return data or None
            if isinstance(data, dict):
                return str(data.get("description") or data.get("text") or "") or None
            return None
        except urllib.error.HTTPError:
            return None

    def get_card_info(self, nm_id: int) -> dict[str, Any] | None:
        """Fetch structured card data (characteristics / specs) from CDN.

        Returns the raw ``card.json`` dict — typically contains keys:
        ``imt_name``, ``description``, ``grouped_params`` (list of
        ``{name, params:[{name,value}]}`` groups).  Returns ``None`` on 404
        or network error.
        """
        url = f"{self._basket_base(nm_id)}/info/ru/card.json"
        try:
            return self._get_json(url)
        except urllib.error.HTTPError:
            return None

    def get_reviews(
        self,
        nm_id: int,
        *,
        limit: int = 10,
        skip: int = 0,
        only_text: bool = False,
    ) -> list[dict[str, Any]]:
        """Fetch customer reviews from ``feedbacks2.wb.ru``.

        Each review dict contains at minimum:
        ``text``, ``productValuation`` (1–5), ``wbUserDetails.name``,
        ``createdDate``.

        Args:
            nm_id: product article number.
            limit: max reviews to fetch (WB hard-caps at 30 per request).
            skip: offset for pagination.
            only_text: if True, drop reviews that have no text body.
        """
        url = (
            f"https://feedbacks2.wb.ru/feedbacks/v1/{nm_id}"
            f"?take={limit}&skip={skip}"
        )
        try:
            data = self._get_json(url)
        except urllib.error.HTTPError:
            return []
        reviews: list[dict[str, Any]] = data.get("feedbacks") or []
        if only_text:
            reviews = [r for r in reviews if r.get("text")]
        return reviews

    # ── Detail endpoint (verified working) ───────────────────────────────

    def get_product(self, article_id: int) -> Product | None:
        """Fetch a single product by article number (``nm``).

        Returns ``None`` if WB reports no product for that ID (it silently
        omits unknown IDs from the response rather than 404'ing).
        """
        products = self.get_products([article_id])
        return products[0] if products else None

    def get_products(self, article_ids: Sequence[int]) -> list[Product]:
        """Bulk fetch up to ~100 products in a single request.

        WB joins IDs with ``;`` and accepts the resulting comma-free param.
        Unknown IDs are silently skipped — count the response, not the
        request, to detect missing items.
        """
        if not article_ids:
            return []
        nm_param = ";".join(str(int(a)) for a in article_ids)
        params = {
            "appType": 1,
            "curr": "rub",
            "dest": self.dest,
            "hide_dtype": 10,
            "lang": "ru",
            "nm": nm_param,
            "spp": 30,
            "ab_testing": "false",
        }
        url = f"{self.DETAIL_URL}?{urllib.parse.urlencode(params)}"
        data = self._get_json(url)
        raw_products = (data.get("data") or {}).get("products") or data.get("products") or []
        return [Product.from_api(p) for p in raw_products]

    # ── Search metadata endpoint ─────────────────────────────────────────

    def search(self, query: str, *, page: int = 1, sort: str = "popular") -> SearchResponse:
        """Hit ``search.wb.ru/.../v9/search``.

        For most text queries WB will return only the preset-routing pointer
        (``shard_key`` + ``preset_query``) and no products. In that case use
        :meth:`search_via_browser` to actually retrieve a product list.

        ``sort`` accepts the same values the frontend uses:
        ``popular``, ``rate``, ``priceup``, ``pricedown``, ``newly``.
        """
        params = {
            "ab_testing": "false",
            "appType": 1,
            "curr": "rub",
            "dest": self.dest,
            "hide_dtype": 10,
            "lang": "ru",
            "page": page,
            "query": query,
            "resultset": "catalog",
            "sort": sort,
            "spp": 30,
            "suppressSpellcheck": "false",
        }
        url = f"{self.SEARCH_URL}?{urllib.parse.urlencode(params)}"
        data = self._get_json(url)

        inline = (data.get("data") or {}).get("products") or []
        search_result = data.get("search_result") or {}
        if not inline and isinstance(search_result, dict):
            inline = search_result.get("products") or []
        products = [Product.from_api(p) for p in inline]

        return SearchResponse(
            query=query,
            norm_query=str(data.get("normQuery") or ""),
            shard_key=data.get("shardKey"),
            preset_query=data.get("query") if str(data.get("query") or "").startswith("preset=") else None,
            products=products,
        )

    # ── Search via real browser (heavy fallback) ─────────────────────────

    def search_via_browser(
        self,
        query: str,
        *,
        max_products: int = 30,
        headless: bool = True,
        wait_sec: float = 8.0,
    ) -> list[Product]:
        """Drive a headless Chromium to ``/catalog/0/search.aspx?search=<query>``,
        extract article IDs from rendered DOM, then bulk-fetch details.

        Requires ``playwright`` to be installed and Chromium to be set up
        (``playwright install chromium``). This is much slower (3–15 s)
        than a single JSON call, but it's the only reliable way to get
        full search results given WB's preset-routing behavior.
        """
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as e:  # pragma: no cover
            raise RuntimeError(
                "search_via_browser() requires `playwright`. "
                "Install with: pip install playwright && playwright install chromium"
            ) from e

        article_ids: list[int] = []
        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=headless,
                args=["--disable-blink-features=AutomationControlled"],
            )
            ctx = browser.new_context(locale="ru-RU", user_agent=self.user_agent)
            page = ctx.new_page()

            # Warm-up: home page sets the antibot challenge cookies that
            # the search page's gateway will demand on the next request.
            page.goto("https://www.wildberries.ru/", wait_until="domcontentloaded", timeout=60000)
            time.sleep(2)

            search_url = f"{self.SEARCH_PAGE_URL}?{urllib.parse.urlencode({'search': query})}"
            page.goto(search_url, wait_until="domcontentloaded", timeout=60000)
            time.sleep(wait_sec)

            # WB cards expose the nm as ``data-nm-id`` on the wrapper element,
            # or as the path segment ``/catalog/<NM>/detail.aspx`` on the link.
            ids_js = """
                () => {
                    const out = new Set();
                    document.querySelectorAll('[data-nm-id]').forEach(el => {
                        const v = el.getAttribute('data-nm-id');
                        if (v && /^\\d+$/.test(v)) out.add(parseInt(v, 10));
                    });
                    document.querySelectorAll('a[href*="/catalog/"]').forEach(a => {
                        const m = a.getAttribute('href') && a.getAttribute('href').match(/\\/catalog\\/(\\d+)\\/detail\\.aspx/);
                        if (m) out.add(parseInt(m[1], 10));
                    });
                    return Array.from(out);
                }
            """
            article_ids = page.evaluate(ids_js)
            browser.close()

        if not article_ids:
            return []
        article_ids = article_ids[:max_products]
        # ``get_products`` accepts up to ~100 in one call.
        return self.get_products(article_ids)


# ── CLI demo ──────────────────────────────────────────────────────────────


def _demo() -> None:
    """Tiny smoke-test entrypoint. Run::

        python -m claude_agent.integrations.wildberries 220745754
    """
    import sys
    import io

    # Windows terminals love to land on cp1251 — force UTF-8 output so
    # cyrillic product names don't crash the demo.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    wb = WildberriesClient()

    if len(sys.argv) >= 2 and sys.argv[1].isdigit():
        nm = int(sys.argv[1])
        p = wb.get_product(nm)
        if p is None:
            print(f"No product for nm={nm}")
            return
        print(f"id:        {p.id}")
        print(f"name:      {p.name}")
        print(f"brand:     {p.brand}")
        print(f"supplier:  {p.supplier} (rating {p.supplier_rating})")
        print(f"rating:    {p.review_rating} ({p.feedbacks} feedbacks)")
        print(f"price:     {p.price_sale_rub:.2f} ₽ (basic {p.price_basic_rub:.2f} ₽, -{p.discount_pct}%)")
        print(f"in stock:  {p.total_quantity} across {len({s.warehouse_id for s in p.stocks})} warehouse(s)")
        for s in p.stocks[:5]:
            print(f"  wh={s.warehouse_id:>7} qty={s.quantity:>4} ETA {s.delivery_hours_min}-{s.delivery_hours_max}h")
        print(f"url:       {p.url}")
        return

    if len(sys.argv) >= 2:
        query = " ".join(sys.argv[1:])
        print(f"[search v9 metadata for {query!r}]")
        resp = wb.search(query)
        print(f"  shard_key:    {resp.shard_key}")
        print(f"  preset_query: {resp.preset_query}")
        print(f"  inline products: {len(resp.products)}")
        if not resp.products:
            print("  (popular query → no inline products; use search_via_browser)")
        return

    print(__doc__)


if __name__ == "__main__":
    _demo()
