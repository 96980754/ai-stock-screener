from __future__ import annotations

import datetime as dt
import json
from typing import Any

import numpy as np
from fastapi import APIRouter, HTTPException, Query

from app.db import db_manager
from app.engine.funnel import compute_market_regime
from app.engine.indicators import compute_stock_fsm
from app.etl.demo_seed import seed_demo_data
from app.etl.pipeline import PostMarketPipeline
from app.schemas import (
    EtlTriggerRequest,
    FavoriteToggleRequest,
    FavoriteUpsertRequest,
    JournalCreateRequest,
    JournalUpdateRequest,
)

router = APIRouter(prefix="/api", tags=["ashare"])


def _parse_json(val: Any, default: Any):
    if val is None:
        return default
    if isinstance(val, (list, dict)):
        return val
    try:
        return json.loads(val)
    except Exception:
        return default


def _latest_trade_date() -> dt.date | None:
    with db_manager.cursor() as cur:
        row = cur.execute("SELECT MAX(trade_date) FROM daily_bars").fetchone()
    return row[0] if row and row[0] is not None else None


def _latest_signals_date() -> dt.date | None:
    with db_manager.cursor() as cur:
        row = cur.execute("SELECT MAX(trade_date) FROM daily_picks").fetchone()
    return row[0] if row and row[0] is not None else _latest_trade_date()


def _compute_rr(entry: float | None, stop_loss: float | None, target: float | None) -> float | None:
    if entry is None or stop_loss is None or target is None:
        return None
    risk = entry - stop_loss
    if risk <= 0:
        return None
    return round((target - entry) / risk, 2)


@router.get("/sentiment/latest")
def get_sentiment_latest(date: dt.date | None = Query(default=None)):
    with db_manager.cursor() as cur:
        if date is not None:
            row = cur.execute(
                "SELECT * FROM market_sentiment WHERE trade_date = ?", [date]
            ).fetchone()
        else:
            row = cur.execute(
                "SELECT * FROM market_sentiment ORDER BY trade_date DESC LIMIT 1"
            ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="未找到市场情绪数据")
        cols = [d[0] for d in cur.description]
        data = dict(zip(cols, row))

        # Count how many candidates belong to each top sector on this date
        picks_rows = cur.execute(
            """
            SELECT s.sector_name, COUNT(*) AS cnt
            FROM daily_picks p
            JOIN stock_basic s ON p.symbol = s.symbol
            WHERE p.trade_date = ?
            GROUP BY s.sector_name
            """,
            [data["trade_date"]],
        ).fetchall()
        sector_counts = {r[0]: int(r[1]) for r in picks_rows if r[0]}

    top_sectors = _parse_json(data.get("top_sectors"), [])
    for sec in top_sectors:
        sec["candidate_count"] = sector_counts.get(sec.get("sector_name", ""), 0)

    regime, pct_above_ma20 = compute_market_regime(data["trade_date"], db=db_manager)

    return {
        "trade_date": str(data["trade_date"]),
        "regime": regime,
        "pct_above_ma20": pct_above_ma20,
        "total_amount": data["total_amount"],
        "amount_delta": data["amount_delta"],
        "amount_delta_pct": data["amount_delta_pct"],
        "breadth": {
            "up": data["up_count"],
            "down": data["down_count"],
            "flat": data["flat_count"],
        },
        "emotion": {
            "limit_up_count": data["limit_up_count"],
            "limit_down_count": data["limit_down_count"],
            "broken_board_count": data["broken_board_count"],
            "broken_board_rate": data["broken_board_rate"],
            "max_continuous_up": data["max_continuous_up"],
            "prev_limit_up_prem": data["prev_limit_up_prem"],
            "promote_2_to_3_rate": data["promote_2_to_3_rate"],
        },
        "top_sectors": top_sectors,
    }


@router.get("/sentiment/history")
def get_sentiment_history(days: int = Query(default=30, ge=5, le=180)):
    with db_manager.cursor() as cur:
        rows = cur.execute(
            """
            SELECT trade_date, total_amount, amount_delta_pct, up_count, down_count,
                   limit_up_count, limit_down_count, broken_board_rate, max_continuous_up,
                   prev_limit_up_prem
            FROM market_sentiment
            ORDER BY trade_date DESC
            LIMIT ?
            """,
            [days],
        ).fetchall()
        cols = [d[0] for d in cur.description]
    items = [dict(zip(cols, r)) for r in reversed(rows)]
    for item in items:
        item["trade_date"] = str(item["trade_date"])
    return {"items": items}


