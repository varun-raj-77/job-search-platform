from __future__ import annotations

from datetime import datetime
from xml.etree import ElementTree

from job_collector.filters import infer_employment_type, infer_work_mode, role_matches
from job_collector.models import JobPosting
from job_collector.utils import first_nonempty, normalize_space, parse_datetime, strip_html

from .base import SourceAdapter


DEFAULT_RSS_FEEDS = [
    ("We Work Remotely Programming", "https://weworkremotely.com/categories/remote-programming-jobs.rss"),
]


class RssFeedsAdapter(SourceAdapter):
    name = "rss_feeds"

    def collect(self, since: datetime, limit: int) -> list[JobPosting]:
        feeds = self._feeds()
        jobs: list[JobPosting] = []
        for source_name, url in feeds:
            try:
                xml_text = self.context.http.get(url, cache_ttl_seconds=900).text
            except Exception as exc:
                self.logger.debug("Skipping RSS feed %s: %s", url, exc)
                continue
            jobs.extend(self._parse_feed(source_name, url, xml_text))
        return jobs

    def _feeds(self) -> list[tuple[str, str]]:
        raw = self.context.env.get("JOB_RSS_FEEDS", "").strip()
        feeds = list(DEFAULT_RSS_FEEDS)
        for chunk in raw.split(";;"):
            parts = [part.strip() for part in chunk.split("|")]
            if len(parts) >= 2 and parts[0] and parts[1]:
                feeds.append((parts[0], parts[1]))
        return feeds

    def _parse_feed(self, source_name: str, url: str, xml_text: str) -> list[JobPosting]:
        try:
            root = ElementTree.fromstring(xml_text)
        except ElementTree.ParseError:
            return []

        jobs: list[JobPosting] = []
        for item in root.findall(".//item") + root.findall(".//{http://www.w3.org/2005/Atom}entry"):
            title = first_nonempty(self._text(item, "title"), self._text(item, "{http://www.w3.org/2005/Atom}title"))
            link = first_nonempty(
                self._text(item, "link"),
                self._text(item, "{http://www.w3.org/2005/Atom}link"),
                self._atom_link(item),
            )
            summary = strip_html(
                first_nonempty(
                    self._text(item, "description"),
                    self._text(item, "summary"),
                    self._text(item, "{http://www.w3.org/2005/Atom}summary"),
                    self._text(item, "{http://www.w3.org/2005/Atom}content"),
                )
            )
            combined = f"{title} {summary}"
            if not role_matches(title, combined, self.context.excluded_keywords or (), self.context.target_keywords or ()):
                continue
            location = self._location(combined)
            jobs.append(
                JobPosting(
                    company=self._company(source_name, title),
                    title=title,
                    location=location,
                    work_mode=infer_work_mode(location, combined),
                    employment_type=infer_employment_type(combined),
                    posted_at=parse_datetime(
                        first_nonempty(
                            self._text(item, "pubDate"),
                            self._text(item, "published"),
                            self._text(item, "{http://www.w3.org/2005/Atom}published"),
                            self._text(item, "{http://www.w3.org/2005/Atom}updated"),
                        )
                    ),
                    source=f"RSS:{source_name}",
                    apply_link=link,
                    description=combined,
                )
            )
        return jobs

    @staticmethod
    def _text(item, tag: str) -> str:
        child = item.find(tag)
        return normalize_space(child.text) if child is not None and child.text else ""

    @staticmethod
    def _atom_link(item) -> str:
        for child in item.findall("{http://www.w3.org/2005/Atom}link"):
            href = child.attrib.get("href", "")
            if href:
                return href
        return ""

    @staticmethod
    def _company(source_name: str, title: str) -> str:
        if " - " in title:
            return normalize_space(title.split(" - ")[0])
        return source_name

    @staticmethod
    def _location(text: str) -> str:
        lower = text.lower()
        if "remote" in lower and any(token in lower for token in ["united states", "usa", " u.s.", " us "]):
            return "Remote, United States"
        if "remote" in lower:
            return "Remote, United States"
        if "united states" in lower or "usa" in lower:
            return "United States"
        return "Unknown"
