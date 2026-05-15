"""Wildberries competitor analysis — data collection + two trigger modes.

Trigger A — API-only (fast, no browser):
    report = analyze_api_only(our_nm, competitor_nms)

Trigger B — API + Playwright carousel screenshots (slower, rich):
    report = analyze_with_visual(our_nm, competitor_nms)

Both return a ``CompetitorReport`` with all collected data + a
``.to_prompt()`` method that builds a ready-to-paste Claude prompt for
analysis.  Call ``report.print_prompt()`` or pass ``report.to_prompt()``
to any LLM call.

CLI usage::

    python -m claude_agent.integrations.wb_competitor_analysis \\
        --our 379896781 \\
        --competitors 876641229 202152226 420822895 420789689 \\
        [--visual] [--reviews 20] [--screenshots-dir /tmp/wb]
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
from dataclasses import dataclass, field
from typing import Any

from claude_agent.integrations.wildberries import WildberriesClient, Product


# ── Data shapes ───────────────────────────────────────────────────────────


@dataclass
class ProductData:
    """All collected data for a single WB product."""

    product: Product
    description: str | None
    characteristics: list[dict[str, Any]]   # grouped_params from card.json
    reviews: list[dict[str, Any]]
    carousel_urls: list[str] = field(default_factory=list)  # CDN image URLs (visual mode)

    @property
    def nm_id(self) -> int:
        return self.product.id

    def characteristics_flat(self) -> list[tuple[str, str]]:
        """Flatten ``grouped_params`` into ``[(key, value)]`` pairs."""
        result: list[tuple[str, str]] = []
        for group in self.characteristics:
            for param in group.get("params") or []:
                k = str(param.get("name") or "").strip()
                v = str(param.get("value") or "").strip()
                if k and v:
                    result.append((k, v))
        return result

    def summary_text(self, *, max_desc: int = 800, max_reviews: int = 5) -> str:
        """Human-readable block for use inside a Claude prompt."""
        p = self.product
        lines: list[str] = [
            f"### nm={p.id} — {p.name}",
            f"Бренд: {p.brand}",
        ]
        if p.supplier:
            lines.append(f"Поставщик: {p.supplier} (рейтинг поставщика: {p.supplier_rating})")
        lines += [
            f"Цена: {p.price_sale_rub:.0f} ₽  (до скидки {p.price_basic_rub:.0f} ₽, -{p.discount_pct}%)",
            f"Рейтинг: {p.review_rating} ⭐  Отзывов: {p.feedbacks}",
            f"Остаток: {p.total_quantity} шт.",
            f"URL: {p.url}",
        ]

        if self.description:
            desc = self.description
            if len(desc) > max_desc:
                desc = desc[:max_desc] + "…"
            lines += ["", "**Описание:**", desc]

        chars = self.characteristics_flat()
        if chars:
            lines += ["", "**Характеристики:**"]
            for k, v in chars[:30]:
                lines.append(f"  • {k}: {v}")

        if self.reviews:
            lines += ["", f"**Отзывы (показано {min(max_reviews, len(self.reviews))}):**"]
            for r in self.reviews[:max_reviews]:
                stars = r.get("productValuation") or r.get("star") or "?"
                text = str(r.get("text") or "").strip()
                if not text:
                    continue
                if len(text) > 350:
                    text = text[:350] + "…"
                lines.append(f"  ★{stars}: {text}")

        if self.carousel_urls:
            lines += ["", f"**Фото карусели ({len(self.carousel_urls)} шт.):**"]
            for url in self.carousel_urls[:5]:
                lines.append(f"  {url}")
            if len(self.carousel_urls) > 5:
                lines.append(f"  … и ещё {len(self.carousel_urls) - 5}")

        return "\n".join(lines)


@dataclass
class CompetitorReport:
    """Full dataset for one competitor analysis run."""

    our_product: ProductData
    competitors: list[ProductData]
    mode: str  # "api_only" | "api_visual"

    def to_prompt(self) -> str:
        """Build the full analysis prompt ready to send to an LLM."""
        parts: list[str] = [
            "# Анализ конкурентов на Wildberries\n",
            "## НАШ ТОВАР\n",
            self.our_product.summary_text(),
        ]

        if self.competitors:
            parts.append("\n---\n## КОНКУРЕНТЫ\n")
            for i, c in enumerate(self.competitors, 1):
                parts.append(f"\n#### Конкурент {i}\n")
                parts.append(c.summary_text())

        parts.append("""
---
## ЗАДАЧА АНАЛИЗА

Проанализируй наш товар на фоне конкурентов и найди конкретные точки роста.
Структурируй ответ по разделам:

1. **Название** — есть ли важные ключевые слова у конкурентов, которых нет у нас?
   Предложи улучшенный вариант названия (≤ 60 симв.).

2. **Описание** — что конкуренты раскрывают лучше или подробнее?
   Какие выгоды выносят на первый план? Что нам стоит добавить?

