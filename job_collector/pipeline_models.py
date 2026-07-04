from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .buckets import BUCKET_ORDER, BucketSummary
from .discovery import DiscoveryReport
from .models import JobPosting


@dataclass
class FilterStats:
    total_found: int = 0
    invalid_removed: int = 0
    duplicates_removed: int = 0
    history_duplicates_removed: int = 0
    link_failures_removed: int = 0
    removed_by_freshness: int = 0
    removed_by_location: int = 0
    removed_by_title_role: int = 0
    removed_by_seniority: int = 0
    removed_by_excluded_keywords: int = 0
    removed_by_c2c: int = 0
    removed_by_missing_apply_link: int = 0
    removed_by_visible_staleness: int = 0
    removed_by_citizenship_required: int = 0
    removed_by_clearance_required: int = 0
    removed_by_duplicate_history: int = 0
    fuzzy_duplicates_removed: int = 0
    recovered_jobs_count: int = 0
    recovered_title_patterns: dict[str, int] = field(default_factory=dict)
    high_quality_sources_count: int = 0
    aggregator_excluded_count: int = 0
    low_quality_filler_count: int = 0
    final_visible_jobs_count: int = 0
    removed_by_quality_engine: int = 0
    demoted_by_quality_engine: int = 0
    quality_good: int = 0
    quality_risky: int = 0
    quality_reject: int = 0
    quality_removed_categories: dict[str, int] = field(default_factory=dict)
    quality_hidden_reasons: dict[int, str] = field(default_factory=dict)
    reason_if_under_60: str = ""
    career_pages_indexed: int = 0
    career_pages_crawled: int = 0
    provider_counts: dict[str, int] | None = None
    category_counts: dict[str, int] | None = None
    opt_counts: dict[str, int] | None = None
    match_counts: dict[str, int] | None = None
    rejection_reason_counts: dict[str, int] = field(default_factory=dict)
    adaptive_search_enabled: bool = False
    adaptive_search_queries_run: int = 0
    adaptive_search_raw_jobs: int = 0
    adaptive_search_unique_jobs: int = 0
    adaptive_search_new_jobs: int = 0
    adaptive_search_apply_maybe: int = 0
    ats_quality_gate_raw_rows: int = 0
    ats_quality_gate_removed_rows: int = 0
    ats_quality_gate_retained_rows: int = 0
    ats_quality_gate_removed_by_reason: dict[str, int] = field(default_factory=dict)
    ats_quality_gate_by_source: dict[str, dict[str, Any]] = field(default_factory=dict)
    bucket_summary: BucketSummary = field(default_factory=BucketSummary)

    def record_rejection(self, reason: str) -> None:
        self.invalid_removed += 1
        self.record_drop_reason(reason)
        if reason == "freshness":
            self.removed_by_freshness += 1
        elif reason == "US/location":
            self.removed_by_location += 1
        elif reason == "title/role mismatch":
            self.removed_by_title_role += 1
        elif reason == "seniority":
            self.removed_by_seniority += 1
        elif reason == "excluded keywords":
            self.removed_by_excluded_keywords += 1
        elif reason == "C2C-only":
            self.removed_by_c2c += 1
        elif reason == "stale_visible_posting":
            self.removed_by_visible_staleness += 1
        elif reason == "citizenship_required":
            self.removed_by_citizenship_required += 1
        elif reason == "clearance_required":
            self.removed_by_clearance_required += 1
        elif reason in {"missing apply link", "missing company/title"}:
            self.removed_by_missing_apply_link += 1

    def record_drop_reason(self, reason: str) -> None:
        self.rejection_reason_counts[reason] = self.rejection_reason_counts.get(reason, 0) + 1

    def as_dict(self) -> dict[str, Any]:
        data = {
            key: value
            for key, value in self.__dict__.items()
            if key not in {"bucket_summary", "quality_hidden_reasons"}
        }
        data["bucket_summary"] = self.bucket_summary.as_dict()
        return data


@dataclass
class CollectorSnapshot:
    run_id: int
    window_label: str
    jobs: list[JobPosting]
    stats: FilterStats
    discovery_report: DiscoveryReport
    raw_jobs: list[JobPosting]
    rejected_rows: list[dict[str, str]]


