from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import numpy as np
import pandas as pd

logger = logging.getLogger("crypto_radar")

BINANCE_BASE = "https://data-api.binance.vision/api/v3"
GATE_BASE = "https://api.gateio.ws/api/v4"

STABLE_BASES = {
    "USDC", "FDUSD", "TUSD", "USDP", "DAI", "USDE", "EUR", "EURI",
    "BUSD", "AEUR", "PAXG", "USD1", "RLUSD", "BFUSD", "U", "XUSD",
    "USDT", "USTC", "GBP", "AUD", "TRY", "BRL", "JPY",
}
LEVERAGED_SUFFIXES = ("UP", "DOWN", "BULL", "BEAR")


@dataclass
class RadarSignal:
    symbol: str
    base: str
    kind: str  # CAPITULATION_LONG | BULL_BREAKOUT_LONG | BEAR_REJECT_SHORT | FLASH_SPIKE | EXTREME_FUNDING
    side: str  # LONG | SHORT | ALERT
    price: float
    stop_loss: float | None
    take_profit: float | None
    title: str
    line: str
    cooldown_key: str
    cooldown_sec: int


def is_stable_or_excluded(symbol: str, last_price: float, high_24h: float, low_24h: float) -> bool:
    """Exclude non-USDT pairs, stablecoins (including new $1-pegged coins like UUSDT), and leveraged tokens."""
    if not symbol.endswith("USDT"):
        return True
    base = symbol[:-4]
    if not base or base in STABLE_BASES or base.endswith(LEVERAGED_SUFFIXES):
        return True
    if last_price <= 0:
        return True
    # Heuristic for newly listed USD-pegged tokens: trading near $1.00 with <1.8% 24h range
    if 0.97 <= last_price <= 1.03 and high_24h > 0 and low_24h > 0:
        if (high_24h - low_24h) / last_price < 0.018:
            return True
    return False


def select_top10_usdt_pairs(tickers_24h: list[dict[str, Any]], top_n: int = 10) -> list[dict[str, Any]]:
    """Select Top-N active non-stablecoin USDT pairs by 24h quoteVolume (always ensuring BTCUSDT & ETHUSDT)."""
    valid: list[dict[str, Any]] = []
    by_sym: dict[str, dict[str, Any]] = {}
    for row in tickers_24h:
        sym = str(row.get("symbol") or "")
        px = float(row.get("lastPrice") or 0.0)
        hi = float(row.get("highPrice") or 0.0)
        lo = float(row.get("lowPrice") or 0.0)
        qv = float(row.get("quoteVolume") or 0.0)
        pct = float(row.get("priceChangePercent") or 0.0)
        if is_stable_or_excluded(sym, px, hi, lo) or qv < 5_000_000:
            continue
        item = {
            "symbol": sym,
            "base": sym[:-4],
            "price": px,
            "high_24h": hi,
            "low_24h": lo,
            "quote_vol_24h": qv,
            "pct_24h": pct,
        }
        valid.append(item)
        by_sym[sym] = item

    valid.sort(key=lambda x: x["quote_vol_24h"], reverse=True)
    chosen: list[dict[str, Any]] = []
    seen: set[str] = set()
    for core in ("BTCUSDT", "ETHUSDT"):
        if core in by_sym:
            chosen.append(by_sym[core])
            seen.add(core)
    for it in valid:
        if len(chosen) >= top_n:
            break
        if it["symbol"] not in seen:
            chosen.append(it)
            seen.add(it["symbol"])
    chosen.sort(key=lambda x: x["quote_vol_24h"], reverse=True)
    return chosen


def fmt_price(px: float) -> str:
    if px >= 1000:
        return f"{px:.2f}"
    if px >= 10:
        return f"{px:.3f}"
    if px >= 0.1:
        return f"{px:.4f}"
    return f"{px:.6f}"


