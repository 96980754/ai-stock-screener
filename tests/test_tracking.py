from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from fastapi.testclient import TestClient

import app.api.routes as routes_mod
import app.db as db_mod
import app.engine.tracking as tracking_mod
from app.db import DuckDBManager
from app.engine.funnel import _clamp_struct_stop
from app.engine.indicators import compute_stock_fsm
from app.engine.tracking import backfill_signal_tracking, classify_open_style, classify_open_verdict
from app.main import app


def test_classify_open_verdict():
    # Golden zone [-3.0%, +0.5%] and above struct_stop
    v, _, pct, dist = classify_open_verdict(10.0, 9.5, 9.95)
    assert v == "BUY_OK"
    assert pct == -0.5
    assert dist > 0
    assert classify_open_style(-0.8) == ("MILD_DIP", "微幅低开")
    assert classify_open_style(0.1) == ("FLAT", "平开")
    assert classify_open_style(1.0) == ("MILD_UP", "微幅高开")

    # High open >= +1.5% -> SKIP_HIGH
    v, _, pct, _ = classify_open_verdict(10.0, 9.5, 10.16)
    assert v == "SKIP_HIGH"
    assert pct == 1.6

    # Broken struct stop
    v, _, pct, _ = classify_open_verdict(10.0, 9.7, 9.65)
    assert v == "SKIP_BROKEN"

    # Watch zone: mild high open (+0.5%, +1.5%) -> wait for pullback
    v, _, pct, _ = classify_open_verdict(10.0, 9.5, 10.10)
    assert v == "WATCH"
    # Deep dip (-3.5%) above stop -> WATCH
    v2, _, _, _ = classify_open_verdict(10.0, 9.5, 9.65)
    assert v2 == "WATCH"


def test_clamp_struct_stop():
    # Never inverted above close (enforces >= 2.5% distance)
    assert _clamp_struct_stop(116.93, 118.20) == round(116.93 * 0.975, 3)
    # Never too wide (enforces <= 6.5% distance)
    assert _clamp_struct_stop(100.0, 77.68) == 93.5
    # Normal stop inside [2.5%, 6.5%] is preserved
    assert _clamp_struct_stop(100.0, 96.0) == 96.0


def test_compute_stock_fsm():
    import numpy as np
    # Steady uptrend -> BULL & dynamic RSI threshold 82
    up = np.linspace(10.0, 20.0, 90)
    fsm_up = compute_stock_fsm(up)
    assert fsm_up["fsm_12_50"] == "BULL"
    assert fsm_up["fsm_20_60"] == "BULL"
    assert fsm_up["rsi_tp_thresh"] == 82

    # Steady downtrend -> BEAR & strict RSI threshold 75
    dn = np.linspace(20.0, 10.0, 90)
    fsm_dn = compute_stock_fsm(dn)
    assert fsm_dn["fsm_12_50"] == "BEAR"
    assert fsm_dn["fsm_20_60"] == "BEAR"
    assert fsm_dn["rsi_tp_thresh"] == 75


