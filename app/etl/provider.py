from __future__ import annotations

import datetime as dt
import logging
import random
import time
from dataclasses import dataclass
from typing import Protocol

import pandas as pd

logger = logging.getLogger(__name__)


def normalize_symbol(code: str) -> str:
    """Normalize A-share code (e.g. '000001', 'sz000001', '600519.SH') to '<6-digit>.<SH|SZ|BJ>'."""
    raw = str(code).strip().upper()
    if "." in raw:
        return raw
    if raw.startswith(("SH", "SZ", "BJ")) and len(raw) >= 8:
        return f"{raw[2:8]}.{raw[:2]}"
    digits = "".join(ch for ch in raw if ch.isdigit()).zfill(6)
    if digits.startswith(("60", "68", "90")):
        return f"{digits}.SH"
    if digits.startswith(("8", "4", "92")):
        return f"{digits}.BJ"
    return f"{digits}.SZ"


def infer_market_and_board(symbol: str) -> tuple[str, str]:
    digits, _, market = symbol.partition(".")
    if market == "SH":
        board = "STAR" if digits.startswith("688") else "MAIN"
        return "SH", board
    if market == "BJ":
        return "BJ", "BSE"
    board = "CHINEXT" if digits.startswith("300") or digits.startswith("301") else "MAIN"
    return "SZ", board


def bare_code(symbol: str) -> str:
    return symbol.split(".")[0]


@dataclass
class SnapshotBundle:
    trade_date: dt.date
    stocks_df: pd.DataFrame
    bars_df: pd.DataFrame
    top_sectors: list[dict]
    broken_board_count: int = 0
    max_continuous_up: int = 1
    promote_2_to_3_rate: float | None = None


class MarketDataProvider(Protocol):
    def is_trading_day(self, trade_date: dt.date) -> bool: ...
    def fetch_daily_snapshot(self, trade_date: dt.date) -> SnapshotBundle: ...
    def fetch_stock_history_qfq(
        self, symbol: str, start_date: dt.date, end_date: dt.date
    ) -> pd.DataFrame: ...
    def fetch_capital_flow_and_lhb(self, trade_date: dt.date) -> pd.DataFrame: ...


