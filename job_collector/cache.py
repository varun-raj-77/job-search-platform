from __future__ import annotations

import json
import sqlite3
import threading
import time
import re
from datetime import datetime
from pathlib import Path
from typing import Optional

from .filters import dedupe_key
from .models import JobPosting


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
                CREATE TABLE IF NOT EXISTS job_memory (
                    memory_key TEXT PRIMARY KEY,
                    canonical_job_key TEXT NOT NULL DEFAULT '',
                    normalized_company TEXT NOT NULL,
                    normalized_title TEXT NOT NULL,
                    normalized_location TEXT NOT NULL DEFAULT '',
                    apply_link TEXT NOT NULL,
                    first_seen_at REAL NOT NULL,
                    last_seen_at REAL NOT NULL,
                    status TEXT NOT NULL DEFAULT 'seen',
                    selected_resume TEXT NOT NULL DEFAULT '',
                    match_score INTEGER NOT NULL DEFAULT 0,
                    decision TEXT NOT NULL DEFAULT '',
                    company TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL DEFAULT ''
                )
                """
            )
            self._ensure_column("job_memory", "canonical_job_key", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column("job_memory", "normalized_location", "TEXT NOT NULL DEFAULT ''")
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
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS companies (
                    company_key TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    first_seen REAL NOT NULL,
                    last_seen REAL NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active'
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS collector_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    started_at REAL NOT NULL,
                    finished_at REAL,
                    status TEXT NOT NULL DEFAULT 'running',
                    source TEXT NOT NULL DEFAULT '',
                    source_names TEXT NOT NULL DEFAULT '',
                    window_label TEXT NOT NULL DEFAULT '',
                    raw_count INTEGER NOT NULL DEFAULT 0,
                    stored_count INTEGER NOT NULL DEFAULT 0,
                    rejected_count INTEGER NOT NULL DEFAULT 0,
                    metadata_json TEXT NOT NULL DEFAULT '{}'
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    dedupe_key TEXT PRIMARY KEY,
                    company_key TEXT NOT NULL,
                    company TEXT NOT NULL,
                    title TEXT NOT NULL,
                    location TEXT NOT NULL,
                    work_mode TEXT NOT NULL,
                    employment_type TEXT NOT NULL,
                    posted_at TEXT,
                    source TEXT NOT NULL,
                    apply_link TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    ats_provider TEXT NOT NULL DEFAULT 'Unknown',
                    source_url TEXT NOT NULL DEFAULT '',
                    discovered_from TEXT NOT NULL DEFAULT '',
                    description_snippet TEXT NOT NULL DEFAULT '',
                    employer_category TEXT NOT NULL DEFAULT 'Unknown',
                    opt_practicality TEXT NOT NULL DEFAULT 'Unknown',
                    match_quality TEXT NOT NULL DEFAULT 'Unknown',
                    source_quality TEXT NOT NULL DEFAULT 'Unknown',
                    sponsor_signal TEXT NOT NULL DEFAULT 'Unknown',
                    reason_included TEXT NOT NULL DEFAULT '',
                    risk_flags TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'active',
                    first_seen REAL NOT NULL,
                    last_seen REAL NOT NULL,
                    collector_run_id INTEGER,
                    rejection_reason TEXT NOT NULL DEFAULT '',
                    FOREIGN KEY(company_key) REFERENCES companies(company_key),
                    FOREIGN KEY(collector_run_id) REFERENCES collector_runs(id)
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS analysis (
                    job_key TEXT PRIMARY KEY,
                    analyzed_at REAL NOT NULL,
                    selected_resume TEXT NOT NULL DEFAULT '',
                    match_score INTEGER NOT NULL DEFAULT 0,
                    ats_score INTEGER,
                    recruiter_score INTEGER,
                    decision TEXT NOT NULL DEFAULT '',
                    source_quality TEXT NOT NULL DEFAULT '',
                    sponsor_signal TEXT NOT NULL DEFAULT '',
                    opt_practicality TEXT NOT NULL DEFAULT '',
                    match_reason TEXT NOT NULL DEFAULT '',
                    risk_flags TEXT NOT NULL DEFAULT '',
                    score_breakdown_json TEXT NOT NULL DEFAULT '{}',
                    FOREIGN KEY(job_key) REFERENCES jobs(dedupe_key)
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS applications (
                    job_key TEXT PRIMARY KEY,
                    status TEXT NOT NULL DEFAULT 'seen_unapplied',
                    first_seen REAL NOT NULL,
                    last_seen REAL NOT NULL,
                    selected_resume TEXT NOT NULL DEFAULT '',
                    match_score INTEGER NOT NULL DEFAULT 0,
                    decision TEXT NOT NULL DEFAULT '',
                    applied_at REAL,
                    notes TEXT NOT NULL DEFAULT '',
                    FOREIGN KEY(job_key) REFERENCES jobs(dedupe_key)
                )
                """
            )

    def _ensure_column(self, table: str, column: str, definition: str) -> None:
        columns = {
            str(row[1])
            for row in self._conn.execute(f"PRAGMA table_info({table})").fetchall()
        }
        if column not in columns:
            self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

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

    def memory_rows(self) -> list[dict[str, object]]:
        with self._lock:
            cursor = self._conn.execute(
                """
                SELECT memory_key, canonical_job_key, normalized_company, normalized_title,
                       normalized_location, apply_link,
                       first_seen_at, last_seen_at, status, selected_resume,
                       match_score, decision, company, title
                FROM job_memory
                """
            )
            columns = [description[0] for description in cursor.description]
            rows = cursor.fetchall()
        return [{columns[index]: row[index] for index in range(len(columns))} for row in rows]

    def legacy_seen_rows(self) -> list[tuple[str, str]]:
        with self._lock:
            rows = self._conn.execute("SELECT dedupe_key, source FROM seen_jobs").fetchall()
        return [(str(row[0]), str(row[1])) for row in rows]

    def upsert_job_memory(
        self,
        *,
        memory_key: str,
        canonical_job_key: str,
        normalized_company: str,
        normalized_title: str,
        normalized_location: str,
        apply_link: str,
        selected_resume: str,
        match_score: int,
        decision: str,
        company: str,
        title: str,
        status: str = "seen",
    ) -> None:
        now = time.time()
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO job_memory(
                    memory_key, canonical_job_key, normalized_company, normalized_title,
                    normalized_location, apply_link,
                    first_seen_at, last_seen_at, status, selected_resume,
                    match_score, decision, company, title
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(memory_key) DO UPDATE SET
                    canonical_job_key = excluded.canonical_job_key,
                    normalized_location = excluded.normalized_location,
                    last_seen_at = excluded.last_seen_at,
                    status = CASE
                        WHEN job_memory.status IN ('applied', 'manually_skipped', 'rejected', 'archived')
                            THEN job_memory.status
                        ELSE excluded.status
                    END,
                    selected_resume = excluded.selected_resume,
                    match_score = CASE
                        WHEN excluded.match_score > job_memory.match_score THEN excluded.match_score
                        ELSE job_memory.match_score
                    END,
                    decision = excluded.decision,
                    company = excluded.company,
                    title = excluded.title
                """,
                (
                    memory_key,
                    canonical_job_key,
                    normalized_company,
                    normalized_title,
                    normalized_location,
                    apply_link,
                    now,
                    now,
                    status,
                    selected_resume,
                    int(match_score),
                    decision,
                    company,
                    title,
                ),
            )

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

    def start_collector_run(self, *, source_names: list[str], window_label: str) -> int:
        now = time.time()
        source_text = ",".join(source_names)
        with self._lock, self._conn:
            cursor = self._conn.execute(
                """
                INSERT INTO collector_runs(started_at, status, source, source_names, window_label)
                VALUES (?, 'running', ?, ?, ?)
                """,
                (now, source_text, source_text, window_label),
            )
            return int(cursor.lastrowid)

    def finish_collector_run(
        self,
        run_id: int,
        *,
        status: str,
        raw_count: int,
        stored_count: int,
        rejected_count: int,
        metadata: dict[str, object],
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """
                UPDATE collector_runs
                SET finished_at = ?,
                    status = ?,
                    raw_count = ?,
                    stored_count = ?,
                    rejected_count = ?,
                    metadata_json = ?
                WHERE id = ?
                """,
                (
                    time.time(),
                    status,
                    int(raw_count),
                    int(stored_count),
                    int(rejected_count),
                    json.dumps(metadata, default=str),
                    int(run_id),
                ),
            )

    def latest_collector_run_id(self) -> int | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT id FROM collector_runs WHERE status = 'completed' ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return int(row[0]) if row else None

    def collector_run(self, run_id: int) -> dict[str, object]:
        with self._lock:
            cursor = self._conn.execute(
                """
                SELECT id, started_at, finished_at, status, source, source_names, window_label,
                       raw_count, stored_count, rejected_count, metadata_json
                FROM collector_runs
                WHERE id = ?
                """,
                (int(run_id),),
            )
            row = cursor.fetchone()
            if not row:
                return {}
            columns = [description[0] for description in cursor.description]
        result = {columns[index]: row[index] for index in range(len(columns))}
        try:
            result["metadata"] = json.loads(str(result.get("metadata_json") or "{}"))
        except json.JSONDecodeError:
            result["metadata"] = {}
        return result

    def upsert_collected_jobs(self, jobs: list[JobPosting], *, run_id: int, status: str = "active") -> None:
        now = time.time()
        with self._lock, self._conn:
            for job in jobs:
                job_key = dedupe_key(job)
                company_key = _company_key(job.company)
                self._conn.execute(
                    """
                    INSERT INTO companies(company_key, name, first_seen, last_seen, status)
                    VALUES (?, ?, ?, ?, 'active')
                    ON CONFLICT(company_key) DO UPDATE SET
                        name = excluded.name,
                        last_seen = excluded.last_seen,
                        status = 'active'
                    """,
                    (company_key, job.company, now, now),
                )
                self._conn.execute(
                    """
                    INSERT INTO jobs(
                        dedupe_key, company_key, company, title, location, work_mode,
                        employment_type, posted_at, source, apply_link, description,
                        ats_provider, source_url, discovered_from, description_snippet,
                        employer_category, opt_practicality, match_quality, source_quality,
                        sponsor_signal, reason_included, risk_flags, status, first_seen,
                        last_seen, collector_run_id, rejection_reason
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '')
                    ON CONFLICT(dedupe_key) DO UPDATE SET
                        company_key = excluded.company_key,
                        company = excluded.company,
                        title = excluded.title,
                        location = excluded.location,
                        work_mode = excluded.work_mode,
                        employment_type = excluded.employment_type,
                        posted_at = excluded.posted_at,
                        source = excluded.source,
                        apply_link = excluded.apply_link,
                        description = excluded.description,
                        ats_provider = excluded.ats_provider,
                        source_url = excluded.source_url,
                        discovered_from = excluded.discovered_from,
                        description_snippet = excluded.description_snippet,
                        employer_category = excluded.employer_category,
                        opt_practicality = excluded.opt_practicality,
                        match_quality = excluded.match_quality,
                        source_quality = excluded.source_quality,
                        sponsor_signal = excluded.sponsor_signal,
                        reason_included = excluded.reason_included,
                        risk_flags = excluded.risk_flags,
                        status = excluded.status,
                        last_seen = excluded.last_seen,
                        collector_run_id = excluded.collector_run_id,
                        rejection_reason = ''
                    """,
                    (
                        job_key,
                        company_key,
                        job.company,
                        job.title,
                        job.location,
                        job.work_mode,
                        job.employment_type,
                        _datetime_to_text(job.posted_at),
                        job.source,
                        job.apply_link,
                        job.description,
                        job.ats_provider,
                        job.source_url,
                        job.discovered_from,
                        job.description_snippet,
                        job.employer_category,
                        job.opt_practicality,
                        job.match_quality,
                        job.source_quality,
                        job.sponsor_signal,
                        job.reason_included,
                        job.risk_flags,
                        status,
                        now,
                        now,
                        int(run_id),
                    ),
                )

    def jobs_for_run(self, run_id: int | None = None, *, status: str = "active") -> list[JobPosting]:
        selected_run_id = run_id if run_id is not None else self.latest_collector_run_id()
        if selected_run_id is None:
            return []
        with self._lock:
            cursor = self._conn.execute(
                """
                SELECT company, title, location, work_mode, employment_type, posted_at,
                       source, apply_link, description, ats_provider, source_url,
                       discovered_from, description_snippet, employer_category,
                       opt_practicality, match_quality, source_quality, sponsor_signal,
                       reason_included, risk_flags
                FROM jobs
                WHERE collector_run_id = ? AND status = ?
                ORDER BY last_seen DESC, company, title
                """,
                (int(selected_run_id), status),
            )
            rows = cursor.fetchall()
        return [_job_from_row(row) for row in rows]

    def upsert_analysis(self, matches) -> None:
        now = time.time()
        with self._lock, self._conn:
            for match in matches:
                job_key = dedupe_key(match.job)
                score_breakdown = {
                    "title_score": match.title_score,
                    "skill_score": match.skill_score,
                    "seniority_penalty": match.seniority_penalty,
                    "backend_penalty": match.backend_penalty,
                    "domain_penalty": match.domain_penalty,
                    "freshness_penalty": match.freshness_penalty,
                    "source_quality_penalty": match.source_quality_penalty,
                }
                self._conn.execute(
                    """
                    INSERT INTO analysis(
                        job_key, analyzed_at, selected_resume, match_score,
                        ats_score, recruiter_score, decision, source_quality,
                        sponsor_signal, opt_practicality, match_reason, risk_flags,
                        score_breakdown_json
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(job_key) DO UPDATE SET
                        analyzed_at = excluded.analyzed_at,
                        selected_resume = excluded.selected_resume,
                        match_score = excluded.match_score,
                        ats_score = excluded.ats_score,
                        recruiter_score = excluded.recruiter_score,
                        decision = excluded.decision,
                        source_quality = excluded.source_quality,
                        sponsor_signal = excluded.sponsor_signal,
                        opt_practicality = excluded.opt_practicality,
                        match_reason = excluded.match_reason,
                        risk_flags = excluded.risk_flags,
                        score_breakdown_json = excluded.score_breakdown_json
                    """,
                    (
                        job_key,
                        now,
                        match.selected_resume,
                        int(match.match_score),
                        None,
                        None,
                        match.decision,
                        match.job.source_quality,
                        match.job.sponsor_signal,
                        match.job.opt_practicality,
                        match.match_reason,
                        match.risk_flags,
                        json.dumps(score_breakdown, sort_keys=True),
                    ),
                )

    def upsert_applications(self, matches) -> None:
        now = time.time()
        terminal_statuses = ("applied", "manually_skipped", "rejected", "archived")
        with self._lock, self._conn:
            for match in matches:
                job_key = dedupe_key(match.job)
                self._conn.execute(
                    """
                    INSERT INTO applications(
                        job_key, status, first_seen, last_seen, selected_resume,
                        match_score, decision
                    )
                    VALUES (?, 'seen_unapplied', ?, ?, ?, ?, ?)
                    ON CONFLICT(job_key) DO UPDATE SET
                        status = CASE
                            WHEN applications.status IN (?, ?, ?, ?) THEN applications.status
                            ELSE excluded.status
                        END,
                        last_seen = excluded.last_seen,
                        selected_resume = excluded.selected_resume,
                        match_score = excluded.match_score,
                        decision = excluded.decision
                    """,
                    (
                        job_key,
                        now,
                        now,
                        match.selected_resume,
                        int(match.match_score),
                        match.decision,
                        *terminal_statuses,
                    ),
                )

    def close(self) -> None:
        with self._lock:
            self._conn.close()


def _company_key(value: str) -> str:
    text = re.sub(r"\b(inc|llc|ltd|corp|corporation|company|co)\b\.?", "", value.lower())
    return re.sub(r"[^a-z0-9]+", "", text) or "unknown"


def _datetime_to_text(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _datetime_from_text(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _job_from_row(row) -> JobPosting:
    return JobPosting(
        company=str(row[0]),
        title=str(row[1]),
        location=str(row[2]),
        work_mode=str(row[3]),
        employment_type=str(row[4]),
        posted_at=_datetime_from_text(row[5]),
        source=str(row[6]),
        apply_link=str(row[7]),
        description=str(row[8] or ""),
        ats_provider=str(row[9] or "Unknown"),
        source_url=str(row[10] or ""),
        discovered_from=str(row[11] or ""),
        description_snippet=str(row[12] or ""),
        employer_category=str(row[13] or "Unknown"),
        opt_practicality=str(row[14] or "Unknown"),
        match_quality=str(row[15] or "Unknown"),
        source_quality=str(row[16] or "Unknown"),
        sponsor_signal=str(row[17] or "Unknown"),
        reason_included=str(row[18] or ""),
        risk_flags=str(row[19] or ""),
    )
