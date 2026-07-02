from __future__ import annotations

import csv
import time
from pathlib import Path

from .cache import SQLiteCache
from .classification import employer_category, opt_practicality
from .models import JobPosting
from .sources.boards import ASHBY_ORGS, GREENHOUSE_BOARDS, LEVER_COMPANIES
from .sources.bamboohr import BAMBOOHR_COMPANIES
from .sources.breezyhr import BREEZY_COMPANIES
from .sources.jobvite import JOBVITE_COMPANIES
from .sources.jazzhr import JAZZHR_COMPANIES
from .sources.recruitee import RECRUITEE_COMPANIES
from .sources.smartrecruiters import SMARTRECRUITERS_COMPANIES
from .sources.workable import WORKABLE_ACCOUNTS
from .utils import display_name_from_token


CAREER_INDEX_COLUMNS = [
    "id",
    "company_name",
    "career_url",
    "ats_provider",
    "source_type",
    "discovery_method",
    "employer_category",
    "opt_practicality_hint",
    "last_crawled_at",
    "last_success_at",
    "last_error",
    "active",
    "notes",
]


def refresh_career_index(cache: SQLiteCache, max_pages: int | None = None) -> None:
    indexed = 0

    def should_continue() -> bool:
        return max_pages is None or indexed < max_pages

    def add(company: str, url: str, provider: str) -> None:
        nonlocal indexed
        if not should_continue():
            return
        _upsert(cache, company, url, provider)
        indexed += 1

    for board in GREENHOUSE_BOARDS:
        if not should_continue():
            return
        company = display_name_from_token(board)
        add(company, f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs", "Greenhouse")
    for company_token in LEVER_COMPANIES:
        if not should_continue():
            return
        company = display_name_from_token(company_token)
        add(company, f"https://api.lever.co/v0/postings/{company_token}", "Lever")
    for org in ASHBY_ORGS:
        if not should_continue():
            return
        add(org, f"https://api.ashbyhq.com/posting-api/job-board/{org}", "Ashby")
    for company in SMARTRECRUITERS_COMPANIES:
        if not should_continue():
            return
        add(display_name_from_token(company), f"https://api.smartrecruiters.com/v1/companies/{company}/postings", "SmartRecruiters")
    for company in BAMBOOHR_COMPANIES:
        if not should_continue():
            return
        add(display_name_from_token(company), f"https://{company}.bamboohr.com/careers/list", "BambooHR")
    for company in BREEZY_COMPANIES:
        if not should_continue():
            return
        add(display_name_from_token(company), f"https://{company}.breezy.hr/json", "BreezyHR")
    for account in WORKABLE_ACCOUNTS:
        if not should_continue():
            return
        add(display_name_from_token(account), f"https://apply.workable.com/api/v1/widget/accounts/{account}?details=true", "Workable")
    for company in RECRUITEE_COMPANIES:
        if not should_continue():
            return
        add(display_name_from_token(company), f"https://{company}.recruitee.com/api/offers/", "Recruitee")
    for company in JAZZHR_COMPANIES:
        if not should_continue():
            return
        add(display_name_from_token(company), f"https://{company}.applytojob.com/apply", "JazzHR")
    for company in JOBVITE_COMPANIES:
        if not should_continue():
            return
        add(display_name_from_token(company), f"https://jobs.jobvite.com/{company}/jobs", "Jobvite")


def export_career_index(cache: SQLiteCache, output_path: str | Path = "career_page_index.csv") -> Path:
    path = Path(output_path)
    rows = cache.career_page_rows()
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=CAREER_INDEX_COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow({column: _format_value(row.get(column, "")) for column in CAREER_INDEX_COLUMNS})
    return path


def _upsert(cache: SQLiteCache, company: str, url: str, provider: str) -> None:
    dummy_job = JobPosting(
        company=company,
        title="",
        location="",
        work_mode="Unknown",
        employment_type="Unknown",
        posted_at=None,
        source=provider,
        apply_link=url,
    )
    category = employer_category(dummy_job)
    cache.upsert_career_page(
        company_name=company,
        career_url=url,
        ats_provider=provider,
        source_type="public_ats_index",
        discovery_method="built_in_seed",
        employer_category=category,
        opt_practicality_hint=opt_practicality(dummy_job, company.lower(), category),
        notes="Built-in public ATS seed",
    )


def _format_value(value) -> str:
    if value in (None, ""):
        return ""
    if isinstance(value, (int, float)) and value > 1_000_000_000:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(value)))
    return str(value)
