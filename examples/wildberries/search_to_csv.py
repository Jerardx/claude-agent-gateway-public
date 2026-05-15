"""Search Wildberries by text query and dump results to CSV.

Uses the browser-fallback flow (Playwright) because WB's search.wb.ru/v9
endpoint no longer returns inline products for popular queries. Requires
chromium installed: `playwright install chromium`.

Examples:

    python examples/wildberries/search_to_csv.py "чайник электрический"
    python examples/wildberries/search_to_csv.py "samsung tv 55" --max 50 --out tv.csv
    python examples/wildberries/search_to_csv.py "iphone 15" --sort-by price_sale_rub
"""
from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from claude_agent.integrations.wildberries import Product, WildberriesClient

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


FIELDS = [
    "id",
    "name",
    "brand",
    "supplier",
    "supplier_rating",
    "review_rating",
    "feedbacks",
    "price_basic_rub",
    "price_sale_rub",
    "discount_pct",
    "total_quantity",
    "warehouses_count",
    "url",
]


def _row(p: Product) -> dict:
    return {
        "id": p.id,
        "name": p.name,
        "brand": p.brand,
        "supplier": p.supplier or "",
        "supplier_rating": p.supplier_rating or "",
        "review_rating": p.review_rating or "",
        "feedbacks": p.feedbacks,
        "price_basic_rub": f"{p.price_basic_rub:.2f}",
        "price_sale_rub": f"{p.price_sale_rub:.2f}",
        "discount_pct": p.discount_pct,
        "total_quantity": p.total_quantity,
        "warehouses_count": len({s.warehouse_id for s in p.stocks}),
        "url": p.url,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("query", help="Search text, e.g. 'чайник электрический'")
    ap.add_argument("--max", type=int, default=30, dest="max_products",
                    help="Max products to fetch (default 30, ~100 cap)")
    ap.add_argument("--out", type=Path, default=None,
                    help="CSV path (default: wb_<query>.csv in cwd)")
    ap.add_argument("--sort-by", default=None, choices=FIELDS,
                    help="Sort rows by this field before writing")
    ap.add_argument("--reverse", action="store_true", help="Reverse sort order")
    ap.add_argument("--headless", action="store_true", default=True)
    ap.add_argument("--no-headless", dest="headless", action="store_false",
                    help="Show the browser window — useful for debugging captchas")
    ap.add_argument("--dest", type=int, default=-1257786)
    args = ap.parse_args()

    out = args.out or Path.cwd() / f"wb_{args.query.replace(' ', '_')}.csv"

    print(f"# searching '{args.query}' (max {args.max_products})…")
    wb = WildberriesClient(dest=args.dest)
    products = wb.search_via_browser(
        args.query,
        max_products=args.max_products,
        headless=args.headless,
    )
    print(f"# got {len(products)} products")

    if args.sort_by:
        # numeric-friendly key — falls back to string compare for text fields
        def keyf(p: Product):
            v = getattr(p, args.sort_by, None)
            if args.sort_by in {"price_basic_rub", "price_sale_rub", "discount_pct"}:
                return getattr(p, args.sort_by) or 0.0
            if args.sort_by == "warehouses_count":
                return len({s.warehouse_id for s in p.stocks})
            return v or ""
        products.sort(key=keyf, reverse=args.reverse)

    with out.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        for p in products:
            w.writerow(_row(p))

    print(f"# wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
