from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path
from typing import Optional


class SQLiteCache:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._init_schema()

    def _init_schema(self) -> None:
        with self._conn:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS http_cache (
                    cache_key TEXT PRIMARY KEY,
                    status_code INTEGER NOT NULL,
                    body TEXT NOT NULL,
                    fetched_at REAL NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS seen_jobs (
                    dedupe_key TEXT PRIMARY KEY,
                    source TEXT NOT NULL,
                    first_seen_at REAL NOT NULL,
                    last_seen_at REAL NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS career_pages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    company_name TEXT NOT NULL,
                    career_url TEXT NOT NULL UNIQUE,
                    ats_provider TEXT NOT NULL,
                    source_type TEXT NOT NULL,
                    discovery_method TEXT NOT NULL,
                    employer_category TEXT NOT NULL DEFAULT 'Unknown',
                    opt_practicality_hint TEXT NOT NULL DEFAULT 'Unknown',
                    last_crawled_at REAL,
                    last_success_at REAL,
                    last_error TEXT,
                    active INTEGER NOT NULL DEFAULT 1,
                    notes TEXT
                )
                """
            )

    def get_http(self, cache_key: str, ttl_seconds: int) -> Optional[str]:
        if ttl_seconds <= 0:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT body, fetched_at FROM http_cache WHERE cache_key = ?",
                (cache_key,),
            ).fetchone()
        if not row:
            return None
        body, fetched_at = row
        if time.time() - float(fetched_at) > ttl_seconds:
            return None
        return str(body)

    def set_http(self, cache_key: str, status_code: int, body: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO http_cache(cache_key, status_code, body, fetched_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    status_code = excluded.status_code,
                    body = excluded.body,
                    fetched_at = excluded.fetched_at
                """,
                (cache_key, status_code, body, time.time()),
            )

    def record_job(self, dedupe_key: str, source: str) -> None:
        now = time.time()
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO seen_jobs(dedupe_key, source, first_seen_at, last_seen_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(dedupe_key) DO UPDATE SET
                    source = excluded.source,
                    last_seen_at = excluded.last_seen_at
                """,
                (dedupe_key, source, now, now),
            )

    def record_jobs(self, rows: list[tuple[str, str]]) -> None:
        now = time.time()
        with self._lock, self._conn:
            self._conn.executemany(
                """
                INSERT INTO seen_jobs(dedupe_key, source, first_seen_at, last_seen_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(dedupe_key) DO UPDATE SET
                    source = excluded.source,
                    last_seen_at = excluded.last_seen_at
                """,
                [(key, source, now, now) for key, source in rows],
            )

    def seen_job_keys(self) -> set[str]:
        with self._lock:
            rows = self._conn.execute("SELECT dedupe_key FROM seen_jobs").fetchall()
        return {str(row[0]) for row in rows}

    def upsert_career_page(
        self,
        *,
        company_name: str,
        career_url: str,
        ats_provider: str,
        source_type: str,
        discovery_method: str,
        employer_category: str = "Unknown",
        opt_practicality_hint: str = "Unknown",
        notes: str = "",
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO career_pages(
                    company_name, career_url, ats_provider, source_type, discovery_method,
                    employer_category, opt_practicality_hint, active, notes
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
                ON CONFLICT(career_url) DO UPDATE SET
                    company_name = excluded.company_name,
                    ats_provider = excluded.ats_provider,
                    source_type = excluded.source_type,
                    discovery_method = excluded.discovery_method,
                    employer_category = excluded.employer_category,
                    opt_practicality_hint = excluded.opt_practicality_hint,
                    active = 1,
                    notes = excluded.notes
                """,
                (
                    company_name,
                    career_url,
                    ats_provider,
                    source_type,
                    discovery_method,
                    employer_category,
                    opt_practicality_hint,
                    notes,
                ),
            )

    def mark_career_page_crawled(self, career_url: str, *, success: bool, error: str = "") -> None:
        now = time.time()
        with self._lock, self._conn:
            self._conn.execute(
                """
                UPDATE career_pages
                SET last_crawled_at = ?,
                    last_success_at = CASE WHEN ? THEN ? ELSE last_success_at END,
                    last_error = ?
                WHERE career_url = ?
                """,
                (now, 1 if success else 0, now, error[:500], career_url),
            )

    def career_page_rows(self) -> list[dict[str, str]]:
        with self._lock:
            cursor = self._conn.execute(
                """
                SELECT id, company_name, career_url, ats_provider, source_type, discovery_method,
                       employer_category, opt_practicality_hint, last_crawled_at, last_success_at,
                       last_error, active, notes
                FROM career_pages
                ORDER BY company_name, career_url
                """
            )
            columns = [description[0] for description in cursor.description]
            rows = cursor.fetchall()
        return [{columns[index]: row[index] for index in range(len(columns))} for row in rows]

    def career_page_count(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) FROM career_pages WHERE active = 1").fetchone()
        return int(row[0] or 0)

    def close(self) -> None:
        with self._lock:
            self._conn.close()