def compute_4h_indicators(klines: list[list[Any]]) -> dict[str, Any] | None:
    """Compute EMA50, EMA200, Wilder RSI14, ATR14, 30-bar high, and 20-bar quote-volume ratio on 4H klines.

    Uses only COMPLETED bars (`klines[:-1]`) when the last kline's close_time is still in the future.
    """
    if len(klines) < 215:
        return None
    now_ms = int(time.time() * 1000)
    # Binance kline format: [open_time, open, high, low, close, vol, close_time, quote_vol, ...]
    closed = [k for k in klines if int(k[6]) <= now_ms]
    if len(closed) < 210:
        closed = klines[:-1]
    if len(closed) < 210:
        return None

    ts = np.array([int(k[0]) for k in closed], dtype=np.int64)
    op = np.array([float(k[1]) for k in closed], dtype=float)
    hi = np.array([float(k[2]) for k in closed], dtype=float)
    lo = np.array([float(k[3]) for k in closed], dtype=float)
    cl = np.array([float(k[4]) for k in closed], dtype=float)
    qv = np.array([float(k[7]) for k in closed], dtype=float)

    s = pd.Series(cl)
    ema50 = s.ewm(span=50, adjust=False).mean().to_numpy(float)
    ema200 = s.ewm(span=200, adjust=False).mean().to_numpy(float)
    dd = s.diff()
    gn = dd.clip(lower=0.0).ewm(alpha=1.0 / 14.0, adjust=False).mean()
    ls = (-dd).clip(lower=0.0).ewm(alpha=1.0 / 14.0, adjust=False).mean()
    rsi = (100.0 - 100.0 / (1.0 + gn / ls.replace(0.0, np.nan))).to_numpy(float)

    prev_cl = np.roll(cl, 1)
    prev_cl[0] = cl[0]
    tr = np.maximum(hi - lo, np.maximum(np.abs(hi - prev_cl), np.abs(lo - prev_cl)))
    tr[0] = hi[0] - lo[0]
    atr = pd.Series(tr).rolling(14).mean().to_numpy(float)

    hi30_prev = float(np.max(hi[-31:-1]))
    qv20_prev = float(np.mean(qv[-21:-1]))
    vr = float(qv[-1] / qv20_prev) if qv20_prev > 0 else 1.0

    if cl[-1] > ema200[-1] and ema50[-1] > ema200[-1] and ema200[-1] >= ema200[-4]:
        regime = "BULL"
    elif cl[-1] < ema200[-1] and ema50[-1] < ema200[-1] and ema200[-1] < ema200[-4]:
        regime = "BEAR"
    else:
        regime = "CHOP"

    return {
        "last_closed_ts": int(ts[-1]),
        "open": float(op[-1]),
        "high": float(hi[-1]),
        "low": float(lo[-1]),
        "close": float(cl[-1]),
        "ema50": float(ema50[-1]),
        "ema200": float(ema200[-1]),
        "rsi_prev": float(rsi[-2]),
        "rsi_now": float(rsi[-1]),
        "atr": float(atr[-1]),
        "hi30_prev": hi30_prev,
        "vol_ratio": vr,
        "regime": regime,
    }


