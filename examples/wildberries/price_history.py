"""Append a price/stock snapshot to a SQLite history file and alert on drops.

Designed to run on a cron (or `kenny`'s scheduler). On each run:

    1. Fetch the current state for every article via card.wb.ru
    2. Append a row to `wb_history.sqlite` (id, ts, prices, stock)
    3. Compare with the previous snapshot for the same nm; if the sale
       price dropped by >= --alert-pct or stock crossed zero, print an
       alert line to stdout (cron mail) and exit 2.

Examples:

    # one-off snapshot for two articles
    python examples/wildberries/price_history.py 220745754 305466884

    # write to a specific db and alert on >=5% drop
    python examples/wildberries/price_history.py 220745754 \\
        --db data/wb_history.sqlite --alert-pct 5

    # see the full history of an article
    python examples/wildberries/price_history.py --show 220745754

Exit codes:
    0  — snapshot written, no alert
    1  — at least one article not found
    2  — alert condition met (price drop / out-of-stock transition)
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from claude_agent.integrations.wildberries import WildberriesClient

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
    id              INTEGER NOT NULL,
    ts              TEXT    NOT NULL,
    name            TEXT,
    brand           TEXT,
    price_basic_kop INTEGER,
    price_sale_kop  INTEGER,
    total_quantity  INTEGER,
    review_rating   REAL,
    feedbacks       INTEGER,
    PRIMARY KEY (id, ts)
);
CREATE INDEX IF NOT EXISTS idx_snapshots_id ON snapshots(id, ts DESC);
"""


def _open(db: Path) -> sqlite3.Connection:
    db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db)
    conn.executescript(SCHEMA)
    conn.row_factory = sqlite3.Row
    return conn


def _last(conn: sqlite3.Connection, nm: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM snapshots WHERE id=? ORDER BY ts DESC LIMIT 1", (nm,)
    ).fetchone()


def cmd_snapshot(args: argparse.Namespace) -> int:
    wb = WildberriesClient(dest=args.dest)
    products = wb.get_products(args.articles)
    got = {p.id for p in products}
    missing = set(args.articles) - got

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    alerts: list[str] = []

    with closing(_open(args.db)) as conn:
        for p in products:
            prev = _last(conn, p.id)
            conn.execute(
                "INSERT OR REPLACE INTO snapshots VALUES (?,?,?,?,?,?,?,?,?)",
                (p.id, now, p.name, p.brand,
                 p.price_basic_kop, p.price_sale_kop,
                 p.total_quantity, p.review_rating, p.feedbacks),
            )

            # Alert: price drop in percent
            if prev and prev["price_sale_kop"] and p.price_sale_kop:
                drop_pct = 100.0 * (1 - p.price_sale_kop / prev["price_sale_kop"])
                if drop_pct >= args.alert_pct:
                    alerts.append(
                        f"🔻 nm={p.id} {p.name[:50]} "
                        f"{prev['price_sale_kop']/100:.2f}₽ → {p.price_sale_rub:.2f}₽ "
                        f"(-{drop_pct:.1f}%)"
                    )

            # Alert: stock transitions across zero
            if prev:
                was, now_q = prev["total_quantity"], p.total_quantity
                if was > 0 and now_q == 0:
                    alerts.append(f"⛔ nm={p.id} {p.name[:50]} OUT OF STOCK")
                elif was == 0 and now_q > 0:
                    alerts.append(f"🟢 nm={p.id} {p.name[:50]} BACK IN STOCK ({now_q} pcs)")

            if args.verbose:
                print(
                    f"saved nm={p.id:>10} sale={p.price_sale_rub:>8.2f}₽ "
                    f"stock={p.total_quantity:>4}  {p.name[:50]}"
                )
        conn.commit()

    for line in alerts:
        print(line)
    for nm in missing:
        print(f"⚠ nm={nm} not found", file=sys.stderr)

    if alerts:
        return 2
    if missing:
        return 1
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    with closing(_open(args.db)) as conn:
        rows = conn.execute(
            "SELECT ts, name, price_basic_kop, price_sale_kop, total_quantity "
            "FROM snapshots WHERE id=? ORDER BY ts ASC",
            (args.show,),
        ).fetchall()
    if not rows:
        print(f"no history for nm={args.show} in {args.db}")
        return 1
    print(f"# history for nm={args.show} ({rows[0]['name']})")
    print(f"# {'ts':<20} {'basic₽':>10} {'sale₽':>10} {'stock':>6}")
    for r in rows:
        print(
            f"  {r['ts']:<20} "
            f"{r['price_basic_kop']/100:>10.2f} "
            f"{r['price_sale_kop']/100:>10.2f} "
            f"{r['total_quantity']:>6}"
        )
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("articles", nargs="*", type=int, help="WB article numbers (nm)")
    ap.add_argument("--db", type=Path, default=Path("wb_history.sqlite"))
    ap.add_argument("--alert-pct", type=float, default=5.0,
                    help="Alert if sale price drops by >= this %% (default 5)")
    ap.add_argument("--dest", type=int, default=-1257786)
    ap.add_argument("--verbose", "-v", action="store_true")
    ap.add_argument("--show", type=int, metavar="NM",
                    help="Print the price history for one article, then exit")
    args = ap.parse_args()

    if args.show:
        return cmd_show(args)
    if not args.articles:
        ap.error("at least one article number required (or use --show)")
    return cmd_snapshot(args)


if __name__ == "__main__":
    sys.exit(main())
