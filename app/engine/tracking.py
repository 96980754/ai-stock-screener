from __future__ import annotations

import datetime as dt
import json
import logging
import urllib.request
from typing import Any

from app.db import DuckDBManager, db_manager

logger = logging.getLogger(__name__)


def classify_open_style(open_pct: float | None) -> tuple[str, str]:
    """Classify T+1 open gap into fine-grained style buckets."""
    if open_pct is None:
        return "PENDING", "待开盘"
    if open_pct < -1.8:
        return "DEEP_DIP", "深低开"
    if open_pct <= -0.3:
        return "MILD_DIP", "微幅低开"
    if open_pct <= 0.5:
        return "FLAT", "平开"
    if open_pct <= 1.5:
        return "MILD_UP", "微幅高开"
    if open_pct < 3.5:
        return "MID_UP", "中高开"
    return "HIGH_UP", "大幅高开"


def classify_open_verdict(
    close_at_signal: float | None,
    struct_stop: float | None,
    open_price: float | None,
) -> tuple[str, str, float | None, float | None]:
    """Evaluate T+1 open price against T-day signal close & structural stop.

    Returns: (verdict, reason, open_pct, open_stop_dist_pct)
      verdict in {'BUY_OK', 'WATCH', 'SKIP_HIGH', 'SKIP_BROKEN', 'PENDING'}
    """
    if not close_at_signal or close_at_signal <= 0 or not open_price or open_price <= 0:
        return "PENDING", "等待次日开盘集合竞价", None, None

    open_pct = round((open_price / close_at_signal - 1.0) * 100.0, 2)
    stop_dist_pct: float | None = None
    if struct_stop and struct_stop > 0:
        stop_dist_pct = round((open_price - struct_stop) / open_price * 100.0, 2)

    if struct_stop and struct_stop > 0 and open_price <= struct_stop:
        return (
            "SKIP_BROKEN",
            f"开盘价 {open_price:.2f} 跌破结构止损位 {struct_stop:.2f}，形态破坏放弃",
            open_pct,
            stop_dist_pct,
        )
    if open_pct <= -4.0:
        return (
            "SKIP_BROKEN",
            f"大幅低开 {open_pct:+.2f}% (≤-4%)，结构走弱放弃",
            open_pct,
            stop_dist_pct,
        )
    if open_pct >= 1.5:
        return (
            "SKIP_HIGH",
            f"高开 {open_pct:+.2f}% (≥+1.5%)，盈亏比恶化不追高",
            open_pct,
            stop_dist_pct,
        )
    if -3.0 <= open_pct <= 0.5:
        _, style_label = classify_open_style(open_pct)
        return (
            "BUY_OK",
            f"{style_label} ({open_pct:+.2f}%) · 黄金低吸/平开区间，结构止损完好",
            open_pct,
            stop_dist_pct,
        )
    _, style_label = classify_open_style(open_pct)
    if open_pct > 0.5:
        return (
            "WATCH",
            f"{style_label} ({open_pct:+.2f}%) · 竞价不追高，等回踩平盘/分时均线承接",
            open_pct,
            stop_dist_pct,
        )
    return (
        "WATCH",
        f"{style_label} ({open_pct:+.2f}%) · 偏深低开，观察开盘15分钟承接",
        open_pct,
        stop_dist_pct,
    )


def _to_tencent_symbol(symbol: str) -> str:
    code, _, mkt = symbol.partition(".")
    mkt_u = mkt.upper()
    if mkt_u == "SH":
        return f"sh{code}"
    if mkt_u == "SZ":
        return f"sz{code}"
    if mkt_u == "BJ":
        return f"bj{code}"
    return f"sh{code}" if code.startswith(("5", "6")) else f"sz{code}"


