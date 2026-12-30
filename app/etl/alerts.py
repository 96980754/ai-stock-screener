from __future__ import annotations

import datetime as dt
import html
import json
import logging
import time
from urllib.parse import quote

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

WXPUSHER_SEND_URL = "https://wxpusher.zjiecode.com/api/send/message"
WXPUSHER_QR_URL = "https://wxpusher.zjiecode.com/api/fun/create/qrcode"
WXPUSHER_USERS_URL = "https://wxpusher.zjiecode.com/api/fun/wxuser/v2"

_qr_cache: dict = {"url": None, "expires_at": 0.0}


def send_alert(title: str, message: str) -> None:
    """Send an operational alert to the configured webhook (Feishu / WeCom / generic)."""
    url = settings.alert_webhook_url.strip()
    if not url:
        logger.warning("[ALERT] %s: %s", title, message)
        return

    payload = {
        "msg_type": "text",
        "content": {"text": f"[A股复盘系统告警] {title}\n{message}"},
        "text": {"content": f"[A股复盘系统告警] {title}\n{message}"},
    }
    try:
        with httpx.Client(timeout=8.0) as client:
            resp = client.post(url, json=payload)
            resp.raise_for_status()
    except Exception as exc:
        logger.error("Failed to send alert webhook: %s", exc)


def send_bark(
    title: str,
    body: str,
    group: str | None = None,
    url: str | None = None,
    ttl: int = 600,
    level: str | None = None,
    sound: str | None = None,
) -> bool:
    """Send push notification via Bark (api.day.app)."""
    base = settings.bark_url.strip().rstrip("/")
    if not base:
        logger.info("[BARK disabled] %s | %s", title, body)
        return False

    grp = group or settings.bark_group
    target_url = url or settings.bark_site_url
    endpoint = f"{base}/{quote(title, safe='')}/{quote(body, safe='')}"
    params = {"group": grp, "ttl": str(ttl)}
    if target_url:
        params["url"] = target_url
    if level:
        params["level"] = level
    if sound:
        params["sound"] = sound
    try:
        with httpx.Client(timeout=10.0) as client:
            resp = client.get(endpoint, params=params)
            resp.raise_for_status()
        return True
    except Exception as exc:
        logger.error("Failed to send Bark notification: %s", exc)
        return False


def fetch_wxpusher_uids() -> list[str]:
    """Fetch all active subscriber UIDs (app-level type=0 and topic-level type=1) for this appToken."""
    token = settings.wxpusher_app_token.strip()
    if not token:
        return []
    uids: set[str] = set()
    try:
        with httpx.Client(timeout=8.0, headers={"User-Agent": "Mozilla/5.0"}) as client:
            for page in range(1, 6):
                resp = client.get(
                    WXPUSHER_USERS_URL,
                    params={"appToken": token, "page": page, "pageSize": 100},
                )
                if resp.status_code != 200:
                    break
                data = resp.json()
                if data.get("code") != 1000:
                    break
                records = (data.get("data") or {}).get("records") or []
                if not records:
                    break
                for rec in records:
                    if (
                        rec.get("uid")
                        and rec.get("enable", True)
                        and not rec.get("reject", False)
                        and rec.get("remove", 0) == 0
                    ):
                        uids.add(str(rec["uid"]))
                if len(records) < 100:
                    break
    except Exception as exc:
        logger.warning("Failed to fetch WxPusher subscriber UIDs: %s", exc)
    return sorted(uids)


def get_wxpusher_qr_info() -> dict:
    """Return live scannable WxPusher WeChat QR URL (cached 15 min) and subscriber count."""
    token = settings.wxpusher_app_token.strip()
    if not token:
        return {"enabled": False, "qr_url": None, "subscriber_count": 0}

    qr_url = settings.wxpusher_qr_url.strip() or None
    now = time.time()
    if not qr_url:
        if _qr_cache["url"] and now < _qr_cache["expires_at"]:
            qr_url = _qr_cache["url"]
        else:
            try:
                with httpx.Client(timeout=8.0, headers={"User-Agent": "Mozilla/5.0"}) as client:
                    resp = client.post(
                        WXPUSHER_QR_URL,
                        json={"appToken": token, "extra": "trade_web", "validTime": 1800},
                    )
                    if resp.status_code == 200:
                        data = resp.json()
                        if data.get("code") == 1000:
                            qr_url = (data.get("data") or {}).get("url")
                            if qr_url:
                                _qr_cache["url"] = qr_url
                                _qr_cache["expires_at"] = now + 900.0
            except Exception as exc:
                logger.warning("Failed to create dynamic WxPusher QR code: %s", exc)

    uids = fetch_wxpusher_uids()
    return {"enabled": True, "qr_url": qr_url, "subscriber_count": len(uids)}


