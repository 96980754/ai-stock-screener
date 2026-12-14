from __future__ import annotations

import datetime as dt
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed

import pandas as pd

from app.db import DuckDBManager, db_manager
from app.engine.funnel import run_screening_funnel
from app.engine.indicators import recompute_indicators
from app.etl.pipeline import PostMarketPipeline, _record_job_run
from app.etl.provider import AKShareProvider

logger = logging.getLogger(__name__)


def init_full_market_history(
    trade_date: dt.date | None = None,
    reset_demo: bool = True,
    max_stocks: int = 2600,
    lookback_days: int = 190,
    workers: int = 6,
    db: DuckDBManager = db_manager,
) -> dict:
    """Initialize DuckDB with real full-market A-share data.

    1. Optionally clears synthetic demo tables (preserving user favorites/journals if desired).
    2. Runs Stage A (Sina full snapshot ~5580 stocks + THS top sectors + ZT/ZB).
    3. Populates industry sector mapping via Sina sectors.
    4. Backfills QFQ daily history for top `max_stocks` active non-ST stocks.
    5. Computes technical indicators and runs 4-layer screening funnel.
    """
    provider = AKShareProvider()
    target_d = trade_date or provider.latest_trading_day(dt.date.today())

    if reset_demo:
        with db.transaction() as cur:
            for tbl in (
                "strategy_signals",
                "daily_picks",
                "daily_indicators",
                "daily_bars",
                "stock_capital_flow",
                "market_sentiment",
                "stock_basic",
                "etl_job_runs",
            ):
                cur.execute(f"DELETE FROM {tbl}")

    pipe = PostMarketPipeline(provider=provider, db=db, max_retries=3, retry_base_seconds=5.0)
    logger.info("Fetching Stage A snapshot for %s...", target_d)
    stage_a_rows = pipe.run_stage_a(target_d)

    # Enrich sector_name from Sina industry sectors
    logger.info("Fetching Sina sector map...")
    sec_map = provider.fetch_sector_map_sina()
    if sec_map:
        sec_df = pd.DataFrame(
            [{"symbol": k, "sector_code": v[0], "sector_name": v[1]} for k, v in sec_map.items()]
        )
        with db.transaction() as cur:
            cur.register("tmp_sec_map", sec_df)
            cur.execute("""
                UPDATE stock_basic AS s
                SET sector_code = t.sector_code,
                    sector_name = t.sector_name
                FROM tmp_sec_map AS t
                WHERE s.symbol = t.symbol
            """)
            cur.unregister("tmp_sec_map")

    # Select active non-ST stocks sorted by today's turnover amount descending
    with db.cursor() as cur:
        active_rows = cur.execute(
            """
            SELECT b.symbol
            FROM daily_bars b
            JOIN stock_basic s ON b.symbol = s.symbol
            WHERE b.trade_date = ?
              AND NOT s.is_st
              AND NOT s.is_delisting
              AND NOT b.is_suspended
              AND b.amount > 0
            ORDER BY b.amount DESC
            LIMIT ?
            """,
            [target_d, max_stocks],
        ).fetchall()
    symbols = [r[0] for r in active_rows]
    logger.info("Backfilling %d active stocks (%d calendar days)...", len(symbols), lookback_days)

    start_d = target_d - dt.timedelta(days=lookback_days)
    bar_cols = [
        "symbol", "trade_date", "open", "high", "low", "close", "prev_close",
        "volume", "amount", "pct_chg", "turnover_rate", "is_suspended", "limit_status",
    ]

    def _fetch_one(sym: str) -> pd.DataFrame:
        try:
            return provider.fetch_stock_history_qfq(sym, start_d, target_d, sleep_jitter=False)
        except Exception:
            return pd.DataFrame()

    batch_frames: list[pd.DataFrame] = []
    total_bars = 0
    done_cnt = 0

    def _flush(frames: list[pd.DataFrame]) -> int:
        if not frames:
            return 0
        merged = pd.concat(frames, ignore_index=True)
        if merged.empty:
            return 0
        write_df = merged[bar_cols].copy()
        with db.transaction() as cur:
            cur.register("tmp_hist_batch", write_df)
            cur.execute("""
                INSERT INTO daily_bars
                SELECT * FROM tmp_hist_batch
                ON CONFLICT (symbol, trade_date) DO UPDATE SET
                    open = EXCLUDED.open,
                    high = EXCLUDED.high,
                    low = EXCLUDED.low,
                    close = EXCLUDED.close,
                    prev_close = EXCLUDED.prev_close,
                    volume = EXCLUDED.volume,
                    amount = EXCLUDED.amount,
                    pct_chg = EXCLUDED.pct_chg,
                    turnover_rate = COALESCE(EXCLUDED.turnover_rate, daily_bars.turnover_rate),
                    is_suspended = EXCLUDED.is_suspended
            """)
            cur.unregister("tmp_hist_batch")
        return len(write_df)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {pool.submit(_fetch_one, s): s for s in symbols}
        for fut in as_completed(futs):
            done_cnt += 1
            df = fut.result()
            if df is not None and not df.empty:
                batch_frames.append(df)
            if len(batch_frames) >= 100:
                total_bars += _flush(batch_frames)
                batch_frames.clear()
                logger.info("Progress: %d/%d stocks, %d bars saved", done_cnt, len(symbols), total_bars)

    total_bars += _flush(batch_frames)
    batch_frames.clear()

    # Re-apply today's snapshot limit_status/prev_close cleanly and run Stage C + indicators + Funnel
    logger.info("Computing technical indicators across DuckDB...")
    ind_rows = recompute_indicators(db=db)

    logger.info("Running Stage C (LHB) and 4-layer screening funnel...")
    stage_c_rows = pipe.run_stage_c(target_d)

    # Also run funnel on the last 5 trading days for historical marker context
    with db.cursor() as cur:
        recent_dates = [
            r[0]
            for r in cur.execute(
                "SELECT DISTINCT trade_date FROM daily_bars ORDER BY trade_date DESC LIMIT 5"
            ).fetchall()
        ]
    funnel_stats = {}
    for d in reversed(recent_dates):
        funnel_stats = run_screening_funnel(d, db=db)

    _record_job_run(db, target_d, "CALENDAR_GATE", "SUCCESS", 1, 1, 10)
    _record_job_run(db, target_d, "STAGE_B", "SUCCESS", 1, ind_rows, 0)
    _record_job_run(db, target_d, "FUNNEL", "SUCCESS", 1, funnel_stats.get("picks", 0), 0)

    return {
        "trade_date": str(target_d),
        "stage_a_stocks": stage_a_rows,
        "sector_mapped": len(sec_map),
        "history_stocks": len(symbols),
        "history_bars": total_bars,
        "indicator_rows": ind_rows,
        "stage_c_rows": stage_c_rows,
        "funnel": funnel_stats,
    }
