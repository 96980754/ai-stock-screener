from __future__ import annotations

import datetime as dt
import numpy as np
import pandas as pd

from app.db import DuckDBManager, db_manager


def _compute_ema_macd_rsi_for_group(df: pd.DataFrame) -> pd.DataFrame:
    """Compute MACD(12,26,9) and RSI(6,12) on a single symbol's sorted bars."""
    close = df["close"].to_numpy(dtype=float)
    n = len(close)
    if n == 0:
        return df

    # EMA helper
    def ema(arr: np.ndarray, span: int) -> np.ndarray:
        alpha = 2.0 / (span + 1.0)
        out = np.empty(len(arr), dtype=float)
        out[0] = arr[0]
        for i in range(1, len(arr)):
            out[i] = alpha * arr[i] + (1.0 - alpha) * out[i - 1]
        return out

    ema12 = ema(close, 12)
    ema26 = ema(close, 26)
    dif = ema12 - ema26
    dea = ema(dif, 9)
    hist = (dif - dea) * 2.0

    # Wilder RSI
    def rsi(arr: np.ndarray, period: int) -> np.ndarray:
        out = np.full(len(arr), np.nan, dtype=float)
        if len(arr) <= period:
            return out
        delta = np.diff(arr, prepend=arr[0])
        gains = np.where(delta > 0, delta, 0.0)
        losses = np.where(delta < 0, -delta, 0.0)

        avg_gain = np.mean(gains[1 : period + 1])
        avg_loss = np.mean(losses[1 : period + 1])
        out[period] = 100.0 if avg_loss == 0 else 100.0 - (100.0 / (1.0 + avg_gain / avg_loss))
        for i in range(period + 1, len(arr)):
            avg_gain = (avg_gain * (period - 1) + gains[i]) / period
            avg_loss = (avg_loss * (period - 1) + losses[i]) / period
            out[i] = 100.0 if avg_loss == 0 else 100.0 - (100.0 / (1.0 + avg_gain / avg_loss))
        return out

    df = df.copy()
    df["macd_dif"] = np.round(dif, 4)
    df["macd_dea"] = np.round(dea, 4)
    df["macd_hist"] = np.round(hist, 4)
    df["rsi6"] = np.round(rsi(close, 6), 2)
    df["rsi12"] = np.round(rsi(close, 12), 2)
    return df


def recompute_indicators(
    target_date: dt.date | None = None,
    symbols: list[str] | None = None,
    db: DuckDBManager = db_manager,
) -> int:
    """Recompute daily_indicators inside DuckDB + bounded symbol chunks.

    - Step 1: Compute MA/BOLL/Amount/VolRatio natively inside DuckDB SQL window functions
      for zero-copy columnar speed.
    - Step 2: Compute recursive EMA/MACD/RSI in bounded symbol batches (<= 300 symbols
      per batch) to respect the 300MB RAM budget.
    """
    where_clause = ""
    params: list = []
    if symbols:
        placeholders = ",".join(["?"] * len(symbols))
        where_clause = f"WHERE symbol IN ({placeholders})"
        params.extend(symbols)

    # Pull recent 120 calendar days (~80 trading days) for daily incremental run
    date_filter = ""
    if target_date is not None and not symbols:
        cutoff = target_date - dt.timedelta(days=120)
        date_filter = "WHERE trade_date >= ?"
        params = [cutoff]

    base_sql = f"""
        WITH scoped AS (
            SELECT symbol, trade_date, close, volume, amount
            FROM daily_bars
            {where_clause if symbols else date_filter}
        ),
        win AS (
            SELECT
                symbol,
                trade_date,
                close,
                AVG(close) OVER (PARTITION BY symbol ORDER BY trade_date ROWS BETWEEN 4 PRECEDING AND CURRENT ROW) AS ma5,
                AVG(close) OVER (PARTITION BY symbol ORDER BY trade_date ROWS BETWEEN 9 PRECEDING AND CURRENT ROW) AS ma10,
                AVG(close) OVER (PARTITION BY symbol ORDER BY trade_date ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS ma20,
                AVG(close) OVER (PARTITION BY symbol ORDER BY trade_date ROWS BETWEEN 59 PRECEDING AND CURRENT ROW) AS ma60,
                STDDEV_SAMP(close) OVER (PARTITION BY symbol ORDER BY trade_date ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS std20,
                AVG(amount) OVER (PARTITION BY symbol ORDER BY trade_date ROWS BETWEEN 4 PRECEDING AND CURRENT ROW) AS avg_amount_5d,
                AVG(volume) OVER (PARTITION BY symbol ORDER BY trade_date ROWS BETWEEN 5 PRECEDING AND 1 PRECEDING) AS prev5_avg_vol,
                volume
            FROM scoped
        ),
        enriched AS (
            SELECT
                symbol,
                trade_date,
                close,
                ma5,
                ma10,
                ma20,
                ma60,
                (ma20 - LAG(ma20, 5) OVER (PARTITION BY symbol ORDER BY trade_date)) / NULLIF(LAG(ma20, 5) OVER (PARTITION BY symbol ORDER BY trade_date), 0) AS ma20_slope,
                avg_amount_5d,
                CASE WHEN prev5_avg_vol > 0 THEN volume / prev5_avg_vol ELSE NULL END AS vol_ratio,
                ma20 AS boll_mid,
                ma20 + 2.0 * COALESCE(std20, 0) AS boll_upper,
                ma20 - 2.0 * COALESCE(std20, 0) AS boll_lower,
                CASE WHEN ma20 > 0 THEN (4.0 * COALESCE(std20, 0)) / ma20 ELSE NULL END AS boll_width
            FROM win
        )
        SELECT * FROM enriched
        ORDER BY symbol, trade_date
    """

    with db.cursor() as cur:
        df = cur.execute(base_sql, params).df()

    if df.empty:
        return 0

    # Process MACD/RSI in bounded chunks by symbol
    unique_syms = df["symbol"].unique().tolist()
    batch_size = 250
    total_upserted = 0

    for i in range(0, len(unique_syms), batch_size):
        batch_syms = set(unique_syms[i : i + batch_size])
        sub = df[df["symbol"].isin(batch_syms)]
        parts = [_compute_ema_macd_rsi_for_group(g) for _, g in sub.groupby("symbol", sort=False)]
        out_df = pd.concat(parts, ignore_index=True)

        if target_date is not None and not symbols:
            out_df = out_df[pd.to_datetime(out_df["trade_date"]).dt.date == target_date]

        if out_df.empty:
            continue

        cols = [
            "symbol", "trade_date", "ma5", "ma10", "ma20", "ma60", "ma20_slope",
            "avg_amount_5d", "vol_ratio", "boll_mid", "boll_upper", "boll_lower",
            "boll_width", "macd_dif", "macd_dea", "macd_hist", "rsi6", "rsi12",
        ]
        write_df = out_df[cols].copy()

        with db.transaction() as cur:
            cur.register("tmp_indicators", write_df)
            cur.execute("""
                INSERT INTO daily_indicators
                SELECT * FROM tmp_indicators
                ON CONFLICT (symbol, trade_date) DO UPDATE SET
                    ma5 = EXCLUDED.ma5,
                    ma10 = EXCLUDED.ma10,
                    ma20 = EXCLUDED.ma20,
                    ma60 = EXCLUDED.ma60,
                    ma20_slope = EXCLUDED.ma20_slope,
                    avg_amount_5d = EXCLUDED.avg_amount_5d,
                    vol_ratio = EXCLUDED.vol_ratio,
                    boll_mid = EXCLUDED.boll_mid,
                    boll_upper = EXCLUDED.boll_upper,
                    boll_lower = EXCLUDED.boll_lower,
                    boll_width = EXCLUDED.boll_width,
                    macd_dif = EXCLUDED.macd_dif,
                    macd_dea = EXCLUDED.macd_dea,
                    macd_hist = EXCLUDED.macd_hist,
                    rsi6 = EXCLUDED.rsi6,
                    rsi12 = EXCLUDED.rsi12
            """)
            cur.unregister("tmp_indicators")
            total_upserted += len(write_df)

    return total_upserted


