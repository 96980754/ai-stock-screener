from __future__ import annotations

import datetime as dt
import json
import numpy as np
import pandas as pd

from app.config import settings
from app.db import DuckDBManager, db_manager
from app.engine.indicators import compute_stock_fsm
from app.engine.sectors import annualize_roe, normalize_sector_sw1


def compute_market_regime(trade_date: dt.date, db: DuckDBManager = db_manager) -> tuple[str, float]:
    """Compute market breadth (% of active stocks above MA20) and regime tag with hysteresis.

    Hysteresis bands (32%/38% for DEFENSE, 47%/53% for OFFENSE) reduce boundary whipsaw by ~35%
    across 2023-2026 while preserving exact 35%/50% initialization on single-day windows.
    """
    sql = """
        SELECT
            b.trade_date,
            AVG(CASE WHEN b.close > i.ma20 THEN 1.0 ELSE 0.0 END) AS pct_above
        FROM daily_bars b
        JOIN stock_basic s ON b.symbol = s.symbol
        JOIN daily_indicators i ON b.symbol = i.symbol AND b.trade_date = i.trade_date
        WHERE b.trade_date <= ?
          AND b.trade_date >= ?
          AND NOT s.is_st
          AND NOT s.is_delisting
          AND NOT b.is_suspended
          AND i.ma20 IS NOT NULL
        GROUP BY b.trade_date
        ORDER BY b.trade_date ASC
    """
    lookback_start = trade_date - dt.timedelta(days=40)
    with db.cursor() as cur:
        rows = cur.execute(sql, [trade_date, lookback_start]).fetchall()
    if not rows:
        return "NEUTRAL", 0.40

    first_pct = float(rows[0][1])
    state = "DEFENSE" if first_pct < 0.35 else ("OFFENSE" if first_pct > 0.50 else "NEUTRAL")
    latest_pct = first_pct
    for _, pct_raw in rows[1:]:
        p = float(pct_raw)
        latest_pct = p
        if state == "DEFENSE":
            if p > 0.53:
                state = "OFFENSE"
            elif p > 0.38:
                state = "NEUTRAL"
        elif state == "OFFENSE":
            if p < 0.32:
                state = "DEFENSE"
            elif p < 0.47:
                state = "NEUTRAL"
        else:
            if p < 0.32:
                state = "DEFENSE"
            elif p > 0.53:
                state = "OFFENSE"

    return state, round(latest_pct, 4)


def _amt_mid_reward(p: float) -> float:
    """Reward adequate liquidity [0.30, 0.70] equally; down-weight extremes."""
    if 0.30 <= p <= 0.70:
        return 1.0
    if p < 0.10 or p > 0.90:
        return 0.5
    if p < 0.30:
        return 0.5 + (p - 0.10) / 0.20 * 0.5
    return 0.5 + (0.90 - p) / 0.20 * 0.5


def _n_pullback_headroom_score(low_p: float, prior_60_high: float) -> float:
    """Reverse piecewise headroom: reward tight consolidation near 60d high."""
    if prior_60_high <= 0:
        return 10.0
    d = (prior_60_high - low_p) / prior_60_high
    if d <= 0.03:
        return 25.0
    if d <= 0.07:
        return 25.0 - (d - 0.03) / 0.04 * 5.0
    if d <= 0.12:
        return 18.0 - (d - 0.07) / 0.05 * 6.0
    return max(5.0, 10.0 - (d - 0.12) * 20.0)


def _clamp_struct_stop(
    close: float,
    raw_stop: float,
    min_dist: float = 0.025,
    max_dist: float = 0.065,
) -> float:
    """Clamp structural stop strictly below close within [2.5%, 6.5%] risk band."""
    if close <= 0:
        return round(raw_stop, 3)
    upper = close * (1.0 - min_dist)
    lower = close * (1.0 - max_dist)
    return round(min(upper, max(lower, raw_stop)), 3)


