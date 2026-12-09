from __future__ import annotations

from contextlib import contextmanager
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Generator, Iterable, Optional

from pc_scraper.models import ScrapeResult


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class PriceDatabase:
    """SQLite storage tracking all scrape runs and per-store historical component prices."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Generator[sqlite3.Connection, None, None]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS scrape_runs (
                    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    sites TEXT NOT NULL,
                    components_count INTEGER NOT NULL DEFAULT 0,
                    notes TEXT
                );

                CREATE TABLE IF NOT EXISTS price_observations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id INTEGER NOT NULL,
                    observed_at TEXT NOT NULL,
                    component_id TEXT NOT NULL,
                    category TEXT NOT NULL,
                    component_name TEXT NOT NULL,
                    site TEXT NOT NULL,
                    status TEXT NOT NULL,
                    matched_title TEXT,
                    price_ron REAL,
                    old_price_ron REAL,
                    currency TEXT NOT NULL DEFAULT 'RON',
                    in_stock INTEGER,
                    product_url TEXT,
                    search_url TEXT,
                    match_score REAL DEFAULT 0.0,
                    candidates_found INTEGER DEFAULT 0,
                    error_message TEXT,
                    FOREIGN KEY (run_id) REFERENCES scrape_runs(run_id)
                );

                CREATE INDEX IF NOT EXISTS idx_obs_comp_site
                    ON price_observations(component_id, site, id DESC);

                CREATE INDEX IF NOT EXISTS idx_obs_run
                    ON price_observations(run_id);
                """
            )

    def start_run(
        self,
        sites: Iterable[str],
        components_count: int,
        notes: Optional[str] = None,
        started_at: Optional[str] = None,
    ) -> int:
        ts = started_at or utc_now_iso()
        sites_csv = ",".join(sites)
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO scrape_runs (started_at, sites, components_count, notes)
                VALUES (?, ?, ?, ?)
                """,
                (ts, sites_csv, components_count, notes),
            )
            return int(cur.lastrowid)

    def finish_run(
        self,
        run_id: int,
        finished_at: Optional[str] = None,
        notes: Optional[str] = None,
    ) -> None:
        ts = finished_at or utc_now_iso()
        with self._connect() as conn:
            if notes is not None:
                conn.execute(
                    "UPDATE scrape_runs SET finished_at = ?, notes = ? WHERE run_id = ?",
                    (ts, notes, run_id),
                )
            else:
                conn.execute(
                    "UPDATE scrape_runs SET finished_at = ? WHERE run_id = ?",
                    (ts, run_id),
                )

    def save_results(
        self,
        run_id: int,
        results: Iterable[ScrapeResult],
        observed_at: Optional[str] = None,
    ) -> int:
        ts = observed_at or utc_now_iso()
        rows = [
            (
                run_id,
                ts,
                r.component_id,
                r.category,
                r.component_name,
                r.site,
                r.status.value if hasattr(r.status, "value") else str(r.status),
                r.matched_title,
                r.price_ron,
                r.old_price_ron,
                r.currency,
                (1 if r.in_stock else 0) if r.in_stock is not None else None,
                r.product_url,
                r.search_url,
                r.match_score,
                r.candidates_found,
                r.error_message,
            )
            for r in results
        ]
        if not rows:
            return 0
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO price_observations (
                    run_id, observed_at, component_id, category, component_name,
                    site, status, matched_title, price_ron, old_price_ron,
                    currency, in_stock, product_url, search_url, match_score,
                    candidates_found, error_message
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
        return len(rows)

    def get_run_count(self) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM scrape_runs").fetchone()
            return int(row["cnt"]) if row else 0

    def get_latest_snapshot_with_history(
        self,
        run_id: Optional[int] = None,
    ) -> dict[tuple[str, str], dict[str, Any]]:
        """
        For every (component_id, site), fetch the latest observation (up to `run_id` if specified),
        plus the immediately preceding valid price observation and historical min/max prices.
        """
        snapshot: dict[tuple[str, str], dict[str, Any]] = {}
        with self._connect() as conn:
            if run_id is not None:
                latest_rows = conn.execute(
                    """
                    SELECT p.*
                    FROM price_observations p
                    INNER JOIN (
                        SELECT component_id, site, MAX(id) AS max_id
                        FROM price_observations
                        WHERE run_id <= ?
                        GROUP BY component_id, site
                    ) latest ON p.id = latest.max_id
                    """,
                    (run_id,),
                ).fetchall()
            else:
                latest_rows = conn.execute(
                    """
                    SELECT p.*
                    FROM price_observations p
                    INNER JOIN (
                        SELECT component_id, site, MAX(id) AS max_id
                        FROM price_observations
                        GROUP BY component_id, site
                    ) latest ON p.id = latest.max_id
                    """
                ).fetchall()

            if run_id is not None:
                stats_rows = conn.execute(
                    """
                    SELECT component_id, site,
                           MIN(price_ron) AS min_price,
                           MAX(price_ron) AS max_price
                    FROM price_observations
                    WHERE price_ron IS NOT NULL
                      AND status = 'ok'
                      AND COALESCE(in_stock, 1) = 1
                      AND run_id <= ?
                    GROUP BY component_id, site
                    """,
                    (run_id,),
                ).fetchall()
                history_rows = conn.execute(
                    """
                    SELECT component_id, site, id, price_ron, observed_at, run_id
                    FROM (
                        SELECT component_id, site, id, price_ron, observed_at, run_id,
                               ROW_NUMBER() OVER (
                                   PARTITION BY component_id, site
                                   ORDER BY id DESC
                               ) AS rn
                        FROM price_observations
                        WHERE price_ron IS NOT NULL
                          AND status = 'ok'
                          AND COALESCE(in_stock, 1) = 1
                          AND run_id <= ?
                    ) ranked
                    WHERE rn <= 2
                    ORDER BY component_id, site, id DESC
                    """,
                    (run_id,),
                ).fetchall()
            else:
                stats_rows = conn.execute(
                    """
                    SELECT component_id, site,
                           MIN(price_ron) AS min_price,
                           MAX(price_ron) AS max_price
                    FROM price_observations
                    WHERE price_ron IS NOT NULL
                      AND status = 'ok'
                      AND COALESCE(in_stock, 1) = 1
                    GROUP BY component_id, site
                    """
                ).fetchall()
                history_rows = conn.execute(
                    """
                    SELECT component_id, site, id, price_ron, observed_at, run_id
                    FROM (
                        SELECT component_id, site, id, price_ron, observed_at, run_id,
                               ROW_NUMBER() OVER (
                                   PARTITION BY component_id, site
                                   ORDER BY id DESC
                               ) AS rn
                        FROM price_observations
                        WHERE price_ron IS NOT NULL
                          AND status = 'ok'
                          AND COALESCE(in_stock, 1) = 1
                    ) ranked
                    WHERE rn <= 2
                    ORDER BY component_id, site, id DESC
                    """
                ).fetchall()

            stats_map = {
                (r["component_id"], r["site"]): (r["min_price"], r["max_price"])
                for r in stats_rows
            }
            history_by_key: dict[tuple[str, str], list[sqlite3.Row]] = {}
            for hr in history_rows:
                history_by_key.setdefault((hr["component_id"], hr["site"]), []).append(hr)

            for row in latest_rows:
                key = (row["component_id"], row["site"])
                prev_row = next(
                    (hr for hr in history_by_key.get(key, ()) if hr["id"] < row["id"]),
                    None,
                )

                min_p, max_p = stats_map.get(key, (None, None))
                snapshot[key] = {
                    "latest": dict(row),
                    "prev_price_ron": float(prev_row["price_ron"]) if prev_row else None,
                    "prev_observed_at": prev_row["observed_at"] if prev_row else None,
                    "historical_low_ron": float(min_p) if min_p is not None else None,
                    "historical_high_ron": float(max_p) if max_p is not None else None,
                }

        return snapshot

    def get_component_history(self, component_id: str) -> list[dict[str, Any]]:
        """Return chronological price observations for a given component across all sites."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT run_id, observed_at, site, status, price_ron, old_price_ron,
                       in_stock, matched_title, product_url
                FROM price_observations
                WHERE component_id = ?
                ORDER BY id ASC
                """,
                (component_id,),
            ).fetchall()
            return [dict(r) for r in rows]