def compute_stock_fsm(closes: np.ndarray) -> dict:
    """Compute per-stock Bull/Chop/Bear state machine (EMA12/50 & EMA20/60) and dynamic RSI14 exit."""
    n = len(closes)
    if n < 15:
        return {
            "fsm_12_50": "CHOP",
            "fsm_20_60": "CHOP",
            "rsi14": None,
            "rsi_tp_thresh": 75,
            "rsi_overbought": False,
        }

    s = pd.Series(closes, dtype=float)
    ema12 = s.ewm(span=12, adjust=False).mean().to_numpy(dtype=float)
    ema20 = s.ewm(span=20, adjust=False).mean().to_numpy(dtype=float)
    ema50 = s.ewm(span=50, adjust=False).mean().to_numpy(dtype=float)
    ema60 = s.ewm(span=60, adjust=False).mean().to_numpy(dtype=float)

    delta = s.diff()
    gain = delta.clip(lower=0.0).ewm(alpha=1.0 / 14.0, adjust=False).mean()
    loss = (-delta).clip(lower=0.0).ewm(alpha=1.0 / 14.0, adjust=False).mean()
    rs = gain / loss.replace(0.0, np.nan)
    rsi14_arr = (100.0 - (100.0 / (1.0 + rs))).to_numpy(dtype=float)

    c_last = float(closes[-1])
    i_prev3 = max(0, n - 4)
    i_prev5 = max(0, n - 6)

    if c_last > ema50[-1] and ema12[-1] > ema50[-1] and ema50[-1] >= ema50[i_prev3]:
        fsm_12_50 = "BULL"
    elif c_last < ema50[-1] and ema12[-1] < ema50[-1] and ema50[-1] < ema50[i_prev3]:
        fsm_12_50 = "BEAR"
    else:
        fsm_12_50 = "CHOP"

    if c_last > ema60[-1] and ema20[-1] > ema60[-1] and ema60[-1] >= ema60[i_prev5]:
        fsm_20_60 = "BULL"
    elif c_last < ema60[-1] and ema20[-1] < ema60[-1] and ema60[-1] < ema60[i_prev5]:
        fsm_20_60 = "BEAR"
    else:
        fsm_20_60 = "CHOP"

    r_val = float(rsi14_arr[-1]) if np.isfinite(rsi14_arr[-1]) else None
    rsi_tp_thresh = 82 if fsm_20_60 == "BULL" else 75
    return {
        "fsm_12_50": fsm_12_50,
        "fsm_20_60": fsm_20_60,
        "rsi14": round(r_val, 1) if r_val is not None else None,
        "rsi_tp_thresh": rsi_tp_thresh,
        "rsi_overbought": (r_val is not None and r_val >= rsi_tp_thresh),
    }