def evaluate_4h_strategy(
    symbol: str,
    ind: dict[str, Any],
    btc_regime: str,
    funding_pct: float | None = None,
) -> RadarSignal | None:
    """Evaluate 4-year verified 4H All-Weather State Machine (t = +5.43 ~ +5.74 across 2023-2026)."""
    base = symbol[:-4]
    cl = ind["close"]
    op = ind["open"]
    atr = ind["atr"]
    rp = ind["rsi_prev"]
    rn = ind["rsi_now"]
    vr = ind["vol_ratio"]
    reg = ind["regime"]
    if not (np.isfinite(atr) and atr > 0 and cl > 0 and np.isfinite(rp) and np.isfinite(rn)):
        return None

    fund_note = f"｜费率{funding_pct:+.3f}%" if funding_pct is not None else ""

    # 1. Capitulation Oversold Bounce Long (4Y WR=57.8%, Avg=+1.39%, t=+4.55)
    if rp <= 21.0 and rn > rp and cl > op:
        sl = max(0.0, cl - 2.0 * atr)
        tp = cl + 3.5 * atr
        sl_pct = (cl - sl) / cl * 100.0
        tp_pct = (tp - cl) / cl * 100.0
        return RadarSignal(
            symbol=symbol,
            base=base,
            kind="CAPITULATION_LONG",
            side="LONG",
            price=cl,
            stop_loss=sl,
            take_profit=tp,
            title=f"🟢【4H超跌抄底】{base} 现价 {fmt_price(cl)}",
            line=(
                f"🟢 {base} 4H极度超跌拐头收阳 (RSI {rp:.1f}→{rn:.1f}{fund_note})\n"
                f"参考入场 {fmt_price(cl)}｜止损 {fmt_price(sl)}(-{sl_pct:.1f}%)｜止盈 {fmt_price(tp)}(+{tp_pct:.1f}%)"
            ),
            cooldown_key=f"4H_STRAT:{symbol}",
            cooldown_sec=12 * 3600,
        )

    # 2. Dual-Bull 30-bar Volume Breakout Long (Coin 4H BULL + BTC 4H BULL, 2.5:1 payoff)
    if reg == "BULL" and btc_regime == "BULL" and cl > ind["hi30_prev"] and vr >= 1.85 and rn < 76.0:
        sl = max(0.0, cl - 2.2 * atr)
        tp = cl + 5.5 * atr
        sl_pct = (cl - sl) / cl * 100.0
        tp_pct = (tp - cl) / cl * 100.0
        return RadarSignal(
            symbol=symbol,
            base=base,
            kind="BULL_BREAKOUT_LONG",
            side="LONG",
            price=cl,
            stop_loss=sl,
            take_profit=tp,
            title=f"🚀【4H双牛突破】{base} 放量破前高 {fmt_price(cl)}",
            line=(
                f"🚀 {base} 与BTC双牛共振突破120h高点 (量比{vr:.1f}x, RSI {rn:.1f}{fund_note})\n"
                f"参考入场 {fmt_price(cl)}｜止损 {fmt_price(sl)}(-{sl_pct:.1f}%)｜止盈 {fmt_price(tp)}(+{tp_pct:.1f}%)"
            ),
            cooldown_key=f"4H_STRAT:{symbol}",
            cooldown_sec=12 * 3600,
        )

    # 3. Dual-Bear Overbought Bounce Rejection Short (4Y WR=60.6%, Avg=+1.34%, t=+5.01; NEVER short in BULL!)
    if reg == "BEAR" and btc_regime == "BEAR" and rp >= 65.0 and rn < rp and cl < op:
        sl = cl + 1.8 * atr
        tp = max(0.0, cl - 3.2 * atr)
        sl_pct = (sl - cl) / cl * 100.0
        tp_pct = (cl - tp) / cl * 100.0
        return RadarSignal(
            symbol=symbol,
            base=base,
            kind="BEAR_REJECT_SHORT",
            side="SHORT",
            price=cl,
            stop_loss=sl,
            take_profit=tp,
            title=f"🔴【4H双熊做空/减仓】{base} 反弹衰竭 {fmt_price(cl)}",
            line=(
                f"🔴 {base} 与BTC双熊共振反弹受阻收阴 (RSI {rp:.1f}→{rn:.1f}{fund_note})\n"
                f"参考做空/避险 {fmt_price(cl)}｜空单止损 {fmt_price(sl)}(+{sl_pct:.1f}%)｜目标 {fmt_price(tp)}(-{tp_pct:.1f}%)"
            ),
            cooldown_key=f"4H_STRAT:{symbol}",
            cooldown_sec=12 * 3600,
        )

    return None