def test_backfill_and_tracking_api(tmp_path: Path):
    mgr = DuckDBManager(db_path=tmp_path / "track_test.duckdb")
    mgr.initialize()

    old_db = db_mod.db_manager
    db_mod.db_manager = mgr
    tracking_mod.db_manager = mgr
    routes_mod.db_manager = mgr

    try:
        sig_date = dt.date(2026, 11, 30)
        with mgr.transaction() as cur:
            cur.execute(
                "INSERT INTO stock_basic (symbol, name, market, board, sector_name) VALUES ('000001.SZ', '平安银行', 'SZ', 'MAIN', '银行')"
            )
            # Pre-11/29 record that should be excluded from tracking overview
            cur.execute(
                """
                INSERT INTO daily_picks (
                    trade_date, symbol, funnel_stage, tags, reasons,
                    base_score, bonus_score, total_score, close_at_signal, struct_stop
                ) VALUES (?, '000001.SZ', 3, ?, '[]', 70, 10, 80, 10.0, 9.5)
                """,
                [dt.date(2026, 11, 20), json.dumps(["N_PULLBACK"])],
            )
            cur.execute(
                """
                INSERT INTO daily_picks (
                    trade_date, symbol, funnel_stage, tags, reasons,
                    base_score, bonus_score, total_score, close_at_signal, struct_stop
                ) VALUES (?, '000001.SZ', 3, ?, '[]', 70, 10, 80, 10.0, 9.5)
                """,
                [sig_date, json.dumps(["N_PULLBACK"])],
            )
            # 5 subsequent trading bars (T+1..T+5), flat open (0.0% -> BUY_OK)
            bars = [
                (dt.date(2026, 12, 1), 10.0, 10.4, 9.9, 10.3),
                (dt.date(2026, 12, 2), 10.3, 10.5, 10.1, 10.4),
                (dt.date(2026, 12, 3), 10.4, 10.7, 10.2, 10.6),
                (dt.date(2026, 12, 4), 10.6, 11.0, 10.4, 10.7),
                (dt.date(2026, 12, 7), 10.7, 10.9, 10.5, 10.8),
            ]
            for d, op, hi, lo, cl in bars:
                cur.execute(
                    """
                    INSERT INTO daily_bars (symbol, trade_date, open, high, low, close, volume, amount)
                    VALUES ('000001.SZ', ?, ?, ?, ?, ?, 1000000, 10000000)
                    """,
                    [d, op, hi, lo, cl],
                )

        res = backfill_signal_tracking(db=mgr, lookback_days=30)
        assert res["updated"] == 2

        client = TestClient(app)
        resp = client.get("/api/tracking/overview", params={"days": 20, "tag": "N_PULLBACK"})
        assert resp.status_code == 200
        data = resp.json()
        assert len(data["history"]) == 1  # 11/20 excluded
        assert data["latest_validation"]["signal_date"] == "2026-11-30"
        assert data["latest_validation"]["counts"]["BUY_OK"] == 1
        row = data["history"][0]
        assert row["open_verdict"] == "BUY_OK"
        assert row["next_open"] == 10.0
        assert row["next_open_pct"] == 0.0
        assert abs(row["ret_1d"] - 3.0) < 0.05
        assert abs(row["ret_3d"] - 6.0) < 0.05
        assert abs(row["ret_5d"] - 8.0) < 0.05
        assert abs(row["ret_since_signal"] - 8.0) < 0.05  # (10.8 / 10.0 - 1) * 100
        assert row["take_profit"] == 11.1  # N_PULLBACK 2.2R on 0.5 risk -> 10.0 + 1.1 = 11.1
        assert row["exit_status"] == "HOLDING"  # max high was 11.0 < 11.1, low never <= 9.5
        assert row["exit_label"] == "持有中"
        assert row["hit_stop_5d"] is False
        assert data["summary"]["win_rate_5d"] == 100.0

        # Now add a bar on 2026-12-08 that hits take_profit (11.1)
        with mgr.transaction() as cur:
            cur.execute(
                """
                INSERT INTO daily_bars (symbol, trade_date, open, high, low, close, volume, amount)
                VALUES ('000001.SZ', ?, 10.8, 11.3, 10.7, 11.2, 1000000, 10000000)
                """,
                [dt.date(2026, 12, 8)],
            )
        backfill_signal_tracking(db=mgr, lookback_days=30)
        row2 = client.get("/api/tracking/overview", params={"days": 20, "tag": "N_PULLBACK"}).json()["history"][0]
        assert row2["exit_status"] == "TP_HIT"
        assert row2["exit_date"] == "2026-12-08"
        assert row2["exit_label"] == "2026/12/08 达止盈位"
        assert row2["is_closed"] is True
        assert row2["exit_ret"] is not None and row2["exit_ret"] > 9.0
        assert row2["ret_since_signal"] == row2["exit_ret"]  # locked to realized TP return

        # Subsequent crash bar MUST NOT alter frozen closed trade
        with mgr.transaction() as cur:
            cur.execute(
                """
                INSERT INTO daily_bars (symbol, trade_date, open, high, low, close, volume, amount)
                VALUES ('000001.SZ', ?, 9.0, 9.1, 8.0, 8.1, 1000000, 10000000)
                """,
                [dt.date(2026, 12, 9)],
            )
        res_frozen = backfill_signal_tracking(db=mgr, lookback_days=30)
        assert res_frozen["skipped_closed"] >= 1
        row3 = client.get("/api/tracking/overview", params={"days": 20, "tag": "N_PULLBACK"}).json()["history"][0]
        assert row3["exit_status"] == "TP_HIT"
        assert row3["exit_date"] == "2026-12-08"
        assert row3["ret_since_signal"] == row2["exit_ret"]

        # Test T+15 TIME_EXIT auto-closing zombie holdings after 15 trading bars without hitting TP/SL
        with mgr.transaction() as cur:
            cur.execute(
                "INSERT INTO stock_basic (symbol, name, market, board, sector_name) VALUES ('000002.SZ', '万科A', 'SZ', 'MAIN', '地产')"
            )
            cur.execute(
                """
                INSERT INTO daily_picks (
                    trade_date, symbol, funnel_stage, tags, reasons,
                    base_score, bonus_score, total_score, close_at_signal, struct_stop
                ) VALUES (?, '000002.SZ', 3, ?, '[]', 72, 0, 72, 10.0, 9.5)
                """,
                [sig_date, json.dumps(["DIV_BOTTOM"])],
            )
            # Insert 14 drifting bars inside (9.5, 10.9) -> still HOLDING
            for k in range(1, 15):
                d_k = sig_date + dt.timedelta(days=k)
                cur.execute(
                    """
                    INSERT INTO daily_bars (symbol, trade_date, open, high, low, close, volume, amount)
                    VALUES ('000002.SZ', ?, 10.0, 10.4, 9.7, 10.2, 1000000, 10000000)
                    """,
                    [d_k],
                )

        backfill_signal_tracking(db=mgr, lookback_days=30)
        r14 = client.get("/api/tracking/overview", params={"days": 20, "tag": "DIV_BOTTOM"}).json()["history"][0]
        assert r14["exit_status"] == "HOLDING"
        assert r14["is_closed"] is False

        # Add 15th bar -> closes as TIME_EXIT at 15th bar close (10.35 -> +3.50% vs 10.0 open)
        d_15 = sig_date + dt.timedelta(days=15)
        with mgr.transaction() as cur:
            cur.execute(
                """
                INSERT INTO daily_bars (symbol, trade_date, open, high, low, close, volume, amount)
                VALUES ('000002.SZ', ?, 10.2, 10.4, 9.8, 10.35, 1000000, 10000000)
                """,
                [d_15],
            )
        backfill_signal_tracking(db=mgr, lookback_days=30)
        r15 = client.get("/api/tracking/overview", params={"days": 20, "tag": "DIV_BOTTOM"}).json()["history"][0]
        assert r15["exit_status"] == "TIME_EXIT"
        assert r15["is_closed"] is True
        assert r15["exit_label"].endswith("到期结案")
        assert abs(r15["exit_ret"] - 3.5) < 0.05
        assert r15["ret_since_signal"] == r15["exit_ret"]

        # Regression: 0-pick FUNNEL day MUST become latest_signal_date and MUST NOT fall back to stale picks
        zero_day = dt.date(2026, 12, 16)
        with mgr.transaction() as cur:
            cur.execute(
                """
                INSERT INTO etl_job_runs (trade_date, stage, status, attempt_count, affected_rows)
                VALUES (?, 'FUNNEL', 'SUCCESS', 1, 0)
                """,
                [zero_day],
            )
        r_zero = tracking_mod.refresh_next_open_validation(db=mgr, use_realtime=False)
        assert r_zero["signal_date"] == "2026-12-16"
        assert r_zero["updated"] == 0
        assert r_zero["empty_signal_day"] is True
        ov_zero = client.get("/api/tracking/overview", params={"days": 20}).json()
        assert ov_zero["latest_validation"]["signal_date"] == "2026-12-16"
        assert ov_zero["latest_validation"]["items"] == []
    finally:
        db_mod.db_manager = old_db
        tracking_mod.db_manager = old_db
        routes_mod.db_manager = old_db
        mgr.close()


