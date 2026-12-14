from __future__ import annotations

import datetime as dt
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.db import DuckDBManager, db_manager
from app.etl.demo_seed import seed_demo_data
from app.etl.pipeline import PostMarketPipeline
from app.etl.provider import SnapshotBundle
from app.main import app


@pytest.fixture()
def isolated_db(tmp_path, monkeypatch):
    db_file = tmp_path / "test_market.duckdb"
    mgr = DuckDBManager(db_path=db_file)
    mgr.initialize()
    monkeypatch.setattr("app.db.db_manager", mgr)
    monkeypatch.setattr("app.api.routes.db_manager", mgr)
    monkeypatch.setattr("app.main.db_manager", mgr)
    monkeypatch.setattr("app.config.settings.enable_scheduler", False)
    monkeypatch.setattr("app.config.settings.min_pick_amount", 100_000_000.0)
    yield mgr
    mgr.close()


def test_demo_seed_funnel_and_api_flow(isolated_db):
    res = seed_demo_data(end_date=dt.date(2026, 11, 30), db=isolated_db)
    assert res["stocks"] == 20
    assert res["days"] == 135

    with TestClient(app) as client:
        # 1. Sentiment
        r_sent = client.get("/api/sentiment/latest")
        assert r_sent.status_code == 200
        sent = r_sent.json()
        assert sent["trade_date"] == "2026-11-30"
        assert len(sent["top_sectors"]) == 5

        # 2. Signals
        r_sig = client.get("/api/signals")
        assert r_sig.status_code == 200
        sig_data = r_sig.json()
        assert sig_data["tag_counts"]["ALL"] > 0
        items = sig_data["items"]
        assert len(items) > 0
        first_sym = items[0]["symbol"]
        assert items[0]["is_favorited"] is False

        # 3. Toggle favorite (收藏)
        r_fav = client.post(f"/api/favorites/{first_sym}/toggle", json={"source_tag": "BREAKOUT"})
        assert r_fav.status_code == 200
        assert r_fav.json()["is_favorited"] is True
        assert r_fav.json()["favorites_count"] == 1

        # Filter signals by favorites_only
        r_sig_fav = client.get("/api/signals", params={"favorites_only": True})
        assert r_sig_fav.status_code == 200
        assert len(r_sig_fav.json()["items"]) == 1
        assert r_sig_fav.json()["items"][0]["symbol"] == first_sym

        # List favorites
        r_favs = client.get("/api/favorites")
        assert r_favs.status_code == 200
        assert r_favs.json()["count"] == 1

        # 4. K-line with markers & favorite flag
        r_kline = client.get(f"/api/kline/{first_sym}")
        assert r_kline.status_code == 200
        kdata = r_kline.json()
        assert kdata["stock"]["is_favorited"] is True
        assert len(kdata["bars"]) == 120
        assert len(kdata["signal_markers"]) >= 1

        # 5. Journal CRUD (price levels + notes, no capital required)
        r_j_create = client.post(
            "/api/journal",
            json={
                "symbol": first_sym,
                "plan_date": "2026-12-01",
                "plan_type": "BUY_PLAN",
                "entry_price": 100.0,
                "stop_loss_price": 95.0,
                "target_price": 115.0,
                "thesis": "放量突破回踩观察",
            },
        )
        assert r_j_create.status_code == 201
        j_item = r_j_create.json()
        assert j_item["risk_reward_ratio"] == 3.0
        j_id = j_item["id"]

        r_j_patch = client.patch(f"/api/journal/{j_id}", json={"status": "EXECUTED", "review_note": "按计划执行"})
        assert r_j_patch.status_code == 200
        assert r_j_patch.json()["status"] == "EXECUTED"

        r_j_del = client.delete(f"/api/journal/{j_id}")
        assert r_j_del.status_code == 200

        # 6. System status
        r_sys = client.get("/api/system/status")
        assert r_sys.status_code == 200
        assert r_sys.json()["stock_count"] == 20