@router.get("/signals")
def get_signals(
    date: dt.date | None = Query(default=None),
    tag: str = Query(default="ALL"),
    sector: str | None = Query(default=None),
    favorites_only: bool = Query(default=False),
    include_untradable: bool = Query(default=False),
    sort_by: str = Query(default="total_score"),
):
    target_date = date or _latest_signals_date()
    if target_date is None:
        return {
            "trade_date": None,
            "tag_counts": {"ALL": 0, "LOW_VOL_VALUE": 0, "DIV_BOTTOM": 0, "N_PULLBACK": 0},
            "favorites_count": 0,
            "items": [],
        }

    with db_manager.cursor() as cur:
        rows = cur.execute(
            """
            SELECT
                p.symbol,
                s.name,
                s.board,
                COALESCE(NULLIF(sf.industry, ''), s.sector_name) AS sector_name,
                s.risk_flags,
                b.close,
                b.pct_chg,
                b.amount,
                b.turnover_rate,
                b.limit_status,
                i.vol_ratio,
                p.funnel_stage,
                p.is_bypass_trend,
                p.is_tradable,
                p.tags,
                p.reasons,
                p.base_score,
                p.bonus_score,
                p.total_score,
                p.struct_stop,
                p.take_profit,
                p.ret_1d,
                p.ret_3d,
                p.ret_5d,
                sf.holders,
                sf.holder_chg_pct,
                sf.roe,
                sf.roe_ann,
                sf.bps,
                sf.profit_yoy,
                sf.gdhs_ann_date,
                sf.yjbb_report_date,
                sf.yjbb_ann_date,
                (f.symbol IS NOT NULL) AS is_favorited,
                f.note AS favorite_note
            FROM daily_picks p
            JOIN stock_basic s ON p.symbol = s.symbol
            JOIN daily_bars b ON p.symbol = b.symbol AND p.trade_date = b.trade_date
            LEFT JOIN daily_indicators i ON p.symbol = i.symbol AND p.trade_date = i.trade_date
            LEFT JOIN stock_fundamentals sf ON p.symbol = sf.symbol
            LEFT JOIN favorites f ON p.symbol = f.symbol
            WHERE p.trade_date = ?
            """,
            [target_date],
        ).fetchall()
        cols = [d[0] for d in cur.description]

        fav_total_row = cur.execute("SELECT COUNT(*) FROM favorites").fetchone()
        fav_total = int(fav_total_row[0]) if fav_total_row else 0

    all_items = [dict(zip(cols, r)) for r in rows]

    # Compute tag counts before tag/sector filtering (respecting tradable toggle)
    tag_counts = {
        "ALL": 0,
        "LOW_VOL_VALUE": 0,
        "DIV_BOTTOM": 0,
        "N_PULLBACK": 0,
    }
    parsed_items: list[dict] = []
    for item in all_items:
        if not include_untradable and not item["is_tradable"]:
            continue
        tags = _parse_json(item["tags"], [])
        reasons = _parse_json(item["reasons"], [])
        risk_flags = _parse_json(item["risk_flags"], [])
        item["tags"] = tags
        item["reasons"] = reasons
        item["risk_flags"] = risk_flags
        item["forward_returns"] = {
            "d1": item.pop("ret_1d"),
            "d3": item.pop("ret_3d"),
            "d5": item.pop("ret_5d"),
        }
        item["is_favorited"] = bool(item["is_favorited"])
        bps_v = item.get("bps")
        cls_v = item.get("close")
        item["pb"] = round(float(cls_v) / float(bps_v), 2) if (cls_v and bps_v and float(bps_v) > 0.1) else None
        from app.engine.sectors import normalize_sector_sw1
        item["sector_sw1"] = normalize_sector_sw1(item.get("sector_name"))
        item["gdhs_ann_date"] = str(item["gdhs_ann_date"]) if item.get("gdhs_ann_date") else None
        item["yjbb_report_date"] = str(item["yjbb_report_date"]) if item.get("yjbb_report_date") else None
        item["yjbb_ann_date"] = str(item["yjbb_ann_date"]) if item.get("yjbb_ann_date") else None

        tag_counts["ALL"] += 1
        for t in tags:
            if t in tag_counts:
                tag_counts[t] += 1
        parsed_items.append(item)

    # Apply filters
    filtered = parsed_items
    if tag and tag != "ALL":
        filtered = [it for it in filtered if tag in it["tags"]]
    if sector:
        filtered = [it for it in filtered if it.get("sector_name") == sector]
    if favorites_only:
        filtered = [it for it in filtered if it["is_favorited"]]

    # If user selects favorites_only and some favorites weren't in today's picks, append them from latest bars
    if favorites_only:
        present = {it["symbol"] for it in filtered}
        with db_manager.cursor() as cur:
            extra_rows = cur.execute(
                """
                SELECT
                    f.symbol,
                    s.name,
                    s.board,
                    s.sector_name,
                    s.risk_flags,
                    b.close,
                    b.pct_chg,
                    b.amount,
                    b.turnover_rate,
                    b.limit_status,
                    i.vol_ratio,
                    f.note AS favorite_note,
                    f.source_tag
                FROM favorites f
                JOIN stock_basic s ON f.symbol = s.symbol
                JOIN daily_bars b ON f.symbol = b.symbol AND b.trade_date = ?
                LEFT JOIN daily_indicators i ON f.symbol = i.symbol AND i.trade_date = b.trade_date
                """,
                [target_date],
            ).fetchall()
            ex_cols = [d[0] for d in cur.description]
        for r in extra_rows:
            ex = dict(zip(ex_cols, r))
            if ex["symbol"] in present:
                continue
            if sector and ex.get("sector_name") != sector:
                continue
            src_tag = ex.pop("source_tag", None)
            filtered.append({
                "symbol": ex["symbol"],
                "name": ex["name"],
                "board": ex["board"],
                "sector_name": ex["sector_name"],
                "risk_flags": _parse_json(ex["risk_flags"], []),
                "close": ex["close"],
                "pct_chg": ex["pct_chg"],
                "amount": ex["amount"],
                "turnover_rate": ex["turnover_rate"],
                "limit_status": ex["limit_status"],
                "vol_ratio": ex["vol_ratio"],
                "funnel_stage": 0,
                "is_bypass_trend": False,
                "is_tradable": ex["limit_status"] not in ("ONE_WORD_UP", "ONE_WORD_DOWN"),
                "tags": [src_tag] if src_tag else ["FAVORITE"],
                "reasons": ["已加入个人自选收藏"],
                "base_score": 0.0,
                "bonus_score": 0.0,
                "total_score": 0.0,
                "is_favorited": True,
                "favorite_note": ex["favorite_note"],
                "forward_returns": {"d1": None, "d3": None, "d5": None},
            })

    sort_key = sort_by if sort_by in ("total_score", "pct_chg", "vol_ratio", "amount") else "total_score"
    if sort_key == "total_score":
        filtered.sort(
            key=lambda x: (1 if "LOW_VOL_VALUE" in (x.get("tags") or []) else 0, float(x.get("total_score") or 0.0)),
            reverse=True,
        )
    else:
        filtered.sort(key=lambda x: float(x.get(sort_key) or 0.0), reverse=True)

    return {
        "trade_date": str(target_date),
        "tag_counts": tag_counts,
        "favorites_count": fav_total,
        "items": filtered,
    }