def test_low_vol_value_and_defense_blocks_npb(tmp_path):
    """Verify Track-1 LOW_VOL_VALUE (-6%/+15%, SW1 mixed-taxonomy dedup, AnnROE>10%) and DEFENSE blocking N_PULLBACK."""
    from app.db import DuckDBManager
    from app.engine.funnel import compute_take_profit, run_screening_funnel
    from app.engine.indicators import recompute_indicators

    # 1. Exact +15% TP rule for LOW_VOL_VALUE (2.5R with +6% EOD breakeven protection)
    assert compute_take_profit(10.0, 9.4, ["LOW_VOL_VALUE"]) == 11.5

    mgr = DuckDBManager(db_path=tmp_path / "funnel_test.duckdb")
    mgr.initialize()
    try:
        # Build 70 trading dates ending on 2026-12-24
        dates = [dt.date(2026, 9, 1) + dt.timedelta(days=i) for i in range(70)]
        target_date = dates[-1]

        with mgr.transaction() as cur:
            # 2 same-SW1-sector LOW_VOL_VALUE stocks with MIXED Sina/Eastmoney labels ('金融行业' vs '银行Ⅱ')
            # -> must collide into SW1 '银行' and dedup to max 1!
            # 1 N_PULLBACK stock + 7 weak stocks below MA20 -> pushes regime into DEFENSE (3/10 = 30% < 35%)
            stocks = [
                ("600001.SH", "稳健银行A", "金融行业", 10.0, 12.0, 16.0, -8.0),
                ("600002.SH", "稳健银行B", "银行Ⅱ", 10.0, 10.5, 14.0, -5.0),
                ("300001.SZ", "脉冲N回踩", "科技", None, None, None, None),
                ("000101.SZ", "弱势股1", "消费", None, None, None, None),
                ("000102.SZ", "弱势股2", "消费", None, None, None, None),
                ("000103.SZ", "弱势股3", "消费", None, None, None, None),
                ("000104.SZ", "弱势股4", "消费", None, None, None, None),
                ("000105.SZ", "弱势股5", "消费", None, None, None, None),
                ("000106.SZ", "弱势股6", "消费", None, None, None, None),
                ("000107.SZ", "弱势股7", "消费", None, None, None, None),
            ]
            for sym, name, sec, bps, roe, roe_ann, hchg in stocks:
                cur.execute(
                    """
                    INSERT INTO stock_basic (symbol, name, market, board, sector_name, list_date, is_st, is_delisting)
                    VALUES (?, ?, 'SH', 'MAIN', ?, ?, FALSE, FALSE)
                    """,
                    [sym, name, sec, dt.date(2020, 1, 1)],
                )
                if bps is not None:
                    cur.execute(
                        """
                        INSERT INTO stock_fundamentals (
                            symbol, holders, holder_chg_pct, gdhs_ann_date,
                            roe, roe_ann, bps, yjbb_report_date, yjbb_ann_date
                        )
                        VALUES (?, 50000, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        [sym, hchg, dt.date(2026, 11, 1), roe, roe_ann, bps, dt.date(2026, 9, 30), dt.date(2026, 11, 1)],
                    )

            bars_rows = []
            for idx, d in enumerate(dates):
                # 600001.SH & 600002.SH: gentle uptrend 12 -> 18, low vol, last bar gently touches MA20 & closes >= open on shrunk volume
                for sym, base_px in [("600001.SH", 12.0), ("600002.SH", 13.0)]:
                    px = base_px + idx * 0.08
                    vol = 20_000_000.0
                    if idx == len(dates) - 1:
                        # Last bar: touch near MA20 (~px - 0.8), close slightly above open, vol_ratio ~0.7
                        ma20_est = base_px + (idx - 9.5) * 0.08
                        op = round(ma20_est + 0.02, 3)
                        cl = round(ma20_est + 0.15, 3)
                        lo = round(ma20_est - 0.05, 3)
                        hi = round(cl + 0.05, 3)
                        vol = 14_000_000.0
                        pct = (cl / (base_px + (idx - 1) * 0.08) - 1.0) * 100.0
                    else:
                        op = round(px - 0.03, 3)
                        cl = round(px, 3)
                        lo = round(px - 0.06, 3)
                        hi = round(px + 0.06, 3)
                        pct = 0.5
                    bars_rows.append((sym, d, op, hi, lo, cl, vol, cl * vol, pct, 1.5, False, "NONE"))

                # 300001.SZ: strong impulse 5 days ago (+7%), then shrunk pullback to MA10/MA20
                px_n = 10.0 + idx * 0.05
                vol_n = 25_000_000.0
                pct_n = 0.4
                if idx == len(dates) - 5:
                    px_n = (10.0 + (idx - 1) * 0.05) * 1.07
                    pct_n = 7.0
                    vol_n = 45_000_000.0
                elif idx > len(dates) - 5 and idx < len(dates) - 1:
                    px_n = (10.0 + (len(dates) - 6) * 0.05) * 1.06
                    pct_n = -0.3
                    vol_n = 30_000_000.0
                elif idx == len(dates) - 1:
                    px_n = (10.0 + (len(dates) - 10) * 0.05) * 1.01
                    pct_n = 0.6
                    vol_n = 15_000_000.0
                bars_rows.append((
                    "300001.SZ", d, round(px_n * 0.995, 3), round(px_n * 1.01, 3),
                    round(px_n * 0.99, 3), round(px_n, 3), vol_n, px_n * vol_n, pct_n, 2.0, False, "NONE",
                ))

                # 7 weak stocks steadily declining so 3/10 = 30% < 35% -> DEFENSE regime!
                for w_sym in ["000101.SZ", "000102.SZ", "000103.SZ", "000104.SZ", "000105.SZ", "000106.SZ", "000107.SZ"]:
                    w_px = 20.0 - idx * 0.12
                    bars_rows.append((
                        w_sym, d, round(w_px + 0.05, 3), round(w_px + 0.1, 3),
                        round(w_px - 0.1, 3), round(w_px, 3), 15_000_000.0, w_px * 15_000_000.0, -0.6, 1.0, False, "NONE",
                    ))

            cur.executemany(
                """
                INSERT INTO daily_bars (
                    symbol, trade_date, open, high, low, close, volume, amount,
                    pct_chg, turnover_rate, is_suspended, limit_status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                bars_rows,
            )

        recompute_indicators(db=mgr)
        res = run_screening_funnel(target_date, db=mgr)
        assert res["regime"] == "DEFENSE"

        with mgr.cursor() as cur:
            picks = cur.execute(
                "SELECT symbol, tags, close_at_signal, struct_stop, take_profit FROM daily_picks WHERE trade_date = ?",
                [target_date],
            ).fetchall()

        picked_syms = [p[0] for p in picks]
        # N_PULLBACK must be blocked in DEFENSE!
        assert "300001.SZ" not in picked_syms
        # Exactly 1 of the two same-sector bank LOW_VOL_VALUE stocks picked (higher ROE/holder_chg wins)
        lv_picks = [p for p in picks if "LOW_VOL_VALUE" in json.loads(p[1])]
        assert len(lv_picks) == 1
        assert lv_picks[0][0] == "600001.SH"
        close_sig, stop_p, tp_p = lv_picks[0][2], lv_picks[0][3], lv_picks[0][4]
        assert abs(stop_p - round(close_sig * 0.94, 3)) < 1e-6
        assert abs(tp_p - round(close_sig * 1.15, 3)) < 1e-6

        # 2. Verify 5-day cooldown skips 600001.SH when re-running on next trading day (lets 600002.SH take the bank slot!)
        next_d = target_date + dt.timedelta(days=1)
        with mgr.transaction() as cur:
            for sym in [s[0] for s in stocks]:
                prev_bar = cur.execute(
                    "SELECT open, high, low, close, volume, amount, pct_chg FROM daily_bars WHERE symbol = ? AND trade_date = ?",
                    [sym, target_date],
                ).fetchone()
                cur.execute(
                    """
                    INSERT INTO daily_bars (
                        symbol, trade_date, open, high, low, close, volume, amount,
                        pct_chg, turnover_rate, is_suspended, limit_status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1.5, FALSE, 'NONE')
                    """,
                    [sym, next_d, *prev_bar],
                )
        recompute_indicators(db=mgr)
        res2 = run_screening_funnel(next_d, db=mgr)
        assert res2["cooldown_skipped"] >= 1
        with mgr.cursor() as cur:
            picks2 = cur.execute("SELECT symbol FROM daily_picks WHERE trade_date = ?", [next_d]).fetchall()
        assert [p[0] for p in picks2] == ["600002.SH"]

        # 3. Verify extreme-ice pause (<15% above MA20 -> 0 picks!)
        with mgr.transaction() as cur:
            for i in range(15):
                sym = f"0002{i:02d}.SZ"
                cur.execute(
                    "INSERT INTO stock_basic (symbol, name, market, board, sector_name, list_date, is_st, is_delisting) VALUES (?, ?, 'SZ', 'MAIN', '消费', ?, FALSE, FALSE)",
                    [sym, f"冰点股{i}", dt.date(2020, 1, 1)],
                )
                cur.execute(
                    "INSERT INTO daily_bars (symbol, trade_date, open, high, low, close, volume, amount, is_suspended) VALUES (?, ?, 10, 10.1, 9.8, 9.9, 1000000, 10000000, FALSE)",
                    [sym, next_d],
                )
                cur.execute(
                    "INSERT INTO daily_indicators (symbol, trade_date, ma20) VALUES (?, ?, 12.0)",
                    [sym, next_d],
                )
        res_ice = run_screening_funnel(next_d, db=mgr)
        assert res_ice["pct_above_ma20"] < 0.15
        assert res_ice["extreme_ice_pause"] is True
        assert res_ice["picks"] == 0
    finally:
        mgr.close()


def test_watch_closure_t1_breach_and_limit_down_deferral(tmp_path: Path):
    """Verify WATCH->WATCH_EXPIRED/SKIPPED closure, T+1 stop breach -> SL_NEXT_OPEN -> T+2 open exit, and limit-down lock deferral."""
    mgr = DuckDBManager(db_path=tmp_path / "fsm_close.duckdb")
    mgr.initialize()
    try:
        sig_d = dt.date(2026, 12, 1)
        d1 = dt.date(2026, 12, 2)
        d2 = dt.date(2026, 12, 3)
        d3 = dt.date(2026, 12, 4)

        with mgr.transaction() as cur:
            for sym, name in [("600100.SH", "观察超时股"), ("600200.SH", "首日破位锁跌停")]:
                cur.execute(
                    "INSERT INTO stock_basic (symbol, name, market, board, sector_name) VALUES (?, ?, 'SH', 'MAIN', '工业')",
                    [sym, name],
                )
                cur.execute(
                    """
                    INSERT INTO daily_picks (
                        trade_date, symbol, funnel_stage, tags, reasons,
                        base_score, bonus_score, total_score, close_at_signal, struct_stop, take_profit
                    ) VALUES (?, ?, 4, '["LOW_VOL_VALUE"]', '[]', 60, 0, 60, 10.0, 9.4, 11.0)
                    """,
                    [sig_d, sym],
                )

            # 600100.SH opens +1.0% (WATCH -> EOD closes to WATCH_EXPIRED / SKIPPED)
            cur.execute(
                "INSERT INTO daily_bars (symbol, trade_date, open, high, low, close, volume, amount) VALUES ('600100.SH', ?, 10.10, 10.50, 10.05, 10.40, 1000000, 10000000)",
                [d1],
            )
            # 600200.SH opens flat 10.00 (BUY_OK) but closes at 9.30 <= struct_stop (9.40) -> SL_NEXT_OPEN
            cur.execute(
                "INSERT INTO daily_bars (symbol, trade_date, open, high, low, close, volume, amount) VALUES ('600200.SH', ?, 10.00, 10.05, 9.25, 9.30, 1000000, 10000000)",
                [d1],
            )

        backfill_signal_tracking(db=mgr, lookback_days=30)
        with mgr.cursor() as cur:
            r_watch = cur.execute(
                "SELECT open_verdict, exit_status, exit_ret FROM daily_picks WHERE symbol='600100.SH'"
            ).fetchone()
            r_breach1 = cur.execute(
                "SELECT open_verdict, exit_status FROM daily_picks WHERE symbol='600200.SH'"
            ).fetchone()
        assert r_watch == ("WATCH_EXPIRED", "SKIPPED", None)
        assert r_breach1 == ("BUY_OK", "SL_NEXT_OPEN")

        # Day 2: 600200.SH hits one-word limit-down (-10%: 8.37 = 9.30*0.90) -> cannot sell, deferred!
        # Day 3: opens at 8.10 (tradable) -> unconditional market SL_HIT at 8.10 (-19.0%)
        with mgr.transaction() as cur:
            cur.execute(
                "INSERT INTO daily_bars (symbol, trade_date, open, high, low, close, volume, amount) VALUES ('600200.SH', ?, 8.37, 8.37, 8.37, 8.37, 100000, 837000)",
                [d2],
            )
            cur.execute(
                "INSERT INTO daily_bars (symbol, trade_date, open, high, low, close, volume, amount) VALUES ('600200.SH', ?, 8.10, 8.50, 8.00, 8.40, 2000000, 16500000)",
                [d3],
            )
        backfill_signal_tracking(db=mgr, lookback_days=30)
        with mgr.cursor() as cur:
            r_breach3 = cur.execute(
                "SELECT exit_status, exit_date, exit_ret FROM daily_picks WHERE symbol='600200.SH'"
            ).fetchone()
        assert r_breach3 == ("SL_HIT", d3, -19.0)
    finally:
        mgr.close()


def test_market_regime_hysteresis(tmp_path: Path):
    """Verify 32%/38% & 47%/53% hysteresis prevents single-day boundary whipsaw."""
    from app.engine.funnel import compute_market_regime

    mgr = DuckDBManager(db_path=tmp_path / "hyst.duckdb")
    mgr.initialize()
    try:
        d1, d2, d3 = dt.date(2026, 12, 1), dt.date(2026, 12, 2), dt.date(2026, 12, 3)
        with mgr.transaction() as cur:
            for i in range(10):
                sym = f"6000{i:02d}.SH"
                cur.execute(
                    "INSERT INTO stock_basic (symbol, name, market, board, sector_name, is_st, is_delisting) VALUES (?, ?, 'SH', 'MAIN', '工业', FALSE, FALSE)",
                    [sym, f"测试{i}"],
                )
            # Day 1: 3/10 (30%) -> DEFENSE
            # Day 2: 3.6/10 -> 4/10 is 40% (>38% exits DEFENSE -> NEUTRAL); let's test 3/10 (30%), then add 10 more? Simpler: 20 stocks!
        with mgr.transaction() as cur:
            for i in range(10, 20):
                sym = f"6000{i:02d}.SH"
                cur.execute(
                    "INSERT INTO stock_basic (symbol, name, market, board, sector_name, is_st, is_delisting) VALUES (?, ?, 'SH', 'MAIN', '工业', FALSE, FALSE)",
                    [sym, f"测试{i}"],
                )
            # Day 1: 6/20 = 30% -> DEFENSE
            # Day 2: 7/20 = 35% (inside [32%,38%] buffer -> MUST stay DEFENSE!)
            # Day 3: 8/20 = 40% (>38% -> exits to NEUTRAL!)
            for d, above_cnt in [(d1, 6), (d2, 7), (d3, 8)]:
                for i in range(20):
                    sym = f"6000{i:02d}.SH"
                    cl = 11.0 if i < above_cnt else 9.0
                    cur.execute(
                        "INSERT INTO daily_bars (symbol, trade_date, open, high, low, close, volume, amount, is_suspended) VALUES (?, ?, 10, 11, 9, ?, 1000000, 10000000, FALSE)",
                        [sym, d, cl],
                    )
                    cur.execute(
                        "INSERT INTO daily_indicators (symbol, trade_date, ma20) VALUES (?, ?, 10.0)",
                        [sym, d],
                    )
        assert compute_market_regime(d1, db=mgr) == ("DEFENSE", 0.3)
        assert compute_market_regime(d2, db=mgr) == ("DEFENSE", 0.35)
        assert compute_market_regime(d3, db=mgr) == ("NEUTRAL", 0.4)
    finally:
        mgr.close()


def test_urgent_stop_loss_bark_alarm(tmp_path: Path, monkeypatch):
    """Verify push_urgent_stop_loss_bark triggers alarm/timeSensitive Bark push for SL_NEXT_OPEN."""
    from app.etl import alerts as alerts_mod

    mgr = DuckDBManager(db_path=tmp_path / "sl_alarm.duckdb")
    mgr.initialize()
    captured: list[dict] = []
    monkeypatch.setattr(alerts_mod, "send_bark", lambda **kw: (captured.append(kw) or True))
    monkeypatch.setattr(alerts_mod, "send_wxpusher", lambda **kw: False)

    try:
        today = dt.date.today()
        sig_d = today - dt.timedelta(days=3)
        d1 = today - dt.timedelta(days=1)
        with mgr.transaction() as cur:
            cur.execute(
                "INSERT INTO stock_basic (symbol, name, market, board, sector_name) VALUES ('603037.SH', '凯众股份', 'SH', 'MAIN', '汽配')"
            )
            cur.execute(
                """
                INSERT INTO daily_picks (
                    trade_date, symbol, funnel_stage, tags, reasons,
                    base_score, bonus_score, total_score, close_at_signal, struct_stop, take_profit,
                    next_open, open_verdict, exit_status
                ) VALUES (?, '603037.SH', 4, '["LOW_VOL_VALUE"]', '[]', 50, 0, 50, 11.36, 10.83, 12.50, 11.30, 'BUY_OK', 'SL_NEXT_OPEN')
                """,
                [sig_d],
            )
            cur.execute(
                "INSERT INTO daily_bars (symbol, trade_date, open, high, low, close, volume, amount) VALUES ('603037.SH', ?, 11.30, 11.45, 10.45, 10.52, 1000000, 11000000)",
                [d1],
            )
        assert alerts_mod.push_urgent_stop_loss_bark(mgr) is True
        assert len(captured) == 1
        assert captured[0]["level"] == "timeSensitive"
        assert captured[0]["sound"] == "alarm"
        assert "凯众股份" in captured[0]["body"]
        assert "紧急止损" in captured[0]["title"]
    finally:
        mgr.close()


def test_sectors_sw1_and_annualized_roe():
    """Verify SW1 normalization prevents mixed taxonomy bypass & annualize_roe fixes Q1/H1/Q3 seasonality."""
    from app.engine.sectors import annualize_roe, normalize_sector_sw1

    assert normalize_sector_sw1("金融行业") == "银行"
    assert normalize_sector_sw1("银行Ⅱ") == "银行"
    assert normalize_sector_sw1("农药化肥") == "基础化工"
    assert normalize_sector_sw1("化工行业") == "基础化工"
    assert normalize_sector_sw1("化学原料") == "基础化工"
    assert normalize_sector_sw1("农化制品") == "基础化工"
    assert normalize_sector_sw1("电力行业") == "公用事业"
    assert normalize_sector_sw1("电力") == "公用事业"

    # Q1 (3%) -> 12%, H1 (5.5%) -> 11%, Q3 (9%) -> 12%, Annual (12%) -> 12%
    assert annualize_roe(3.0, dt.date(2026, 3, 31)) == 12.0
    assert annualize_roe(5.5, dt.date(2026, 6, 30)) == 11.0
    assert annualize_roe(9.0, dt.date(2026, 9, 30)) == 12.0
    assert annualize_roe(12.0, dt.date(2026, 12, 31)) == 12.0
    assert annualize_roe(None, dt.date(2026, 3, 31)) is None


def test_zero_lookahead_breakeven_be_hit(tmp_path: Path):
    """Verify +6% EOD close arms +0.5% breakeven stop for subsequent days and exits as BE_HIT on pullback."""
    mgr = DuckDBManager(db_path=tmp_path / "be_test.duckdb")
    mgr.initialize()
    try:
        sig_d = dt.date(2026, 12, 1)
        d1 = dt.date(2026, 12, 2)
        d2 = dt.date(2026, 12, 3)
        d3 = dt.date(2026, 12, 4)
        with mgr.transaction() as cur:
            cur.execute(
                "INSERT INTO stock_basic (symbol, name, market, board, sector_name) VALUES ('600900.SH', '长江电力', 'SH', 'MAIN', '电力')"
            )
            cur.execute(
                """
                INSERT INTO daily_picks (
                    trade_date, symbol, funnel_stage, tags, reasons,
                    base_score, bonus_score, total_score, close_at_signal, struct_stop, take_profit
                ) VALUES (?, '600900.SH', 4, '["LOW_VOL_VALUE"]', '[]', 75, 5, 80, 10.0, 9.4, 11.5)
                """,
                [sig_d],
            )
            # T+1: open 10.00 (BUY_OK), close 10.20 (+2%) -> BE NOT armed yet
            # T+2: rallies and closes 10.65 (+6.5% >= +6%!) -> arms BE stop at 10.05 (+0.5%) starting T+3!
            cur.execute(
                "INSERT INTO daily_bars (symbol, trade_date, open, high, low, close, volume, amount) VALUES ('600900.SH', ?, 10.00, 10.30, 9.90, 10.20, 1000000, 10000000)",
                [d1],
            )
            cur.execute(
                "INSERT INTO daily_bars (symbol, trade_date, open, high, low, close, volume, amount) VALUES ('600900.SH', ?, 10.25, 10.80, 10.20, 10.65, 1000000, 10500000)",
                [d2],
            )
        backfill_signal_tracking(db=mgr, lookback_days=30)
        with mgr.cursor() as cur:
            r2 = cur.execute(
                "SELECT exit_status, be_armed, effective_stop FROM daily_picks WHERE symbol='600900.SH'"
            ).fetchone()
        assert r2 == ("HOLDING", True, 10.05)

        # T+3: pulls back intraday to low 9.95 (crosses raised 10.05 BE stop!) -> closes cleanly as BE_HIT (+0.5%)
        with mgr.transaction() as cur:
            cur.execute(
                "INSERT INTO daily_bars (symbol, trade_date, open, high, low, close, volume, amount) VALUES ('600900.SH', ?, 10.50, 10.55, 9.95, 10.00, 1000000, 10200000)",
                [d3],
            )
        backfill_signal_tracking(db=mgr, lookback_days=30)
        with mgr.cursor() as cur:
            r3 = cur.execute(
                "SELECT exit_status, exit_date, exit_ret, be_armed, effective_stop FROM daily_picks WHERE symbol='600900.SH'"
            ).fetchone()
        assert r3 == ("BE_HIT", d3, 0.5, True, 10.05)
    finally:
        mgr.close()
