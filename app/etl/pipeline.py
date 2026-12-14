from __future__ import annotations

import datetime as dt
import json
import logging
import time
from typing import Iterable

import pandas as pd

from app.config import settings
from app.db import DuckDBManager, db_manager
from app.engine.funnel import run_screening_funnel
from app.engine.indicators import recompute_indicators
from app.etl.alerts import send_alert
from app.etl.provider import AKShareProvider, MarketDataProvider

logger = logging.getLogger(__name__)


def _record_job_run(
    db: DuckDBManager,
    trade_date: dt.date,
    stage: str,
    status: str,
    attempt_count: int = 1,
    affected_rows: int = 0,
    duration_ms: int = 0,
    error_message: str | None = None,
) -> None:
    with db.transaction() as cur:
        cur.execute(
            """
            INSERT INTO etl_job_runs (
                trade_date, stage, status, attempt_count, affected_rows,
                duration_ms, error_message, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT (trade_date, stage) DO UPDATE SET
                status = EXCLUDED.status,
                attempt_count = EXCLUDED.attempt_count,
                affected_rows = EXCLUDED.affected_rows,
                duration_ms = EXCLUDED.duration_ms,
                error_message = EXCLUDED.error_message,
                updated_at = EXCLUDED.updated_at
            """,
            [trade_date, stage, status, attempt_count, affected_rows, duration_ms, error_message],
        )