@router.get("/favorites")
def list_favorites():
    latest = _latest_trade_date()
    with db_manager.cursor() as cur:
        rows = cur.execute(
            """
            SELECT
                f.symbol,
                f.note,
                f.source_tag,
                f.added_date,
                f.created_at,
                s.name,
                s.sector_name,
                b.close,
                b.pct_chg,
                b.amount,
                p.total_score,
                p.tags
            FROM favorites f
            LEFT JOIN stock_basic s ON f.symbol = s.symbol
            LEFT JOIN daily_bars b ON f.symbol = b.symbol AND b.trade_date = ?
            LEFT JOIN daily_picks p ON f.symbol = p.symbol AND p.trade_date = ?
            ORDER BY f.created_at DESC
            """,
            [latest, latest],
        ).fetchall()
        cols = [d[0] for d in cur.description]

    items = []
    for r in rows:
        item = dict(zip(cols, r))
        item["added_date"] = str(item["added_date"]) if item["added_date"] else None
        item["created_at"] = item["created_at"].isoformat() if item["created_at"] else None
        item["tags"] = _parse_json(item["tags"], [])
        items.append(item)
    return {"items": items, "count": len(items)}


@router.post("/favorites/{symbol}")
def add_favorite(symbol: str, payload: FavoriteUpsertRequest | None = None):
    body = payload or FavoriteUpsertRequest()
    added_date = body.added_date or _latest_trade_date()
    with db_manager.transaction() as cur:
        exists = cur.execute("SELECT 1 FROM stock_basic WHERE symbol = ?", [symbol]).fetchone()
        if not exists:
            raise HTTPException(status_code=404, detail=f"未找到股票 {symbol}")
        cur.execute(
            """
            INSERT INTO favorites (symbol, note, source_tag, added_date, created_at)
            VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT (symbol) DO UPDATE SET
                note = COALESCE(EXCLUDED.note, favorites.note),
                source_tag = COALESCE(EXCLUDED.source_tag, favorites.source_tag),
                added_date = COALESCE(EXCLUDED.added_date, favorites.added_date)
            """,
            [symbol, body.note, body.source_tag, added_date],
        )
    return {"symbol": symbol, "is_favorited": True}


@router.post("/favorites/{symbol}/toggle")
def toggle_favorite(symbol: str, payload: FavoriteToggleRequest | None = None):
    body = payload or FavoriteToggleRequest()
    with db_manager.transaction() as cur:
        exists_stock = cur.execute("SELECT 1 FROM stock_basic WHERE symbol = ?", [symbol]).fetchone()
        if not exists_stock:
            raise HTTPException(status_code=404, detail=f"未找到股票 {symbol}")
        already = cur.execute("SELECT 1 FROM favorites WHERE symbol = ?", [symbol]).fetchone()
        if already:
            cur.execute("DELETE FROM favorites WHERE symbol = ?", [symbol])
            is_fav = False
        else:
            added_date = body.added_date or _latest_trade_date()
            cur.execute(
                """
                INSERT INTO favorites (symbol, note, source_tag, added_date, created_at)
                VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
                """,
                [symbol, body.note, body.source_tag, added_date],
            )
            is_fav = True
        cnt = cur.execute("SELECT COUNT(*) FROM favorites").fetchone()[0]
    return {"symbol": symbol, "is_favorited": is_fav, "favorites_count": int(cnt)}


