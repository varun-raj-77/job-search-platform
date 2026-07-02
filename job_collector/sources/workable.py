from __future__ import annotations

from datetime import datetime
from urllib.parse import quote

from job_collector.config import env_list
from job_collector.filters import infer_employment_type, infer_work_mode
from job_collector.models import JobPosting
from job_collector.utils import display_name_from_token, first_nonempty, flatten_text, parse_datetime, strip_html

from .base import SourceAdapter


WORKABLE_ACCOUNTS = [
    "canonical",
    "formlabs",
    "kraken",
    "swordhealth",
    "worldremit",
]


class WorkableAdapter(SourceAdapter):
    name = "workable"

    def collect(self, since: datetime, limit: int) -> list[JobPosting]:
        accounts = env_list(self.context.env, "WORKABLE_ACCOUNTS", WORKABLE_ACCOUNTS)
        jobs: list[JobPosting] = []
        for account in accounts:
            url = f"https://apply.workable.com/api/v1/widget/accounts/{quote(account)}"
            try:
                data = self.context.http.get_json(url, params={"details": "true"}, cache_ttl_seconds=900)
            except Exception as exc:
                self.logger.debug("Skipping Workable account %s: %s", account, exc)
                continue

            for item in self._iter_jobs(data):
                title = first_nonempty(item.get("title"), item.get("full_title"), item.get("job_title"))
                location = first_nonempty(
                    flatten_text(item.get("location")),
                    flatten_text(item.get("locations")),
                    item.get("city"),
                    item.get("country"),
                    "Unknown",
                )
                description = " ".join(
                    [
                        strip_html(item.get("description")),
                        strip_html(item.get("requirements")),
                        strip_html(item.get("benefits")),
                        flatten_text(item.get("department")),
                    ]
                )
                text = " ".join([title, location, flatten_text(item.get("employment_type")), description])
                shortcode = first_nonempty(item.get("shortcode"), item.get("code"), item.get("id"))
                jobs.append(
                    JobPosting(
                        company=display_name_from_token(first_nonempty(item.get("company"), account)),
                        title=title,
                        location=location,
                        work_mode=infer_work_mode(location, text),
                        employment_type=infer_employment_type(text),
                        posted_at=parse_datetime(
                            first_nonempty(item.get("published"), item.get("published_on"), item.get("created_at"))
                        ),
                        source=f"Workable:{account}",
                        apply_link=first_nonempty(
                            item.get("url"),
                            item.get("application_url"),
                            item.get("shortlink"),
                            f"https://apply.workable.com/{quote(account)}/j/{quote(shortcode)}/" if shortcode else "",
                        ),
                        description=text,
                    )
                )
        return jobs

    @staticmethod
    def _iter_jobs(data):
        queue = [data]
        seen: set[int] = set()
        while queue:
            item = queue.pop(0)
            if id(item) in seen:
                continue
            seen.add(id(item))
            if isinstance(item, list):
                queue.extend(item)
                continue
            if not isinstance(item, dict):
                continue
            if any(item.get(key) for key in ("title", "full_title", "job_title")) and any(
                item.get(key) for key in ("shortcode", "code", "id", "url", "application_url")
            ):
                yield item
            for key in ("jobs", "positions", "results", "items", "departments", "children"):
                value = item.get(key)
                if isinstance(value, (list, dict)):
                    queue.append(value)