class MockExDivProvider:
    """Mock provider testing calendar gate, Stage A retry, and Stage B ex-dividend repair."""

    def __init__(self) -> None:
        self.stage_a_calls = 0
        self.repaired_symbols: list[str] = []

    def is_trading_day(self, trade_date: dt.date) -> bool:
        return trade_date.weekday() < 5

    def fetch_daily_snapshot(self, trade_date: dt.date) -> SnapshotBundle:
        self.stage_a_calls += 1
        if self.stage_a_calls == 1:
            raise RuntimeError("Simulated AKShare transient timeout")
        stocks_df = pd.DataFrame([
            {
                "symbol": "000001.SZ",
                "name": "平安银行",
                "market": "SZ",
                "board": "MAIN",
                "sector_code": "BK0429",
                "sector_name": "证券",
                "is_st": False,
                "is_delisting": False,
                "float_mkt_cap": 2.2e11,
            }
        ])
        # prev_close is 10.00 while local previous close was 11.00 -> triggers ex-div repair
        bars_df = pd.DataFrame([
            {
                "symbol": "000001.SZ",
                "trade_date": trade_date,
                "open": 10.05,
                "high": 10.30,
                "low": 9.95,
                "close": 10.20,
                "prev_close": 10.00,
                "volume": 50_000_000.0,
                "amount": 510_000_000.0,
                "pct_chg": 2.0,
                "turnover_rate": 2.1,
                "is_suspended": False,
                "limit_status": "NONE",
            }
        ])
        return SnapshotBundle(
            trade_date=trade_date,
            stocks_df=stocks_df,
            bars_df=bars_df,
            top_sectors=[{"sector_code": "BK0429", "sector_name": "证券", "pct_chg": 1.2, "net_inflow": 1e9}],
        )

    def fetch_stock_history_qfq(self, symbol: str, start_date: dt.date, end_date: dt.date) -> pd.DataFrame:
        self.repaired_symbols.append(symbol)
        return pd.DataFrame([
            {
                "symbol": symbol,
                "trade_date": dt.date(2026, 11, 27),
                "open": 9.9,
                "high": 10.1,
                "low": 9.85,
                "close": 10.00,
                "prev_close": 9.95,
                "volume": 40_000_000.0,
                "amount": 400_000_000.0,
                "pct_chg": 0.5,
                "turnover_rate": 1.8,
                "is_suspended": False,
                "limit_status": "NONE",
            }
        ])

    def fetch_capital_flow_and_lhb(self, trade_date: dt.date) -> pd.DataFrame:
        return pd.DataFrame([
            {
                "symbol": "000001.SZ",
                "trade_date": trade_date,
                "main_net_inflow": 45_000_000.0,
                "main_inflow_ratio": 8.8,
                "is_lhb": False,
                "lhb_inst_net_buy": 0.0,
                "lhb_tags": "[]",
            }
        ])


def test_etl_state_machine_retry_and_ex_dividend_repair(isolated_db):
    d_prev = dt.date(2026, 11, 27)
    d_curr = dt.date(2026, 11, 30)

    # Insert prior bar with unadjusted close 11.00
    with isolated_db.transaction() as cur:
        cur.execute(
            """
            INSERT INTO stock_basic (symbol, name, market, board, is_st, is_delisting)
            VALUES ('000001.SZ', '平安银行', 'SZ', 'MAIN', FALSE, FALSE)
            """
        )
        cur.execute(
            """
            INSERT INTO daily_bars (symbol, trade_date, open, high, low, close, prev_close, volume, amount, pct_chg, is_suspended, limit_status)
            VALUES ('000001.SZ', ?, 10.8, 11.1, 10.7, 11.00, 10.9, 40000000, 440000000, 0.9, FALSE, 'NONE')
            """,
            [d_prev],
        )

    provider = MockExDivProvider()
    pipe = PostMarketPipeline(provider=provider, db=isolated_db, max_retries=3, retry_base_seconds=0.0)

    # Non-trading day (Saturday) should skip
    assert pipe.check_calendar_gate(dt.date(2026, 11, 28)) is False

    summary = pipe.run_full_day(d_curr)
    assert summary["status"] == "SUCCESS"
    assert provider.stage_a_calls == 2  # 1 failure + 1 retry success
    assert provider.repaired_symbols == ["000001.SZ"]

    # Verify prior bar close was repaired from 11.00 -> 10.00
    with isolated_db.cursor() as cur:
        row = cur.execute(
            "SELECT close FROM daily_bars WHERE symbol = '000001.SZ' AND trade_date = ?",
            [d_prev],
        ).fetchone()
    assert row[0] == 10.00