def fetch_realtime_quotes(symbols: list[str], timeout: float = 6.0) -> dict[str, dict[str, Any]]:
    """Fetch fast realtime A-share quotes via Tencent qt.gtimg.cn (single batch request)."""
    if not symbols:
        return {}
    tx_to_sym = {_to_tencent_symbol(s): s for s in symbols}
    url = "http://qt.gtimg.cn/q=" + ",".join(tx_to_sym.keys())
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    out: dict[str, dict[str, Any]] = {}
    try:
        raw = urllib.request.urlopen(req, timeout=timeout).read().decode("gbk", errors="ignore")
    except Exception as exc:
        logger.warning("Tencent realtime quote fetch failed: %s", exc)
        return out

    for line in raw.splitlines():
        line = line.strip()
        if not line.startswith("v_") or '="' not in line:
            continue
        lhs, _, rhs = line.partition('="')
        tx_sym = lhs[2:]
        sym = tx_to_sym.get(tx_sym)
        if not sym:
            continue
        parts = rhs.rstrip('";').split("~")
        if len(parts) < 38:
            continue
        try:
            price = float(parts[3]) if parts[3] else 0.0
            prev_close = float(parts[4]) if parts[4] else 0.0
            open_px = float(parts[5]) if parts[5] else 0.0
            pct_chg = float(parts[32]) if parts[32] else 0.0
            ts_raw = parts[30] if len(parts) > 30 else ""
            quote_date: dt.date | None = None
            if len(ts_raw) >= 8 and ts_raw[:8].isdigit():
                quote_date = dt.date(int(ts_raw[:4]), int(ts_raw[4:6]), int(ts_raw[6:8]))
            out[sym] = {
                "price": price if price > 0 else None,
                "prev_close": prev_close if prev_close > 0 else None,
                "open": open_px if open_px > 0 else None,
                "pct_chg": pct_chg,
                "quote_date": quote_date,
            }
        except ValueError:
            continue
    return out


