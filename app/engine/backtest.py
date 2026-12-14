from __future__ import annotations

import datetime as dt
import numpy as np
import pandas as pd

from app.db import DuckDBManager, db_manager
from app.engine.funnel import run_screening_funnel


def _simulate_risk_managed_exit(
    bars_slice: pd.DataFrame,
    entry_price: float,
    hard_stop_pct: float = -0.04,
    trail_activate_pct: float = 0.06,
    trail_drawdown_pct: float = 0.02,
    max_hold_days: int = 7,
    cost_pct: float = 0.15,
) -> tuple[float, str]:
    """Simulate bar-by-bar intraday exit from T+1 (entry day) through T+max_hold_days.

    A-share T+1 rule: cannot sell on T+1 (entry day); exit checks start on T+2.
    """
    stop_price = entry_price * (1.0 + hard_stop_pct)
    peak_high = entry_price
    trailing_active = False

    n = min(len(bars_slice), max_hold_days)
    for idx in range(n):
        row = bars_slice.iloc[idx]
        o = float(row["open"])
        h = float(row["high"])
        l = float(row["low"])
        c = float(row["close"])

        # Track intraday peak from entry day onwards
        if h > peak_high:
            peak_high = h
        if peak_high >= entry_price * (1.0 + trail_activate_pct):
            trailing_active = True

        # T+1 restriction: cannot sell on idx == 0 (entry day)
        if idx == 0:
            continue

        # Gap-down stop at open
        if o <= stop_price:
            return round((o / entry_price - 1.0) * 100.0 - cost_pct, 3), "HARD_STOP_OPEN"
        if l <= stop_price:
            return round((stop_price / entry_price - 1.0) * 100.0 - cost_pct, 3), "HARD_STOP"

        if trailing_active:
            trail_stop = peak_high * (1.0 - trail_drawdown_pct)
            if o <= trail_stop:
                return round((o / entry_price - 1.0) * 100.0 - cost_pct, 3), "TRAIL_OPEN"
            if l <= trail_stop:
                return round((trail_stop / entry_price - 1.0) * 100.0 - cost_pct, 3), "TRAIL_STOP"

    last_close = float(bars_slice.iloc[n - 1]["close"])
    return round((last_close / entry_price - 1.0) * 100.0 - cost_pct, 3), "TIME_EXIT"