def send_wxpusher(
    summary: str,
    html_content: str,
    url: str | None = None,
) -> bool:
    """Broadcast rich HTML review message to WxPusher Topic and/or all active app subscribers."""
    token = settings.wxpusher_app_token.strip()
    if not token:
        logger.info("[WxPusher disabled] %s", summary)
        return False

    topic_id = settings.wxpusher_topic_id
    uids = fetch_wxpusher_uids()
    if not topic_id and not uids:
        logger.info("[WxPusher] No topic_id and 0 active subscribers yet; skip send.")
        return False

    payload: dict = {
        "appToken": token,
        "content": html_content,
        "summary": summary[:95],
        "contentType": 2,  # HTML
        "url": url or settings.bark_site_url,
        "verifyPayType": 0,
    }
    if topic_id:
        payload["topicIds"] = [int(topic_id)]
    if uids:
        payload["uids"] = uids[:100]

    try:
        with httpx.Client(timeout=10.0, headers={"User-Agent": "Mozilla/5.0"}) as client:
            resp = client.post(WXPUSHER_SEND_URL, json=payload)
            resp.raise_for_status()
            data = resp.json()
            if data.get("code") != 1000:
                logger.warning("WxPusher API returned non-1000: %s", data)
                return False
        return True
    except Exception as exc:
        logger.error("Failed to send WxPusher broadcast: %s", exc)
        return False


def _tag_label(tags_raw) -> str:
    tags = tags_raw
    if isinstance(tags_raw, str):
        try:
            tags = json.loads(tags_raw)
        except Exception:
            tags = []
    if not isinstance(tags, list):
        return ""
    mapping = {
        "LOW_VOL_VALUE": "💎低波价值",
        "DIV_BOTTOM": "底背离",
        "N_PULLBACK": "N字回踩",
        "BREAKOUT": "突破",
    }
    labels = [mapping[t] for t in tags if t in mapping]
    return "+".join(labels) or "形态"


def _build_signals_html(prefix: str, trade_date: dt.date, regime_cn: str, pct_ma20: float, rows: list) -> str:
    header = (
        f"<div style='font-family:-apple-system,sans-serif;font-size:14px;color:#1e293b;'>"
        f"<h3 style='margin:0 0 8px;color:#0f172a;'>⚡ {html.escape(prefix)} · {trade_date}</h3>"
        f"<p style='margin:0 0 10px;color:#475569;font-size:13px;'>"
        f"当前市况：<b>{html.escape(regime_cn)}</b> ｜ 全市场站上MA20：<b>{pct_ma20*100:.0f}%</b> ｜ 入选 <b>{len(rows)}</b> 只</p>"
    )
    if not rows:
        return header + "<p style='color:#64748b;'>今日无符合条件的候选形态，耐心观察。</p></div>"

    tr_list = []
    for sym, name, tags_raw, score, px, stop in rows[:10]:
        code = sym.split(".")[0]
        t_lbl = _tag_label(tags_raw)
        if stop and px and px > 0:
            risk_pct = (px - stop) / px * 100.0
            stop_td = f"<span style='color:#dc2626;font-weight:700;'>{stop:.2f}</span> <small style='color:#ef4444;'>(-{risk_pct:.1f}%)</small>"
        else:
            stop_td = "--"
        tr_list.append(
            f"<tr style='border-bottom:1px solid #e2e8f0;'>"
            f"<td style='padding:6px 4px;'><b>{html.escape(name)}</b><br><small style='color:#64748b;'>{code}</small></td>"
            f"<td style='padding:6px 4px;'>{html.escape(t_lbl)}</td>"
            f"<td style='padding:6px 4px;text-align:right;'>{px:.2f}</td>"
            f"<td style='padding:6px 4px;text-align:right;'>{stop_td}</td>"
            f"</tr>"
        )
    table = (
        "<table style='width:100%;border-collapse:collapse;font-size:13px;'>"
        "<thead><tr style='background:#f1f5f9;color:#475569;'>"
        "<th style='padding:6px 4px;text-align:left;'>标的</th>"
        "<th style='padding:6px 4px;text-align:left;'>形态</th>"
        "<th style='padding:6px 4px;text-align:right;'>参考价</th>"
        "<th style='padding:6px 4px;text-align:right;'>结构止损</th>"
        "</tr></thead><tbody>"
        + "".join(tr_list)
        + "</tbody></table>"
        "<p style='margin:10px 0 0;font-size:12px;color:#64748b;'>仅作量化技术形态记录，点击下方原文直达 AI选股器。</p></div>"
    )
    return header + table


