"""Monitor a single Wildberries product — price, stock, discount.

One-shot mode (default):

    python examples/wildberries/monitor_price.py 220745754

Watch mode — repolls every N seconds, only prints on change:

    python examples/wildberries/monitor_price.py 220745754 --watch 300

Multiple articles in one call:

    python examples/wildberries/monitor_price.py 220745754 305466884 --json

Exit code is 0 on success, 1 if any article wasn't found.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

# Make src/ importable without installing the package.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from claude_agent.integrations.wildberries import Product, WildberriesClient

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


def _format(p: Product) -> str:
    return (
        f"[{datetime.now():%H:%M:%S}] "
        f"nm={p.id:>10}  {p.price_sale_rub:>8.2f}₽ "
        f"(basic {p.price_basic_rub:>8.2f}₽, -{p.discount_pct:>4.1f}%) "
        f"stock={p.total_quantity:>4} ({len({s.warehouse_id for s in p.stocks})} wh)  "
        f"{p.name[:50]}"
    )


def _snapshot_key(p: Product) -> tuple:
    """What counts as a change for watch-mode (price + stock totals)."""
    return (p.price_sale_kop, p.price_basic_kop, p.total_quantity)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("articles", nargs="+", type=int, help="WB article numbers (nm)")
    ap.add_argument("--watch", type=int, metavar="SECONDS",
                    help="Repoll every N seconds, print only when something changes")
    ap.add_argument("--json", action="store_true", help="Print full JSON instead of one-line summary")
    ap.add_argument("--dest", type=int, default=-1257786, help="WB region code (default Moscow)")
    args = ap.parse_args()

    wb = WildberriesClient(dest=args.dest)
    last: dict[int, tuple] = {}
    missing_seen = False

    def poll_once() -> None:
        nonlocal missing_seen
        products = wb.get_products(args.articles)
        got_ids = {p.id for p in products}
        for missing in set(args.articles) - got_ids:
            print(f"[{datetime.now():%H:%M:%S}] nm={missing} not found", file=sys.stderr)
            missing_seen = True
        for p in products:
            key = _snapshot_key(p)
            if last.get(p.id) == key:
                continue
            last[p.id] = key
            if args.json:
                print(json.dumps({
                    "ts": datetime.now().isoformat(timespec="seconds"),
                    "id": p.id,
                    "name": p.name,
                    "brand": p.brand,
                    "price_sale_rub": p.price_sale_rub,
                    "price_basic_rub": p.price_basic_rub,
                    "discount_pct": p.discount_pct,
                    "total_quantity": p.total_quantity,
                    "warehouses": sorted({s.warehouse_id for s in p.stocks}),
                    "rating": p.review_rating,
                    "feedbacks": p.feedbacks,
                    "url": p.url,
                }, ensure_ascii=False))
            else:
                print(_format(p))

    if args.watch:
        print(f"# watching {len(args.articles)} article(s) every {args.watch}s — Ctrl+C to stop")
        try:
            while True:
                poll_once()
                time.sleep(args.watch)
        except KeyboardInterrupt:
            print("\n# stopped")
    else:
        poll_once()

    return 1 if missing_seen else 0


if __name__ == "__main__":
    sys.exit(main())