3. **Характеристики** — какие параметры заполнены у конкурентов, но отсутствуют у нас?
   Перечисли конкретные поля.

4. **Цена и позиционирование** — как мы выглядим по цене относительно конкурентов?
   Есть ли ценовая аномалия?

5. **Отзывы** — что покупатели хвалят у конкурентов? Что критикуют?
   Какие темы из отзывов конкурентов можно отразить в нашем описании?

6. **Итог и приоритеты** — сводная таблица рекомендаций:
   | Пункт | Рекомендация | Приоритет |
   |---|---|---|
   (высокий / средний / низкий)
""")
        return "\n".join(parts)

    def print_prompt(self) -> None:
        """Print the full analysis prompt to stdout."""
        print(self.to_prompt())

    def save_json(self, path: str) -> None:
        """Save raw collected data as JSON for later reuse."""
        def _serialize(obj: Any) -> Any:
            if hasattr(obj, "__dataclass_fields__"):
                return {k: _serialize(getattr(obj, k)) for k in obj.__dataclass_fields__}
            if isinstance(obj, list):
                return [_serialize(i) for i in obj]
            if isinstance(obj, dict):
                return {k: _serialize(v) for k, v in obj.items()}
            return obj

        with open(path, "w", encoding="utf-8") as f:
            json.dump(_serialize(self), f, ensure_ascii=False, indent=2)
        print(f"[WB] Raw data saved to {path}")


# ── Internal helpers ──────────────────────────────────────────────────────


def _collect_product_data(
    wb: WildberriesClient,
    nm_id: int,
    *,
    reviews_limit: int = 15,
    inter_request_delay: float = 0.6,
) -> ProductData | None:
    """Fetch product card + description + characteristics + reviews.

    Returns ``None`` if the product is not found on WB.
    Sleeps briefly between requests to avoid 429s.
    """
    print(f"  [fetch] product nm={nm_id}…")
    product = wb.get_product(nm_id)
    if product is None:
        print(f"  [fetch] WARNING: nm={nm_id} not found, skipping")
        return None

    time.sleep(inter_request_delay)
    print(f"  [fetch] description nm={nm_id}…")
    description = wb.get_description(nm_id)

    time.sleep(inter_request_delay)
    print(f"  [fetch] card_info nm={nm_id}…")
    card_info = wb.get_card_info(nm_id)
    characteristics: list[dict[str, Any]] = []
    if card_info:
        characteristics = (
            card_info.get("grouped_params")
            or card_info.get("groupedParams")
            or []
        )

    time.sleep(inter_request_delay)
    print(f"  [fetch] reviews nm={nm_id} (limit={reviews_limit})…")
    reviews = wb.get_reviews(nm_id, limit=reviews_limit, only_text=True)

    return ProductData(
        product=product,
        description=description,
        characteristics=characteristics,
        reviews=reviews,
    )


# ── Trigger A: API-only ───────────────────────────────────────────────────


def analyze_api_only(
    our_nm: int,
    competitor_nms: list[int],
    *,
    reviews_limit: int = 15,
) -> CompetitorReport | None:
    """Collect all data via HTTP/JSON — no browser needed.

    Args:
        our_nm: article number (nm) of our product.
        competitor_nms: list of competitor nm article numbers.
        reviews_limit: how many reviews to fetch per product (max 30 per WB API).

    Returns:
        :class:`CompetitorReport` ready for ``.to_prompt()`` / ``.save_json()``,
        or ``None`` if our product cannot be found.
    """
    wb = WildberriesClient()

    print(f"\n[WB Competitor Analysis — API mode]")
    print(f"  Our product: nm={our_nm}")
    print(f"  Competitors: {competitor_nms}\n")

    our_data = _collect_product_data(wb, our_nm, reviews_limit=reviews_limit)
    if our_data is None:
        print(f"[WB] ERROR: our product nm={our_nm} not found. Aborting.")
        return None

    competitors: list[ProductData] = []
    for nm in competitor_nms:
        data = _collect_product_data(wb, nm, reviews_limit=reviews_limit)
        if data:
            competitors.append(data)

    print(f"\n[WB] Collected: 1 ours + {len(competitors)} competitors")
    return CompetitorReport(
        our_product=our_data,
        competitors=competitors,
        mode="api_only",
    )


# ── Trigger B: API + Playwright visual ───────────────────────────────────


def analyze_with_visual(
    our_nm: int,
    competitor_nms: list[int],
    *,
    reviews_limit: int = 15,
    screenshots_dir: str = "/tmp/wb_screenshots",
    headless: bool = True,
    scroll_pause_sec: float = 3.0,
) -> CompetitorReport | None:
    """Collect API data + capture carousel image URLs via Playwright.

    Network-intercepts the product page to harvest CDN image URLs from
    ``basket-*.wbbasket.ru`` without actually downloading the images.

    Requires ``playwright``:
        pip install playwright && playwright install chromium

    Args:
        our_nm: article number of our product.
        competitor_nms: list of competitor nm article numbers.
        reviews_limit: reviews per product.
        screenshots_dir: directory to save screenshots (created if absent).
        headless: run Chromium headlessly (set False for debugging).
        scroll_pause_sec: seconds to wait after page scroll for lazy images.

    Returns:
        :class:`CompetitorReport` with ``carousel_urls`` populated, or
        ``None`` if our product not found.
    """
    try:
        from playwright.sync_api import sync_playwright, Response
    except ImportError as exc:
        raise RuntimeError(
            "analyze_with_visual() requires playwright. "
            "Run: pip install playwright && playwright install chromium"
        ) from exc

    # Step 1: collect API data first (no browser needed)
    report = analyze_api_only(our_nm, competitor_nms, reviews_limit=reviews_limit)
    if report is None:
        return None
    report.mode = "api_visual"

    os.makedirs(screenshots_dir, exist_ok=True)
    all_nms = [our_nm] + competitor_nms

    print(f"\n[WB Visual] Launching Playwright to capture carousels…")

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=headless,
            args=["--disable-blink-features=AutomationControlled"],
        )
        ctx = browser.new_context(
            locale="ru-RU",
            user_agent=WildberriesClient().user_agent,
        )

        # Antibot warm-up — visiting home page sets challenge cookies
        warmup = ctx.new_page()
        print("[WB Visual] Antibot warm-up…")
        warmup.goto("https://www.wildberries.ru/", wait_until="domcontentloaded", timeout=60_000)
        time.sleep(2)
        warmup.close()

        for nm_id in all_nms:
            print(f"[WB Visual] Capturing carousel nm={nm_id}…")
            collected: list[str] = []

            page = ctx.new_page()

            def on_response(response: "Response", _nm: int = nm_id, _col: list = collected) -> None:
                url = response.url
                if ("basket-" in url or "wbbasket.ru" in url) and any(
                    url.endswith(ext) for ext in (".jpg", ".jpeg", ".webp", ".png")
                ):
                    if "/images/" in url or "/img/" in url or url.count("/") >= 7:
                        _col.append(url)

            page.on("response", on_response)

            try:
                page.goto(
                    f"https://www.wildberries.ru/catalog/{nm_id}/detail.aspx",
                    wait_until="domcontentloaded",
                    timeout=60_000,
                )
                time.sleep(scroll_pause_sec)
                # Scroll down to trigger lazy-loaded carousel images
                page.evaluate("window.scrollBy(0, 600)")
                time.sleep(1.5)
                page.evaluate("window.scrollBy(0, 600)")
                time.sleep(1.5)
            except Exception as exc:
                print(f"[WB Visual] WARNING: nm={nm_id} page load failed — {exc}")

            page.close()

            # De-duplicate while preserving order; keep first 30 images
            seen: set[str] = set()
            unique: list[str] = []
            for u in collected:
                if u not in seen:
                    seen.add(u)
                    unique.append(u)
            unique = unique[:30]

            print(f"[WB Visual]   → {len(unique)} carousel images captured")

            # Attach to the matching ProductData object
            if nm_id == our_nm:
                report.our_product.carousel_urls = unique
            else:
                for comp in report.competitors:
                    if comp.nm_id == nm_id:
                        comp.carousel_urls = unique
                        break

        browser.close()

    print("[WB Visual] Done.")
    return report


# ── CLI entry point ───────────────────────────────────────────────────────


def _cli() -> None:
    import argparse
    import sys

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(
        description="WB competitor analysis — fetches product data and prints Claude prompt."
    )
    parser.add_argument("--our", type=int, required=True, help="Our product nm article number")
    parser.add_argument(
        "--competitors", type=int, nargs="+", required=True, help="Competitor nm article numbers"
    )
    parser.add_argument("--visual", action="store_true", help="Enable Playwright visual mode")
    parser.add_argument("--reviews", type=int, default=15, help="Reviews per product (default 15)")
    parser.add_argument(
        "--save-json", metavar="PATH", help="Save raw data as JSON to this path"
    )
    parser.add_argument(
        "--screenshots-dir", default="/tmp/wb_screenshots", help="Dir for screenshots (visual mode)"
    )
    args = parser.parse_args()

    if args.visual:
        report = analyze_with_visual(
            args.our,
            args.competitors,
            reviews_limit=args.reviews,
            screenshots_dir=args.screenshots_dir,
        )
    else:
        report = analyze_api_only(args.our, args.competitors, reviews_limit=args.reviews)

    if report is None:
        sys.exit(1)

    if args.save_json:
        report.save_json(args.save_json)

    print("\n" + "=" * 70)
    report.print_prompt()


if __name__ == "__main__":
    _cli()