def backfill_signal_tracking(
    db: DuckDBManager = db_manager,
    lookback_days: int = 90,
    force: bool = False,
) -> dict[str, int]:
    """Backfill T+1 open validation, TP/SL hit dates & T+1/T+3/T+5 returns using daily_bars.

    Once a pick has hit take-profit (TP_HIT), stop-loss (SL_HIT), or T+15 expiry (TIME_EXIT),
    it is frozen and skipped on subsequent runs unless `force=True`.
    """
    from app.engine.funnel import compute_take_profit

    with db.cursor() as cur:
        max_row = cur.execute("SELECT MAX(trade_date) FROM daily_picks").fetchone()
        if not max_row or max_row[0] is None:
            return {"updated": 0}
        cutoff = max_row[0] - dt.timedelta(days=lookback_days)
        picks = cur.execute(
            """
            SELECT trade_date, symbol, tags, close_at_signal, struct_stop, take_profit, exit_status
            FROM daily_picks
            WHERE trade_date >= ?
            ORDER BY trade_date DESC
            """,
            [cutoff],
        ).fetchall()

        if not picks:
            return {"updated": 0}

        active_picks = [
            p for p in picks
            if force or p[6] not in ("TP_HIT", "SL_HIT", "BE_HIT", "TIME_EXIT", "SKIPPED")
        ]
        if not active_picks:
            return {"updated": 0, "skipped_closed": len(picks)}

        symbols = sorted({p[1] for p in active_picks})
        placeholders = ",".join(["?"] * len(symbols))
        bars_rows = cur.execute(
            f"""
            SELECT symbol, trade_date, open, high, low, close
            FROM daily_bars
            WHERE symbol IN ({placeholders}) AND trade_date > ?
            ORDER BY symbol, trade_date ASC
            """,
            [*symbols, cutoff],
        ).fetchall()

    # Group bars by symbol
    bars_by_sym: dict[str, list[tuple[dt.date, float, float, float, float]]] = {}
    for sym, td, op, hi, lo, cl in bars_rows:
        bars_by_sym.setdefault(sym, []).append((td, float(op), float(hi), float(lo), float(cl)))

    updates: list[tuple[Any, ...]] = []
    tp_only_updates: list[tuple[Any, ...]] = []
    for sig_date, sym, tags, close_sig, struct_stop, take_profit, _old_exit in active_picks:
        tp = float(take_profit) if (take_profit is not None and take_profit > 0) else compute_take_profit(float(close_sig or 0.0), struct_stop, tags)
        sym_bars = bars_by_sym.get(sym, [])
        future15 = [b for b in sym_bars if b[0] > sig_date][:15]
        if not future15:
            if take_profit is None and tp > 0:
                tp_only_updates.append((tp, "PENDING", sig_date, sym))
            continue

        future = future15[:5]
        t1_date, t1_open, _, _, t1_close = future[0]
        verdict, reason, open_pct, stop_dist_pct = classify_open_verdict(close_sig, struct_stop, t1_open)

        ret_1d = round((t1_close / t1_open - 1.0) * 100.0, 2) if t1_open > 0 else None
        ret_3d = round((future[2][4] / t1_open - 1.0) * 100.0, 2) if len(future) >= 3 and t1_open > 0 else None
        ret_5d = round((future[4][4] / t1_open - 1.0) * 100.0, 2) if len(future) >= 5 and t1_open > 0 else None
        max_hi = max(b[2] for b in future)
        max_up_5d = round((max_hi / t1_open - 1.0) * 100.0, 2) if t1_open > 0 else None
        hit_stop_5d = (
            any(b[3] <= struct_stop for b in future)
            if (struct_stop is not None and struct_stop > 0)
            else None
        )

        # Close WATCH dead state conservatively at EOD if never confirmed intraday,
        # and mark non-BUY_OK entries as terminal SKIPPED (do not simulate fake HOLDING).
        if verdict == "WATCH":
            verdict = "WATCH_EXPIRED"
            reason = f"{reason} · 10:00前未确认回踩，超时放弃"

        if verdict != "BUY_OK":
            exit_status = "SKIPPED"
            exit_date = t1_date
            exit_ret = None
            be_armed = False
            effective_stop = struct_stop
        else:
            # Parse tags to enable zero-lookahead +6% EOD breakeven protection on LOW_VOL_VALUE
            if isinstance(tags, str):
                try:
                    tag_list = json.loads(tags)
                except Exception:
                    tag_list = [tags]
            else:
                tag_list = list(tags or [])
            use_be_protect = "LOW_VOL_VALUE" in tag_list

            # Simulate chronological TP / BE / SL trigger respecting A-share T+1 (sellable from idx >= 1)
            # + T+1 close stop-breach unconditional exit at T+2 open + one-word limit-down lock deferral
            t1_broken = bool(struct_stop and struct_stop > 0 and t1_close <= struct_stop)
            exit_status = "SL_NEXT_OPEN" if (t1_broken and len(future15) == 1) else "HOLDING"
            exit_date = None
            exit_ret = None
            init_stop = float(struct_stop) if (struct_stop is not None and struct_stop > 0) else 0.0
            dyn_stop = init_stop
            be_armed = False
            peak_prev_close = t1_close
            if t1_open > 0:
                for idx in range(1, len(future15)):
                    b_date, bo, bh, bl, bc = future15[idx]
                    prev_close = future15[idx - 1][4]
                    # Update zero-lookahead breakeven stop using STRICTLY prior trading day's EOD close
                    if use_be_protect:
                        if prev_close > peak_prev_close:
                            peak_prev_close = prev_close
                        if peak_prev_close >= t1_open * 1.06:
                            be_armed = True
                            dyn_stop = max(dyn_stop, round(t1_open * 1.005, 3))

                    # One-word limit-down: cannot sell today, defer to next tradable bar
                    if bh == bl and prev_close > 0 and (bo / prev_close - 1.0) <= -0.095:
                        continue
                    if t1_broken:
                        exit_status = "SL_HIT"
                        exit_date = b_date
                        exit_ret = round((bo / t1_open - 1.0) * 100.0, 2)
                        break
                    if dyn_stop > 0 and bo <= dyn_stop:
                        exit_status = "BE_HIT" if (be_armed and dyn_stop > init_stop) else "SL_HIT"
                        exit_date = b_date
                        exit_ret = round((bo / t1_open - 1.0) * 100.0, 2)
                        break
                    if tp > 0 and bo >= tp:
                        exit_status = "TP_HIT"
                        exit_date = b_date
                        exit_ret = round((bo / t1_open - 1.0) * 100.0, 2)
                        break
                    if dyn_stop > 0 and bl <= dyn_stop:
                        exit_status = "BE_HIT" if (be_armed and dyn_stop > init_stop) else "SL_HIT"
                        exit_date = b_date
                        exit_ret = round((dyn_stop / t1_open - 1.0) * 100.0, 2)
                        break
                    if tp > 0 and bh >= tp:
                        exit_status = "TP_HIT"
                        exit_date = b_date
                        exit_ret = round((tp / t1_open - 1.0) * 100.0, 2)
                        break

                # For still-HOLDING LOW_VOL_VALUE positions, also check latest EOD close to arm tomorrow's BE stop
                if exit_status == "HOLDING" and use_be_protect:
                    last_eod_close = future15[-1][4]
                    if last_eod_close > peak_prev_close:
                        peak_prev_close = last_eod_close
                    if peak_prev_close >= t1_open * 1.06:
                        be_armed = True
                        dyn_stop = max(dyn_stop, round(t1_open * 1.005, 3))

                # Auto-close zombie holdings at T+15 close if neither TP nor SL triggered in 15 trading days
                if exit_status in ("HOLDING", "SL_NEXT_OPEN") and len(future15) >= 15:
                    b_date, _, _, _, bc = future15[14]
                    exit_status = "TIME_EXIT"
                    exit_date = b_date
                    exit_ret = round((bc / t1_open - 1.0) * 100.0, 2)

            effective_stop = round(dyn_stop, 3) if dyn_stop > 0 else struct_stop

        updates.append((
            tp,
            t1_date,
            t1_open,
            open_pct,
            verdict,
            reason,
            stop_dist_pct,
            ret_1d,
            ret_3d,
            ret_5d,
            max_up_5d,
            hit_stop_5d,
            exit_status,
            exit_date,
            exit_ret,
            be_armed,
            effective_stop,
            sig_date,
            sym,
        ))

    if updates or tp_only_updates:
        with db.transaction() as cur:
            if tp_only_updates:
                cur.executemany(
                    "UPDATE daily_picks SET take_profit = ?, exit_status = COALESCE(exit_status, ?) WHERE trade_date = ? AND symbol = ?",
                    tp_only_updates,
                )
            if updates:
                cur.executemany(
                    """
                    UPDATE daily_picks
                    SET take_profit = ?,
                        next_trade_date = ?,
                        next_open = ?,
                        next_open_pct = ?,
                        open_verdict = ?,
                        open_verdict_reason = ?,
                        open_stop_dist_pct = ?,
                        ret_1d = ?,
                        ret_3d = ?,
                        ret_5d = ?,
                        max_up_5d = ?,
                        hit_stop_5d = ?,
                        exit_status = ?,
                        exit_date = ?,
                        exit_ret = ?,
                        be_armed = ?,
                        effective_stop = ?
                    WHERE trade_date = ? AND symbol = ?
                    """,
                    updates,
                )

    return {
        "updated": len(updates),
        "tp_seeded": len(tp_only_updates),
        "skipped_closed": len(picks) - len(active_picks),
    }