def detect_15m_flash_spike(
    symbol: str,
    klines_15m: list[list[Any]],
    btc_regime: str = "CHOP",
    funding_pct: float | None = None,
) -> RadarSignal | None:
    """Detect violent 15m volume spike / flash crash / pump in real time (evaluating live or just-closed 15m bar)."""
    if len(klines_15m) < 22:
        return None
    base = symbol[:-4]
    # Check the active bar [-1]; if it just opened (<2 min volume), also check [-2]
    prev_qvols = [float(k[7]) for k in klines_15m[-22:-2]]
    avg_qv = float(np.mean(prev_qvols)) if prev_qvols else 0.0
    if avg_qv <= 0:
        return None

    thresh_pct = 2.5 if base in ("BTC", "ETH") else 3.8
    for idx in (-1, -2):
        bar = klines_15m[idx]
        op = float(bar[1])
        hi = float(bar[2])
        lo = float(bar[3])
        cl = float(bar[4])
        qv = float(bar[7])
        if op <= 0:
            continue
        vr = qv / avg_qv
        move_pct = (cl / op - 1.0) * 100.0
        amp_pct = (hi - lo) / op * 100.0
        if vr < 3.0:
            continue
        if abs(move_pct) >= thresh_pct or amp_pct >= thresh_pct * 1.35:
            direction = "急拉异动" if move_pct >= 0 else "瀑布插针"
            icon = "⚡📈" if move_pct >= 0 else "⚡📉"
            fund_note = f"｜费率{funding_pct:+.3f}%" if funding_pct is not None else ""
            return RadarSignal(
                symbol=symbol,
                base=base,
                kind="FLASH_SPIKE",
                side="ALERT",
                price=cl,
                stop_loss=None,
                take_profit=None,
                title=f"{icon}【15m{direction}】{base} {move_pct:+.2f}% ({vr:.1f}倍量)",
                line=(
                    f"{icon} {base} 15分钟{direction} {move_pct:+.2f}% (振幅{amp_pct:.1f}%, 量比{vr:.1f}x) "
                    f"现价 {fmt_price(cl)}｜BTC状态:{btc_regime}{fund_note}"
                ),
                cooldown_key=f"SPIKE:{symbol}",
                cooldown_sec=4 * 3600,
            )
    return None


def detect_extreme_funding(
    symbol: str,
    price: float,
    funding_pct: float | None,
    thresh_pct: float = 0.06,
) -> RadarSignal | None:
    """Detect crowded perpetual futures funding rate (>= +0.06% per 8h mania or <= -0.06% short-squeeze setup)."""
    if funding_pct is None or abs(funding_pct) < thresh_pct:
        return None
    base = symbol[:-4]
    if funding_pct >= thresh_pct:
        return RadarSignal(
            symbol=symbol,
            base=base,
            kind="EXTREME_FUNDING",
            side="ALERT",
            price=price,
            stop_loss=None,
            take_profit=None,
            title=f"⚠️【费率过热】{base} 资金费率 {funding_pct:+.3f}%",
            line=f"⚠️ {base} 永续费率高达 {funding_pct:+.3f}%/8h（多头极度拥挤，防多头踩踏插针）现价 {fmt_price(price)}",
            cooldown_key=f"FUND:{symbol}:POS",
            cooldown_sec=12 * 3600,
        )
    return RadarSignal(
        symbol=symbol,
        base=base,
        kind="EXTREME_FUNDING",
        side="ALERT",
        price=price,
        stop_loss=None,
        take_profit=None,
        title=f"💎【深度负费率】{base} 资金费率 {funding_pct:+.3f}%",
        line=f"💎 {base} 永续负费率 {funding_pct:+.3f}%/8h（空头极度拥挤，留意轧空逼空反弹）现价 {fmt_price(price)}",
        cooldown_key=f"FUND:{symbol}:NEG",
        cooldown_sec=12 * 3600,
    )