class AKShareProvider:
    """Production provider backed by AKShare (Sina Spot + THS Sectors + Eastmoney Hist/ZT/LHB)."""

    def _ak(self):
        import akshare as ak
        return ak

    def is_trading_day(self, trade_date: dt.date) -> bool:
        ak = self._ak()
        df = ak.tool_trade_date_hist_sina()
        dates = pd.to_datetime(df["trade_date"]).dt.date
        return trade_date in set(dates)

    def latest_trading_day(self, on_or_before: dt.date) -> dt.date:
        ak = self._ak()
        df = ak.tool_trade_date_hist_sina()
        dates = sorted(d for d in pd.to_datetime(df["trade_date"]).dt.date if d <= on_or_before)
        return dates[-1]

    def fetch_sector_map_sina(self) -> dict[str, tuple[str, str]]:
        """Fetch Sina industry sector -> symbol mapping (~49 sectors, ~10s)."""
        ak = self._ak()
        sec_map: dict[str, tuple[str, str]] = {}
        try:
            sec_df = ak.stock_sector_spot(indicator="新浪行业")
            for _, row in sec_df.iterrows():
                label = str(row.get("label", "")).strip()
                sec_name = str(row.get("板块", "")).strip()
                if not label or not sec_name:
                    continue
                try:
                    detail = ak.stock_sector_detail(sector=label)
                    if detail is not None and not detail.empty:
                        code_col = "symbol" if "symbol" in detail.columns else "代码"
                        for c in detail[code_col].tolist():
                            sec_map[normalize_symbol(str(c))] = (label, sec_name)
                except Exception:
                    continue
        except Exception as exc:
            logger.warning("Sina sector map fetch degraded: %s", exc)
        return sec_map

    def _fetch_top_sectors(self) -> list[dict]:
        ak = self._ak()
        top_sectors: list[dict] = []
        try:
            ths_df = ak.stock_board_industry_summary_ths()
            if ths_df is not None and not ths_df.empty:
                ths_df = ths_df.copy()
                ths_df["_pct"] = pd.to_numeric(ths_df["涨跌幅"], errors="coerce").fillna(-999.0)
                ths_df = ths_df.sort_values(by="_pct", ascending=False)
                for _, row in ths_df.head(5).iterrows():
                    inflow_yi = float(pd.to_numeric(row.get("净流入"), errors="coerce") or 0.0)
                    top_sectors.append(
                        {
                            "sector_code": str(row.get("板块", "")),
                            "sector_name": str(row.get("板块", "")),
                            "pct_chg": float(row.get("_pct", 0.0)),
                            "net_inflow": inflow_yi * 1e8,
                            "leader_symbol": "",
                            "leader_name": str(row.get("领涨股", "")),
                        }
                    )
                return top_sectors
        except Exception as exc:
            logger.warning("THS industry summary degraded: %s", exc)

        try:
            sina_sec = ak.stock_sector_spot(indicator="新浪行业")
            if sina_sec is not None and not sina_sec.empty:
                sina_sec = sina_sec.copy()
                sina_sec["_pct"] = pd.to_numeric(sina_sec["涨跌幅"], errors="coerce").fillna(-999.0)
                sina_sec = sina_sec.sort_values(by="_pct", ascending=False)
                for _, row in sina_sec.head(5).iterrows():
                    top_sectors.append(
                        {
                            "sector_code": str(row.get("label", "")),
                            "sector_name": str(row.get("板块", "")),
                            "pct_chg": float(row.get("_pct", 0.0)),
                            "net_inflow": float(pd.to_numeric(row.get("总成交额"), errors="coerce") or 0.0),
                            "leader_symbol": "",
                            "leader_name": str(row.get("股票名称", "")),
                        }
                    )
        except Exception as exc:
            logger.warning("Sina sector summary degraded: %s", exc)
        return top_sectors

    def fetch_daily_snapshot(self, trade_date: dt.date) -> SnapshotBundle:
        ak = self._ak()
        spot = ak.stock_zh_a_spot()
        top_sectors = self._fetch_top_sectors()

        broken_count = 0
        max_up = 1
        zt_sector_map: dict[str, str] = {}
        try:
            date_s = trade_date.strftime("%Y%m%d")
            zb_df = ak.stock_zt_pool_zbgc_em(date=date_s)
            broken_count = len(zb_df) if zb_df is not None else 0
            zt_df = ak.stock_zt_pool_em(date=date_s)
            if zt_df is not None and not zt_df.empty:
                if "连板数" in zt_df.columns:
                    max_up = int(pd.to_numeric(zt_df["连板数"], errors="coerce").max() or 1)
                if "代码" in zt_df.columns and "所属行业" in zt_df.columns:
                    for _, zr in zt_df.iterrows():
                        zt_sector_map[normalize_symbol(str(zr["代码"]))] = str(zr["所属行业"] or "")
        except Exception as exc:
            logger.warning("ZT/ZB pool fetch degraded: %s", exc)

        rows_stock = []
        rows_bar = []
        for _, r in spot.iterrows():
            code = str(r.get("代码", "")).strip()
            if not code:
                continue
            symbol = normalize_symbol(code)
            name = str(r.get("名称", "")).strip()
            market, board = infer_market_and_board(symbol)

            close_val = pd.to_numeric(r.get("最新价"), errors="coerce")
            open_val = pd.to_numeric(r.get("今开"), errors="coerce")
            high_val = pd.to_numeric(r.get("最高"), errors="coerce")
            low_val = pd.to_numeric(r.get("最低"), errors="coerce")
            prev_close = pd.to_numeric(r.get("昨收"), errors="coerce")
            vol_shares_raw = pd.to_numeric(r.get("成交量"), errors="coerce")
            amount = pd.to_numeric(r.get("成交额"), errors="coerce")
            pct_chg = pd.to_numeric(r.get("涨跌幅"), errors="coerce")

            is_suspended = pd.isna(close_val) or pd.isna(vol_shares_raw) or float(vol_shares_raw or 0) <= 0
            if is_suspended:
                close_f = float(prev_close) if pd.notna(prev_close) else 0.0
                open_f = high_f = low_f = close_f
                vol_shares = 0.0
                amt_f = 0.0
            else:
                close_f = float(close_val)
                open_f = float(open_val) if pd.notna(open_val) else close_f
                high_f = float(high_val) if pd.notna(high_val) else close_f
                low_f = float(low_val) if pd.notna(low_val) else close_f
                vol_shares = float(vol_shares_raw)
                amt_f = float(amount) if pd.notna(amount) else 0.0

            pct_f = float(pct_chg) if pd.notna(pct_chg) else 0.0
            limit_threshold = 19.8 if board in ("CHINEXT", "STAR") else (29.5 if board == "BSE" else 9.8)
            if is_suspended:
                limit_status = "NONE"
            elif pct_f >= limit_threshold and abs(high_f - low_f) < 1e-6:
                limit_status = "ONE_WORD_UP"
            elif pct_f >= limit_threshold:
                limit_status = "LIMIT_UP"
            elif pct_f <= -limit_threshold and abs(high_f - low_f) < 1e-6:
                limit_status = "ONE_WORD_DOWN"
            elif pct_f <= -limit_threshold:
                limit_status = "LIMIT_DOWN"
            else:
                limit_status = "NONE"

            sec_name = zt_sector_map.get(symbol, "")
            rows_stock.append(
                {
                    "symbol": symbol,
                    "name": name,
                    "market": market,
                    "board": board,
                    "sector_code": "",
                    "sector_name": sec_name,
                    "is_st": ("ST" in name.upper()),
                    "is_delisting": ("退" in name),
                    "float_mkt_cap": None,
                }
            )
            if close_f > 0:
                rows_bar.append(
                    {
                        "symbol": symbol,
                        "trade_date": trade_date,
                        "open": open_f,
                        "high": high_f,
                        "low": low_f,
                        "close": close_f,
                        "prev_close": float(prev_close) if pd.notna(prev_close) else None,
                        "volume": vol_shares,
                        "amount": amt_f,
                        "pct_chg": pct_f,
                        "turnover_rate": None,
                        "is_suspended": is_suspended,
                        "limit_status": limit_status,
                    }
                )

        return SnapshotBundle(
            trade_date=trade_date,
            stocks_df=pd.DataFrame(rows_stock),
            bars_df=pd.DataFrame(rows_bar),
            top_sectors=top_sectors,
            broken_board_count=broken_count,
            max_continuous_up=max_up,
        )

    def fetch_stock_history_qfq(
        self, symbol: str, start_date: dt.date, end_date: dt.date, sleep_jitter: bool = True
    ) -> pd.DataFrame:
        ak = self._ak()
        if sleep_jitter:
            time.sleep(random.uniform(0.05, 0.15))

        digits, _, market = symbol.partition(".")
        prefixed = f"{market.lower()}{digits}"

        # Primary: Sina daily QFQ (reliable on cloud IPs)
        try:
            df = ak.stock_zh_a_daily(
                symbol=prefixed,
                start_date=start_date.strftime("%Y%m%d"),
                end_date=end_date.strftime("%Y%m%d"),
                adjust="qfq",
            )
            if df is not None and not df.empty:
                out = pd.DataFrame(
                    {
                        "symbol": symbol,
                        "trade_date": pd.to_datetime(df["date"]).dt.date,
                        "open": pd.to_numeric(df["open"], errors="coerce"),
                        "high": pd.to_numeric(df["high"], errors="coerce"),
                        "low": pd.to_numeric(df["low"], errors="coerce"),
                        "close": pd.to_numeric(df["close"], errors="coerce"),
                        "volume": pd.to_numeric(df["volume"], errors="coerce"),
                        "amount": pd.to_numeric(df["amount"], errors="coerce"),
                        "turnover_rate": pd.to_numeric(df.get("turnover"), errors="coerce") * 100.0,
                    }
                )
                out["prev_close"] = out["close"].shift(1)
                out["pct_chg"] = ((out["close"] / out["prev_close"]) - 1.0) * 100.0
                out["is_suspended"] = out["volume"].fillna(0) <= 0
                out["limit_status"] = "NONE"
                return out.dropna(subset=["close"])
        except Exception as exc:
            logger.debug("Sina hist fallback for %s: %s", symbol, exc)

        # Fallback: Tencent QFQ
        try:
            df_tx = ak.stock_zh_a_hist_tx(
                symbol=prefixed,
                start_date=start_date.strftime("%Y%m%d"),
                end_date=end_date.strftime("%Y%m%d"),
                adjust="qfq",
            )
            if df_tx is not None and not df_tx.empty:
                out = pd.DataFrame(
                    {
                        "symbol": symbol,
                        "trade_date": pd.to_datetime(df_tx["date"]).dt.date,
                        "open": pd.to_numeric(df_tx["open"], errors="coerce"),
                        "high": pd.to_numeric(df_tx["high"], errors="coerce"),
                        "low": pd.to_numeric(df_tx["low"], errors="coerce"),
                        "close": pd.to_numeric(df_tx["close"], errors="coerce"),
                        "volume": pd.to_numeric(df_tx["volume"], errors="coerce") * 100.0,
                        "amount": pd.to_numeric(df_tx["amount"], errors="coerce") * 10000.0
                        if "amount" in df_tx.columns
                        else pd.to_numeric(df_tx["close"], errors="coerce")
                        * pd.to_numeric(df_tx["volume"], errors="coerce")
                        * 100.0,
                        "turnover_rate": None,
                    }
                )
                out["prev_close"] = out["close"].shift(1)
                out["pct_chg"] = ((out["close"] / out["prev_close"]) - 1.0) * 100.0
                out["is_suspended"] = out["volume"].fillna(0) <= 0
                out["limit_status"] = "NONE"
                return out.dropna(subset=["close"])
        except Exception as exc:
            logger.debug("Tencent hist failed for %s: %s", symbol, exc)

        return pd.DataFrame()

    def fetch_capital_flow_and_lhb(self, trade_date: dt.date) -> pd.DataFrame:
        ak = self._ak()
        records: dict[str, dict] = {}
        try:
            date_s = trade_date.strftime("%Y%m%d")
            lhb_df = ak.stock_lhb_detail_em(start_date=date_s, end_date=date_s)
            if lhb_df is not None and not lhb_df.empty:
                for _, r in lhb_df.iterrows():
                    code = str(r.get("代码", "")).strip()
                    if not code:
                        continue
                    sym = normalize_symbol(code)
                    net_buy = float(pd.to_numeric(r.get("龙虎榜净买额"), errors="coerce") or 0.0)
                    records[sym] = {
                        "symbol": sym,
                        "trade_date": trade_date,
                        "main_net_inflow": net_buy,
                        "main_inflow_ratio": 0.0,
                        "is_lhb": True,
                        "lhb_inst_net_buy": net_buy,
                        "lhb_tags": '["LHB_NET_BUY"]' if net_buy > 0 else '["LHB"]',
                    }
        except Exception as exc:
            logger.warning("LHB detail fetch degraded: %s", exc)

        return pd.DataFrame(list(records.values()))
