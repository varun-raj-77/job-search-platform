from __future__ import annotations

import csv
import re
from dataclasses import dataclass, field
from pathlib import Path
from difflib import SequenceMatcher
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from .cache import SQLiteCache
from .matcher import MATCH_COLUMNS, MatchResult
from .utils import normalize_space

try:
    from rapidfuzz import fuzz
except Exception:  # pragma: no cover - optional dependency fallback
    fuzz = None


SEEN_COLUMNS = [*MATCH_COLUMNS, "Memory Status", "Hidden Reason"]
FUZZY_MEMORY_THRESHOLD = 88
TERMINAL_STATUSES = {"applied", "manually_skipped", "rejected", "archived"}
TRACKING_PARAM_PREFIXES = ("utm_",)
TRACKING_PARAMS = {
    "fbclid",
    "gclid",
    "msclkid",
    "mc_cid",
    "mc_eid",
    "source",
    "ref",
    "referrer",
    "src",
    "campaign",
    "gh_src",
    "lever-source",
}
STATE_CODES = (
    "AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|"
    "NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC"
)


@dataclass
class MemorySplit:
    new_matches: list[MatchResult] = field(default_factory=list)
    seen_unapplied_matches: list[tuple[MatchResult, str]] = field(default_factory=list)
    seen_matches: list[tuple[MatchResult, str, str]] = field(default_factory=list)
    new_count: int = 0
    seen_unapplied_count: int = 0
    previously_seen_hidden: int = 0
    applied_hidden: int = 0
    skipped_hidden: int = 0


class JobMemory:
    def __init__(self, cache: SQLiteCache):
        self.cache = cache
        self._migrate_legacy_seen_rows()
        self.rows = cache.memory_rows()
        self.by_key = {str(row["memory_key"]): row for row in self.rows}
        self.by_canonical = {
            str(row.get("canonical_job_key") or row.get("memory_key")): row
            for row in self.rows
            if row.get("canonical_job_key") or row.get("memory_key")
        }
        self.by_link = {str(row["apply_link"]): row for row in self.rows if row.get("apply_link")}

    def split(self, matches: list[MatchResult], *, new_only: bool = False) -> MemorySplit:
        result = MemorySplit()
        for match in matches:
            row, seen_reason = self._seen_row(match)
            if row is None:
                result.new_matches.append(match)
                result.new_count += 1
                continue

            status = normalize_status(str(row.get("status") or "seen"))
            if status == "applied":
                result.applied_hidden += 1
                result.seen_matches.append((match, status, "applied"))
            elif status in {"manually_skipped", "rejected", "archived"}:
                result.skipped_hidden += 1
                result.seen_matches.append((match, status, status))
            elif new_only:
                result.previously_seen_hidden += 1
                result.seen_matches.append((match, "seen_unapplied", seen_reason))
            else:
                result.seen_unapplied_matches.append((match, seen_reason))
                result.seen_unapplied_count += 1
        return result

    def record_exported(self, matches: list[MatchResult]) -> None:
        for match in matches:
            self.cache.upsert_job_memory(
                memory_key=memory_key(match),
                canonical_job_key=canonical_job_key(match),
                normalized_company=normalized_company(match.job.company),
                normalized_title=normalized_title(match.job.title),
                normalized_location=normalized_location(match.job.location),
                apply_link=normalize_link(match.job.apply_link),
                selected_resume=match.selected_resume,
                match_score=match.match_score,
                decision=match.decision,
                company=match.job.company,
                title=match.job.title,
                status="seen_unapplied",
            )

    def touch_hidden(self, matches: list[tuple[MatchResult, str, str]]) -> None:
        for match, status, _ in matches:
            self.cache.upsert_job_memory(
                memory_key=memory_key(match),
                canonical_job_key=canonical_job_key(match),
                normalized_company=normalized_company(match.job.company),
                normalized_title=normalized_title(match.job.title),
                normalized_location=normalized_location(match.job.location),
                apply_link=normalize_link(match.job.apply_link),
                selected_resume=match.selected_resume,
                match_score=match.match_score,
                decision=match.decision,
                company=match.job.company,
                title=match.job.title,
                status=normalize_status(status),
            )

    def _migrate_legacy_seen_rows(self) -> None:
        for dedupe_key, _source in self.cache.legacy_seen_rows():
            parts = dedupe_key.split("|")
            if len(parts) < 4:
                continue
            company, title, _location, link = parts[0], parts[1], parts[2], parts[3]
            if not company or not title or not link:
                continue
            self.cache.upsert_job_memory(
                memory_key=_memory_key_parts(company, title, link),
                canonical_job_key=_canonical_parts(company, title, ""),
                normalized_company=normalized_company(company),
                normalized_title=normalized_title(title),
                normalized_location="",
                apply_link=normalize_link(link),
                selected_resume="",
                match_score=0,
                decision="",
                company=company,
                title=title,
                status="seen_unapplied",
            )

    def _seen_row(self, match: MatchResult) -> tuple[dict[str, object] | None, str]:
        canonical = canonical_job_key(match)
        if canonical in self.by_canonical:
            return self.by_canonical[canonical], "exact_canonical_match"

        link_key = normalize_link(match.job.apply_link)
        if link_key in self.by_link:
            return self.by_link[link_key], "exact_canonical_match"

        company = normalized_company(match.job.company)
        title = normalized_title(match.job.title)
        location = normalized_location(match.job.location)
        if not company or not title:
            return None, ""

        for row in self.rows:
            row_company = str(row.get("normalized_company") or "")
            row_title = str(row.get("normalized_title") or "")
            if row_company == company and row_title and _ratio(title, row_title) >= FUZZY_MEMORY_THRESHOLD:
                return row, "fuzzy_company_title_match"

        if location:
            for row in self.rows:
                row_title = str(row.get("normalized_title") or "")
                row_location = str(row.get("normalized_location") or "")
                row_company = str(row.get("normalized_company") or "")
                if (
                    row_title == title
                    and row_location == location
                    and row_company
                    and _ratio(company, row_company) >= FUZZY_MEMORY_THRESHOLD
                ):
                    return row, "same_title_location_match"
        return None, ""


