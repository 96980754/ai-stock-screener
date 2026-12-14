from __future__ import annotations

import argparse
import datetime as dt
import json

from app.db import db_manager
from app.etl.backfill import init_full_market_history
from app.etl.demo_seed import seed_demo_data
from app.etl.pipeline import PostMarketPipeline


def main() -> None:
    parser = argparse.ArgumentParser(description="A-share Workbench CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init-db", help="Initialize DuckDB schema")

    seed_p = sub.add_parser("seed-demo", help="Seed offline demo dataset")
    seed_p.add_argument("--date", type=str, default=None, help="End date YYYY-MM-DD")

    init_m = sub.add_parser("init-market", help="Backfill full real A-share market history via AKShare")
    init_m.add_argument("--date", type=str, default=None, help="Target date YYYY-MM-DD")
    init_m.add_argument("--max-stocks", type=int, default=2600, help="Top active stocks to backfill")
    init_m.add_argument("--keep-demo", action="store_true", help="Do not clear existing rows first")

    etl_p = sub.add_parser("run-etl", help="Run post-market ETL via AKShare")
    etl_p.add_argument("--date", type=str, default=None, help="Trade date YYYY-MM-DD")
    etl_p.add_argument("--bypass-calendar", action="store_true")

    args = parser.parse_args()
    db_manager.initialize()

    if args.cmd == "init-db":
        print("DuckDB initialized successfully.")
    elif args.cmd == "seed-demo":
        d = dt.date.fromisoformat(args.date) if args.date else None
        res = seed_demo_data(end_date=d, db=db_manager)
        print(json.dumps(res, ensure_ascii=False))
    elif args.cmd == "init-market":
        d = dt.date.fromisoformat(args.date) if args.date else None
        res = init_full_market_history(
            trade_date=d,
            reset_demo=not args.keep_demo,
            max_stocks=args.max_stocks,
            db=db_manager,
        )
        print(json.dumps(res, ensure_ascii=False))
    elif args.cmd == "run-etl":
        d = dt.date.fromisoformat(args.date) if args.date else dt.date.today()
        pipe = PostMarketPipeline(db=db_manager)
        res = pipe.run_full_day(d, bypass_calendar_gate=args.bypass_calendar)
        print(json.dumps(res, ensure_ascii=False))


if __name__ == "__main__":
    main()
