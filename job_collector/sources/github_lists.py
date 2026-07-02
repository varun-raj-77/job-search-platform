from __future__ import annotations

import csv
import io
import re
from datetime import datetime

from job_collector.filters import infer_employment_type, infer_work_mode
from job_collector.models import JobPosting
from job_collector.utils import first_nonempty, parse_datetime, strip_html

from .base import SourceAdapter


LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)]+)\)|(?P<url>https?://[^\s|)]+)")
MARKDOWN_RE = re.compile(r"[*_`]")


class GitHubJobListsAdapter(SourceAdapter):
    name = "github_lists"

    def collect(self, since: datetime, limit: int) -> list[JobPosting]:
        entries = self._entries()
        if not entries:
            self.logger.info("Skipping GitHub job lists because GITHUB_JOB_LIST_URLS is not set")
            return []

        jobs: list[JobPosting] = []
        for source_name, url in entries:
            text = self.context.http.get(url, cache_ttl_seconds=900).text
            if url.lower().endswith(".csv"):
                rows = self._csv_rows(text)
            else:
                rows = self._markdown_rows(text)
            for row in rows:
                job = self._row_to_job(source_name, row)
                if job:
                    jobs.append(job)
        return jobs

    def _entries(self) -> list[tuple[str, str]]:
        raw = self.context.env.get("GITHUB_JOB_LIST_URLS", "").strip()
        entries: list[tuple[str, str]] = []
        for chunk in raw.split(";;"):
            parts = [part.strip() for part in chunk.split("|")]
            if len(parts) >= 2 and parts[0] and parts[1]:
                entries.append((parts[0], parts[1]))
        return entries

    @staticmethod
    def _csv_rows(text: str) -> list[dict[str, str]]:
        reader = csv.DictReader(io.StringIO(text))
        return [{str(k or "").strip().lower(): str(v or "").strip() for k, v in row.items()} for row in reader]

    @staticmethod
    def _markdown_rows(text: str) -> list[dict[str, str]]:
        rows: list[dict[str, str]] = []
        lines = [line.strip() for line in text.splitlines() if line.strip().startswith("|")]
        index = 0
        while index < len(lines) - 1:
            header_cells = GitHubJobListsAdapter._split_md_row(lines[index])
            divider_cells = GitHubJobListsAdapter._split_md_row(lines[index + 1])
            if header_cells and divider_cells and all(set(cell) <= {"-", ":"} for cell in divider_cells):
                headers = [GitHubJobListsAdapter._clean_cell(cell).lower() for cell in header_cells]
                index += 2
                while index < len(lines):
                    cells = GitHubJobListsAdapter._split_md_row(lines[index])
                    if len(cells) != len(headers):
                        break
                    rows.append(dict(zip(headers, cells)))
                    index += 1
                continue
            index += 1
        return rows

    @staticmethod
    def _split_md_row(line: str) -> list[str]:
        return [cell.strip() for cell in line.strip().strip("|").split("|")]

    @staticmethod
    def _clean_cell(value: str) -> str:
        cleaned = MARKDOWN_RE.sub("", strip_html(value))
        link_match = LINK_RE.search(cleaned)
        if link_match and link_match.group(1):
            cleaned = link_match.group(1)
        return cleaned.strip()

    def _row_to_job(self, source_name: str, row: dict[str, str]) -> JobPosting | None:
        company = self._pick(row, "company", "organization", "employer")
        title = self._pick(row, "title", "role", "job title", "position")
        location = self._pick(row, "location", "locations", "region")
        posted = self._pick(row, "posted", "posted date", "date", "created", "published")
        apply_cell = self._pick(row, "apply", "apply link", "url", "link", "job link")
        if not apply_cell:
            apply_cell = " ".join(row.values())
        apply_link = self._extract_url(apply_cell)
        posted_at = parse_datetime(posted)
        if not apply_link or not posted_at:
            return None

        combined = " ".join(row.values())
        return JobPosting(
            company=first_nonempty(company, source_name),
            title=title,
            location=first_nonempty(location, "Unknown"),
            work_mode=infer_work_mode(location, combined),
            employment_type=infer_employment_type(combined),
            posted_at=posted_at,
            source=f"GitHub:{source_name}",
            apply_link=apply_link,
            description=combined,
        )

    @staticmethod
    def _pick(row: dict[str, str], *keys: str) -> str:
        for key in keys:
            if key in row and row[key]:
                return GitHubJobListsAdapter._clean_cell(row[key])
        return ""

    @staticmethod
    def _extract_url(value: str) -> str:
        match = LINK_RE.search(value)
        if not match:
            return ""
        return first_nonempty(match.group(2) if len(match.groups()) > 1 else "", match.group("url"))
