from __future__ import annotations

from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ASHARE_", env_file=".env", extra="ignore")

    db_path: Path = BASE_DIR / "data" / "market.duckdb"
    schema_path: Path = BASE_DIR / "sql" / "schema.sql"
    duckdb_memory_limit: str = "150MB"
    duckdb_threads: int = 2
    duckdb_temp_dir: Path = Path("/tmp/ashare_duckdb_temp")
    frontend_dist_dir: Path = BASE_DIR / "frontend" / "dist"

    # Optional auth token / basic auth for deployment behind Caddy
    auth_token: str = ""

    # Alert webhook (Feishu / WeCom / generic webhook), Bark iOS push & WxPusher WeChat broadcast
    alert_webhook_url: str = ""
    bark_url: str = ""
    bark_group: str = "trade"
    bark_site_url: str = ""
    wxpusher_app_token: str = ""
    wxpusher_topic_id: int | None = None
    wxpusher_qr_url: str = ""
    wxpusher_subscribe_link: str = ""

    # Scheduler settings (Asia/Shanghai)
    enable_scheduler: bool = True
    timezone: str = "Asia/Shanghai"

    # Funnel & ETL defaults
    min_listed_days: int = 60
    min_avg_amount_5d: float = 150_000_000.0  # 1.5亿 baseline (or dynamic quantile)
    min_pick_amount: float = 100_000_000.0    # 1.0亿 verified by 0.35% friction sensitivity test
    min_headroom_pct: float = 0.08            # 8% minimum headroom below 60d resistance
    max_stop_dist_pct: float = 0.09           # 9% max structural stop distance
    max_per_sector: int = 2                   # Max 2 picks per sector
    use_dynamic_liquidity: bool = True
    liquidity_quantile: float = 0.50          # keep top 50% by 5d avg amount
    ex_div_tolerance_ratio: float = 0.002     # 0.2% tolerance for prev_close check
    history_init_days: int = 260


settings = Settings()