@router.delete("/favorites/{symbol}")
def remove_favorite(symbol: str):
    with db_manager.transaction() as cur:
        cur.execute("DELETE FROM favorites WHERE symbol = ?", [symbol])
        cnt = cur.execute("SELECT COUNT(*) FROM favorites").fetchone()[0]
    return {"symbol": symbol, "is_favorited": False, "favorites_count": int(cnt)}


@router.get("/kline/{symbol}")
def get_kline(
    symbol: str,
    end_date: dt.date | None = Query(default=None),
    limit: int = Query(default=120, ge=20, le=250),
):
    target_end = end_date or _latest_trade_date()
    with db_manager.cursor() as cur:
        stock_row = cur.execute(
            """
            SELECT s.symbol, s.name, s.board, COALESCE(NULLIF(sf.industry, ''), s.sector_name) AS sector_name,
                   s.float_mkt_cap, s.risk_flags,
                   sf.holders, sf.holder_chg_pct, sf.roe, sf.roe_ann, sf.bps, sf.profit_yoy,
                   sf.gdhs_ann_date, sf.yjbb_report_date, sf.yjbb_ann_date,
                   (f.symbol IS NOT NULL) AS is_favorited, f.note AS favorite_note
            FROM stock_basic s
            LEFT JOIN stock_fundamentals sf ON s.symbol = sf.symbol
            LEFT JOIN favorites f ON s.symbol = f.symbol
            WHERE s.symbol = ?
            """,
            [symbol],
        ).fetchone()
        if not stock_row:
            raise HTTPException(status_code=404, detail=f"未找到股票 {symbol}")
        s_cols = [d[0] for d in cur.description]
        stock_info = dict(zip(s_cols, stock_row))
        stock_info["risk_flags"] = _parse_json(stock_info["risk_flags"], [])
        stock_info["is_favorited"] = bool(stock_info["is_favorited"])
        stock_info["gdhs_ann_date"] = str(stock_info["gdhs_ann_date"]) if stock_info.get("gdhs_ann_date") else None
        stock_info["yjbb_report_date"] = str(stock_info["yjbb_report_date"]) if stock_info.get("yjbb_report_date") else None
        stock_info["yjbb_ann_date"] = str(stock_info["yjbb_ann_date"]) if stock_info.get("yjbb_ann_date") else None

        bar_rows = cur.execute(
            """
            SELECT
                b.trade_date, b.open, b.high, b.low, b.close, b.volume, b.amount,
                b.pct_chg, b.turnover_rate,
                i.ma5, i.ma10, i.ma20, i.ma60,
                i.boll_upper, i.boll_mid, i.boll_lower,
                i.macd_dif, i.macd_dea, i.macd_hist,
                i.rsi6, i.rsi12
            FROM daily_bars b
            LEFT JOIN daily_indicators i ON b.symbol = i.symbol AND b.trade_date = i.trade_date
            WHERE b.symbol = ? AND (? IS NULL OR b.trade_date <= ?)
            ORDER BY b.trade_date DESC
            LIMIT ?
            """,
            [symbol, target_end, target_end, limit],
        ).fetchall()
        b_cols = [d[0] for d in cur.description]
        bars = [dict(zip(b_cols, r)) for r in reversed(bar_rows)]
        for bar in bars:
            bar["trade_date"] = str(bar["trade_date"])
        if bars and stock_info.get("bps") and float(stock_info["bps"]) > 0.1 and bars[-1].get("close"):
            stock_info["pb"] = round(float(bars[-1]["close"]) / float(stock_info["bps"]), 2)
        else:
            stock_info["pb"] = None

        min_date = bars[0]["trade_date"] if bars else None
        max_date = bars[-1]["trade_date"] if bars else None

        signal_markers: list[dict] = []
        if min_date and max_date:
            mk_rows = cur.execute(
                """
                SELECT trade_date, total_score, tags, reasons, close_at_signal, struct_stop, take_profit,
                       ret_1d, ret_3d, ret_5d, exit_status, exit_date, exit_ret
                FROM daily_picks
                WHERE symbol = ? AND trade_date BETWEEN ? AND ?
                ORDER BY trade_date ASC
                """,
                [symbol, min_date, max_date],
            ).fetchall()
            mk_cols = [d[0] for d in cur.description]
            for r in mk_rows:
                mk = dict(zip(mk_cols, r))
                mk["trade_date"] = str(mk["trade_date"])
                mk["exit_date"] = str(mk["exit_date"]) if mk.get("exit_date") else None
                mk["tags"] = _parse_json(mk["tags"], [])
                mk["reasons"] = _parse_json(mk["reasons"], [])
                signal_markers.append(mk)

        j_rows = cur.execute(
            """
            SELECT id, symbol, plan_date, plan_type, entry_price, stop_loss_price, target_price,
                   risk_reward_ratio, thesis, review_note, status, created_at, updated_at
            FROM trade_journal
            WHERE symbol = ?
            ORDER BY plan_date DESC, id DESC
            LIMIT 20
            """,
            [symbol],
        ).fetchall()
        j_cols = [d[0] for d in cur.description]
        journals = []
        for r in j_rows:
            j = dict(zip(j_cols, r))
            j["plan_date"] = str(j["plan_date"])
            j["created_at"] = j["created_at"].isoformat() if j["created_at"] else None
            j["updated_at"] = j["updated_at"].isoformat() if j["updated_at"] else None
            journals.append(j)

    fsm = compute_stock_fsm(np.array([float(b["close"]) for b in bars], dtype=float)) if bars else {
        "fsm_12_50": "CHOP",
        "fsm_20_60": "CHOP",
        "rsi14": None,
        "rsi_tp_thresh": 75,
        "rsi_overbought": False,
    }

    return {
        "stock": stock_info,
        "bars": bars,
        "signal_markers": signal_markers,
        "journals": journals,
        "fsm": fsm,
    }