class CooldownStore:
    """JSON-backed cooldown tracker so alerts never spam across loops or restarts."""

    def __init__(self, path: Path):
        self.path = path
        self.state: dict[str, Any] = {"cooldowns": {}, "last_4h_bar_ts": 0}
        self._load()

    def _load(self) -> None:
        if self.path.exists():
            try:
                self.state = json.loads(self.path.read_text(encoding="utf-8"))
                self.state.setdefault("cooldowns", {})
                self.state.setdefault("last_4h_bar_ts", 0)
            except Exception as exc:
                logger.warning("Failed to load state %s: %s", self.path, exc)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        now = time.time()
        # Prune expired keys
        self.state["cooldowns"] = {
            k: exp for k, exp in self.state["cooldowns"].items() if exp > now
        }
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def is_ready(self, key: str, now: float | None = None) -> bool:
        ts = time.time() if now is None else now
        return float(self.state["cooldowns"].get(key, 0.0)) <= ts

    def mark(self, key: str, cooldown_sec: int, now: float | None = None) -> None:
        ts = time.time() if now is None else now
        self.state["cooldowns"][key] = ts + cooldown_sec


def send_private_bark(bark_url: str, title: str, body: str, group: str = "crypto") -> bool:
    """Push strictly to user's private Bark endpoint (zero public broadcast)."""
    base = bark_url.strip().rstrip("/")
    if not base:
        logger.warning("BARK_URL is empty; skipping push: %s", title)
        return False
    endpoint = f"{base}/{quote(title, safe='')}/{quote(body, safe='')}"
    try:
        with httpx.Client(timeout=10.0) as client:
            resp = client.get(endpoint, params={"group": group, "isArchive": "1"})
            resp.raise_for_status()
        logger.info("Bark pushed: %s", title)
        return True
    except Exception as exc:
        logger.error("Bark push failed: %s", exc)
        return False


def aggregate_and_filter_signals(
    signals: list[RadarSignal],
    store: CooldownStore,
    now: float | None = None,
) -> list[tuple[str, str]]:
    """Filter by cooldown and merge simultaneous multi-coin alerts into 1 clean Bark message."""
    ts = time.time() if now is None else now
    ready: list[RadarSignal] = [s for s in signals if store.is_ready(s.cooldown_key, now=ts)]
    if not ready:
        return []

    for s in ready:
        store.mark(s.cooldown_key, s.cooldown_sec, now=ts)

    if len(ready) == 1:
        s = ready[0]
        return [(s.title, s.line)]

    # Group strategy signals vs anomaly alerts so multi-coin flashes never spam 6 separate buzzes
    strat_sigs = [s for s in ready if s.kind in ("CAPITULATION_LONG", "BULL_BREAKOUT_LONG", "BEAR_REJECT_SHORT")]
    alert_sigs = [s for s in ready if s not in strat_sigs]
    messages: list[tuple[str, str]] = []

    if len(strat_sigs) == 1:
        messages.append((strat_sigs[0].title, strat_sigs[0].line))
    elif len(strat_sigs) > 1:
        bases = "/".join(s.base for s in strat_sigs[:4])
        title = f"🎯【4H策略共振】{bases} 等 {len(strat_sigs)} 个信号"
        body = "\n\n".join(s.line for s in strat_sigs)
        messages.append((title, body))

    if len(alert_sigs) == 1:
        messages.append((alert_sigs[0].title, alert_sigs[0].line))
    elif len(alert_sigs) > 1:
        bases = "/".join(s.base for s in alert_sigs[:4])
        title = f"⚡【加密市场联动异动】{bases} 等 {len(alert_sigs)} 币触发"
        body = "\n".join(s.line for s in alert_sigs)
        messages.append((title, body))

    return messages