@dataclass
class RunSummary:
    total_found: int
    duplicates_removed: int
    final_jobs_exported: int
    remote_count: int
    hybrid_count: int
    onsite_count: int
    full_time_count: int
    contract_count: int
    window_label: str
    removed_by_freshness: int = 0
    removed_by_location: int = 0
    removed_by_title_role: int = 0
    removed_by_seniority: int = 0
    removed_by_excluded_keywords: int = 0
    removed_by_c2c: int = 0
    removed_by_missing_apply_link: int = 0
    removed_by_visible_staleness: int = 0
    removed_by_citizenship_required: int = 0
    removed_by_clearance_required: int = 0
    link_failures_removed: int = 0
    removed_by_duplicate_history: int = 0
    fuzzy_duplicates_removed: int = 0
    recovered_jobs_count: int = 0
    recovered_title_patterns: dict[str, int] = field(default_factory=dict)
    high_quality_sources_count: int = 0
    aggregator_excluded_count: int = 0
    low_quality_filler_count: int = 0
    final_visible_jobs_count: int = 0
    removed_by_quality_engine: int = 0
    demoted_by_quality_engine: int = 0
    quality_good: int = 0
    quality_risky: int = 0
    quality_reject: int = 0
    quality_removed_categories: dict[str, int] = field(default_factory=dict)
    reason_if_under_60: str = ""
    discovery_urls_found: int = 0
    discovery_urls_parsed: int = 0
    linkedin_urls_found: int = 0
    ats_urls_found: int = 0
    company_career_urls_found: int = 0
    aggregator_urls_rejected: int = 0
    brightdata_urls_found: int = 0
    serpapi_urls_found: int = 0
    merged_urls: int = 0
    deduplicated_urls: int = 0
    reason_if_under_50: str = ""
    source_quality_counts: dict[str, int] = field(default_factory=dict)
    career_pages_indexed: int = 0
    career_pages_crawled: int = 0
    provider_counts: dict[str, int] = field(default_factory=dict)
    category_counts: dict[str, int] = field(default_factory=dict)
    opt_counts: dict[str, int] = field(default_factory=dict)
    match_counts: dict[str, int] = field(default_factory=dict)
    top_rejection_reasons: dict[str, int] = field(default_factory=dict)
    booster_message: str = ""
    new_jobs_exported: int = 0
    seen_unapplied_exported: int = 0
    previously_seen_hidden: int = 0
    applied_hidden: int = 0
    skipped_hidden: int = 0
    linkedin_jobs_used: int = 0
    career_ats_jobs_used: int = 0
    apply_count: int = 0
    maybe_count: int = 0
    resume_a_count: int = 0
    resume_b_count: int = 0
    opt_high_count: int = 0
    opt_medium_count: int = 0
    opt_low_count: int = 0
    opt_reject_count: int = 0
    adaptive_search_enabled: bool = False
    adaptive_search_queries_run: int = 0
    adaptive_search_raw_jobs: int = 0
    adaptive_search_unique_jobs: int = 0
    adaptive_search_new_jobs: int = 0
    adaptive_search_apply_maybe: int = 0
    ats_quality_gate_raw_rows: int = 0
    ats_quality_gate_removed_rows: int = 0
    ats_quality_gate_retained_rows: int = 0
    ats_quality_gate_removed_by_reason: dict[str, int] = field(default_factory=dict)
    ats_quality_gate_by_source: dict[str, dict[str, Any]] = field(default_factory=dict)
    rolling_windows_evaluated: list[str] = field(default_factory=list)
    rolling_window_used: str = ""
    jobs_from_24h: int = 0
    jobs_from_48h: int = 0
    jobs_from_7d: int = 0
    average_job_age_hours: float = 0.0
    reason_if_under_limit: str = ""
    discovery_report: DiscoveryReport | None = None

    def lines(self) -> list[str]:
        lines = [
            "Final run summary:",
            f"  Search window used: {self.window_label}",
            f"  Rolling windows evaluated: {', '.join(self.rolling_windows_evaluated or [self.window_label])}",
            f"  Final jobs exported: {self.final_jobs_exported}",
            f"  Quality Good/Risky/Reject: {self.quality_good}/{self.quality_risky}/{self.quality_reject}",
            f"  New jobs: {self.new_jobs_exported}",
            f"  Seen-unapplied jobs: {self.seen_unapplied_exported}",
            f"  Jobs from 24h: {self.jobs_from_24h}",
            f"  Jobs from 48h: {self.jobs_from_48h}",
            f"  Jobs from 7d: {self.jobs_from_7d}",
            f"  Average job age: {self.average_job_age_hours:.1f} hours",
            f"  Remote count: {self.remote_count}",
            f"  Hybrid count: {self.hybrid_count}",
            f"  Onsite count: {self.onsite_count}",
            f"  Full-time count: {self.full_time_count}",
            f"  Contract count: {self.contract_count}",
        ]
        if self.adaptive_search_enabled:
            lines.append(
                "  Adaptive search: "
                f"{self.adaptive_search_queries_run} queries, "
                f"{self.adaptive_search_raw_jobs} raw, "
                f"{self.adaptive_search_unique_jobs} unique, "
                f"{self.adaptive_search_apply_maybe} visible Apply/Maybe"
            )
        if self.reason_if_under_limit:
            lines.append(f"  Reason if under limit: {self.reason_if_under_limit}")
        if self.booster_message:
            lines.append(f"  Note: {self.booster_message}")
        return lines