def push_signals_bark(db, trade_date: dt.date, mode: str = "TAIL_1430") -> bool:
    """Push candidate picks summary via Bark + WxPusher for 14:30 pre-close or post-market review."""
    from app.engine.funnel import compute_market_regime

    regime, pct_ma20 = compute_market_regime(trade_date, db=db)
    regime_cn = {"OFFENSE": "进攻55%", "NEUTRAL": "震荡60%", "DEFENSE": "防守30%"}.get(regime, regime)

    with db.cursor() as cur:
        rows = cur.execute(
            """
            SELECT p.symbol, s.name, p.tags, p.total_score, p.close_at_signal, p.struct_stop
            FROM daily_picks p
            JOIN stock_basic s ON p.symbol = s.symbol
            WHERE p.trade_date = ?
            ORDER BY CASE WHEN p.tags LIKE '%LOW_VOL_VALUE%' THEN 0 ELSE 1 END, p.total_score DESC
            """,
            [trade_date],
        ).fetchall()

    prefix = "14:30尾盘预演" if mode == "TAIL_1430" else "盘后正式复盘"
    ice_note = " · ❄️极冰点暂停" if pct_ma20 < 0.15 else ""
    title = f"【{prefix}】{regime_cn}{ice_note} · 命中 {len(rows)} 只"
    if not rows:
        if pct_ma20 < 0.15:
            body = f"{trade_date} 站上MA20仅 {pct_ma20*100:.1f}% (<15%极端冰点闸门)，暂停新开仓，空仓观望。"
        else:
            body = f"{trade_date} 站上MA20 {pct_ma20*100:.0f}%，当前无候选形态，空仓观察。"
    else:
        lines = [f"{trade_date} 站上MA20 {pct_ma20*100:.0f}% (前{min(len(rows), 6)}只):"]
        for sym, name, tags_raw, score, px, stop in rows[:6]:
            t_lbl = _tag_label(tags_raw)
            code = sym.split(".")[0]
            if stop and px and px > 0:
                risk_pct = (px - stop) / px * 100.0
                lines.append(f"• {name}({code}) {t_lbl} {px:.2f} 止损{stop:.2f}(-{risk_pct:.1f}%)")
            else:
                lines.append(f"• {name}({code}) {t_lbl} {px:.2f}")
        if len(rows) > 6:
            lines.append(f"...共 {len(rows)} 只，点此打开工作台查看")
        body = "\n".join(lines)

    bark_ok = send_bark(title=title, body=body, group=settings.bark_group, ttl=600)
    wx_html = _build_signals_html(prefix, trade_date, regime_cn, pct_ma20, rows)
    wx_ok = send_wxpusher(summary=title, html_content=wx_html)
    return bark_ok or wx_ok