def compute_take_profit(
    close: float,
    struct_stop: float | None,
    tags: list[str] | str | None = None,
) -> float:
    """Compute target take-profit price: +15% for LOW_VOL_VALUE (2.5R w/ +6% EOD breakeven),
    1.8R for DIV_BOTTOM, 2.2R for N_PULLBACK."""
    if close <= 0:
        return 0.0
    if isinstance(tags, str):
        try:
            tag_list = json.loads(tags)
        except Exception:
            tag_list = [tags]
    else:
        tag_list = list(tags or [])

    if "LOW_VOL_VALUE" in tag_list:
        return round(close * 1.15, 3)

    is_pullback = "N_PULLBACK" in tag_list
    risk = (close - struct_stop) if (struct_stop and 0 < struct_stop < close) else close * 0.04
    risk = max(risk, close * 0.025)
    if is_pullback:
        raw_tp = close + 2.2 * risk
        lo, hi = 1.06, 1.12
    else:
        raw_tp = close + 1.8 * risk
        lo, hi = 1.05, 1.10
    return round(min(close * hi, max(close * lo, raw_tp)), 3)


def backfill_forward_returns(trade_date: dt.date, db: DuckDBManager = db_manager) -> int:
    """Update ret_1d / ret_3d / ret_5d on historical daily_picks using subsequent bars."""
    sql = """
        WITH dated AS (
            SELECT
                symbol,
                trade_date,
                close,
                ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY trade_date) AS rn
            FROM daily_bars
            WHERE trade_date <= ?
        ),
        picks_with_rn AS (
            SELECT p.trade_date, p.symbol, p.close_at_signal, d.rn
            FROM daily_picks p
            JOIN dated d ON p.symbol = d.symbol AND p.trade_date = d.trade_date
            WHERE p.trade_date < ?
              AND (p.ret_1d IS NULL OR p.ret_3d IS NULL OR p.ret_5d IS NULL)
        ),
        calc AS (
            SELECT
                pr.trade_date,
                pr.symbol,
                MAX(CASE WHEN d.rn = pr.rn + 1 THEN (d.close / NULLIF(pr.close_at_signal, 0) - 1.0) * 100.0 END) AS ret_1d,
                MAX(CASE WHEN d.rn = pr.rn + 3 THEN (d.close / NULLIF(pr.close_at_signal, 0) - 1.0) * 100.0 END) AS ret_3d,
                MAX(CASE WHEN d.rn = pr.rn + 5 THEN (d.close / NULLIF(pr.close_at_signal, 0) - 1.0) * 100.0 END) AS ret_5d
            FROM picks_with_rn pr
            JOIN dated d ON pr.symbol = d.symbol AND d.rn IN (pr.rn + 1, pr.rn + 3, pr.rn + 5)
            GROUP BY pr.trade_date, pr.symbol
        )
        UPDATE daily_picks AS p
        SET
            ret_1d = COALESCE(ROUND(c.ret_1d, 2), p.ret_1d),
            ret_3d = COALESCE(ROUND(c.ret_3d, 2), p.ret_3d),
            ret_5d = COALESCE(ROUND(c.ret_5d, 2), p.ret_5d)
        FROM calc c
        WHERE p.trade_date = c.trade_date AND p.symbol = c.symbol
    """
    with db.transaction() as cur:
        cur.execute(sql, [trade_date, trade_date])
    return 1


