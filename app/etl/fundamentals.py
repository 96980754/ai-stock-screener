from __future__ import annotations

import datetime as dt
import logging

import pandas as pd

from app.db import DuckDBManager, db_manager
from app.etl.provider import normalize_symbol

logger = logging.getLogger(__name__)


def _recent_quarters(today: dt.date, count: int = 2) -> list[str]:
    """Return the most recent `count` completed calendar quarter-end dates as YYYYMMDD."""
    year = today.year
    q_ends = [
        dt.date(year, 12, 31),
        dt.date(year, 9, 30),
        dt.date(year, 6, 30),
        dt.date(year, 3, 31),
        dt.date(year - 1, 12, 31),
        dt.date(year - 1, 9, 30),
        dt.date(year - 1, 6, 30),
        dt.date(year - 1, 3, 31),
    ]
    completed = [d for d in q_ends if d <= today]
    return [d.strftime("%Y%m%d") for d in completed[:count]]


def sync_stock_fundamentals(
    db: DuckDBManager = db_manager,
    today: dt.date | None = None,
    fill_empty_sector: bool = True,
    unify_sector: bool = True,
) -> dict:
    """Sync latest published shareholder counts (gdhs) and quarterly financials (yjbb).

    Strictly filters announcement dates <= today (point-in-time), annualizes cumulative
    report-period ROE (Q1*4, H1*2, Q3*4/3, Annual*1), and standardizes stock_basic.sector_name
    to Eastmoney Shenwan Level-2 industry labels so mixed taxonomies cannot bypass dedup.
    """
    import akshare as ak
    from app.engine.sectors import annualize_roe

    ref_date = today or dt.date.today()
    quarters = _recent_quarters(ref_date, count=2)
    # Process older -> newer so keep="last" preserves the latest announcement per symbol
    quarters_asc = list(reversed(quarters))

    gdhs_frames: list[pd.DataFrame] = []
    yjbb_frames: list[pd.DataFrame] = []

    for q in quarters_asc:
        report_dt = dt.date(int(q[:4]), int(q[4:6]), int(q[6:8]))
        try:
            df_g = ak.stock_zh_a_gdhs(symbol=q)
            if df_g is not None and not df_g.empty:
                sub_g = pd.DataFrame({
                    "symbol": df_g["代码"].map(normalize_symbol),
                    "holders": pd.to_numeric(df_g["股东户数-本次"], errors="coerce"),
                    "holder_chg_pct": pd.to_numeric(df_g["股东户数-增减比例"], errors="coerce"),
                    "gdhs_ann_date": pd.to_datetime(df_g["公告日期"], errors="coerce").dt.date,
                })
                sub_g = sub_g.dropna(subset=["gdhs_ann_date"])
                sub_g = sub_g[sub_g["gdhs_ann_date"] <= ref_date]
                gdhs_frames.append(sub_g)
        except Exception as exc:
            logger.warning("Failed to fetch gdhs %s: %s", q, exc)

        try:
            df_y = ak.stock_yjbb_em(date=q)
            if df_y is not None and not df_y.empty:
                raw_roe = pd.to_numeric(df_y["净资产收益率"], errors="coerce")
                sub_y = pd.DataFrame({
                    "symbol": df_y["股票代码"].map(normalize_symbol),
                    "roe": raw_roe,
                    "roe_ann": raw_roe.map(lambda v: annualize_roe(v, report_dt)),
                    "bps": pd.to_numeric(df_y["每股净资产"], errors="coerce"),
                    "profit_yoy": pd.to_numeric(df_y["净利润-同比增长"], errors="coerce"),
                    "gross_margin": pd.to_numeric(df_y["销售毛利率"], errors="coerce"),
                    "industry": df_y["所处行业"].fillna("").astype(str).str.strip(),
                    "yjbb_report_date": report_dt,
                    "yjbb_ann_date": pd.to_datetime(df_y["最新公告日期"], errors="coerce").dt.date,
                })
                sub_y = sub_y.dropna(subset=["yjbb_ann_date"])
                sub_y = sub_y[sub_y["yjbb_ann_date"] <= ref_date]
                yjbb_frames.append(sub_y)
        except Exception as exc:
            logger.warning("Failed to fetch yjbb %s: %s", q, exc)

    if not gdhs_frames and not yjbb_frames:
        return {"status": "EMPTY", "quarters": quarters, "upserted": 0, "sectors_filled": 0}

    gdhs_all = (
        pd.concat(gdhs_frames, ignore_index=True)
        .sort_values("gdhs_ann_date")
        .drop_duplicates("symbol", keep="last")
        if gdhs_frames
        else pd.DataFrame(columns=["symbol", "holders", "holder_chg_pct", "gdhs_ann_date"])
    )
    yjbb_all = (
        pd.concat(yjbb_frames, ignore_index=True)
        .sort_values(["yjbb_ann_date", "yjbb_report_date"])
        .drop_duplicates("symbol", keep="last")
        if yjbb_frames
        else pd.DataFrame(columns=["symbol", "roe", "roe_ann", "bps", "profit_yoy", "gross_margin", "industry", "yjbb_report_date", "yjbb_ann_date"])
    )

    merged = pd.merge(gdhs_all, yjbb_all, on="symbol", how="outer")
    merged["holders"] = pd.to_numeric(merged["holders"], errors="coerce").round().astype("Int64")
    merged["industry"] = merged["industry"].fillna("").astype(str)
    merged["updated_at"] = dt.datetime.now()

    cols = [
        "symbol", "holders", "holder_chg_pct", "gdhs_ann_date",
        "roe", "roe_ann", "bps", "profit_yoy", "gross_margin", "industry",
        "yjbb_report_date", "yjbb_ann_date", "updated_at",
    ]
    write_df = merged[cols].copy()

    sectors_filled = 0
    with db.transaction() as cur:
        cur.register("tmp_fund", write_df)
        cur.execute("""
            INSERT INTO stock_fundamentals (
                symbol, holders, holder_chg_pct, gdhs_ann_date,
                roe, roe_ann, bps, profit_yoy, gross_margin, industry,
                yjbb_report_date, yjbb_ann_date, updated_at
            )
            SELECT
                symbol, holders, holder_chg_pct, gdhs_ann_date,
                roe, roe_ann, bps, profit_yoy, gross_margin, industry,
                yjbb_report_date, yjbb_ann_date, updated_at
            FROM tmp_fund
            ON CONFLICT (symbol) DO UPDATE SET
                holders = COALESCE(EXCLUDED.holders, stock_fundamentals.holders),
                holder_chg_pct = COALESCE(EXCLUDED.holder_chg_pct, stock_fundamentals.holder_chg_pct),
                gdhs_ann_date = COALESCE(EXCLUDED.gdhs_ann_date, stock_fundamentals.gdhs_ann_date),
                roe = COALESCE(EXCLUDED.roe, stock_fundamentals.roe),
                roe_ann = COALESCE(EXCLUDED.roe_ann, stock_fundamentals.roe_ann),
                bps = COALESCE(EXCLUDED.bps, stock_fundamentals.bps),
                profit_yoy = COALESCE(EXCLUDED.profit_yoy, stock_fundamentals.profit_yoy),
                gross_margin = COALESCE(EXCLUDED.gross_margin, stock_fundamentals.gross_margin),
                industry = CASE WHEN EXCLUDED.industry <> '' THEN EXCLUDED.industry ELSE stock_fundamentals.industry END,
                yjbb_report_date = COALESCE(EXCLUDED.yjbb_report_date, stock_fundamentals.yjbb_report_date),
                yjbb_ann_date = COALESCE(EXCLUDED.yjbb_ann_date, stock_fundamentals.yjbb_ann_date),
                updated_at = EXCLUDED.updated_at
        """)
        cur.unregister("tmp_fund")

        if unify_sector or fill_empty_sector:
            cond = (
                "COALESCE(f.industry, '') <> '' AND COALESCE(s.sector_name, '') <> f.industry"
                if unify_sector
                else "COALESCE(s.sector_name, '') = '' AND COALESCE(f.industry, '') <> ''"
            )
            cnt_row = cur.execute(
                f"SELECT COUNT(*) FROM stock_basic s JOIN stock_fundamentals f ON s.symbol = f.symbol WHERE {cond}"
            ).fetchone()
            cur.execute(f"""
                UPDATE stock_basic AS s
                SET sector_name = f.industry
                FROM stock_fundamentals AS f
                WHERE s.symbol = f.symbol
                  AND {cond}
            """)
            sectors_filled = int(cnt_row[0]) if cnt_row else 0

    return {
        "status": "SUCCESS",
        "quarters": quarters,
        "upserted": int(len(write_df)),
        "gdhs_rows": int(len(gdhs_all)),
        "yjbb_rows": int(len(yjbb_all)),
        "sectors_filled": sectors_filled,
    }