@dataclass
class RunResult:
    jobs: list[JobPosting]
    csv_path: Path
    html_path: Path
    summary: RunSummary
    stats: FilterStats
    discovery_report: DiscoveryReport
    raw_debug_path: Path
    rejected_debug_path: Path
    run_summary_path: Path
    bucket_summary_path: Path
    rejected_title_audit_path: Path
    matched_jobs_path: Path
    score_breakdown_path: Path
    all_matched_candidates_debug_path: Path
    seen_jobs_path: Path
    stale_freshness_debug_path: Path
    discovery_report_path: Path


def filter_stats_from_dict(data: dict[str, Any] | None) -> FilterStats:
    stats = FilterStats()
    if not data:
        return stats
    bucket_data = data.get("bucket_summary") if isinstance(data, dict) else None
    for key, value in data.items():
        if key == "bucket_summary" or not hasattr(stats, key):
            continue
        setattr(stats, key, value)
    if isinstance(bucket_data, dict):
        stats.bucket_summary = bucket_summary_from_dict(bucket_data)
    return stats


def bucket_summary_from_dict(data: dict[str, Any]) -> BucketSummary:
    summary = BucketSummary()
    summary.total_collected = _bucket_counts(data.get("total_collected_per_bucket"), BUCKET_ORDER)
    summary.exported = _bucket_counts(data.get("exported_per_bucket"), BUCKET_ORDER)
    summary.rejected = {
        str(key): int(value)
        for key, value in dict(data.get("rejected_per_bucket") or {}).items()
    } or summary.rejected
    summary.fill_behavior = [str(item) for item in list(data.get("fill_behavior") or [])]
    return summary


def discovery_report_from_dict(data: dict[str, Any] | None) -> DiscoveryReport:
    report = DiscoveryReport()
    if not data:
        return report
    for key in (
        "urls_discovered",
        "urls_successfully_parsed",
        "urls_rejected",
        "jobs_extracted",
        "linkedin_urls_found",
        "ats_urls_found",
        "company_career_urls_found",
        "aggregator_urls_rejected",
        "brightdata_urls_found",
        "serpapi_urls_found",
        "merged_urls",
        "deduplicated_urls",
    ):
        if key in data:
            setattr(report, key, int(data.get(key) or 0))
    report.rows = [dict(row) for row in list(data.get("rows") or []) if isinstance(row, dict)]
    report.provider_failures = {
        str(key): str(value)
        for key, value in dict(data.get("provider_failures") or {}).items()
    }
    return report


def discovery_report_as_dict(report: DiscoveryReport) -> dict[str, Any]:
    return {
        "urls_discovered": report.urls_discovered,
        "urls_successfully_parsed": report.urls_successfully_parsed,
        "urls_rejected": report.urls_rejected,
        "jobs_extracted": report.jobs_extracted,
        "linkedin_urls_found": report.linkedin_urls_found,
        "ats_urls_found": report.ats_urls_found,
        "company_career_urls_found": report.company_career_urls_found,
        "aggregator_urls_rejected": report.aggregator_urls_rejected,
        "brightdata_urls_found": report.brightdata_urls_found,
        "serpapi_urls_found": report.serpapi_urls_found,
        "merged_urls": report.merged_urls,
        "deduplicated_urls": report.deduplicated_urls,
        "rows": report.rows,
        "provider_failures": report.provider_failures or {},
    }


def _bucket_counts(value: object, buckets: list[str]) -> dict[str, int]:
    source = dict(value or {}) if isinstance(value, dict) else {}
    return {bucket: int(source.get(bucket, 0) or 0) for bucket in buckets}