def push_open_validation_bark(db, signal_date: dt.date | None = None) -> bool:
    """Push 09:26 T+1 open validation summary via Bark + WxPusher."""
    from app.engine.tracking import _resolve_latest_signal_date, classify_open_style

    with db.cursor() as cur:
        if signal_date is None:
            signal_date = _resolve_latest_signal_date(cur)
            if signal_date is None:
                return False

        rows = cur.execute(
            """
            SELECT p.symbol, s.name, p.next_open, p.next_open_pct, p.open_verdict,
                   p.open_stop_dist_pct, p.struct_stop
            FROM daily_picks p
            JOIN stock_basic s ON p.symbol = s.symbol
            WHERE p.trade_date = ?
            ORDER BY CASE WHEN p.tags LIKE '%LOW_VOL_VALUE%' THEN 0 ELSE 1 END, p.total_score DESC
            """,
            [signal_date],
        ).fetchall()

    if not rows:
        return False

    buy_ok = [r for r in rows if r[4] == "BUY_OK"]
    watch = [r for r in rows if r[4] == "WATCH"]
    skipped = [r for r in rows if r[4] in ("SKIP_HIGH", "SKIP_BROKEN")]

    title = f"【09:26开盘验证】🟢买点{len(buy_ok)} 🟡观察{len(watch)} 🔴放弃{len(skipped)}"
    if buy_ok:
        lines = [f"信号日 {signal_date} 符合观察区间标的:"]
        for sym, name, op, pct, _, dist, stop in buy_ok[:6]:
            code = sym.split(".")[0]
            _, s_lbl = classify_open_style(pct)
            s_str = f" 止损{stop:.2f}" if stop else ""
            d_str = f" 1R:{dist:.1f}%" if dist is not None else ""
            lines.append(f"🟢 {name}({code}) [{s_lbl}] 开{op:.2f}({pct:+.2f}%){s_str}{d_str}")
        body = "\n".join(lines)
    else:
        body = f"信号日 {signal_date} 今早无直接符合区间标的（观察{len(watch)}只 / 放弃{len(skipped)}只），点击查看明细。"

    bark_ok = send_bark(title=title, body=body, group=settings.bark_group, ttl=600)

    # Build mobile-friendly HTML table for WxPusher
    tr_list = []
    for sym, name, op, pct, verdict, dist, stop in rows:
        code = sym.split(".")[0]
        _, s_lbl = classify_open_style(pct)
        v_cn = {"BUY_OK": "🟢符合", "WATCH": "🟡观察", "SKIP_HIGH": "🔴高开", "SKIP_BROKEN": "🔴破位"}.get(verdict, "⏳待开")
        op_str = f"{op:.2f} ({pct:+.2f}%)" if op is not None and pct is not None else "--"
        stop_str = f"<b style='color:#dc2626;'>{stop:.2f}</b>" if stop else "--"
        tr_list.append(
            f"<tr style='border-bottom:1px solid #e2e8f0;'>"
            f"<td style='padding:5px 4px;'><b>{html.escape(name)}</b><br><small style='color:#64748b;'>{code}</small></td>"
            f"<td style='padding:5px 4px;'>{html.escape(s_lbl)}</td>"
            f"<td style='padding:5px 4px;text-align:right;'>{op_str}</td>"
            f"<td style='padding:5px 4px;text-align:right;'>{stop_str}</td>"
            f"<td style='padding:5px 4px;text-align:center;'>{v_cn}</td>"
            f"</tr>"
        )
    wx_html = (
        f"<div style='font-family:-apple-system,sans-serif;font-size:14px;color:#1e293b;'>"
        f"<h3 style='margin:0 0 8px;'>🎯 09:26 开盘形态核验（信号日 {signal_date}）</h3>"
        f"<p style='margin:0 0 10px;font-size:13px;color:#475569;'>"
        f"🟢 符合区间 <b>{len(buy_ok)}</b> ｜ 🟡 谨慎观察 <b>{len(watch)}</b> ｜ 🔴 放弃 <b>{len(skipped)}</b></p>"
        "<table style='width:100%;border-collapse:collapse;font-size:12px;'>"
        "<thead><tr style='background:#f1f5f9;color:#475569;'>"
        "<th style='padding:5px 4px;text-align:left;'>标的</th>"
        "<th style='padding:5px 4px;text-align:left;'>形态</th>"
        "<th style='padding:5px 4px;text-align:right;'>开盘(竞价)</th>"
        "<th style='padding:5px 4px;text-align:right;'>止损位</th>"
        "<th style='padding:5px 4px;text-align:center;'>判定</th>"
        "</tr></thead><tbody>"
        + "".join(tr_list)
        + "</tbody></table>"
        "<p style='margin:10px 0 0;font-size:12px;color:#64748b;'>点击下方原文查看完整 K 线与止损线。</p></div>"
    )
    wx_ok = send_wxpusher(summary=title, html_content=wx_html)
    return bark_ok or wx_ok