@router.get("/journal")
def list_journal(
    symbol: str | None = Query(default=None),
    plan_date: dt.date | None = Query(default=None),
    status: str | None = Query(default=None),
):
    clauses = ["1=1"]
    params: list[Any] = []
    if symbol:
        clauses.append("j.symbol = ?")
        params.append(symbol)
    if plan_date:
        clauses.append("j.plan_date = ?")
        params.append(plan_date)
    if status:
        clauses.append("j.status = ?")
        params.append(status)

    where_sql = " AND ".join(clauses)
    with db_manager.cursor() as cur:
        rows = cur.execute(
            f"""
            SELECT j.id, j.symbol, s.name, j.plan_date, j.plan_type,
                   j.entry_price, j.stop_loss_price, j.target_price, j.risk_reward_ratio,
                   j.thesis, j.review_note, j.status, j.created_at, j.updated_at
            FROM trade_journal j
            LEFT JOIN stock_basic s ON j.symbol = s.symbol
            WHERE {where_sql}
            ORDER BY j.plan_date DESC, j.id DESC
            LIMIT 100
            """,
            params,
        ).fetchall()
        cols = [d[0] for d in cur.description]

    items = []
    for r in rows:
        it = dict(zip(cols, r))
        it["plan_date"] = str(it["plan_date"])
        it["created_at"] = it["created_at"].isoformat() if it["created_at"] else None
        it["updated_at"] = it["updated_at"].isoformat() if it["updated_at"] else None
        items.append(it)
    return {"items": items}


@router.post("/journal", status_code=201)
def create_journal(payload: JournalCreateRequest):
    if (
        payload.plan_type == "BUY_PLAN"
        and payload.entry_price is not None
        and payload.stop_loss_price is not None
        and payload.stop_loss_price >= payload.entry_price
    ):
        raise HTTPException(status_code=422, detail="止损价必须低于介入价")

    rr = _compute_rr(payload.entry_price, payload.stop_loss_price, payload.target_price)
    with db_manager.transaction() as cur:
        row = cur.execute(
            """
            INSERT INTO trade_journal (
                symbol, plan_date, plan_type, entry_price, stop_loss_price,
                target_price, risk_reward_ratio, thesis, review_note, status
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'PLANNED')
            RETURNING id, symbol, plan_date, plan_type, entry_price, stop_loss_price,
                      target_price, risk_reward_ratio, thesis, review_note, status,
                      created_at, updated_at
            """,
            [
                payload.symbol,
                payload.plan_date,
                payload.plan_type,
                payload.entry_price,
                payload.stop_loss_price,
                payload.target_price,
                rr,
                payload.thesis,
                payload.review_note,
            ],
        ).fetchone()
        cols = [d[0] for d in cur.description]
    out = dict(zip(cols, row))
    out["plan_date"] = str(out["plan_date"])
    out["created_at"] = out["created_at"].isoformat() if out["created_at"] else None
    out["updated_at"] = out["updated_at"].isoformat() if out["updated_at"] else None
    return out


@router.patch("/journal/{journal_id}")
def update_journal(journal_id: int, payload: JournalUpdateRequest):
    with db_manager.transaction() as cur:
        existing = cur.execute(
            "SELECT entry_price, stop_loss_price, target_price, plan_type FROM trade_journal WHERE id = ?",
            [journal_id],
        ).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="记录不存在")

        entry = payload.entry_price if payload.entry_price is not None else existing[0]
        stop_loss = payload.stop_loss_price if payload.stop_loss_price is not None else existing[1]
        target = payload.target_price if payload.target_price is not None else existing[2]
        plan_type = payload.plan_type if payload.plan_type is not None else existing[3]
        if plan_type == "BUY_PLAN" and entry is not None and stop_loss is not None and stop_loss >= entry:
            raise HTTPException(status_code=422, detail="止损价必须低于介入价")

        rr = _compute_rr(entry, stop_loss, target)
        row = cur.execute(
            """
            UPDATE trade_journal SET
                plan_type = COALESCE(?, plan_type),
                entry_price = COALESCE(?, entry_price),
                stop_loss_price = COALESCE(?, stop_loss_price),
                target_price = COALESCE(?, target_price),
                risk_reward_ratio = ?,
                thesis = COALESCE(?, thesis),
                review_note = COALESCE(?, review_note),
                status = COALESCE(?, status),
                updated_at = now()
            WHERE id = ?
            RETURNING id, symbol, plan_date, plan_type, entry_price, stop_loss_price,
                      target_price, risk_reward_ratio, thesis, review_note, status,
                      created_at, updated_at
            """,
            [
                payload.plan_type,
                payload.entry_price,
                payload.stop_loss_price,
                payload.target_price,
                rr,
                payload.thesis,
                payload.review_note,
                payload.status,
                journal_id,
            ],
        ).fetchone()
        cols = [d[0] for d in cur.description]

    out = dict(zip(cols, row))
    out["plan_date"] = str(out["plan_date"])
    out["created_at"] = out["created_at"].isoformat() if out["created_at"] else None
    out["updated_at"] = out["updated_at"].isoformat() if out["updated_at"] else None
    return out


