from __future__ import annotations

import logging
from datetime import timedelta
from typing import Iterable

from .cache import SQLiteCache
from .collector_engine import JobCollectorEngine, build_adapters
from .config import CollectorSettings
from .decision_engine import AIDecisionEngine
from .models import JobPosting
from .pipeline_models import FilterStats, RunResult, RunSummary


class JobCollector:
    """Compatibility facade for the two-engine pipeline."""

    def __init__(
        self,
        env: dict[str, str],
        cache_path: str,
        logger: logging.Logger,
        settings: CollectorSettings | None = None,
    ):
        self.env = env
        self.settings = settings or CollectorSettings()
        self.cache = SQLiteCache(cache_path)
        self.logger = logger
        self.collector_engine = JobCollectorEngine(
            env=env,
            cache=self.cache,
            logger=logger,
            settings=self.settings,
        )
        self.decision_engine = AIDecisionEngine(
            env=env,
            cache=self.cache,
            logger=logger,
            settings=self.settings,
        )

    @property
    def verify_links(self) -> bool:
        return self.collector_engine.verify_links

    @verify_links.setter
    def verify_links(self, value: bool) -> None:
        self.collector_engine.verify_links = value

    def run(
        self,
        *,
        windows: list[tuple[str, timedelta]],
        limit: int,
        output: str,
        html_output: str | None = None,
        sources: Iterable[str] | None = None,
        include_seen: bool = False,
        new_only: bool = False,
        refresh_index: bool = False,
        max_career_pages: int | None = None,
    ) -> RunResult:
        snapshot = self.collector_engine.run(
            windows=windows,
            limit=limit,
            sources=sources,
            refresh_index=refresh_index,
            max_career_pages=max_career_pages,
        )
        return self.decision_engine.run(
            run_id=snapshot.run_id,
            limit=limit,
            output=output,
            html_output=html_output,
            include_seen=include_seen,
            new_only=new_only,
        )

    def collect(
        self,
        *,
        window: timedelta,
        limit: int,
        output: str,
        sources: Iterable[str] | None = None,
    ) -> list[JobPosting]:
        result = self.run(
            windows=[(f"{int(window.total_seconds() // 3600)} hour(s)", window)],
            limit=limit,
            output=output,
            sources=sources,
        )
        return result.jobs

    def close(self) -> None:
        self.cache.close()


__all__ = [
    "FilterStats",
    "JobCollector",
    "RunResult",
    "RunSummary",
    "build_adapters",
]
