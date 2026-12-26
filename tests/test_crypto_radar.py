from __future__ import annotations

from pathlib import Path

from crypto_radar.detector import (
    CooldownStore,
    aggregate_and_filter_signals,
    compute_4h_indicators,
    detect_15m_flash_spike,
    detect_extreme_funding,
    evaluate_4h_strategy,
    select_top10_usdt_pairs,
)


def test_select_top10_excludes_old_and_new_stablecoins():
    tickers = [
        {"symbol": "BTCUSDT", "lastPrice": "50000", "highPrice": "51200", "lowPrice": "49100", "quoteVolume": "900000000", "priceChangePercent": "1.2"},
        {"symbol": "USDCUSDT", "lastPrice": "1.0001", "highPrice": "1.0005", "lowPrice": "0.9998", "quoteVolume": "800000000", "priceChangePercent": "0.01"},
        {"symbol": "UUSDT", "lastPrice": "1.0006", "highPrice": "1.0020", "lowPrice": "0.9995", "quoteVolume": "500000000", "priceChangePercent": "0.02"},
        {"symbol": "MysteryPegUSDT", "lastPrice": "0.999", "highPrice": "1.003", "lowPrice": "0.996", "quoteVolume": "400000000", "priceChangePercent": "-0.05"},
        {"symbol": "BTCUPUSDT", "lastPrice": "12.5", "highPrice": "13.5", "lowPrice": "11.8", "quoteVolume": "300000000", "priceChangePercent": "5.0"},
        {"symbol": "ETHUSDT", "lastPrice": "1600", "highPrice": "1650", "lowPrice": "1550", "quoteVolume": "350000000", "priceChangePercent": "0.8"},
        {"symbol": "SOLUSDT", "lastPrice": "62.5", "highPrice": "65.0", "lowPrice": "59.5", "quoteVolume": "120000000", "priceChangePercent": "-1.5"},
    ]
    top = select_top10_usdt_pairs(tickers, top_n=10)
    syms = [x["symbol"] for x in top]
    assert syms == ["BTCUSDT", "ETHUSDT", "SOLUSDT"]


def test_4h_signals_and_never_short_in_bull():
    # 1. Capitulation bounce long
    ind_cap = {
        "close": 60.0,
        "open": 58.5,
        "atr": 2.0,
        "rsi_prev": 19.5,
        "rsi_now": 24.0,
        "vol_ratio": 1.4,
        "hi30_prev": 70.0,
        "regime": "BEAR",
    }
    s1 = evaluate_4h_strategy("SOLUSDT", ind_cap, btc_regime="BEAR", funding_pct=-0.02)
    assert s1 is not None and s1.kind == "CAPITULATION_LONG" and s1.side == "LONG"
    assert s1.stop_loss == 56.0 and s1.take_profit == 67.0

    # 2. Overbought in BULL must NEVER trigger short
    ind_bull_ob = {
        "close": 52000.0,
        "open": 52500.0,
        "atr": 800.0,
        "rsi_prev": 78.0,
        "rsi_now": 73.0,
        "vol_ratio": 1.2,
        "hi30_prev": 53000.0,
        "regime": "BULL",
    }
    assert evaluate_4h_strategy("BTCUSDT", ind_bull_ob, btc_regime="BULL") is None

    # 3. Dual-Bear overbought rejection triggers short
    ind_bear_ob = dict(ind_bull_ob, regime="BEAR")
    s3 = evaluate_4h_strategy("BTCUSDT", ind_bear_ob, btc_regime="BEAR")
    assert s3 is not None and s3.kind == "BEAR_REJECT_SHORT" and s3.side == "SHORT"


def test_15m_spike_funding_and_cooldown_aggregation(tmp_path: Path):
    # Build 25 15m klines: 24 quiet bars + 1 violent -4.5% dump on 4.5x volume
    kl = []
    for i in range(24):
        t = 1700000000000 + i * 900_000
        kl.append([t, "100", "100.5", "99.5", "100", "1000", t + 899_999, "100000"])
    t_last = 1700000000000 + 24 * 900_000
    kl.append([t_last, "100", "100.2", "95.0", "95.4", "4500", t_last + 899_999, "450000"])

    sp1 = detect_15m_flash_spike("SOLUSDT", kl, btc_regime="BEAR", funding_pct=0.01)
    sp2 = detect_15m_flash_spike("DOGEUSDT", kl, btc_regime="BEAR", funding_pct=0.08)
    fd2 = detect_extreme_funding("DOGEUSDT", 0.05, 0.08)
    assert sp1 is not None and sp2 is not None and fd2 is not None

    store = CooldownStore(tmp_path / "state.json")
    # Simultaneous multi-coin anomaly alerts must merge into 1 single Bark notification!
    msgs = aggregate_and_filter_signals([sp1, sp2, fd2], store, now=1000.0)
    assert len(msgs) == 1
    assert "3 币触发" in msgs[0][0]

    # Immediate re-scan within cooldown window produces 0 duplicate pushes
    msgs_dup = aggregate_and_filter_signals([sp1, sp2, fd2], store, now=1200.0)
    assert msgs_dup == []


def test_compute_4h_indicators_uses_closed_bars():
    kl = []
    px = 100.0
    for i in range(225):
        t = 1700000000000 + i * 4 * 3600_000
        px += 0.4
        kl.append([t, str(px - 0.3), str(px + 0.5), str(px - 0.5), str(px), "100", t + 4 * 3600_000 - 1, "10000"])
    ind = compute_4h_indicators(kl)
    assert ind is not None
    assert ind["regime"] == "BULL"
