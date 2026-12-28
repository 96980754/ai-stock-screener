from __future__ import annotations

import datetime as dt
import logging
import threading
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from app.config import settings
from app.db import db_manager
from app.etl.pipeline import PostMarketPipeline

logger = logging.getLogger(__name__)


def _today_shanghai() -> dt.date:
    return dt.datetime.now(ZoneInfo(settings.timezone)).date()


def _now_shanghai() -> dt.datetime:
    return dt.datetime.now(ZoneInfo(settings.timezone))


def job_stage_a() -> None:
    d = _today_shanghai()
    pipe = PostMarketPipeline(db=db_manager)
    if pipe.check_calendar_gate(d):
        pipe.run_stage_a(d)


def job_stage_b() -> None:
    d = _today_shanghai()
    pipe = PostMarketPipeline(db=db_manager)
    if pipe.check_calendar_gate(d):
        pipe.run_stage_b(d)
        # Immediately generate initial picks at 15:46 so UI isn't empty before 16:10 Stage C
        pipe.run_funnel_stage(d)


def job_stage_c_and_funnel() -> None:
    d = _today_shanghai()
    pipe = PostMarketPipeline(db=db_manager)
    if pipe.check_calendar_gate(d):
        pipe.run_stage_c(d)
        pipe.run_funnel_stage(d)
        try:
            from app.etl.alerts import push_signals_bark
            push_signals_bark(db_manager, d, mode="POST_MARKET")
        except Exception as exc:
            logger.warning("Post-market Bark push failed: %s", exc)


def job_pre_close_1430() -> None:
    """Run at 14:30 Mon-Fri (30 min before close) for tail-session trading preview + Bark push."""
    d = _today_shanghai()
    pipe = PostMarketPipeline(db=db_manager)
    try:
        if not pipe.check_calendar_gate(d):
            return
        pipe.run_stage_a(d)
        pipe.run_stage_b(d)
        pipe.run_funnel_stage(d)
        from app.etl.alerts import push_signals_bark
        push_signals_bark(db_manager, d, mode="TAIL_1430")
    except Exception as exc:
        logger.warning("14:30 pre-close run failed for %s: %s", d, exc)


def job_sync_fundamentals() -> None:
    """Weekly sync of shareholder counts (gdhs) and quarterly financials (yjbb) + industry backfill."""
    try:
        from app.etl.fundamentals import sync_stock_fundamentals
        res = sync_stock_fundamentals(db=db_manager, fill_empty_sector=True)
        logger.info("Weekly fundamentals sync finished: %s", res)
    except Exception as exc:
        logger.warning("Weekly fundamentals sync failed: %s", exc)


def job_morning_open_validation(push_bark: bool = True) -> None:
    """Run at 09:26 & 09:31 Mon-Fri to validate T+1 open prices for previous day's signals."""
    d = _today_shanghai()
    pipe = PostMarketPipeline(db=db_manager)
    try:
        if pipe.check_calendar_gate(d):
            from app.engine.tracking import refresh_next_open_validation
            res = refresh_next_open_validation(db=db_manager, use_realtime=True)
            if push_bark:
                from app.etl.alerts import push_open_validation_bark, push_urgent_stop_loss_bark
                # Always check SL_NEXT_OPEN / breached active holdings even on 0-pick signal days!
                push_urgent_stop_loss_bark(db_manager)
                if res.get("updated", 0) > 0 and not res.get("empty_signal_day"):
                    sig_str = res.get("signal_date")
                    sig_dt = dt.date.fromisoformat(sig_str) if sig_str else None
                    push_open_validation_bark(db_manager, signal_date=sig_dt)
    except Exception as exc:
        logger.warning("Morning open validation failed for %s: %s", d, exc)


def catchup_today_if_needed() -> None:
    """Catch up any missed post-market stages on trading days after 15:40."""
    now = _now_shanghai()
    if now.weekday() >= 5 or (now.hour, now.minute) < (15, 40):
        return
    d = now.date()
    try:
        with db_manager.cursor() as cur:
            rows = cur.execute(
                "SELECT stage, status, updated_at FROM etl_job_runs WHERE trade_date = ?",
                [d],
            ).fetchall()
        # Only count STAGE_A/STAGE_B/FUNNEL as post-market done if updated after 15:30 (not 14:30 preview)
        done = {
            r[0]
            for r in rows
            if r[1] == "SUCCESS" and r[2] is not None and (r[2].hour, r[2].minute) >= (15, 30)
        }
        if "SKIPPED" in {r[1] for r in rows}:
            return

        pipe = PostMarketPipeline(db=db_manager)
        if not pipe.check_calendar_gate(d):
            return
        if "STAGE_A" not in done:
            pipe.run_stage_a(d)
        if "STAGE_B" not in done:
            pipe.run_stage_b(d)
        if (now.hour, now.minute) >= (16, 10) and "STAGE_C" not in done:
            pipe.run_stage_c(d)
        if "FUNNEL" not in done or ((now.hour, now.minute) >= (16, 10) and "STAGE_C" not in done):
            pipe.run_funnel_stage(d)
    except Exception as exc:
        logger.warning("Startup/periodic catchup failed for %s: %s", d, exc)


def trigger_startup_catchup_async() -> None:
    t = threading.Thread(target=catchup_today_if_needed, daemon=True, name="etl-catchup")
    t.start()


def create_scheduler() -> BackgroundScheduler:
    tz = ZoneInfo(settings.timezone)
    scheduler = BackgroundScheduler(timezone=tz)
    scheduler.add_job(
        job_sync_fundamentals,
        CronTrigger(day_of_week="mon", hour=8, minute=30, timezone=tz),
        id="weekly_fundamentals_sync",
        replace_existing=True,
        misfire_grace_time=3600,
    )
    scheduler.add_job(
        job_morning_open_validation,
        CronTrigger(day_of_week="mon-fri", hour=9, minute=26, timezone=tz),
        kwargs={"push_bark": True},
        id="morning_open_validation",
        replace_existing=True,
        misfire_grace_time=300,
    )
    scheduler.add_job(
        job_morning_open_validation,
        CronTrigger(day_of_week="mon-fri", hour=9, minute=31, timezone=tz),
        kwargs={"push_bark": False},
        id="morning_open_validation_catchup",
        replace_existing=True,
        misfire_grace_time=300,
    )
    scheduler.add_job(
        job_pre_close_1430,
        CronTrigger(day_of_week="mon-fri", hour=14, minute=30, timezone=tz),
        id="pre_close_1430_preview",
        replace_existing=True,
        misfire_grace_time=300,
    )
    scheduler.add_job(
        job_stage_a,
        CronTrigger(day_of_week="mon-fri", hour=15, minute=35, timezone=tz),
        id="post_market_stage_a",
        replace_existing=True,
        misfire_grace_time=300,
    )
    scheduler.add_job(
        job_stage_b,
        CronTrigger(day_of_week="mon-fri", hour=15, minute=45, timezone=tz),
        id="post_market_stage_b",
        replace_existing=True,
        misfire_grace_time=300,
    )
    scheduler.add_job(
        job_stage_c_and_funnel,
        CronTrigger(day_of_week="mon-fri", hour=16, minute=10, timezone=tz),
        id="post_market_stage_c_funnel",
        replace_existing=True,
        misfire_grace_time=300,
    )
    scheduler.add_job(
        catchup_today_if_needed,
        CronTrigger(day_of_week="mon-fri", hour=16, minute=30, timezone=tz),
        id="post_market_catchup",
        replace_existing=True,
        misfire_grace_time=300,
    )
    return scheduler