def _resolve_latest_signal_date(cur) -> dt.date | None:
    """Resolve the latest signal date including 0-pick days where FUNNEL succeeded."""
    f_row = cur.execute(
        "SELECT MAX(trade_date) FROM etl_job_runs WHERE stage = 'FUNNEL' AND status = 'SUCCESS'"
    ).fetchone()
    p_row = cur.execute("SELECT MAX(trade_date) FROM daily_picks").fetchone()
    f_dt = f_row[0] if f_row and f_row[0] is not None else None
    p_dt = p_row[0] if p_row and p_row[0] is not None else None
    if f_dt and p_dt:
        return max(f_dt, p_dt)
    return f_dt or p_dt


def refresh_next_open_validation(
    db: DuckDBManager = db_manager,
    signal_date: dt.date | None = None,
    use_realtime: bool = True,
) -> dict[str, Any]:
    """Validate T+1 open for the latest signal batch (uses daily_bars if closed, else realtime quotes)."""
    # First ensure any available T+1..T+15 daily_bars are backfilled
    backfill_signal_tracking(db=db, lookback_days=45)

    with db.cursor() as cur:
        if signal_date is None:
            signal_date = _resolve_latest_signal_date(cur)
            if signal_date is None:
                return {"signal_date": None, "updated": 0}

        picks = cur.execute(
            """
            SELECT symbol, close_at_signal, struct_stop, next_trade_date, next_open
            FROM daily_picks
            WHERE trade_date = ?
            """,
            [signal_date],
        ).fetchall()

    if not picks:
        return {"signal_date": str(signal_date), "updated": 0, "empty_signal_day": True}

    if not use_realtime:
        return {"signal_date": str(signal_date), "updated": len(picks)}

    symbols = [p[0] for p in picks]
    quotes = fetch_realtime_quotes(symbols)
    if not quotes:
        return {"signal_date": str(signal_date), "updated": 0, "realtime_fetched": 0}

    now_ts = dt.datetime.now()
    updates: list[tuple[Any, ...]] = []
    for sym, close_sig, struct_stop, existing_next_date, existing_next_open in picks:
        q = quotes.get(sym)
        if not q:
            continue
        q_date = q.get("quote_date")
        # Only apply realtime open as T+1 open if quote_date is strictly after signal_date
        # AND never overwrite an already-recorded earlier T+1 open date with T+2/later quotes!
        if q_date and q_date > signal_date and q.get("open"):
            if existing_next_date is not None and q_date > existing_next_date:
                continue
            op = q["open"]
            verdict, reason, open_pct, stop_dist_pct = classify_open_verdict(close_sig, struct_stop, op)
            live_px = q.get("price")
            live_pct = round((live_px / close_sig - 1.0) * 100.0, 2) if (live_px and close_sig) else None

            # Close WATCH state machine intraday: pullback <= close*1.003 before 10:00 -> BUY_OK; >=10:00 -> WATCH_EXPIRED
            if verdict == "WATCH":
                is_after_cutoff = now_ts.date() > q_date or (
                    now_ts.date() == q_date and now_ts.time() >= dt.time(10, 0)
                )
                if (
                    not is_after_cutoff
                    and live_px is not None
                    and close_sig
                    and live_px <= close_sig * 1.003
                    and (not struct_stop or live_px > struct_stop)
                ):
                    verdict = "BUY_OK"
                    reason = f"盘中回踩至 {live_px:.2f} (≤信号收盘×1.003)，WATCH 转符合买点"
                elif is_after_cutoff:
                    verdict = "WATCH_EXPIRED"
                    reason = f"{reason} · 10:00 前未回踩至买点区间，超时放弃"

            updates.append((
                q_date,
                op,
                open_pct,
                verdict,
                reason,
                stop_dist_pct,
                live_px,
                live_pct,
                now_ts,
                signal_date,
                sym,
            ))

    if updates:
        with db.transaction() as cur:
            cur.executemany(
                """
                UPDATE daily_picks
                SET next_trade_date = ?,
                    next_open = ?,
                    next_open_pct = ?,
                    open_verdict = ?,
                    open_verdict_reason = ?,
                    open_stop_dist_pct = ?,
                    live_price = ?,
                    live_pct = ?,
                    live_updated_at = ?
                WHERE trade_date = ? AND symbol = ?
                """,
                updates,
            )

    return {
        "signal_date": str(signal_date),
        "updated": len(updates),
        "realtime_fetched": len(quotes),
    }
