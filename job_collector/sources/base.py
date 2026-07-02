from __future__ import annotations

import logging
import inspect
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from typing import ClassVar

from job_collector.cache import SQLiteCache
from job_collector.http import HttpClient
from job_collector.models import JobPosting


@dataclass
class SourceContext:
    http: HttpClient
    cache: SQLiteCache
    logger: logging.Logger
    env: dict[str, str]
    max_workers: int = 8
    target_keywords: list[str] | None = None
    excluded_keywords: list[str] | None = None


class SourceAdapter(ABC):
    name: ClassVar[str] = ""
    registry: ClassVar[dict[str, type["SourceAdapter"]]] = {}

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        name = getattr(cls, "name", "")
        if name and not inspect.isabstract(cls):
            SourceAdapter.registry[name] = cls

    def __init__(self, context: SourceContext):
        self.context = context
        self.logger = context.logger.getChild(self.name)

    def search_terms(self, fallback: list[str]) -> list[str]:
        terms = [term for term in (self.context.target_keywords or []) if term]
        return terms or fallback

    @abstractmethod
    def collect(self, since: datetime, limit: int) -> list[JobPosting]:
        raise NotImplementedError