@router.delete("/journal/{journal_id}")
def delete_journal(journal_id: int):
    with db_manager.transaction() as cur:
        res = cur.execute("DELETE FROM trade_journal WHERE id = ? RETURNING id", [journal_id]).fetchone()
        if not res:
            raise HTTPException(status_code=404, detail="记录不存在")
    return {"deleted_id": journal_id}


@router.get("/system/status")
def system_status():
    with db_manager.cursor() as cur:
        latest_date = cur.execute("SELECT MAX(trade_date) FROM daily_bars").fetchone()[0]
        bar_count = cur.execute("SELECT COUNT(*) FROM daily_bars").fetchone()[0]
        stock_count = cur.execute("SELECT COUNT(*) FROM stock_basic").fetchone()[0]
        fav_count = cur.execute("SELECT COUNT(*) FROM favorites").fetchone()[0]
        job_rows = cur.execute(
            """
            SELECT trade_date, stage, status, attempt_count, affected_rows, duration_ms, error_message, updated_at
            FROM etl_job_runs
            ORDER BY trade_date DESC, updated_at DESC
            LIMIT 15
            """
        ).fetchall()
        j_cols = [d[0] for d in cur.description]

    runs = []
    for r in job_rows:
        item = dict(zip(j_cols, r))
        item["trade_date"] = str(item["trade_date"])
        item["updated_at"] = item["updated_at"].isoformat() if item["updated_at"] else None
        runs.append(item)

    return {
        "latest_trade_date": str(latest_date) if latest_date else None,
        "stock_count": int(stock_count),
        "bar_count": int(bar_count),
        "favorites_count": int(fav_count),
        "recent_runs": runs,
    }


@router.post("/system/etl/trigger")
def trigger_etl(payload: EtlTriggerRequest):
    target = payload.trade_date or dt.date.today()
    pipeline = PostMarketPipeline(db=db_manager, max_retries=2, retry_base_seconds=3.0)
    return pipeline.run_full_day(
        target,
        stages=payload.stages,
        bypass_calendar_gate=payload.bypass_calendar_gate,
    )


@router.post("/system/seed-demo")
def trigger_demo_seed():
    return seed_demo_data(db=db_manager)


@router.post("/system/fundamentals/sync")
def trigger_fundamentals_sync():
    """Sync latest published shareholder counts (gdhs) and quarterly financials (yjbb)."""
    from app.etl.fundamentals import sync_stock_fundamentals

    return sync_stock_fundamentals(db=db_manager, fill_empty_sector=True)


@router.get("/system/push-info")
def get_push_info():
    """Return public WeChat (WxPusher) subscription channel info for frontend modal."""
    from app.config import settings
    from app.etl.alerts import get_wxpusher_qr_info

    qr_info = get_wxpusher_qr_info()
    return {
        "wxpusher_enabled": qr_info["enabled"],
        "topic_id": settings.wxpusher_topic_id,
        "qr_url": qr_info["qr_url"],
        "subscribe_link": settings.wxpusher_subscribe_link.strip() or None,
        "subscriber_count": qr_info["subscriber_count"],
        "schedules": [
            {"time": "09:26", "label": "昨日信号次日开盘验证（微幅低开 / 平开 / 止损核验）"},
            {"time": "14:30", "label": "停盘前30分钟尾盘预演选股"},
            {"time": "16:10", "label": "盘后正式收盘复盘与止损清单"},
        ],
    }


def _format_tracking_row(cols: list[str], row: tuple) -> dict[str, Any]:
    from app.engine.tracking import classify_open_style

    it = dict(zip(cols, row))
    it["trade_date"] = str(it["trade_date"]) if it.get("trade_date") else None
    it["next_trade_date"] = str(it["next_trade_date"]) if it.get("next_trade_date") else None
    it["exit_date"] = str(it["exit_date"]) if it.get("exit_date") else None
    it["live_updated_at"] = it["live_updated_at"].isoformat() if it.get("live_updated_at") else None
    it["tags"] = _parse_json(it.get("tags"), [])
    it["open_verdict"] = it.get("open_verdict") or "PENDING"
    it["open_verdict_reason"] = it.get("open_verdict_reason") or "等待次日开盘集合竞价"
    style_code, style_label = classify_open_style(it.get("next_open_pct"))
    it["open_style"] = style_code
    it["open_style_label"] = style_label

    ex_st = it.get("exit_status") or ("PENDING" if it["next_trade_date"] is None else "HOLDING")
    it["exit_status"] = ex_st
    it["be_armed"] = bool(it.get("be_armed"))
    ex_d_slash = it["exit_date"].replace("-", "/") if it["exit_date"] else None
    if ex_st == "TP_HIT" and ex_d_slash:
        it["exit_label"] = f"{ex_d_slash} 达止盈位"
    elif ex_st == "BE_HIT" and ex_d_slash:
        it["exit_label"] = f"{ex_d_slash} 保本止盈"
    elif ex_st == "SL_HIT" and ex_d_slash:
        it["exit_label"] = f"{ex_d_slash} 达止损位"
    elif ex_st == "TIME_EXIT" and ex_d_slash:
        it["exit_label"] = f"{ex_d_slash} 到期结案"
    elif ex_st == "SL_NEXT_OPEN":
        it["exit_label"] = "⚠️ T+1破止损·明早市价平"
    elif ex_st == "SKIPPED":
        it["exit_label"] = "未触发·已跳过"
    elif ex_st == "HOLDING":
        it["exit_label"] = "🛡️ 保本持有中" if it["be_armed"] else "持有中"
    else:
        it["exit_label"] = "待开盘"
    return it