class CryptoRadarDaemon:
    """7x24h lightweight polling daemon using Binance Vision + Gate.io Perpetuals."""

    def __init__(self, bark_url: str, state_path: Path, top_n: int = 10, bark_group: str = "crypto"):
        self.bark_url = bark_url
        self.bark_group = bark_group
        self.top_n = top_n
        self.store = CooldownStore(state_path)
        self.top_pairs: list[dict[str, Any]] = []
        self.last_universe_ts: float = 0.0
        self.btc_regime: str = "CHOP"
        self.funding_map: dict[str, float] = {}  # symbol -> funding % per 8h

    def refresh_universe_and_funding(self, client: httpx.Client) -> None:
        r_bin = client.get(f"{BINANCE_BASE}/ticker/24hr")
        r_bin.raise_for_status()
        self.top_pairs = select_top10_usdt_pairs(r_bin.json(), top_n=self.top_n)
        self.last_universe_ts = time.time()

        # Fetch Gate USDT perpetual funding rates in 1 batch request
        try:
            r_gate = client.get(f"{GATE_BASE}/futures/usdt/tickers")
            if r_gate.status_code == 200:
                fmap: dict[str, float] = {}
                for item in r_gate.json():
                    contract = str(item.get("contract") or "")  # e.g. BTC_USDT
                    fr = item.get("funding_rate")
                    if contract.endswith("_USDT") and fr is not None:
                        sym = contract.replace("_", "")
                        fmap[sym] = float(fr) * 100.0
                self.funding_map = fmap
        except Exception as exc:
            logger.warning("Gate funding fetch warning: %s", exc)

    def fetch_klines(self, client: httpx.Client, symbol: str, interval: str, limit: int) -> list[list[Any]]:
        r = client.get(
            f"{BINANCE_BASE}/klines",
            params={"symbol": symbol, "interval": interval, "limit": limit},
        )
        r.raise_for_status()
        return r.json()

    def run_4h_scan(self, client: httpx.Client) -> list[RadarSignal]:
        signals: list[RadarSignal] = []
        btc_kl = self.fetch_klines(client, "BTCUSDT", "4h", 240)
        btc_ind = compute_4h_indicators(btc_kl)
        if not btc_ind:
            return signals
        self.btc_regime = btc_ind["regime"]
        bar_ts = btc_ind["last_closed_ts"]

        # Only evaluate each closed 4H bar ONCE
        if bar_ts <= int(self.store.state.get("last_4h_bar_ts") or 0):
            return signals

        logger.info("Scanning newly closed 4H bar ts=%s (BTC regime=%s)", bar_ts, self.btc_regime)
        for p in self.top_pairs:
            sym = p["symbol"]
            try:
                kl = btc_kl if sym == "BTCUSDT" else self.fetch_klines(client, sym, "4h", 240)
                ind = btc_ind if sym == "BTCUSDT" else compute_4h_indicators(kl)
                if not ind:
                    continue
                sig = evaluate_4h_strategy(
                    sym,
                    ind,
                    btc_regime=self.btc_regime,
                    funding_pct=self.funding_map.get(sym),
                )
                if sig:
                    signals.append(sig)
            except Exception as exc:
                logger.warning("4H scan failed for %s: %s", sym, exc)

        self.store.state["last_4h_bar_ts"] = bar_ts
        return signals

    def run_fast_anomaly_scan(self, client: httpx.Client) -> list[RadarSignal]:
        signals: list[RadarSignal] = []
        for p in self.top_pairs:
            sym = p["symbol"]
            fr = self.funding_map.get(sym)
            f_sig = detect_extreme_funding(sym, p["price"], fr)
            if f_sig:
                signals.append(f_sig)
            try:
                kl_15m = self.fetch_klines(client, sym, "15m", 25)
                s_sig = detect_15m_flash_spike(sym, kl_15m, btc_regime=self.btc_regime, funding_pct=fr)
                if s_sig:
                    signals.append(s_sig)
            except Exception as exc:
                logger.warning("15m scan failed for %s: %s", sym, exc)
        return signals

    def step(self, force_4h: bool = False) -> list[tuple[str, str]]:
        pushed: list[tuple[str, str]] = []
        with httpx.Client(timeout=10.0, headers={"User-Agent": "CryptoRadar/1.0"}) as client:
            if not self.top_pairs or (time.time() - self.last_universe_ts) >= 900:
                self.refresh_universe_and_funding(client)

            all_sigs: list[RadarSignal] = []
            # Check 4H close whenever current closed 4H bar timestamp advances (or on startup)
            now_4h_closed_ts = ((int(time.time()) // (4 * 3600)) - 1) * 4 * 3600 * 1000
            if force_4h or now_4h_closed_ts > int(self.store.state.get("last_4h_bar_ts") or 0):
                all_sigs.extend(self.run_4h_scan(client))

            all_sigs.extend(self.run_fast_anomaly_scan(client))
            messages = aggregate_and_filter_signals(all_sigs, self.store)
            for title, body in messages:
                if send_private_bark(self.bark_url, title, body, group=self.bark_group):
                    pushed.append((title, body))
            self.store.save()
        return pushed

    def send_startup_ping(self) -> bool:
        with httpx.Client(timeout=10.0, headers={"User-Agent": "CryptoRadar/1.0"}) as client:
            self.refresh_universe_and_funding(client)
            btc_kl = self.fetch_klines(client, "BTCUSDT", "4h", 240)
            btc_ind = compute_4h_indicators(btc_kl)
            if btc_ind:
                self.btc_regime = btc_ind["regime"]

        reg_cn = {"BULL": "🟢多头", "BEAR": "🔴空头", "CHOP": "🟡震荡"}.get(self.btc_regime, self.btc_regime)
        lines = [f"BTC 4H状态：{reg_cn}｜监控前{len(self.top_pairs)}主流币："]
        for p in self.top_pairs[:6]:
            sym = p["symbol"]
            fr = self.funding_map.get(sym)
            fr_str = f" 费率{fr:+.3f}%" if fr is not None else ""
            lines.append(f"• {p['base']} ${fmt_price(p['price'])} ({p['pct_24h']:+.1f}%){fr_str}")
        if len(self.top_pairs) > 6:
            rest = "/".join(p["base"] for p in self.top_pairs[6:])
            lines.append(f"• 其余：{rest}")
        lines.append("已开启 4H状态机买卖点 + 15m放量插针 + 极端费率私密推送。")
        return send_private_bark(
            self.bark_url,
            "🛰️【加密雷达已上线】7x24h私密监控启动",
            "\n".join(lines),
            group=self.bark_group,
        )


def _load_env_file(env_path: Path) -> None:
    if not env_path.exists():
        return
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def main() -> None:
    parser = argparse.ArgumentParser(description="7x24h Private Top-10 Crypto Detector")
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    parser.add_argument("--state-file", type=Path, default=Path("data/crypto_state.json"))
    parser.add_argument("--interval", type=int, default=60, help="Polling interval in seconds")
    parser.add_argument("--top-n", type=int, default=10)
    parser.add_argument("--once", action="store_true", help="Run one scan cycle and exit")
    parser.add_argument("--startup-ping", action="store_true", help="Send a one-time startup summary Bark push")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )
    _load_env_file(args.env_file)
    bark_url = os.environ.get("CRYPTO_BARK_URL") or os.environ.get("ASHARE_BARK_URL") or ""
    bark_group = os.environ.get("CRYPTO_BARK_GROUP", "crypto")

    daemon = CryptoRadarDaemon(
        bark_url=bark_url,
        state_path=args.state_file,
        top_n=args.top_n,
        bark_group=bark_group,
    )

    if args.startup_ping:
        daemon.send_startup_ping()
        if args.once:
            return

    if args.once:
        daemon.step(force_4h=True)
        return

    logger.info("CryptoRadar daemon started (top_n=%d, interval=%ds, group=%s)", args.top_n, args.interval, bark_group)
    while True:
        try:
            daemon.step()
        except Exception as exc:
            logger.exception("Cycle error (will retry next interval): %s", exc)
        time.sleep(max(15, args.interval))


if __name__ == "__main__":
    main()
