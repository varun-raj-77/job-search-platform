from __future__ import annotations

import re
from dataclasses import dataclass, field

from .models import JobPosting
from .utils import normalize_space


BUCKET_A = "Bucket A: Software Engineer / Software Developer"
BUCKET_B = "Bucket B: Frontend Engineer / Frontend Developer"
BUCKET_C = "Bucket C: React / UI / Web / JavaScript / TypeScript / Full Stack React"
UNCLASSIFIED = "Unclassified"
BUCKET_ORDER = [BUCKET_A, BUCKET_B, BUCKET_C]
BUCKET_TARGET = 50

BAD_FULL_STACK_BACKEND_RE = re.compile(r"\b(java|python|go|golang|cloud|backend|back[-\s]?end|microservices)\b", re.I)
FRONTEND_SIGNAL_RE = re.compile(
    r"\b(react|front[\s-]?end|frontend|ui|web|javascript|typescript|js|next\.?js|angular|vue|html|css)\b",
    re.I,
)


@dataclass
class BucketSummary:
    total_collected: dict[str, int] = field(default_factory=lambda: {bucket: 0 for bucket in BUCKET_ORDER})
    exported: dict[str, int] = field(default_factory=lambda: {bucket: 0 for bucket in BUCKET_ORDER})
    rejected: dict[str, int] = field(default_factory=lambda: {bucket: 0 for bucket in [*BUCKET_ORDER, UNCLASSIFIED]})
    fill_behavior: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        return {
            "total_collected_per_bucket": self.total_collected,
            "exported_per_bucket": self.exported,
            "rejected_per_bucket": self.rejected,
            "fill_behavior": self.fill_behavior,
        }


def classify_job_bucket(job: JobPosting) -> str:
    title = normalize_space(job.title).lower()
    combined = normalize_space(f"{job.title} {job.description}").lower()

    if re.search(r"\bfront[\s-]?end\b|\bfrontend\b", title):
        return BUCKET_B
    if re.search(r"\bsoftware (engineer|developer)\b.*\bfront[\s-]?end\b", title):
        return BUCKET_B

    if re.search(r"\b(react|ui engineer|ui developer|web developer|javascript|typescript|react native)\b", title):
        return BUCKET_C
    if re.search(r"\bfull[\s-]?stack\b|\bfullstack\b", title):
        if FRONTEND_SIGNAL_RE.search(combined):
            return BUCKET_C
        if BAD_FULL_STACK_BACKEND_RE.search(combined):
            return UNCLASSIFIED
        return UNCLASSIFIED

    if re.search(r"\b(associate|junior|new grad|entry level)?\s*software (engineer|developer)(\s*(i|ii|1|2))?\b", title):
        return BUCKET_A

    return UNCLASSIFIED
