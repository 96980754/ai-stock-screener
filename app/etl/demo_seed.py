from __future__ import annotations

import datetime as dt
import json
import numpy as np
import pandas as pd

from app.db import DuckDBManager, db_manager
from app.engine.funnel import run_screening_funnel
from app.engine.indicators import recompute_indicators
from app.etl.pipeline import _record_job_run


SECTORS = [
    ("BK0428", "半导体"),
    ("BK0475", "算力芯片"),
    ("BK0732", "人形机器人"),
    ("BK0486", "低空经济"),
    ("BK0457", "新能源车"),
    ("BK0429", "证券"),
]

STOCK_UNIVERSE = [
    ("603986.SH", "兆易创新", "SH", "MAIN", "BK0428", "半导体", 6.8e10),
    ("688981.SH", "中芯国际", "SH", "STAR", "BK0428", "半导体", 1.8e11),
    ("002371.SZ", "北方华创", "SZ", "MAIN", "BK0428", "半导体", 1.4e11),
    ("300308.SZ", "中际旭创", "SZ", "CHINEXT", "BK0475", "算力芯片", 1.3e11),
    ("000977.SZ", "浪潮信息", "SZ", "MAIN", "BK0475", "算力芯片", 6.5e10),
    ("688256.SH", "寒武纪", "SH", "STAR", "BK0475", "算力芯片", 1.6e11),
    ("002050.SZ", "三花智控", "SZ", "MAIN", "BK0732", "人形机器人", 8.2e10),
    ("601689.SH", "拓普集团", "SH", "MAIN", "BK0732", "人形机器人", 7.4e10),
    ("300124.SZ", "汇川技术", "SZ", "CHINEXT", "BK0732", "人形机器人", 1.5e11),
    ("002085.SZ", "万丰奥威", "SZ", "MAIN", "BK0486", "低空经济", 3.6e10),
    ("688297.SH", "中无人机", "SH", "STAR", "BK0486", "低空经济", 2.8e10),
    ("300750.SZ", "宁德时代", "SZ", "CHINEXT", "BK0457", "新能源车", 9.8e11),
    ("002594.SZ", "比亚迪", "SZ", "MAIN", "BK0457", "新能源车", 6.2e11),
    ("600030.SH", "中信证券", "SH", "MAIN", "BK0429", "证券", 3.4e11),
    ("300059.SZ", "东方财富", "SZ", "CHINEXT", "BK0429", "证券", 3.1e11),
    ("601162.SH", "天风证券", "SH", "MAIN", "BK0429", "证券", 4.1e10),
    ("000001.SZ", "平安银行", "SZ", "MAIN", "BK0429", "证券", 2.2e11),
    ("600519.SH", "贵州茅台", "SH", "MAIN", "BK0457", "新能源车", 1.9e12),
    ("002475.SZ", "立讯精密", "SZ", "MAIN", "BK0475", "算力芯片", 2.7e11),
    ("300274.SZ", "阳光电源", "SZ", "CHINEXT", "BK0457", "新能源车", 1.5e11),
]


def _recent_weekdays(end_date: dt.date, count: int) -> list[dt.date]:
    days: list[dt.date] = []
    cur = end_date
    while len(days) < count:
        if cur.weekday() < 5:
            days.append(cur)
        cur -= dt.timedelta(days=1)
    return list(reversed(days))