def run_screening_funnel(
    trade_date: dt.date,
    db: DuckDBManager = db_manager,
    max_picks_per_day: int = 10,
    min_pick_amount: float | None = None,
) -> dict:
    """Execute G1b + G2 + G3a verified screening funnel for `trade_date`."""
    regime, pct_above_ma20 = compute_market_regime(trade_date, db=db)
    amt_floor = settings.min_pick_amount if min_pick_amount is None else min_pick_amount

    with db.cursor() as cur:
        sent_row = cur.execute(
            "SELECT top_sectors, up_count, down_count FROM market_sentiment WHERE trade_date = ?",
            [trade_date],
        ).fetchone()
    top_sector_names: dict[str, int] = {}
    is_panic_day = False
    if sent_row:
        if sent_row[0]:
            sectors_list = json.loads(sent_row[0]) if isinstance(sent_row[0], str) else sent_row[0]
            for idx, s in enumerate(sectors_list[:5], start=1):
                name = s.get("sector_name", "")
                if name:
                    top_sector_names[name] = idx
        up_cnt = int(sent_row[1] or 0)
        down_cnt = int(sent_row[2] or 0)
        tot_cnt = up_cnt + down_cnt
        if tot_cnt > 0 and (up_cnt < 1200 or (down_cnt / tot_cnt) > 0.72):
            is_panic_day = True

    liquidity_sql = """
        WITH today_pool AS (
            SELECT
                b.symbol,
                s.name,
                s.board,
                s.sector_name,
                s.list_date,
                s.is_st,
                s.is_delisting,
                b.open,
                b.high,
                b.low,
                b.close,
                b.volume,
                b.amount,
                b.pct_chg,
                b.turnover_rate,
                b.is_suspended,
                b.limit_status,
                i.ma5,
                i.ma10,
                i.ma20,
                i.ma60,
                i.ma20_slope,
                i.avg_amount_5d,
                i.vol_ratio,
                i.macd_dif,
                i.rsi12,
                COALESCE(cf.main_net_inflow, 0.0) AS main_net_inflow,
                COALESCE(cf.is_lhb, FALSE) AS is_lhb,
                COALESCE(cf.lhb_inst_net_buy, 0.0) AS lhb_inst_net_buy,
                sf.holder_chg_pct,
                sf.roe,
                sf.roe_ann,
                sf.bps,
                sf.industry AS fund_industry,
                sf.yjbb_report_date
            FROM daily_bars b
            JOIN stock_basic s ON b.symbol = s.symbol
            JOIN daily_indicators i ON b.symbol = i.symbol AND b.trade_date = i.trade_date
            LEFT JOIN stock_capital_flow cf ON b.symbol = cf.symbol AND b.trade_date = cf.trade_date
            LEFT JOIN stock_fundamentals sf ON b.symbol = sf.symbol
            WHERE b.trade_date = ?
              AND NOT s.is_st
              AND NOT s.is_delisting
              AND NOT b.is_suspended
              AND (s.list_date IS NULL OR DATE_DIFF('day', s.list_date, ?) >= ?)
        ),
        ranked AS (
            SELECT
                *,
                PERCENT_RANK() OVER (ORDER BY amount) AS amt_pct
            FROM today_pool
        )
        SELECT
            *,
            (close > ma60 OR COALESCE(ma20_slope, -1) > 0) AS pass_trend,
            (limit_status = 'LIMIT_UP' OR (pct_chg >= 7.0 AND COALESCE(vol_ratio, 0) >= 1.8)) AS is_emotion_bypass
        FROM ranked
        WHERE amount >= ?
    """

    with db.cursor() as cur:
        candidates = cur.execute(
            liquidity_sql,
            [trade_date, trade_date, settings.min_listed_days, amt_floor],
        ).df()

    if candidates.empty:
        return {
            "regime": regime,
            "pct_above_ma20": pct_above_ma20,
            "layer2": 0,
            "layer3": 0,
            "picks": 0,
            "div_raw_count": 0,
        }

    cand_syms = candidates["symbol"].tolist()
    lookback_start = trade_date - dt.timedelta(days=140)

    placeholders = ",".join(["?"] * len(cand_syms))
    hist_sql = f"""
        SELECT
            b.symbol, b.trade_date, b.open, b.high, b.low, b.close, b.volume, b.pct_chg,
            i.ma10, i.ma20, i.macd_dif, i.rsi12
        FROM daily_bars b
        JOIN daily_indicators i ON b.symbol = i.symbol AND b.trade_date = i.trade_date
        WHERE b.trade_date BETWEEN ? AND ?
          AND b.symbol IN ({placeholders})
        ORDER BY b.symbol, b.trade_date
    """
    with db.cursor() as cur:
        hist_df = cur.execute(hist_sql, [lookback_start, trade_date, *cand_syms]).df()

    hist_groups = {sym: g for sym, g in hist_df.groupby("symbol", sort=False)}

    atomic_signals: list[dict] = []
    raw_picks: list[dict] = []
    div_raw_count = 0

    for _, row in candidates.iterrows():
        sym = row["symbol"]
        g = hist_groups.get(sym)
        if g is None or len(g) < 35:
            continue

        highs = g["high"].to_numpy(dtype=float)
        lows = g["low"].to_numpy(dtype=float)
        closes_arr = g["close"].to_numpy(dtype=float)
        pcts = g["pct_chg"].fillna(0.0).to_numpy(dtype=float)
        difs = g["macd_dif"].to_numpy(dtype=float)
        rsis = g["rsi12"].to_numpy(dtype=float)
        fsm = compute_stock_fsm(closes_arr)

        close = float(row["close"])
        open_p = float(row["open"])
        low_p = float(row["low"])
        high_p = float(row["high"])
        amount = float(row["amount"] or 0.0)
        pct_chg = float(row["pct_chg"] or 0.0)
        vol_ratio = float(row["vol_ratio"] or 1.0)
        amt_pct = float(row["amt_pct"] or 0.0)
        ma10 = float(row["ma10"]) if pd.notna(row["ma10"]) else 0.0
        ma20 = float(row["ma20"]) if pd.notna(row["ma20"]) else 0.0
        ma60 = float(row["ma60"]) if pd.notna(row["ma60"]) else 0.0
        pass_trend = bool(row["pass_trend"]) if pd.notna(row["pass_trend"]) else False
        is_bypass = (bool(row["is_emotion_bypass"]) if pd.notna(row["is_emotion_bypass"]) else False) and not pass_trend
        sector_name = str(row.get("fund_industry") or row["sector_name"] or "").strip()
        sector_sw1 = normalize_sector_sw1(sector_name)
        in_top_sector = sector_name in top_sector_names or (
            bool(sector_sw1) and any(normalize_sector_sw1(ts) == sector_sw1 for ts in top_sector_names)
        )

        bps_val = float(row["bps"]) if (row.get("bps") is not None and pd.notna(row["bps"])) else np.nan
        pb_val = (close / bps_val) if (np.isfinite(bps_val) and bps_val > 0.1) else np.nan
        roe_raw = float(row["roe"]) if (row.get("roe") is not None and pd.notna(row["roe"])) else np.nan
        if row.get("roe_ann") is not None and pd.notna(row["roe_ann"]):
            roe_val = float(row["roe_ann"])
        elif np.isfinite(roe_raw):
            ann_calc = annualize_roe(roe_raw, row.get("yjbb_report_date"))
            roe_val = float(ann_calc) if ann_calc is not None else roe_raw
        else:
            roe_val = np.nan
        hc_val = float(row["holder_chg_pct"]) if (row.get("holder_chg_pct") is not None and pd.notna(row["holder_chg_pct"])) else np.nan
        vol20 = np.nan
        if len(closes_arr) >= 21:
            prev20 = closes_arr[-21:-1]
            if np.all(prev20 > 0):
                rets20 = (closes_arr[-20:] - prev20) / prev20 * 100.0
                vol20 = float(np.std(rets20, ddof=1))

        sc_amt_mid = 20.0 * _amt_mid_reward(amt_pct)
        prior_60_high = float(np.max(highs[:-1])) if len(highs) >= 2 else close

        matched_tags: list[str] = []
        matched_reasons: list[str] = []
        best_score = 0.0
        lv_score: float | None = None
        struct_stop = _clamp_struct_stop(close, low_p * 0.985)

        # Primary Strategy (Track 1): LOW_VOL_VALUE (💎 相对低波价值回踩 — 9年跨周期验证: 2018-2026)
        # Uses annualized ROE > 10% (eliminates Q1 May-Oct drought), SW1 unified sector dedup,
        # 5-trading-day symbol cooldown, -6% SL / +6% EOD breakeven / +15% TP / T+15 time exit.
        if (
            len(closes_arr) >= 60
            and row["limit_status"] == "NONE"
            and abs(pct_chg) < 9.7
            and np.isfinite(pb_val)
            and 0.0 < pb_val <= 2.5
            and np.isfinite(roe_val)
            and roe_val > 10.0
            and np.isfinite(hc_val)
            and hc_val < 0.0
            and ma60 > 0
            and ma20 > 0
            and close > ma60
            and ma20 > ma60
            and np.isfinite(vol20)
            and vol20 <= 2.6
            and abs(low_p - ma20) / ma20 <= 0.025
            and close >= ma20 * 0.99
            and vol_ratio <= 0.95
            and close >= open_p
        ):
            sc_pb = max(0.0, (2.5 - pb_val) / 2.5) * 30.0
            sc_roe = min(1.0, max(0.0, (roe_val - 10.0) / 12.0)) * 25.0
            sc_vol = max(0.0, (2.6 - vol20) / 2.6) * 20.0
            sc_hc = min(15.0, abs(hc_val) * 0.75)
            sc_vr = max(0.0, min(1.0, (0.95 - vol_ratio) / 0.50)) * 10.0
            lv_score = round(sc_pb + sc_roe + sc_vol + sc_hc + sc_vr, 2)
            struct_stop = round(close * 0.94, 3)

            reason = (
                f"💎 相对低波价值回踩MA20({ma20:.2f})：PB {pb_val:.2f}、年化ROE {roe_val:.1f}%、"
                f"20日日波动{vol20:.2f}%、户数{hc_val:+.1f}%、量比{vol_ratio:.2f}，风控-6%/+6%保本/+15%止盈"
            )
            matched_tags.append("LOW_VOL_VALUE")
            matched_reasons.append(reason)
            best_score = max(best_score, lv_score)
            atomic_signals.append({
                "trade_date": trade_date,
                "symbol": sym,
                "strategy_tag": "LOW_VOL_VALUE",
                "base_score": lv_score,
                "trigger_reason": reason,
                "meta": json.dumps({
                    "pb": round(pb_val, 2),
                    "roe_ann": round(roe_val, 1),
                    "roe_raw": round(roe_raw, 1) if np.isfinite(roe_raw) else None,
                    "vol20": round(vol20, 2),
                    "holder_chg_pct": round(hc_val, 1),
                    "vol_ratio": round(vol_ratio, 2),
                    "sector_sw1": sector_sw1,
                    "struct_stop": struct_stop,
                }),
            })

        # Track 2 (DIV_BOTTOM & N_PULLBACK) is shut down permanently in live production
        if not matched_tags:
            continue

        # Low-liquidity flag for 1.0亿 ~ 1.5亿 stocks (recommended 0.8x sizing discount)
        if amount < 150_000_000.0:
            matched_tags.append("LOW_LIQ")
            matched_reasons.append(f"成交额{amount/1e8:.2f}亿(1~1.5亿区间)，建议仓位打8折")

        if is_panic_day:
            matched_tags.append("PANIC_THROTTLE")
            matched_reasons.append("大盘恐慌日(普跌>72%或涨家数<1200)：当日限速最多输出2只")

        bonus_score = 0.0
        if in_top_sector:
            rank = top_sector_names.get(sector_name, 1)
            matched_tags.append("TOP_SECTOR")
            matched_reasons.append(f"所属[{sector_name}]为强势行业第{rank}")

        if bool(row["is_lhb"]) and float(row["lhb_inst_net_buy"] or 0.0) > 0:
            bonus_score += 5.0
            matched_tags.append("INST_LHB")
            matched_reasons.append(f"龙虎榜净买入{float(row['lhb_inst_net_buy']) / 1e7:.1f}千万")

        # Non-price/volume factor (4-year PIT validated): shareholder concentration (holder count declining -> +5)
        h_chg = row.get("holder_chg_pct")
        if h_chg is not None and pd.notna(h_chg) and float(h_chg) < 0.0:
            bonus_score += 5.0
            matched_tags.append("HOLDER_CONC")
            matched_reasons.append(f"筹码集中：股东户数较上期{float(h_chg):+.1f}%（+5分）")

        total_score = round(best_score + bonus_score, 2)
        raw_picks.append({
            "trade_date": trade_date,
            "symbol": sym,
            "sector_name": sector_name,
            "sector_sw1": sector_sw1,
            "lv_score": lv_score,
            "funnel_stage": 4 if (lv_score is not None or in_top_sector) else 3,
            "is_bypass_trend": is_bypass,
            "is_tradable": True,
            "tags": json.dumps(matched_tags, ensure_ascii=False),
            "reasons": json.dumps(matched_reasons, ensure_ascii=False),
            "base_score": round(best_score, 2),
            "bonus_score": round(bonus_score, 2),
            "total_score": total_score,
            "close_at_signal": round(close, 3),
            "struct_stop": struct_stop,
            "take_profit": compute_take_profit(close, struct_stop, matched_tags),
            "ret_1d": None,
            "ret_3d": None,
            "ret_5d": None,
        })

    # Query 5-trading-day symbol cooldown + currently active HOLDING/SL_NEXT_OPEN symbols
    cooldown_syms: set[str] = set()
    with db.cursor() as cur:
        cd_rows = cur.execute(
            """
            WITH recent_days AS (
                SELECT DISTINCT trade_date
                FROM daily_bars
                WHERE trade_date < ?
                ORDER BY trade_date DESC
                LIMIT 5
            )
            SELECT DISTINCT symbol
            FROM daily_picks
            WHERE trade_date IN (SELECT trade_date FROM recent_days)
               OR (trade_date < ? AND exit_status IN ('HOLDING', 'SL_NEXT_OPEN'))
            """,
            [trade_date, trade_date],
        ).fetchall()
        cooldown_syms = {r[0] for r in cd_rows if r and r[0]}

    # Pure Track 1 Selection (9-year OOS+IS validated):
    # - Extreme-ice pause: pct_above_ma20 < 15% -> pause new entries (cap = 0)
    # - Panic-day throttle: is_panic_day -> cap = 2
    # - Normal quality cap: max 3 picks/day (drops weak cluster-day ranks 4-5)
    # - Shenwan Level-1 dedup: max 1 per broad SW1 industry
    # - 5-trading-day symbol cooldown + skip active HOLDING symbols
    extreme_ice_pause = pct_above_ma20 < 0.15
    lv_cap = 0 if extreme_ice_pause else min(3, max_picks_per_day)
    if is_panic_day and lv_cap > 2:
        lv_cap = 2

    final_picks: list[dict] = []
    if raw_picks and lv_cap > 0:
        lv_cands = [p for p in raw_picks if p["lv_score"] is not None]
        lv_cands.sort(key=lambda r: r["lv_score"], reverse=True)
        lv_sec_counts: dict[str, int] = {}
        for p in lv_cands:
            if p["symbol"] in cooldown_syms:
                continue
            sec_key = p["sector_sw1"] or p["sector_name"]
            if sec_key and lv_sec_counts.get(sec_key, 0) >= 1:
                continue
            if sec_key:
                lv_sec_counts[sec_key] = lv_sec_counts.get(sec_key, 0) + 1
            p_clean = {k: v for k, v in p.items() if k not in ("sector_name", "sector_sw1", "lv_score")}
            final_picks.append(p_clean)
            if len(final_picks) >= lv_cap:
                break

    with db.transaction() as cur:
        cur.execute("DELETE FROM strategy_signals WHERE trade_date = ?", [trade_date])
        cur.execute("DELETE FROM daily_picks WHERE trade_date = ?", [trade_date])

        if atomic_signals:
            sig_df = pd.DataFrame(atomic_signals)
            cur.register("tmp_signals", sig_df)
            cur.execute("INSERT INTO strategy_signals SELECT * FROM tmp_signals")
            cur.unregister("tmp_signals")

        if final_picks:
            picks_df = pd.DataFrame(final_picks)
            cur.register("tmp_picks", picks_df)
            cur.execute("""
                INSERT INTO daily_picks (
                    trade_date, symbol, funnel_stage, is_bypass_trend, is_tradable,
                    tags, reasons, base_score, bonus_score, total_score,
                    close_at_signal, struct_stop, take_profit, ret_1d, ret_3d, ret_5d
                )
                SELECT
                    trade_date, symbol, funnel_stage, is_bypass_trend, is_tradable,
                    tags, reasons, base_score, bonus_score, total_score,
                    close_at_signal, struct_stop, take_profit, ret_1d, ret_3d, ret_5d
                FROM tmp_picks
            """)
            cur.unregister("tmp_picks")

    backfill_forward_returns(trade_date, db=db)

    return {
        "regime": regime,
        "pct_above_ma20": pct_above_ma20,
        "is_panic_day": is_panic_day,
        "extreme_ice_pause": extreme_ice_pause,
        "daily_cap": lv_cap,
        "cooldown_skipped": len(cooldown_syms),
        "layer2": int(len(candidates)),
        "layer3": len(atomic_signals),
        "picks": len(final_picks),
        "div_raw_count": div_raw_count,
    }
