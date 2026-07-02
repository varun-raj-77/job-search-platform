from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from urllib.parse import quote

from job_collector.config import env_list
from job_collector.filters import infer_employment_type, infer_work_mode
from job_collector.http import HttpRequestError
from job_collector.models import JobPosting
from job_collector.utils import display_name_from_token, first_nonempty, flatten_text, parse_datetime, strip_html

from .base import SourceAdapter
from .boards import GREENHOUSE_BOARDS


class GreenhouseAdapter(SourceAdapter):
    name = "greenhouse"

    def collect(self, since: datetime, limit: int) -> list[JobPosting]:
        boards = env_list(self.context.env, "GREENHOUSE_BOARDS", GREENHOUSE_BOARDS)
        jobs: list[JobPosting] = []

        with ThreadPoolExecutor(max_workers=self.context.max_workers) as executor:
            futures = {executor.submit(self._fetch_board, board): board for board in boards}
            for future in as_completed(futures):
                board = futures[future]
                try:
                    jobs.extend(future.result())
                except HttpRequestError as exc:
                    if exc.status_code not in {404, 410}:
                        self.logger.debug("Skipping Greenhouse board %s: %s", board, exc)
                except Exception as exc:
                    self.logger.debug("Skipping Greenhouse board %s: %s", board, exc)

        return jobs

    def _fetch_board(self, board: str) -> list[JobPosting]:
        data = self.context.http.get_json(
            f"https://boards-api.greenhouse.io/v1/boards/{quote(board)}/jobs",
            params={"content": "true"},
        )
        company = display_name_from_token(board)
        jobs: list[JobPosting] = []
        for item in data.get("jobs", []):
            location_data = item.get("location") or {}
            location = first_nonempty(location_data.get("name"), flatten_text(item.get("offices")), "Unknown")
            description = strip_html(item.get("content")) + " " + flatten_text(item.get("metadata"))
            text = f"{item.get('title', '')} {location} {description[:1000]}"
            jobs.append(
                JobPosting(
                    company=company,
                    title=first_nonempty(item.get("title")),
                    location=location,
                    work_mode=infer_work_mode(location, text),
                    employment_type=infer_employment_type(text),
                    posted_at=parse_datetime(first_nonempty(item.get("first_published_at"), item.get("updated_at"))),
                    source=f"Greenhouse:{board}",
                    apply_link=first_nonempty(item.get("absolute_url")),
                    description=description,
                )
            )
        return jobs