def seed_demo_data(end_date: dt.date | None = None, db: DuckDBManager = db_manager) -> dict:
    """Populate realistic 135-trading-day A-share dataset for instant offline testing & review."""
    end_d = end_date or dt.date(2026, 11, 30)
    trade_dates = _recent_weekdays(end_d, 135)
    rng = np.random.default_rng(42)

    stocks_rows = []
    for sym, name, market, board, sec_code, sec_name, mcap in STOCK_UNIVERSE:
        stocks_rows.append({
            "symbol": sym,
            "name": name,
            "market": market,
            "board": board,
            "sector_code": sec_code,
            "sector_name": sec_name,
            "list_date": dt.date(2018, 5, 1),
            "is_st": False,
            "is_delisting": False,
            "float_mkt_cap": mcap,
            "risk_flags": "[]",
        })

    bars_rows = []
    for idx, (sym, _name, _m, board, _sc, _sn, _mc) in enumerate(STOCK_UNIVERSE):
        base_price = 20.0 + idx * 4.5
        prices = [base_price]
        for day_i in range(1, len(trade_dates)):
            drift = 0.0012 if idx < 14 else -0.0002
            shock = float(rng.normal(drift, 0.018))
            prices.append(max(5.0, prices[-1] * (1.0 + shock)))

        # Craft explicit pattern signatures at the tail so all 4 strategies trigger naturally
        if idx in (0, 3, 13):  # BREAKOUT on last day
            plateau = max(prices[-22:-1])
            prices[-3] = plateau * 0.97
            prices[-2] = plateau * 0.985
            prices[-1] = plateau * 1.045
        elif idx in (1, 6, 10):  # LOW_VOL_VALUE (gentle low-vol uptrend pulling back to MA20)
            base_lv = 12.0 + idx * 0.5
            for k in range(len(prices)):
                prices[k] = base_lv + k * 0.08
            ma20_est = float(np.mean(prices[-20:]))
            prices[-1] = ma20_est * 1.005
        elif idx in (2, 7, 14):  # BOLL_SQUEEZE
            anchor = float(np.mean(prices[-30:-18]))
            for k in range(-22, -1):
                prices[k] = anchor * (1.0 + float(rng.normal(0, 0.003)))
            prices[-1] = anchor * 1.018
        elif idx in (4, 8):  # DIV_BOTTOM
            for k in range(-32, -20):
                prices[k] = prices[-33] * (1.0 - 0.008 * (k + 33))
            low1 = min(prices[-32:-18])
            for k in range(-18, -3):
                prices[k] = low1 * 1.04
            prices[-3] = low1 * 0.992
            prices[-2] = low1 * 0.990
            prices[-1] = low1 * 1.025

        for day_i, d in enumerate(trade_dates):
            close_p = round(float(prices[day_i]), 2)
            prev_c = round(float(prices[day_i - 1]), 2) if day_i > 0 else round(close_p * 0.99, 2)
            pct = round((close_p / prev_c - 1.0) * 100.0, 2)
            open_p = round(prev_c * (1.0 + float(rng.normal(0, 0.006))), 2)
            if idx in (1, 6, 10) and day_i == len(trade_dates) - 1:
                low_p = round(close_p * 0.992, 2)
                open_p = round(close_p * 0.996, 2)
            else:
                low_p = round(min(open_p, close_p) * (1.0 - abs(float(rng.normal(0, 0.007)))), 2)
            high_p = round(max(open_p, close_p) * (1.0 + abs(float(rng.normal(0, 0.008)))), 2)

            vol_mult = 1.0
            if day_i == len(trade_dates) - 1:
                if idx in (0, 3, 13):
                    vol_mult = 2.35
                elif idx in (1, 6, 10):
                    vol_mult = 0.72
            vol = round(float(12_000_000 + idx * 900_000) * vol_mult * float(rng.uniform(0.85, 1.15)), 0)
            amt = round(vol * close_p, 2)
            limit_status = "LIMIT_UP" if (idx == 15 and day_i == len(trade_dates) - 1) else "NONE"
            if limit_status == "LIMIT_UP":
                close_p = round(prev_c * 1.10, 2)
                high_p = close_p
                pct = 10.0

            bars_rows.append({
                "symbol": sym,
                "trade_date": d,
                "open": open_p,
                "high": high_p,
                "low": low_p,
                "close": close_p,
                "prev_close": prev_c,
                "volume": vol,
                "amount": amt,
                "pct_chg": pct,
                "turnover_rate": round(float(rng.uniform(1.8, 7.5)), 2),
                "is_suspended": False,
                "limit_status": limit_status,
            })

    stocks_df = pd.DataFrame(stocks_rows)
    bars_df = pd.DataFrame(bars_rows)

    fund_rows = []
    for idx in (1, 6, 10):
        sym = stocks_rows[idx]["symbol"]
        last_close = float(bars_rows[(idx + 1) * len(trade_dates) - 1]["close"])
        fund_rows.append({
            "symbol": sym,
            "holders": 45000 + idx * 1000,
            "holder_chg_pct": -8.5,
            "gdhs_ann_date": end_date - dt.timedelta(days=15),
            "roe": 11.5 + idx * 0.3,
            "roe_ann": round((11.5 + idx * 0.3) * 4.0 / 3.0, 2),
            "bps": round(last_close / 1.5, 3),
            "profit_yoy": 18.0,
            "gross_margin": 32.0,
            "industry": stocks_rows[idx]["sector_name"],
            "yjbb_report_date": dt.date(end_date.year, 9, 30),
            "yjbb_ann_date": end_date - dt.timedelta(days=20),
        })
    fund_df = pd.DataFrame(fund_rows)

    with db.transaction() as cur:
        cur.register("tmp_fund", fund_df)
        cur.execute("""
            INSERT INTO stock_fundamentals (
                symbol, holders, holder_chg_pct, gdhs_ann_date,
                roe, roe_ann, bps, profit_yoy, gross_margin, industry,
                yjbb_report_date, yjbb_ann_date, updated_at
            )
            SELECT *, CURRENT_TIMESTAMP AS updated_at FROM tmp_fund
            ON CONFLICT (symbol) DO UPDATE SET
                holders = EXCLUDED.holders,
                holder_chg_pct = EXCLUDED.holder_chg_pct,
                roe = EXCLUDED.roe,
                roe_ann = EXCLUDED.roe_ann,
                bps = EXCLUDED.bps,
                yjbb_report_date = EXCLUDED.yjbb_report_date,
                updated_at = EXCLUDED.updated_at
        """)
        cur.unregister("tmp_fund")

        cur.register("tmp_s", stocks_df)
        cur.execute("""
            INSERT INTO stock_basic (
                symbol, name, market, board, sector_code, sector_name,
                list_date, is_st, is_delisting, float_mkt_cap, risk_flags, updated_at
            )
            SELECT *, CURRENT_TIMESTAMP AS updated_at FROM tmp_s
            ON CONFLICT (symbol) DO UPDATE SET
                name = EXCLUDED.name,
                sector_code = EXCLUDED.sector_code,
                sector_name = EXCLUDED.sector_name,
                float_mkt_cap = EXCLUDED.float_mkt_cap,
                updated_at = EXCLUDED.updated_at
        """)
        cur.unregister("tmp_s")

        cur.register("tmp_b", bars_df)
        cur.execute("""
            INSERT INTO daily_bars
            SELECT * FROM tmp_b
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
        cur.unregister("tmp_b")

    # Seed sentiment for recent 10 trading days & capital flow for last day
    top_sectors = [
        {"sector_code": "BK0428", "sector_name": "半导体", "pct_chg": 3.85, "net_inflow": 5840000000, "leader_symbol": "603986.SH", "leader_name": "兆易创新"},
        {"sector_code": "BK0475", "sector_name": "算力芯片", "pct_chg": 3.12, "net_inflow": 4210000000, "leader_symbol": "300308.SZ", "leader_name": "中际旭创"},
        {"sector_code": "BK0732", "sector_name": "人形机器人", "pct_chg": 2.45, "net_inflow": 2950000000, "leader_symbol": "002050.SZ", "leader_name": "三花智控"},
        {"sector_code": "BK0486", "sector_name": "低空经济", "pct_chg": 1.78, "net_inflow": 1620000000, "leader_symbol": "002085.SZ", "leader_name": "万丰奥威"},
        {"sector_code": "BK0429", "sector_name": "证券", "pct_chg": 1.15, "net_inflow": 1150000000, "leader_symbol": "601162.SH", "leader_name": "天风证券"},
    ]

    for k, d in enumerate(trade_dates[-10:]):
        tot_amt = 1_540_000_000_000 + k * 18_000_000_000
        delta = 18_000_000_000 if k > 0 else 45_000_000_000
        with db.transaction() as cur:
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
                    top_sectors = EXCLUDED.top_sectors,
                    updated_at = EXCLUDED.updated_at
                """,
                [
                    d,
                    tot_amt,
                    delta,
                    round(delta / (tot_amt - delta) * 100.0, 2),
                    3280 + k * 20,
                    1820 - k * 15,
                    195,
                    68 + k,
                    8,
                    16,
                    round(16 / (68 + k + 16) * 100.0, 2),
                    5 + (k % 2),
                    2.65,
                    35.0,
                    json.dumps(top_sectors, ensure_ascii=False),
                ],
            )

    cf_rows = []
    for idx, (sym, *_rest) in enumerate(STOCK_UNIVERSE[:10]):
        cf_rows.append({
            "symbol": sym,
            "trade_date": end_d,
            "main_net_inflow": float(180_000_000 - idx * 15_000_000),
            "main_inflow_ratio": round(12.5 - idx * 0.8, 2),
            "is_lhb": idx in (0, 3),
            "lhb_inst_net_buy": 120_000_000.0 if idx in (0, 3) else 0.0,
            "lhb_tags": '["INST_BUY"]' if idx in (0, 3) else "[]",
        })
    cf_df = pd.DataFrame(cf_rows)
    with db.transaction() as cur:
        cur.register("tmp_cf_seed", cf_df)
        cur.execute("""
            INSERT INTO stock_capital_flow
            SELECT * FROM tmp_cf_seed
            ON CONFLICT (symbol, trade_date) DO UPDATE SET
                main_net_inflow = EXCLUDED.main_net_inflow,
                is_lhb = EXCLUDED.is_lhb,
                lhb_inst_net_buy = EXCLUDED.lhb_inst_net_buy
        """)
        cur.unregister("tmp_cf_seed")

    recompute_indicators(db=db)
    # Run funnel on last 6 days so historical markers & forward returns exist
    for d in trade_dates[-6:]:
        run_screening_funnel(d, db=db)

    _record_job_run(db, end_d, "CALENDAR_GATE", "SUCCESS", 1, 1, 5)
    _record_job_run(db, end_d, "STAGE_A", "SUCCESS", 1, len(STOCK_UNIVERSE), 120)
    _record_job_run(db, end_d, "STAGE_B", "SUCCESS", 1, len(STOCK_UNIVERSE), 85)
    _record_job_run(db, end_d, "STAGE_C", "SUCCESS", 1, len(cf_rows), 45)
    _record_job_run(db, end_d, "FUNNEL", "SUCCESS", 1, 10, 60)

    return {"trade_date": str(end_d), "stocks": len(STOCK_UNIVERSE), "days": len(trade_dates)}