def export_seen_jobs(rows: list[tuple[MatchResult, str, str]], output_path: str | Path) -> Path:
    path = Path(output_path)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=SEEN_COLUMNS)
        writer.writeheader()
        for match, status, hidden_reason in rows:
            row = match.csv_row()
            row["Memory Status"] = status
            row["Hidden Reason"] = hidden_reason
            writer.writerow(row)
    return path


def memory_key(match: MatchResult) -> str:
    return _memory_key_parts(match.job.company, match.job.title, match.job.apply_link)


def canonical_job_key(match: MatchResult) -> str:
    return _canonical_parts(match.job.company, match.job.title, match.job.location)


def normalize_status(status: str) -> str:
    value = normalize_space(status).lower()
    if value in TERMINAL_STATUSES:
        return value
    if value == "skipped":
        return "manually_skipped"
    if value == "new":
        return "new"
    return "seen_unapplied"


def _memory_key_parts(company: str, title: str, apply_link: str) -> str:
    return "|".join([normalized_company(company), normalized_title(title), normalize_link(apply_link)])


def _canonical_parts(company: str, title: str, location: str) -> str:
    return "|".join([normalized_company(company), normalized_title(title), normalized_location(location)])


def normalized_company(value: str) -> str:
    text = normalize_space(value).lower()
    text = re.sub(r"\b(inc|llc|ltd|corp|corporation|company|co)\b\.?", "", text)
    return re.sub(r"[^a-z0-9]+", "", text)


def normalized_title(value: str) -> str:
    text = normalize_space(value).lower()
    text = re.sub(r"\bfront[\s-]?end\b", "frontend", text)
    text = re.sub(r"\breact(?:\.js|js)\b", "react", text)
    text = re.sub(
        r"\b(job at|hiring immediately|remote|onsite|on site|hybrid|w2 only|w2-only|contract|full time|full-time)\b",
        " ",
        text,
    )
    return normalize_space(re.sub(r"[^a-z0-9]+", " ", text))


def normalized_location(value: str) -> str:
    text = normalize_space(value).lower()
    if not text:
        return ""
    text = re.sub(r"\b(remote|hybrid|onsite|on site|united states|usa|u\.s\.|us)\b", " ", text)
    match = re.search(rf"\b([a-z][a-z .'-]+),\s*({STATE_CODES})\b", value, re.I)
    if match:
        return normalize_space(re.sub(r"[^a-z0-9]+", " ", f"{match.group(1)} {match.group(2)}".lower()))
    state_match = re.search(rf"\b({STATE_CODES})\b", value, re.I)
    if state_match:
        return state_match.group(1).lower()
    cleaned = normalize_space(re.sub(r"[^a-z0-9]+", " ", text))
    return cleaned or ("remote" if "remote" in normalize_space(value).lower() else "")


def normalize_link(value: str) -> str:
    parsed = urlparse((value or "").strip())
    if not parsed.scheme or not parsed.netloc:
        return normalize_space(value).lower()
    clean_query = []
    for key, item_value in parse_qsl(parsed.query, keep_blank_values=True):
        key_lower = key.lower()
        if key_lower in TRACKING_PARAMS or any(key_lower.startswith(prefix) for prefix in TRACKING_PARAM_PREFIXES):
            continue
        clean_query.append((key, item_value))
    path = parsed.path.rstrip("/")
    return urlunparse(
        (
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            path,
            "",
            urlencode(clean_query, doseq=True),
            "",
        )
    )


def _ratio(left: str, right: str) -> int:
    if not left or not right:
        return 0
    if fuzz is not None:
        return int(fuzz.token_set_ratio(left, right))
    left_sorted = " ".join(sorted(left.split()))
    right_sorted = " ".join(sorted(right.split()))
    return int(SequenceMatcher(None, left_sorted, right_sorted).ratio() * 100)