class PostMarketPipeline:
    """Post-market ETL state machine with staged retries & idempotency."""

    def __init__(
        self,
        provider: MarketDataProvider | None = None,
        db: DuckDBManager | None = None,
        max_retries: int = 5,
        retry_base_seconds: float = 180.0,
    ) -> None:
        self.provider = provider or AKShareProvider()
        self.db = db or db_manager
        self.max_retries = max_retries
        self.retry_base_seconds = retry_base_seconds

    def check_calendar_gate(self, trade_date: dt.date) -> bool:
        t0 = time.monotonic()
        try:
            is_open = self.provider.is_trading_day(trade_date)
            dur = int((time.monotonic() - t0) * 1000)
            _record_job_run(
                self.db,
                trade_date,
                "CALENDAR_GATE",
                "SUCCESS" if is_open else "SKIPPED",
                attempt_count=1,
                affected_rows=1 if is_open else 0,
                duration_ms=dur,
            )
            return is_open
        except Exception as exc:
            dur = int((time.monotonic() - t0) * 1000)
            _record_job_run(
                self.db, trade_date, "CALENDAR_GATE", "FAILED", 1, 0, dur, str(exc)
            )
            send_alert("CALENDAR_GATE 失败", f"{trade_date}: {exc}")
            raise

    def run_stage_a(self, trade_date: dt.date) -> int:
        """15:35 Stage A: full market snapshot & macro sentiment with retries."""
        t0 = time.monotonic()
        last_err: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            try:
                bundle = self.provider.fetch_daily_snapshot(trade_date)
                affected = self._persist_stage_a(bundle)
                dur = int((time.monotonic() - t0) * 1000)
                _record_job_run(
                    self.db, trade_date, "STAGE_A", "SUCCESS", attempt, affected, dur
                )
                return affected
            except Exception as exc:
                last_err = exc
                logger.warning(
                    "Stage A attempt %d/%d failed for %s: %s",
                    attempt,
                    self.max_retries,
                    trade_date,
                    exc,
                )
                if attempt < self.max_retries and self.retry_base_seconds > 0:
                    time.sleep(self.retry_base_seconds)

        dur = int((time.monotonic() - t0) * 1000)
        _record_job_run(
            self.db,
            trade_date,
            "STAGE_A",
            "FAILED",
            self.max_retries,
            0,
            dur,
            str(last_err),
        )
        send_alert("Stage A 行情快照拉取失败", f"{trade_date} 重试 {self.max_retries} 次后失败: {last_err}")
        assert last_err is not None
        raise last_err

    def _persist_stage_a(self, bundle) -> int:
        trade_date = bundle.trade_date
        stocks_df = bundle.stocks_df.copy()
        bars_df = bundle.bars_df.copy()

        # Upsert stock_basic (preserving sector_name / list_date if incoming is empty)
        if not stocks_df.empty:
            if "list_date" not in stocks_df.columns:
                stocks_df["list_date"] = None
            if "risk_flags" not in stocks_df.columns:
                stocks_df["risk_flags"] = "[]"
            cols = [
                "symbol", "name", "market", "board", "sector_code", "sector_name",
                "list_date", "is_st", "is_delisting", "float_mkt_cap", "risk_flags",
            ]
            stocks_write = stocks_df[cols].copy()
            with self.db.transaction() as cur:
                cur.register("tmp_stocks", stocks_write)
                cur.execute("""
                    INSERT INTO stock_basic (
                        symbol, name, market, board, sector_code, sector_name,
                        list_date, is_st, is_delisting, float_mkt_cap, risk_flags, updated_at
                    )
                    SELECT *, CURRENT_TIMESTAMP AS updated_at FROM tmp_stocks
                    ON CONFLICT (symbol) DO UPDATE SET
                        name = EXCLUDED.name,
                        market = EXCLUDED.market,
                        board = EXCLUDED.board,
                        sector_code = COALESCE(NULLIF(EXCLUDED.sector_code, ''), stock_basic.sector_code),
                        sector_name = COALESCE(NULLIF(EXCLUDED.sector_name, ''), stock_basic.sector_name),
                        list_date = COALESCE(EXCLUDED.list_date, stock_basic.list_date),
                        is_st = EXCLUDED.is_st,
                        is_delisting = EXCLUDED.is_delisting,
                        float_mkt_cap = COALESCE(EXCLUDED.float_mkt_cap, stock_basic.float_mkt_cap),
                        updated_at = EXCLUDED.updated_at
                """)
                cur.unregister("tmp_stocks")

        # Upsert daily_bars
        if not bars_df.empty:
            bar_cols = [
                "symbol", "trade_date", "open", "high", "low", "close", "prev_close",
                "volume", "amount", "pct_chg", "turnover_rate", "is_suspended", "limit_status",
            ]
            bars_write = bars_df[bar_cols].copy()
            with self.db.transaction() as cur:
                cur.register("tmp_bars", bars_write)
                cur.execute("""
                    INSERT INTO daily_bars
                    SELECT * FROM tmp_bars
                    ON CONFLICT (symbol, trade_date) DO UPDATE SET
                        open = EXCLUDED.open,
                        high = EXCLUDED.high,
                        low = EXCLUDED.low,
                        close = EXCLUDED.close,
                        prev_close = EXCLUDED.prev_close,
                        volume = EXCLUDED.volume,
                        amount = EXCLUDED.amount,
                        pct_chg = EXCLUDED.pct_chg,
                        turnover_rate = EXCLUDED.turnover_rate,
                        is_suspended = EXCLUDED.is_suspended,
                        limit_status = EXCLUDED.limit_status
                """)
                cur.unregister("tmp_bars")

        # Compute & upsert market_sentiment
        self._compute_and_save_sentiment(bundle)
        # Backfill T+1 open validation & T+1/T+3/T+5 returns for historical picks
        try:
            from app.engine.tracking import backfill_signal_tracking
            backfill_signal_tracking(db=self.db, lookback_days=60)
        except Exception as exc:
            logger.warning("Signal tracking backfill degraded: %s", exc)
        return len(bars_df)

    def _compute_and_save_sentiment(self, bundle) -> None:
        trade_date = bundle.trade_date
        bars_df = bundle.bars_df
        total_amount = float(bars_df["amount"].sum()) if not bars_df.empty else 0.0
        active = bars_df[~bars_df["is_suspended"]] if not bars_df.empty else bars_df

        up_count = int((active["pct_chg"] > 0).sum()) if not active.empty else 0
        down_count = int((active["pct_chg"] < 0).sum()) if not active.empty else 0
        flat_count = int((active["pct_chg"] == 0).sum()) if not active.empty else 0
        limit_up_count = int(active["limit_status"].isin(["LIMIT_UP", "ONE_WORD_UP"]).sum()) if not active.empty else 0
        limit_down_count = int(active["limit_status"].isin(["LIMIT_DOWN", "ONE_WORD_DOWN"]).sum()) if not active.empty else 0

        broken_count = int(bundle.broken_board_count or 0)
        denom = limit_up_count + broken_count
        broken_rate = round((broken_count / denom) * 100.0, 2) if denom > 0 else 0.0

        with self.db.cursor() as cur:
            prev_row = cur.execute(
                """
                SELECT trade_date, total_amount
                FROM market_sentiment
                WHERE trade_date < ?
                ORDER BY trade_date DESC
                LIMIT 1
                """,
                [trade_date],
            ).fetchone()

            prev_bar_date_row = cur.execute(
                """
                SELECT MAX(trade_date)
                FROM daily_bars
                WHERE trade_date < ?
                """,
                [trade_date],
            ).fetchone()

        prev_amount = float(prev_row[1]) if prev_row and prev_row[1] else None
        amount_delta = (total_amount - prev_amount) if prev_amount is not None else None
        amount_delta_pct = (
            round((amount_delta / prev_amount) * 100.0, 2)
            if (amount_delta is not None and prev_amount and prev_amount > 0)
            else None
        )

        # Compute yesterday's limit-up today premium
        prev_limit_up_prem = None
        if prev_bar_date_row and prev_bar_date_row[0] is not None:
            prev_d = prev_bar_date_row[0]
            with self.db.cursor() as cur:
                prem_row = cur.execute(
                    """
                    SELECT AVG(t.pct_chg)
                    FROM daily_bars y
                    JOIN daily_bars t ON y.symbol = t.symbol
                    WHERE y.trade_date = ?
                      AND t.trade_date = ?
                      AND y.limit_status IN ('LIMIT_UP', 'ONE_WORD_UP')
                      AND NOT t.is_suspended
                    """,
                    [prev_d, trade_date],
                ).fetchone()
                if prem_row and prem_row[0] is not None:
                    prev_limit_up_prem = round(float(prem_row[0]), 2)

        with self.db.transaction() as cur:
            cur.execute(
                """
                INSERT INTO market_sentiment (
                    trade_date, total_amount, amount_delta, amount_delta_pct,
                    up_count, down_count, flat_count,
                    limit_up_count, limit_down_count,
                    broken_board_count, broken_board_rate,
                    max_continuous_up, prev_limit_up_prem, promote_2_to_3_rate,
                    top_sectors, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT (trade_date) DO UPDATE SET
                    total_amount = EXCLUDED.total_amount,
                    amount_delta = EXCLUDED.amount_delta,
                    amount_delta_pct = EXCLUDED.amount_delta_pct,
                    up_count = EXCLUDED.up_count,
                    down_count = EXCLUDED.down_count,
                    flat_count = EXCLUDED.flat_count,
                    limit_up_count = EXCLUDED.limit_up_count,
                    limit_down_count = EXCLUDED.limit_down_count,
                    broken_board_count = EXCLUDED.broken_board_count,
                    broken_board_rate = EXCLUDED.broken_board_rate,
                    max_continuous_up = EXCLUDED.max_continuous_up,
                    prev_limit_up_prem = EXCLUDED.prev_limit_up_prem,
                    promote_2_to_3_rate = EXCLUDED.promote_2_to_3_rate,
                    top_sectors = EXCLUDED.top_sectors,
                    updated_at = EXCLUDED.updated_at
                """,
                [
                    trade_date,
                    total_amount,
                    amount_delta,
                    amount_delta_pct,
                    up_count,
                    down_count,
                    flat_count,
                    limit_up_count,
                    limit_down_count,
                    broken_count,
                    broken_rate,
                    bundle.max_continuous_up,
                    prev_limit_up_prem,
                    bundle.promote_2_to_3_rate,
                    json.dumps(bundle.top_sectors, ensure_ascii=False),
                ],
            )

    def detect_ex_dividend_symbols(self, trade_date: dt.date) -> list[str]:
        """Compare today's prev_close vs local previous bar close within tolerance."""
        sql = """
            WITH prev_dates AS (
                SELECT symbol, MAX(trade_date) AS prev_date
                FROM daily_bars
                WHERE trade_date < ?
                GROUP BY symbol
            ),
            compared AS (
                SELECT
                    t.symbol,
                    t.prev_close,
                    p.close AS local_prev_close
                FROM daily_bars t
                JOIN prev_dates pd ON t.symbol = pd.symbol
                JOIN daily_bars p ON p.symbol = pd.symbol AND p.trade_date = pd.prev_date
                WHERE t.trade_date = ?
                  AND t.prev_close IS NOT NULL
                  AND p.close > 0
            )
            SELECT symbol
            FROM compared
            WHERE ABS(prev_close - local_prev_close) / local_prev_close > ?
        """
        with self.db.cursor() as cur:
            rows = cur.execute(sql, [trade_date, trade_date, settings.ex_div_tolerance_ratio]).fetchall()
        return [r[0] for r in rows]

    def run_stage_b(self, trade_date: dt.date) -> int:
        """15:45 Stage B: Ex-dividend check, single-stock QFQ repair, and indicator refresh."""
        t0 = time.monotonic()
        try:
            mismatched = self.detect_ex_dividend_symbols(trade_date)
            repaired_rows = 0
            start_hist = trade_date - dt.timedelta(days=settings.history_init_days)

            for sym in mismatched:
                hist_df = self.provider.fetch_stock_history_qfq(sym, start_hist, trade_date)
                if hist_df.empty:
                    continue
                cols = [
                    "symbol", "trade_date", "open", "high", "low", "close", "prev_close",
                    "volume", "amount", "pct_chg", "turnover_rate", "is_suspended", "limit_status",
                ]
                hist_write = hist_df[cols].copy()
                with self.db.transaction() as cur:
                    cur.register("tmp_hist", hist_write)
                    cur.execute("""
                        INSERT INTO daily_bars
                        SELECT * FROM tmp_hist
                        ON CONFLICT (symbol, trade_date) DO UPDATE SET
                            open = EXCLUDED.open,
                            high = EXCLUDED.high,
                            low = EXCLUDED.low,
                            close = EXCLUDED.close,
                            prev_close = EXCLUDED.prev_close,
                            volume = EXCLUDED.volume,
                            amount = EXCLUDED.amount,
                            pct_chg = EXCLUDED.pct_chg,
                            turnover_rate = EXCLUDED.turnover_rate,
                            is_suspended = EXCLUDED.is_suspended,
                            limit_status = EXCLUDED.limit_status
                    """)
                    cur.unregister("tmp_hist")
                repaired_rows += len(hist_write)

            # Recompute indicators for repaired stocks (full) and all stocks (today)
            if mismatched:
                recompute_indicators(symbols=mismatched, db=self.db)
            ind_count = recompute_indicators(target_date=trade_date, db=self.db)

            dur = int((time.monotonic() - t0) * 1000)
            _record_job_run(
                self.db, trade_date, "STAGE_B", "SUCCESS", 1, ind_count + repaired_rows, dur
            )
            return len(mismatched)
        except Exception as exc:
            dur = int((time.monotonic() - t0) * 1000)
            _record_job_run(self.db, trade_date, "STAGE_B", "FAILED", 1, 0, dur, str(exc))
            send_alert("Stage B 前复权校验与指标计算失败", f"{trade_date}: {exc}")
            raise

    def run_stage_c(self, trade_date: dt.date) -> int:
        """16:10 Stage C: Capital flow and Dragon-Tiger List enrichment."""
        t0 = time.monotonic()
        try:
            cf_df = self.provider.fetch_capital_flow_and_lhb(trade_date)
            count = 0
            if not cf_df.empty:
                cols = [
                    "symbol", "trade_date", "main_net_inflow", "main_inflow_ratio",
                    "is_lhb", "lhb_inst_net_buy", "lhb_tags",
                ]
                cf_write = cf_df[cols].copy()
                with self.db.transaction() as cur:
                    cur.register("tmp_cf", cf_write)
                    cur.execute("""
                        INSERT INTO stock_capital_flow
                        SELECT * FROM tmp_cf
                        ON CONFLICT (symbol, trade_date) DO UPDATE SET
                            main_net_inflow = EXCLUDED.main_net_inflow,
                            main_inflow_ratio = EXCLUDED.main_inflow_ratio,
                            is_lhb = EXCLUDED.is_lhb,
                            lhb_inst_net_buy = EXCLUDED.lhb_inst_net_buy,
                            lhb_tags = EXCLUDED.lhb_tags
                    """)
                    cur.unregister("tmp_cf")
                count = len(cf_write)
            dur = int((time.monotonic() - t0) * 1000)
            _record_job_run(self.db, trade_date, "STAGE_C", "SUCCESS", 1, count, dur)
            return count
        except Exception as exc:
            dur = int((time.monotonic() - t0) * 1000)
            _record_job_run(self.db, trade_date, "STAGE_C", "FAILED", 1, 0, dur, str(exc))
            send_alert("Stage C 龙虎榜与资金流向补全失败", f"{trade_date}: {exc}")
            raise

    def run_funnel_stage(self, trade_date: dt.date) -> dict[str, int]:
        t0 = time.monotonic()
        try:
            stats = run_screening_funnel(trade_date, db=self.db)
            dur = int((time.monotonic() - t0) * 1000)
            _record_job_run(self.db, trade_date, "FUNNEL", "SUCCESS", 1, stats["picks"], dur)
            return stats
        except Exception as exc:
            dur = int((time.monotonic() - t0) * 1000)
            _record_job_run(self.db, trade_date, "FUNNEL", "FAILED", 1, 0, dur, str(exc))
            send_alert("选股漏斗执行失败", f"{trade_date}: {exc}")
            raise

    def run_full_day(
        self,
        trade_date: dt.date,
        stages: Iterable[str] | None = None,
        bypass_calendar_gate: bool = False,
    ) -> dict:
        """Run full post-market workflow or specified stages."""
        stage_set = set(stages) if stages else {"STAGE_A", "STAGE_B", "STAGE_C", "FUNNEL"}

        if not bypass_calendar_gate:
            if not self.check_calendar_gate(trade_date):
                return {"trade_date": str(trade_date), "status": "SKIPPED_NON_TRADING"}

        summary: dict[str, object] = {"trade_date": str(trade_date), "status": "SUCCESS"}
        if "STAGE_A" in stage_set:
            summary["stage_a_rows"] = self.run_stage_a(trade_date)
        if "STAGE_B" in stage_set:
            summary["stage_b_repaired"] = self.run_stage_b(trade_date)
        if "STAGE_C" in stage_set:
            summary["stage_c_rows"] = self.run_stage_c(trade_date)
        if "FUNNEL" in stage_set:
            summary["funnel"] = self.run_funnel_stage(trade_date)
        return summary
