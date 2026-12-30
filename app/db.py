from __future__ import annotations

import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

import duckdb

from app.config import settings


class DuckDBManager:
    """Single-process DuckDB connection manager with thread-safe locking.

    DuckDB does not allow concurrent cross-process writers and enforces memory
    bounds per connection. Using a single managed connection guarded by a
    reentrant lock eliminates lock conflicts between FastAPI requests and the
    embedded APScheduler ETL tasks.
    """

    def __init__(
        self,
        db_path: Path | None = None,
        schema_path: Path | None = None,
        memory_limit: str | None = None,
        threads: int | None = None,
    ) -> None:
        self.db_path = Path(db_path or settings.db_path)
        self.schema_path = Path(schema_path or settings.schema_path)
        self.memory_limit = memory_limit or settings.duckdb_memory_limit
        self.threads = threads or settings.duckdb_threads
        self._lock = threading.RLock()
        self._conn: duckdb.DuckDBPyConnection | None = None

    def _open_connection(self) -> duckdb.DuckDBPyConnection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        settings.duckdb_temp_dir.mkdir(parents=True, exist_ok=True)
        conn = duckdb.connect(str(self.db_path))
        conn.execute(f"SET memory_limit='{self.memory_limit}'")
        conn.execute(f"SET threads={self.threads}")
        conn.execute(f"SET temp_directory='{settings.duckdb_temp_dir}'")
        return conn

    def initialize(self) -> None:
        with self._lock:
            if self._conn is None:
                self._conn = self._open_connection()
            if self.schema_path.exists():
                sql = self.schema_path.read_text(encoding="utf-8")
                self._conn.execute(sql)
            for col_def in (
                "struct_stop DOUBLE",
                "take_profit DOUBLE",
                "next_trade_date DATE",
                "next_open DOUBLE",
                "next_open_pct DOUBLE",
                "open_verdict VARCHAR",
                "open_verdict_reason VARCHAR",
                "open_stop_dist_pct DOUBLE",
                "max_up_5d DOUBLE",
                "hit_stop_5d BOOLEAN",
                "exit_status VARCHAR",
                "exit_date DATE",
                "exit_ret DOUBLE",
                "be_armed BOOLEAN DEFAULT FALSE",
                "effective_stop DOUBLE",
                "live_price DOUBLE",
                "live_pct DOUBLE",
                "live_updated_at TIMESTAMP",
            ):
                self._conn.execute(f"ALTER TABLE daily_picks ADD COLUMN IF NOT EXISTS {col_def}")
            for col_def in (
                "roe_ann DOUBLE",
                "yjbb_report_date DATE",
            ):
                self._conn.execute(f"ALTER TABLE stock_fundamentals ADD COLUMN IF NOT EXISTS {col_def}")

    @contextmanager
    def cursor(self) -> Iterator[duckdb.DuckDBPyConnection]:
        """Yield a thread-safe cursor sharing the configured DuckDB database."""
        with self._lock:
            if self._conn is None:
                self.initialize()
            assert self._conn is not None
            cur = self._conn.cursor()
            try:
                yield cur
            finally:
                cur.close()

    @contextmanager
    def transaction(self) -> Iterator[duckdb.DuckDBPyConnection]:
        """Execute a write block inside an explicit DuckDB transaction."""
        with self.cursor() as cur:
            cur.execute("BEGIN TRANSACTION")
            try:
                yield cur
                cur.execute("COMMIT")
            except Exception:
                cur.execute("ROLLBACK")
                raise

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None


db_manager = DuckDBManager()