@router.get("/tracking/overview")
def get_tracking_overview(
    days: int = Query(default=20, ge=1, le=90),
    tag: str = Query(default="ALL"),
    verdict: str = Query(default="ALL"),
):
    """Return latest T+1 open validation batch + historical T+1/T+3/T+5 performance ledger."""
    with db_manager.cursor() as cur:
        from app.engine.tracking import _resolve_latest_signal_date
        latest_sig_date = _resolve_latest_signal_date(cur)
        if latest_sig_date is None:
            return {
                "latest_validation": {"signal_date": None, "counts": {}, "items": []},
                "summary": {
                    "total_picks": 0,
                    "validated_count": 0,
                    "buy_ok_count": 0,
                    "avg_ret_1d": None,
                    "win_rate_1d": None,
                    "avg_ret_3d": None,
                    "win_rate_3d": None,
                    "avg_ret_5d": None,
                    "win_rate_5d": None,
                    "hit_stop_rate": None,
                },
                "history": [],
            }

        # Exclude pre-2026-11-29 records as requested
        min_tracking_date = dt.date(2026, 11, 29)
        date_rows = cur.execute(
            "SELECT DISTINCT trade_date FROM daily_picks WHERE trade_date >= ? ORDER BY trade_date DESC LIMIT ?",
            [min_tracking_date, days],
        ).fetchall()
        cutoff_date = max(date_rows[-1][0], min_tracking_date) if date_rows else min_tracking_date

        rows = cur.execute(
            """
            WITH latest_bar AS (
                SELECT symbol, close AS latest_close, trade_date AS latest_bar_date,
                       ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY trade_date DESC) AS rn
                FROM daily_bars
            )
            SELECT
                p.trade_date, p.symbol, s.name,
                COALESCE(NULLIF(sf.industry, ''), s.sector_name) AS sector_name,
                p.tags, p.total_score, p.close_at_signal, p.struct_stop, p.take_profit,
                p.next_trade_date, p.next_open, p.next_open_pct,
                p.open_verdict, p.open_verdict_reason, p.open_stop_dist_pct,
                p.ret_1d, p.ret_3d, p.ret_5d, p.max_up_5d, p.hit_stop_5d,
                p.exit_status, p.exit_date, p.exit_ret,
                p.be_armed, p.effective_stop,
                p.live_price, p.live_pct, p.live_updated_at,
                lb.latest_close, lb.latest_bar_date
            FROM daily_picks p
            JOIN stock_basic s ON p.symbol = s.symbol
            LEFT JOIN stock_fundamentals sf ON p.symbol = sf.symbol
            LEFT JOIN latest_bar lb ON p.symbol = lb.symbol AND lb.rn = 1
            WHERE p.trade_date >= ?
            ORDER BY p.trade_date DESC, p.total_score DESC
            """,
            [cutoff_date],
        ).fetchall()
        cols = [d[0] for d in cur.description]

    all_items = []
    for r in rows:
        it = _format_tracking_row(cols, r)
        sig_px = it.get("close_at_signal")
        lat_px = it.pop("latest_close", None)
        lat_dt = it.pop("latest_bar_date", None)
        is_closed = it["exit_status"] in ("TP_HIT", "BE_HIT", "SL_HIT", "TIME_EXIT", "SKIPPED")
        it["is_closed"] = is_closed
        if it["exit_status"] == "SKIPPED":
            it["ret_since_signal"] = None
        elif is_closed:
            # Freeze final realized return at the TP/SL exit; do not keep drifting with later prices
            it["ret_since_signal"] = it.get("exit_ret")
        else:
            ref_px = None
            if it.get("live_price") is not None and (lat_dt is None or (it.get("next_trade_date") and it["next_trade_date"] > str(lat_dt))):
                ref_px = it["live_price"]
            elif lat_px is not None and lat_dt is not None and str(lat_dt) > (it.get("trade_date") or ""):
                ref_px = lat_px
            it["ret_since_signal"] = (
                round((float(ref_px) / float(sig_px) - 1.0) * 100.0, 2)
                if (ref_px is not None and sig_px and sig_px > 0)
                else None
            )
        all_items.append(it)

    # Latest signal batch for morning open validation panel (primary LOW_VOL_VALUE first!)
    latest_str = str(latest_sig_date)
    latest_items = [x for x in all_items if x["trade_date"] == latest_str]
    latest_items.sort(
        key=lambda x: (1 if "LOW_VOL_VALUE" in (x.get("tags") or []) else 0, float(x.get("total_score") or 0.0)),
        reverse=True,
    )
    v_counts = {
        "BUY_OK": 0,
        "WATCH": 0,
        "WATCH_EXPIRED": 0,
        "SKIP_HIGH": 0,
        "SKIP_BROKEN": 0,
        "PENDING": 0,
    }
    for x in latest_items:
        v = x["open_verdict"]
        v_counts[v] = v_counts.get(v, 0) + 1

    # Filtered history
    hist = []
    for x in all_items:
        if tag != "ALL" and tag not in x["tags"]:
            continue
        if verdict != "ALL" and x["open_verdict"] != verdict:
            continue
        hist.append(x)

    def _agg(vals: list[float]) -> tuple[float | None, float | None]:
        if not vals:
            return None, None
        avg = round(sum(vals) / len(vals), 2)
        wr = round(sum(1 for v in vals if v > 0) / len(vals) * 100.0, 1)
        return avg, wr

    r1_vals = [x["ret_1d"] for x in hist if x["ret_1d"] is not None]
    r3_vals = [x["ret_3d"] for x in hist if x["ret_3d"] is not None]
    r5_vals = [x["ret_5d"] for x in hist if x["ret_5d"] is not None]
    stop_vals = [x["hit_stop_5d"] for x in hist if x["hit_stop_5d"] is not None]

    avg1, wr1 = _agg(r1_vals)
    avg3, wr3 = _agg(r3_vals)
    avg5, wr5 = _agg(r5_vals)
    hit_stop_rate = round(sum(1 for s in stop_vals if s) / len(stop_vals) * 100.0, 1) if stop_vals else None
    tracked_exits = [x for x in hist if x["exit_status"] in ("TP_HIT", "BE_HIT", "SL_HIT", "TIME_EXIT", "HOLDING", "SL_NEXT_OPEN")]
    tp_hit_cnt = sum(1 for x in tracked_exits if x["exit_status"] == "TP_HIT")
    be_hit_cnt = sum(1 for x in tracked_exits if x["exit_status"] == "BE_HIT")
    sl_hit_cnt = sum(1 for x in tracked_exits if x["exit_status"] == "SL_HIT")
    time_exit_cnt = sum(1 for x in tracked_exits if x["exit_status"] == "TIME_EXIT")
    holding_cnt = sum(1 for x in hist if x["exit_status"] in ("HOLDING", "SL_NEXT_OPEN"))
    tp_hit_rate = round(tp_hit_cnt / len(tracked_exits) * 100.0, 1) if tracked_exits else None
    sl_hit_rate = round(sl_hit_cnt / len(tracked_exits) * 100.0, 1) if tracked_exits else None

    closed_rets = [float(x["exit_ret"]) for x in hist if x["is_closed"] and x.get("exit_ret") is not None]
    closed_avg_ret, closed_win_rate = _agg(closed_rets)
    c_pos = [v for v in closed_rets if v > 0]
    c_neg = [abs(v) for v in closed_rets if v <= 0]
    closed_payoff = (
        round((sum(c_pos) / len(c_pos)) / (sum(c_neg) / len(c_neg)), 2)
        if (c_pos and c_neg)
        else None
    )

    return {
        "latest_validation": {
            "signal_date": latest_str,
            "counts": v_counts,
            "items": latest_items,
        },
        "summary": {
            "total_picks": len(hist),
            "validated_count": sum(1 for x in hist if x["open_verdict"] != "PENDING"),
            "buy_ok_count": sum(1 for x in hist if x["open_verdict"] == "BUY_OK"),
            "holding_count": holding_cnt,
            "closed_count": len(closed_rets),
            "closed_avg_ret": closed_avg_ret,
            "closed_win_rate": closed_win_rate,
            "closed_payoff": closed_payoff,
            "avg_ret_1d": avg1,
            "win_rate_1d": wr1,
            "avg_ret_3d": avg3,
            "win_rate_3d": wr3,
            "avg_ret_5d": avg5,
            "win_rate_5d": wr5,
            "hit_stop_rate": hit_stop_rate,
            "tp_hit_count": tp_hit_cnt,
            "be_hit_count": be_hit_cnt,
            "sl_hit_count": sl_hit_cnt,
            "time_exit_count": time_exit_cnt,
            "tp_hit_rate": tp_hit_rate,
            "sl_hit_rate": sl_hit_rate,
        },
        "history": hist,
    }


@router.post("/tracking/refresh-open")
def refresh_tracking_open():
    """Fetch realtime quotes and refresh T+1 open validation for the latest signal batch."""
    from app.engine.tracking import refresh_next_open_validation

    res = refresh_next_open_validation(db=db_manager, use_realtime=True)
    overview = get_tracking_overview(days=20, tag="ALL", verdict="ALL")
    return {"refresh": res, "latest_validation": overview["latest_validation"]}
