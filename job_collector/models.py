from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from .utils import now_utc


CSV_COLUMNS = [
    "Company",
    "Job Title",
    "Location",
    "Work Mode",
    "Employment Type",
    "Posted Date",
    "Source",
    "Apply Link",
]


@dataclass(frozen=True)
class JobPosting:
    company: str
    title: str
    location: str
    work_mode: str
    employment_type: str
    posted_at: Optional[datetime]
    source: str
    apply_link: str
    description: str = ""
    ats_provider: str = "Unknown"
    source_url: str = ""
    discovered_from: str = ""
    description_snippet: str = ""
    employer_category: str = "Unknown"
    opt_practicality: str = "Unknown"
    match_quality: str = "Unknown"
    source_quality: str = "Unknown"
    sponsor_signal: str = "Unknown"
    reason_included: str = ""
    risk_flags: str = ""

    def csv_row(self) -> dict[str, str]:
        return {
            "Company": self.company.strip(),
            "Job Title": self.title.strip(),
            "Location": self.location.strip(),
            "Work Mode": self.work_mode,
            "Employment Type": self.employment_type,
            "Posted Date": self.posted_at.date().isoformat() if self.posted_at else "Unknown",
            "Source": self.source,
            "Apply Link": self.apply_link.strip(),
        }

    def freshness(self, reference: Optional[datetime] = None) -> str:
        if not self.posted_at:
            return "Unknown"
        current = reference or now_utc()
        age_hours = max((current - self.posted_at).total_seconds() / 3600, 0)
        if age_hours <= 24:
            return "0-24h"
        if age_hours <= 48:
            return "24-48h"
        return "3-7d"