def run_split_backtest(
    db: DuckDBManager = db_manager,
    train_ratio: float = 0.60,
    apply_open_filter: bool = True,
    skip_funnel: bool = False,
) -> dict:
    """Run full-history Train vs Out-of-Sample Blind Test comparing Fixed 5d vs Risk-Managed Exit."""
    with db.cursor() as cur:
        all_dates = [
            r[0]
            for r in cur.execute("SELECT DISTINCT trade_date FROM daily_bars ORDER BY trade_date").fetchall()
        ]

    if len(all_dates) < 80:
        raise ValueError(f"Not enough trading days ({len(all_dates)}) for split backtest")

    # Reserve 60 days for MA60 warmup, and 7 days at end for T+7 exit
    testable = all_dates[60:-7]
    split_idx = int(len(testable) * train_ratio)
    train_dates = testable[:split_idx]
    oos_dates = testable[split_idx:]

    regimes: dict[dt.date, str] = {}
    if not skip_funnel:
        for d in testable:
            st = run_screening_funnel(d, db=db, max_picks_per_day=10)
            regimes[d] = st["regime"]

    # Fetch all signals & bars for simulation
    with db.cursor() as cur:
        sig_df = cur.execute(
            """
            SELECT s.trade_date, s.symbol, s.strategy_tag, p.total_score, p.is_tradable
            FROM strategy_signals s
            JOIN daily_picks p ON s.trade_date = p.trade_date AND s.symbol = p.symbol
            WHERE s.trade_date BETWEEN ? AND ?
              AND p.is_tradable
            """,
            [testable[0], testable[-1]],
        ).df()

        bars_df = cur.execute(
            """
            SELECT symbol, trade_date, open, high, low, close
            FROM daily_bars
            WHERE trade_date >= ?
            ORDER BY symbol, trade_date
            """,
            [testable[0]],
        ).df()

    if not sig_df.empty:
        sig_df["trade_date"] = pd.to_datetime(sig_df["trade_date"]).dt.date
    if not bars_df.empty:
        bars_df["trade_date"] = pd.to_datetime(bars_df["trade_date"]).dt.date

    bars_by_sym = {sym: g.reset_index(drop=True) for sym, g in bars_df.groupby("symbol", sort=False)}
    date_pos_by_sym = {
        sym: {d: idx for idx, d in enumerate(g["trade_date"].tolist())}
        for sym, g in bars_by_sym.items()
    }

    records = []
    skipped_open_filter = 0
    for _, sr in sig_df.iterrows():
        sym = sr["symbol"]
        sig_d = sr["trade_date"]
        g = bars_by_sym.get(sym)
        pos_map = date_pos_by_sym.get(sym)
        if g is None or pos_map is None or sig_d not in pos_map:
            continue
        i0 = pos_map[sig_d]
        if i0 + 7 >= len(g):
            continue

        sig_close = float(g.iloc[i0]["close"])
        sig_low = float(g.iloc[i0]["low"])
        entry_open = float(g.iloc[i0 + 1]["open"])
        if entry_open <= 0 or sig_close <= 0:
            continue

        open_gap_pct = (entry_open / sig_close - 1.0) * 100.0
        # Exclude unbuyable limit-up open
        if open_gap_pct >= 9.5:
            continue

        # Next-day open confirmation filter: skip gap-down > 2% or open < signal day low
        if apply_open_filter and (open_gap_pct < -2.0 or entry_open < sig_low):
            skipped_open_filter += 1
            continue

        fixed_5d = (float(g.iloc[i0 + 5]["close"]) / entry_open - 1.0) * 100.0 - 0.15
        risk_ret, exit_type = _simulate_risk_managed_exit(g.iloc[i0 + 1 : i0 + 8], entry_open)

        records.append({
            "split": "TRAIN" if sig_d <= train_dates[-1] else "OOS_BLIND",
            "trade_date": sig_d,
            "symbol": sym,
            "strategy_tag": sr["strategy_tag"],
            "regime": regimes.get(sig_d, "NEUTRAL"),
            "fixed_5d": round(fixed_5d, 3),
            "risk_exit": risk_ret,
            "exit_type": exit_type,
        })

    res_df = pd.DataFrame(records)

    def summarize(sub: pd.DataFrame) -> dict:
        if sub.empty:
            return {"n": 0}
        out = {"n": int(len(sub))}
        for col in ("fixed_5d", "risk_exit"):
            s = sub[col]
            wins = s[s > 0]
            losses = s[s <= 0]
            wl = float(wins.mean() / abs(losses.mean())) if len(losses) and losses.mean() != 0 else 0.0
            out[col] = {
                "win_pct": round(float((s > 0).mean() * 100.0), 1),
                "avg_pct": round(float(s.mean()), 2),
                "med_pct": round(float(s.median()), 2),
                "wl_ratio": round(wl, 2),
            }
        return out

    report = {
        "total_days": len(all_dates),
        "train_range": [str(train_dates[0]), str(train_dates[-1]), len(train_dates)],
        "oos_range": [str(oos_dates[0]), str(oos_dates[-1]), len(oos_dates)],
        "skipped_by_open_filter": skipped_open_filter,
        "splits": {},
    }
    for sp in ("TRAIN", "OOS_BLIND"):
        sp_df = res_df[res_df["split"] == sp] if not res_df.empty else pd.DataFrame()
        by_tag = {}
        if not sp_df.empty:
            for tag, g in sp_df.groupby("strategy_tag"):
                by_tag[tag] = summarize(g)
        report["splits"][sp] = {
            "overall": summarize(sp_df),
            "by_strategy": by_tag,
        }

    return report
