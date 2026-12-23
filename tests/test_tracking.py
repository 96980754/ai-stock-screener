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
            # 5 subsequent trading bars (T+1..T+5)
            bars = [
                (dt.date(2026, 12, 1), 10.1, 10.4, 9.9, 10.3),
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
        assert data["latest_validation"]["counts"]["WATCH"] == 1
        row = data["history"][0]
        assert row["open_verdict"] == "WATCH"  # +1.0% mild high open -> wait for pullback
        assert row["next_open"] == 10.1
        assert row["next_open_pct"] == 1.0
        assert abs(row["ret_1d"] - 1.98) < 0.05
        assert abs(row["ret_3d"] - 4.95) < 0.05
        assert abs(row["ret_5d"] - 6.93) < 0.05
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