def push_urgent_stop_loss_bark(db) -> bool:
    """Send urgent 09:26 alarm for any active BUY_OK pick whose T+1 close broke struct_stop (SL_NEXT_OPEN)."""
    cutoff = dt.date.today() - dt.timedelta(days=45)
    with db.cursor() as cur:
        rows = cur.execute(
            """
            WITH latest_bar AS (
                SELECT symbol, trade_date AS last_dt, close AS last_close,
                       ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY trade_date DESC) AS rn
                FROM daily_bars
            )
            SELECT
                p.trade_date, p.symbol, s.name, p.next_open,
                COALESCE(p.effective_stop, p.struct_stop) AS active_stop,
                lb.last_close, lb.last_dt, p.exit_status, COALESCE(p.be_armed, FALSE) AS be_armed
            FROM daily_picks p
            JOIN stock_basic s ON p.symbol = s.symbol
            LEFT JOIN latest_bar lb ON p.symbol = lb.symbol AND lb.rn = 1
            WHERE p.trade_date >= ?
              AND p.open_verdict = 'BUY_OK'
              AND COALESCE(p.effective_stop, p.struct_stop) IS NOT NULL
              AND COALESCE(p.effective_stop, p.struct_stop) > 0
              AND (
                  p.exit_status = 'SL_NEXT_OPEN'
                  OR (p.exit_status = 'HOLDING' AND lb.last_close IS NOT NULL AND lb.last_close <= COALESCE(p.effective_stop, p.struct_stop))
              )
            ORDER BY p.trade_date DESC
            """,
            [cutoff],
        ).fetchall()

    if not rows:
        return False

    has_sl = any(not bool(r[8]) for r in rows)
    title = (
        f"🚨【09:26紧急止损】{len(rows)} 只已破止损·开盘市价平"
        if has_sl
        else f"🛡️【09:26保本止盈】{len(rows)} 只破保本线·开盘平仓"
    )
    lines = ["以下持仓昨日收盘已跌破止损/保本线，今早09:30开盘无条件平仓："]
    tr_list = []
    for sig_d, sym, name, entry_px, stop_px, last_cl, last_dt, ex_st, be_armed in rows[:10]:
        code = sym.split(".")[0]
        ref_px = last_cl if last_cl is not None else entry_px
        pnl_str = f" (浮盈{(last_cl / entry_px - 1) * 100:+.1f}%)" if (entry_px and last_cl) else ""
        icon = "🛡️保本线" if be_armed else "🛑止损线"
        lines.append(f"{icon} {name}({code}) 信号日{sig_d} 阈值{stop_px:.2f} 昨收{ref_px:.2f}{pnl_str}")
        tr_list.append(
            f"<tr style='border-bottom:1px solid #fecaca;'>"
            f"<td style='padding:6px 4px;'><b>{html.escape(name)}</b><br><small style='color:#64748b;'>{code} · {sig_d} · {icon}</small></td>"
            f"<td style='padding:6px 4px;text-align:right;color:#dc2626;font-weight:700;'>{stop_px:.2f}</td>"
            f"<td style='padding:6px 4px;text-align:right;'>{ref_px:.2f}{pnl_str}</td>"
            f"</tr>"
        )
    body = "\n".join(lines)
    bark_ok = send_bark(
        title=title,
        body=body,
        group=settings.bark_group,
        ttl=3600,
        level="timeSensitive",
        sound="alarm",
    )
    wx_html = (
        f"<div style='font-family:-apple-system,sans-serif;font-size:14px;color:#7f1d1d;'>"
        f"<h3 style='margin:0 0 8px;color:#dc2626;'>🚨 09:26 紧急止损预警（{len(rows)} 只）</h3>"
        f"<p style='margin:0 0 10px;color:#991b1b;font-size:13px;'>"
        f"以下标的 <b>T+1 收盘已跌破结构止损位</b>，按铁律今早 09:30 开盘无条件市价止损，绝不死扛隔夜：</p>"
        "<table style='width:100%;border-collapse:collapse;font-size:13px;background:#fef2f2;'>"
        "<thead><tr style='background:#fee2e2;color:#991b1b;'>"
        "<th style='padding:6px 4px;text-align:left;'>标的</th>"
        "<th style='padding:6px 4px;text-align:right;'>止损位</th>"
        "<th style='padding:6px 4px;text-align:right;'>最新收盘</th>"
        "</tr></thead><tbody>"
        + "".join(tr_list)
        + "</tbody></table></div>"
    )
    wx_ok = send_wxpusher(summary=title, html_content=wx_html)
    return bark_ok or wx_ok
