from __future__ import annotations

import logging
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from collections import Counter
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Iterable

from .audit import export_rejected_title_audit, title_pattern
from .buckets import BUCKET_ORDER, BUCKET_TARGET, UNCLASSIFIED, BucketSummary, classify_job_bucket
from .cache import SQLiteCache
from .career_index import refresh_career_index
from .classification import enrich_job
from .config import DEFAULT_USER_AGENT, CollectorSettings, env_int
from .discovery import DiscoveryEngine, DiscoveryReport
from .export import (
    debug_paths,
    default_html_path,
    export_csv,
    export_discovery_report,
    export_html,
    export_raw_debug,
    export_rejected_debug,
    export_stale_freshness_debug,
)
from .filters import dedupe_key, evaluate_job, matches_recoverable_title
from .fuzzy_dedupe import is_fuzzy_duplicate
from .http import HttpClient
from .matcher import (
    export_all_matched_candidates_debug,
    export_matched_jobs,
    export_score_breakdown,
    match_jobs,
    sort_matches_for_html,
)
from .memory import JobMemory, export_seen_jobs
from .models import JobPosting
from .resume import load_resume_profiles
from .sources import SourceAdapter, SourceContext, discover_source_adapters
from .utils import now_utc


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
    reason_if_under_60: str = ""
    career_pages_indexed: int = 0
    career_pages_crawled: int = 0
    provider_counts: dict[str, int] | None = None
    category_counts: dict[str, int] | None = None
    opt_counts: dict[str, int] | None = None
    match_counts: dict[str, int] | None = None
    rejection_reason_counts: dict[str, int] = field(default_factory=dict)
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
    discovery_report: DiscoveryReport | None = None

    def lines(self) -> list[str]:
        lines = [
            "Final run summary:",
            f"  Search window used: {self.window_label}",
            f"  Final jobs exported: {self.final_jobs_exported}",
            f"  Remote count: {self.remote_count}",
            f"  Hybrid count: {self.hybrid_count}",
            f"  Onsite count: {self.onsite_count}",
            f"  Full-time count: {self.full_time_count}",
            f"  Contract count: {self.contract_count}",
        ]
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


def build_adapters(
    context: SourceContext,
    names: Iterable[str] | None = None,
    source_toggles: dict[str, bool] | None = None,
) -> list[SourceAdapter]:
    adapters = discover_source_adapters()
    source_toggles = source_toggles or {}
    selected_names = []
    if names:
        for raw_name in names:
            selected_names.append(raw_name.strip().lower())
    else:
        selected_names = list(adapters)

    selected = []
    for name in selected_names:
        if not name:
            continue
        if name not in adapters:
            context.logger.warning("Unknown source '%s'; available sources: %s", name, ", ".join(adapters))
            continue
        if not _source_enabled(name, source_toggles):
            context.logger.info("Skipping disabled source: %s", name)
            continue
        selected.append(adapters[name](context))
    return selected


FREE_ATS_SOURCES = {
    "greenhouse",
    "lever",
    "ashby",
    "workday",
    "smartrecruiters",
    "bamboohr",
    "breezyhr",
    "workable",
    "recruitee",
    "jazzhr",
    "jobvite",
    "icims",
    "company_pages",
    "staffing_pages",
}

PAID_OR_OPTIONAL_SOURCES = {
    "adzuna",
    "apify",
    "brightdata_linkedin_jobs",
    "serpapi",
    "job_posting_feed",
    "rapidapi",
}


def _source_enabled(name: str, toggles: dict[str, bool]) -> bool:
    if name in FREE_ATS_SOURCES and toggles.get("free_ats", True) is False:
        return False
    if name in PAID_OR_OPTIONAL_SOURCES and name not in toggles:
        return False
    if toggles and name not in toggles and name not in FREE_ATS_SOURCES:
        return False
    return toggles.get(name, True)


class JobCollector:
    def __init__(
        self,
        env: dict[str, str],
        cache_path: str,
        logger: logging.Logger,
        settings: CollectorSettings | None = None,
    ):
        self.env = env
        self.settings = settings or CollectorSettings()
        self.cache = SQLiteCache(cache_path)
        self.logger = logger
        self.http = HttpClient(
            cache=self.cache,
            logger=logger,
            user_agent=env.get("JOB_COLLECTOR_USER_AGENT", DEFAULT_USER_AGENT),
            cache_ttl_seconds=env_int(env, "CACHE_TTL_SECONDS", 900),
        )
        self.context = SourceContext(
            http=self.http,
            cache=self.cache,
            logger=logger,
            env=env,
            max_workers=env_int(env, "MAX_WORKERS", 8),
            target_keywords=self.settings.target_keywords,
            excluded_keywords=self.settings.excluded_keywords,
        )
        self.verify_links = env_int(env, "VERIFY_LINKS", 1) == 1
        self.discovery_engine = DiscoveryEngine(
            http=self.http,
            logger=logger,
            env=env,
            settings=self.settings.discovery,
            target_keywords=self.settings.target_keywords,
            max_workers=env_int(env, "MAX_WORKERS", 8),
        )

    def run(
        self,
        *,
        windows: list[tuple[str, timedelta]],
        limit: int,
        output: str,
        html_output: str | None = None,
        sources: Iterable[str] | None = None,
        include_seen: bool = False,
        new_only: bool = False,
        refresh_index: bool = False,
        max_career_pages: int | None = None,
    ) -> RunResult:
        if refresh_index or self.cache.career_page_count() == 0:
            refresh_career_index(self.cache, max_pages=max_career_pages)
        history_keys: set[str] = set()
        final_jobs: list[JobPosting] = []
        final_stats = FilterStats()
        final_discovery_report = DiscoveryReport()
        final_raw_jobs: list[JobPosting] = []
        final_rejected_rows: list[dict[str, str]] = []
        final_label = windows[-1][0] if windows else "unknown"

        for index, (label, window) in enumerate(windows):
            since = now_utc() - window
            raw_jobs, discovery_report = self._collect_raw(since=since, limit=limit, sources=sources)
            filtered_jobs, stats, rejected_rows = self._filter_dedupe_sort(raw_jobs, since, limit, history_keys)
            final_jobs = filtered_jobs
            final_stats = stats
            final_discovery_report = discovery_report
            final_raw_jobs = raw_jobs
            final_rejected_rows = rejected_rows
            final_label = label
            if len(filtered_jobs) >= limit or index == len(windows) - 1:
                break
            self.logger.info("Only found %s/%s job(s); expanding search window", len(filtered_jobs), limit)

        resume_profiles = load_resume_profiles(
            resume_a_path=self.env.get("RESUME_A_PATH", ""),
            resume_b_path=self.env.get("RESUME_B_PATH", ""),
        )
        match_results = match_jobs(final_jobs, resume_profiles)
        memory = JobMemory(self.cache)
        memory_split = memory.split(match_results, new_only=new_only and not include_seen)
        new_ranked = sort_matches_for_html(memory_split.new_matches)
        seen_unapplied_ranked = sort_matches_for_html([match for match, _reason in memory_split.seen_unapplied_matches])
        ranked_matches = self._quality_gate_matches(new_ranked, seen_unapplied_ranked, limit, final_stats)
        all_matched_candidates_debug_path = Path(output).with_name("all_matched_candidates_debug.csv")
        export_all_matched_candidates_debug(
            match_results,
            all_matched_candidates_debug_path,
            self._match_hidden_reasons(match_results, memory_split, ranked_matches),
        )
        memory.record_exported(ranked_matches)
        memory.touch_hidden(memory_split.seen_matches)
        matched_jobs_path = Path(output).with_name("matched_jobs.csv")
        export_matched_jobs(ranked_matches, matched_jobs_path)
        score_breakdown_path = Path(output).with_name("score_breakdown.csv")
        export_score_breakdown(ranked_matches, score_breakdown_path)
        exported_jobs = [match.job for match in ranked_matches]
        csv_path = export_csv(exported_jobs, output)
        html_path = export_html(
            exported_jobs,
            html_output or default_html_path(output),
            matched_rows=[match.csv_row() for match in ranked_matches],
        )
        raw_debug_path, rejected_debug_path = debug_paths(output)
        export_raw_debug([enrich_job(job) for job in final_raw_jobs], raw_debug_path)
        export_rejected_debug(final_rejected_rows, rejected_debug_path)
        stale_freshness_debug_path = Path(output).with_name("stale_freshness_debug.csv")
        export_stale_freshness_debug(final_rejected_rows, stale_freshness_debug_path)
        seen_jobs_path = Path(output).with_name("seen_jobs.csv")
        export_seen_jobs(memory_split.seen_matches, seen_jobs_path)
        discovery_report_path = Path(output).with_name("discovery_report.csv")
        export_discovery_report(final_discovery_report.rows, discovery_report_path)
        rejected_title_audit_path = Path(output).with_name("rejected_title_audit.csv")
        export_rejected_title_audit(final_rejected_rows, rejected_title_audit_path)
        self.cache.record_jobs([(dedupe_key(job), job.source) for job in exported_jobs])
        summary = self._summary(exported_jobs, final_stats, final_label, final_discovery_report)
        summary.career_pages_indexed = self.cache.career_page_count()
        summary.career_pages_crawled = self._career_pages_crawled(final_raw_jobs)
        summary.booster_message = self._booster_message(len(exported_jobs), limit)
        summary.discovery_urls_found = final_discovery_report.urls_discovered
        summary.discovery_urls_parsed = final_discovery_report.urls_successfully_parsed
        summary.linkedin_urls_found = final_discovery_report.linkedin_urls_found
        summary.ats_urls_found = final_discovery_report.ats_urls_found
        summary.company_career_urls_found = final_discovery_report.company_career_urls_found
        summary.aggregator_urls_rejected = final_discovery_report.aggregator_urls_rejected
        summary.brightdata_urls_found = final_discovery_report.brightdata_urls_found
        summary.serpapi_urls_found = final_discovery_report.serpapi_urls_found
        summary.merged_urls = final_discovery_report.merged_urls
        summary.deduplicated_urls = final_discovery_report.deduplicated_urls
        if len(exported_jobs) < 50:
            summary.reason_if_under_50 = (
                final_stats.reason_if_under_60
                or f"Only {len(exported_jobs)} Apply/Maybe jobs passed discovery, source quality, freshness, link, and role filters."
            )
        exported_ids = {id(match) for match in ranked_matches}
        new_ids = {id(match) for match in new_ranked}
        summary.new_jobs_exported = sum(1 for match in ranked_matches if id(match) in new_ids)
        summary.seen_unapplied_exported = sum(1 for match in ranked_matches if id(match) in exported_ids and id(match) not in new_ids)
        summary.previously_seen_hidden = memory_split.previously_seen_hidden
        summary.applied_hidden = memory_split.applied_hidden
        summary.skipped_hidden = memory_split.skipped_hidden
        self._attach_production_counts(summary, ranked_matches)
        run_summary_path = Path(output).with_name("run_summary.json")
        bucket_summary_path = Path(output).with_name("bucket_summary.json")
        self._export_run_summary(summary, run_summary_path)
        self._export_bucket_summary(final_stats.bucket_summary, bucket_summary_path)
        self.logger.info("Wrote %s new job(s) to %s and %s", len(exported_jobs), csv_path, html_path)
        return RunResult(
            exported_jobs,
            csv_path,
            html_path,
            summary,
            final_stats,
            final_discovery_report,
            raw_debug_path,
            rejected_debug_path,
            run_summary_path,
            bucket_summary_path,
            rejected_title_audit_path,
            matched_jobs_path,
            score_breakdown_path,
            all_matched_candidates_debug_path,
            seen_jobs_path,
            stale_freshness_debug_path,
            discovery_report_path,
        )

    def collect(
        self,
        *,
        window: timedelta,
        limit: int,
        output: str,
        sources: Iterable[str] | None = None,
    ) -> list[JobPosting]:
        result = self.run(
            windows=[(f"{int(window.total_seconds() // 3600)} hour(s)", window)],
            limit=limit,
            output=output,
            sources=sources,
        )
        return result.jobs

    def _collect_raw(
        self,
        *,
        since,
        limit: int,
        sources: Iterable[str] | None = None,
    ) -> tuple[list[JobPosting], DiscoveryReport]:
        adapters = build_adapters(self.context, sources, self.settings.source_toggles)
        all_jobs: list[JobPosting] = []
        discovery_report = DiscoveryReport()

        self.logger.info("Searching %s source(s) since %s", len(adapters), since.date().isoformat())
        with ThreadPoolExecutor(max_workers=min(len(adapters), 6) or 1) as executor:
            futures = {executor.submit(adapter.collect, since, limit): adapter.name for adapter in adapters}
            for future in as_completed(futures):
                source_name = futures[future]
                try:
                    source_jobs = future.result()
                    self.logger.info("%s returned %s raw posting(s)", source_name, len(source_jobs))
                    all_jobs.extend(source_jobs)
                except Exception as exc:
                    self.logger.warning("%s failed: %s", source_name, exc)

        try:
            discovered_jobs, discovery_report = self.discovery_engine.collect(since, limit)
            self.logger.info("discovery returned %s raw posting(s)", len(discovered_jobs))
            all_jobs.extend(discovered_jobs)
        except Exception as exc:
            discovery_report.provider_failures["discovery"] = str(exc)
            self.logger.warning("discovery failed: %s", exc)

        return all_jobs, discovery_report

    def _filter_dedupe_sort(
        self,
        jobs: Iterable[JobPosting],
        since,
        limit: int,
        history_keys: set[str],
    ) -> tuple[list[JobPosting], FilterStats, list[dict[str, str]]]:
        raw_jobs = list(jobs)
        stats = FilterStats(total_found=len(raw_jobs))
        deduped: dict[str, JobPosting] = {}
        deduped_values: list[JobPosting] = []
        rejected_rows: list[dict[str, str]] = []
        for job in raw_jobs:
            eligible, reason = evaluate_job(
                job,
                since,
                self.settings.excluded_keywords,
                self.settings.target_keywords,
                include_contract=self.settings.include_contract,
                include_unknown_employment_type=self.settings.include_unknown_employment_type,
                include_unknown_posted_date=self.settings.include_unknown_posted_date,
                exclude_senior_roles=self.settings.exclude_senior_roles,
                exclude_c2c_only=self.settings.exclude_c2c_only,
            )
            if not eligible:
                stats.bucket_summary.rejected[self._bucket_for_debug(job)] += 1
                stats.record_rejection(reason)
                rejected_rows.append(self._rejected_row(job, reason))
                continue
            enriched = enrich_job(job)
            if not self.settings.include_staffing and enriched.employer_category in {"Staffing-W2", "Consulting"}:
                stats.record_rejection("excluded keywords")
                rejected_rows.append(self._rejected_row(enriched, "staffing disabled"))
                continue

            key = dedupe_key(enriched)
            if key in history_keys:
                stats.bucket_summary.rejected[self._bucket_for_debug(enriched)] += 1
                stats.duplicates_removed += 1
                stats.history_duplicates_removed += 1
                stats.removed_by_duplicate_history += 1
                stats.record_drop_reason("duplicate/history")
                rejected_rows.append(self._rejected_row(enriched, "duplicate/history"))
                continue
            if key in deduped:
                stats.bucket_summary.rejected[self._bucket_for_debug(enriched)] += 1
                stats.duplicates_removed += 1
                stats.removed_by_duplicate_history += 1
                stats.record_drop_reason("duplicate")
                rejected_rows.append(self._rejected_row(enriched, "duplicate"))
                continue
            if is_fuzzy_duplicate(enriched, deduped_values):
                stats.bucket_summary.rejected[self._bucket_for_debug(enriched)] += 1
                stats.duplicates_removed += 1
                stats.fuzzy_duplicates_removed += 1
                stats.record_drop_reason("fuzzy duplicate")
                rejected_rows.append(self._rejected_row(enriched, "fuzzy duplicate"))
                continue
            deduped[key] = enriched
            deduped_values.append(enriched)

        for candidate in deduped.values():
            bucket = classify_job_bucket(candidate)
            if bucket in BUCKET_ORDER:
                stats.bucket_summary.total_collected[bucket] += 1

        candidates = sorted(
            deduped.values(),
            key=self._candidate_sort_key,
            reverse=True,
        )
        candidates = self._apply_top_tier_cap(candidates, limit)
        candidates = self._balanced_candidates(candidates, limit, stats.bucket_summary)
        if self.verify_links:
            selected = self._select_reachable(candidates, limit, stats, rejected_rows)
            self._record_exported_buckets(selected, stats.bucket_summary)
            self._record_recovered_jobs(selected, stats)
            return selected, stats, rejected_rows

        selected = candidates[:limit]
        self._record_exported_buckets(selected, stats.bucket_summary)
        self._record_recovered_jobs(selected, stats)
        return selected, stats, rejected_rows

    def _balanced_candidates(
        self,
        candidates: list[JobPosting],
        limit: int,
        bucket_summary: BucketSummary,
    ) -> list[JobPosting]:
        by_bucket: dict[str, list[JobPosting]] = {bucket: [] for bucket in BUCKET_ORDER}
        overflow: list[JobPosting] = []
        selected: list[JobPosting] = []
        selected_keys: set[str] = set()

        for job in candidates:
            bucket = classify_job_bucket(job)
            if bucket in by_bucket:
                by_bucket[bucket].append(job)

        per_bucket_target = min(BUCKET_TARGET, max(limit // len(BUCKET_ORDER), 1))
        for bucket in BUCKET_ORDER:
            bucket_jobs = by_bucket[bucket]
            take = min(per_bucket_target, len(bucket_jobs), limit - len(selected))
            selected.extend(bucket_jobs[:take])
            selected_keys.update(dedupe_key(job) for job in bucket_jobs[:take])
            overflow.extend(bucket_jobs[take:])
            bucket_summary.fill_behavior.append(
                f"{bucket}: selected {take} of target {per_bucket_target}; available {len(bucket_jobs)}"
            )
            if len(selected) >= limit:
                return selected

        for job in overflow:
            if len(selected) >= limit:
                break
            key = dedupe_key(job)
            if key in selected_keys:
                continue
            selected.append(job)
            selected_keys.add(key)
        if overflow and len(selected) > sum(min(per_bucket_target, len(by_bucket[bucket])) for bucket in BUCKET_ORDER):
            bucket_summary.fill_behavior.append("Filled remaining slots from buckets with extra eligible jobs.")
        return selected

    @staticmethod
    def _record_exported_buckets(jobs: list[JobPosting], bucket_summary: BucketSummary) -> None:
        bucket_summary.exported = {bucket: 0 for bucket in BUCKET_ORDER}
        for job in jobs:
            bucket = classify_job_bucket(job)
            if bucket in bucket_summary.exported:
                bucket_summary.exported[bucket] += 1

    @staticmethod
    def _record_recovered_jobs(jobs: list[JobPosting], stats: FilterStats) -> None:
        counter = Counter(title_pattern(job.title) for job in jobs if matches_recoverable_title(job.title))
        stats.recovered_jobs_count = sum(counter.values())
        stats.recovered_title_patterns = dict(counter.most_common(20))

    @staticmethod
    def _quality_gate_matches(
        new_ranked: list,
        seen_unapplied_ranked: list,
        limit: int,
        stats: FilterStats,
    ) -> list:
        eligible = [match for match in new_ranked if match.decision != "Skip"]
        eligible.extend(match for match in seen_unapplied_ranked if match.decision != "Skip")
        quality_floor = min(35, limit)
        non_low = [match for match in eligible if match.job.source_quality != "Low"]
        low = [match for match in eligible if match.job.source_quality == "Low"]

        if len(non_low) >= quality_floor:
            selected = non_low[:limit]
            selected_ids = {id(match) for match in selected}
            stats.aggregator_excluded_count = sum(1 for match in low if id(match) not in selected_ids)
            stats.low_quality_filler_count = 0
        else:
            filler = low[: max(limit - len(non_low), 0)]
            selected = (non_low + filler)[:limit]
            stats.low_quality_filler_count = len(filler)
            stats.aggregator_excluded_count = max(len(low) - len(filler), 0)

        stats.high_quality_sources_count = sum(1 for match in selected if match.job.source_quality != "Low")
        stats.final_visible_jobs_count = len(selected)
        if len(selected) < limit:
            if len(non_low) < quality_floor and stats.low_quality_filler_count:
                stats.reason_if_under_60 = (
                    f"Only {len(selected)} Apply/Maybe jobs were available after freshness, title, source quality, "
                    "and link checks; Low-quality sources were used only as limited filler."
                )
            elif len(non_low) < quality_floor:
                stats.reason_if_under_60 = (
                    f"Only {len(non_low)} non-Low source Apply/Maybe jobs passed strict source quality filters."
                )
            else:
                stats.reason_if_under_60 = (
                    f"Only {len(selected)} Apply/Maybe jobs were available after quality filtering."
                )
        return selected

    @staticmethod
    def _match_hidden_reasons(match_results: list, memory_split, ranked_matches: list) -> dict[int, str]:
        selected_ids = {id(match) for match in ranked_matches}
        terminal_hidden: dict[int, str] = {
            id(match): f"memory hidden: {status} ({hidden_reason})"
            for match, status, hidden_reason in memory_split.seen_matches
        }
        seen_unapplied_ids = {id(match) for match, _seen_reason in memory_split.seen_unapplied_matches}
        reasons: dict[int, str] = {}
        for match in match_results:
            match_id = id(match)
            if match_id in selected_ids:
                reasons[match_id] = "visible in jobs.csv"
            elif match_id in terminal_hidden:
                reasons[match_id] = terminal_hidden[match_id]
            elif match.decision == "Skip":
                reasons[match_id] = "decision=Skip"
            elif match_id in seen_unapplied_ids:
                if match.job.source_quality == "Low":
                    reasons[match_id] = "seen_unapplied; not selected by quality gate/limit; low source quality"
                else:
                    reasons[match_id] = "seen_unapplied; ranked below selected jobs"
            elif match.job.source_quality == "Low":
                reasons[match_id] = "not selected by quality gate/limit; low source quality"
            else:
                reasons[match_id] = "ranked below selected jobs"
        return reasons

    @staticmethod
    def _bucket_for_debug(job: JobPosting) -> str:
        bucket = classify_job_bucket(job)
        return bucket if bucket in BUCKET_ORDER else UNCLASSIFIED

    def _select_reachable(
        self,
        candidates: list[JobPosting],
        limit: int,
        stats: FilterStats,
        rejected_rows: list[dict[str, str]],
    ) -> list[JobPosting]:
        selected: list[JobPosting] = []
        max_workers = max(4, min(self.context.max_workers * 2, 24))
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            iterator = iter(candidates)
            future_to_job = {}

            def submit_next() -> bool:
                if len(selected) >= limit:
                    return False
                try:
                    job = next(iterator)
                except StopIteration:
                    return False
                if self._trusted_linkedin_dataset_link(job):
                    selected.append(job)
                    return True
                future_to_job[executor.submit(self.http.inspect_link, job.apply_link)] = job
                return True

            for _ in range(min(max_workers, len(candidates))):
                submit_next()

            while future_to_job and len(selected) < limit:
                for future in as_completed(list(future_to_job)):
                    job = future_to_job.pop(future)
                    try:
                        inspection = future.result()
                    except Exception:
                        inspection = None

                    if inspection and inspection.reachable:
                        selected.append(job)
                        if len(selected) >= limit:
                            break
                    else:
                        reason = inspection.rejection_reason if inspection else "link verification"
                        if reason == "link verification":
                            stats.link_failures_removed += 1
                            stats.record_drop_reason("link verification")
                        else:
                            stats.record_rejection(reason)
                        rejected_rows.append(self._rejected_row(job, reason))
                        self.logger.debug("Dropping apply link after verification (%s): %s", reason, job.apply_link)

                    submit_next()
                    break

            for future in future_to_job:
                future.cancel()
        return selected

    @staticmethod
    def _trusted_linkedin_dataset_link(job: JobPosting) -> bool:
        return (
            "brightdata:linkedinjobs" in job.source.lower()
            and "linkedin.com/jobs/view" in job.apply_link.lower()
            and job.posted_at is not None
        )

    def _candidate_sort_key(self, job: JobPosting):
        priority = {
            "Staffing-W2": 9,
            "Consulting": 8,
            "Healthcare": 7,
            "Insurance": 7,
            "Fintech": 7,
            "Education": 7,
            "Enterprise": 6,
            "Mid-size product": 5,
            "Government": 4,
            "Startup": 3,
            "Low": 2,
            "Unknown": 1,
            "Top-tier tech": 0,
        }
        opt_priority = {"High": 3, "Medium": 2, "Unknown": 1, "Low": 0}
        match_priority = {"High": 3, "Medium": 2, "Unknown": 1, "Low": 0}
        category_priority = priority.get(job.employer_category, 1) if self.settings.prefer_opt_practical_companies else 1
        practicality_priority = opt_priority.get(job.opt_practicality, 1) if self.settings.prefer_opt_practical_companies else 1
        return (
            category_priority,
            practicality_priority,
            match_priority.get(job.match_quality, 1),
            job.posted_at is not None,
            job.posted_at.timestamp() if job.posted_at else 0,
            job.company.lower(),
            job.title.lower(),
        )

    def _apply_top_tier_cap(self, candidates: list[JobPosting], limit: int) -> list[JobPosting]:
        cap_percent = max(0, min(self.settings.top_tier_company_cap_percent, 100))
        top_tier = [job for job in candidates if job.employer_category == "Top-tier tech"]
        practical = [job for job in candidates if job.employer_category != "Top-tier tech"]
        if cap_percent == 0:
            max_top_tier = 0
        elif cap_percent >= 100:
            max_top_tier = limit
        else:
            practical_count = min(len(practical), limit)
            ratio_cap = int(practical_count * cap_percent / (100 - cap_percent))
            limit_cap = int(limit * cap_percent / 100)
            max_top_tier = max(1, min(ratio_cap, limit_cap))
        return practical + top_tier[:max_top_tier]

    def _booster_message(self, exported_count: int, limit: int) -> str:
        if exported_count >= limit:
            return ""
        paid_source_enabled = any(
            self.settings.source_toggles.get(name, False)
            for name in (
                "adzuna",
                "apify",
                "brightdata_linkedin_jobs",
                "rapidapi",
                "brave_search",
                "serpapi",
                "bing_search",
                "google_cse",
            )
        )
        search_enabled = any(self.settings.discovery.providers.values())
        if paid_source_enabled or search_enabled:
            return ""
        return "Free sources could not reach target volume. Enable Brave/SerpAPI/Apify/RapidAPI booster for more coverage."

    @staticmethod
    def _rejected_row(job: JobPosting, reason: str) -> dict[str, str]:
        return {
            "Company": job.company,
            "Job Title": job.title,
            "Location": job.location,
            "Source": job.source,
            "ATS Provider": job.ats_provider,
            "Apply Link": job.apply_link,
            "Rejection Reason": reason,
            "Description Snippet": job.description_snippet or job.description[:240],
        }

    @staticmethod
    def _career_pages_crawled(jobs: Iterable[JobPosting]) -> int:
        return len({job.source for job in jobs if job.source})

    @staticmethod
    def _summary(
        jobs: list[JobPosting],
        stats: FilterStats,
        window_label: str,
        discovery_report: DiscoveryReport | None = None,
    ) -> RunSummary:
        return RunSummary(
            total_found=stats.total_found,
            duplicates_removed=stats.duplicates_removed,
            final_jobs_exported=len(jobs),
            remote_count=sum(1 for job in jobs if job.work_mode == "Remote"),
            hybrid_count=sum(1 for job in jobs if job.work_mode == "Hybrid"),
            onsite_count=sum(1 for job in jobs if job.work_mode == "Onsite"),
            full_time_count=sum(1 for job in jobs if job.employment_type == "Full-time"),
            contract_count=sum(1 for job in jobs if job.employment_type.startswith("Contract")),
            window_label=window_label,
            removed_by_freshness=stats.removed_by_freshness,
            removed_by_location=stats.removed_by_location,
            removed_by_title_role=stats.removed_by_title_role,
            removed_by_seniority=stats.removed_by_seniority,
            removed_by_excluded_keywords=stats.removed_by_excluded_keywords,
            removed_by_c2c=stats.removed_by_c2c,
            removed_by_missing_apply_link=stats.removed_by_missing_apply_link,
            removed_by_visible_staleness=stats.removed_by_visible_staleness,
            removed_by_citizenship_required=stats.removed_by_citizenship_required,
            removed_by_clearance_required=stats.removed_by_clearance_required,
            link_failures_removed=stats.link_failures_removed,
            removed_by_duplicate_history=stats.removed_by_duplicate_history,
            fuzzy_duplicates_removed=stats.fuzzy_duplicates_removed,
            recovered_jobs_count=stats.recovered_jobs_count,
            recovered_title_patterns=stats.recovered_title_patterns,
            high_quality_sources_count=stats.high_quality_sources_count,
            aggregator_excluded_count=stats.aggregator_excluded_count,
            low_quality_filler_count=stats.low_quality_filler_count,
            final_visible_jobs_count=stats.final_visible_jobs_count,
            reason_if_under_60=stats.reason_if_under_60,
            provider_counts=dict(Counter(job.ats_provider for job in jobs)),
            category_counts=dict(Counter(job.employer_category for job in jobs)),
            opt_counts=dict(Counter(job.opt_practicality for job in jobs)),
            match_counts=dict(Counter(job.match_quality for job in jobs)),
            source_quality_counts=dict(Counter(job.source_quality for job in jobs)),
            top_rejection_reasons=dict(Counter(stats.rejection_reason_counts).most_common(10)),
            discovery_report=discovery_report,
        )

    @staticmethod
    def _attach_production_counts(summary: RunSummary, ranked_matches: list) -> None:
        summary.linkedin_jobs_used = sum(
            1
            for match in ranked_matches
            if "linkedin" in match.job.source.lower() or "linkedin.com" in match.job.apply_link.lower()
        )
        summary.career_ats_jobs_used = max(len(ranked_matches) - summary.linkedin_jobs_used, 0)
        summary.apply_count = sum(1 for match in ranked_matches if match.decision == "Apply")
        summary.maybe_count = sum(1 for match in ranked_matches if match.decision == "Maybe")
        summary.resume_a_count = sum(1 for match in ranked_matches if match.selected_resume == "Resume A")
        summary.resume_b_count = sum(1 for match in ranked_matches if match.selected_resume == "Resume B")
        opt_counts = Counter(match.job.opt_practicality for match in ranked_matches)
        summary.opt_high_count = opt_counts.get("High", 0)
        summary.opt_medium_count = opt_counts.get("Medium", 0)
        summary.opt_low_count = opt_counts.get("Low", 0)
        summary.opt_reject_count = opt_counts.get("Reject", 0)

    @staticmethod
    def _export_run_summary(summary: RunSummary, output_path: Path) -> None:
        payload = {
            "career_pages_indexed": summary.career_pages_indexed,
            "career_pages_crawled": summary.career_pages_crawled,
            "raw_postings_collected": summary.total_found,
            "removed_by_freshness": summary.removed_by_freshness,
            "removed_by_us_location": summary.removed_by_location,
            "removed_by_title_role_mismatch": summary.removed_by_title_role,
            "removed_by_seniority": summary.removed_by_seniority,
            "removed_by_excluded_keywords": summary.removed_by_excluded_keywords,
            "removed_by_c2c_only": summary.removed_by_c2c,
            "removed_by_missing_apply_link": summary.removed_by_missing_apply_link,
            "removed_by_visible_staleness": summary.removed_by_visible_staleness,
            "removed_by_citizenship_required": summary.removed_by_citizenship_required,
            "removed_by_clearance_required": summary.removed_by_clearance_required,
            "removed_by_link_verification": summary.link_failures_removed,
            "removed_by_duplicate_history": summary.removed_by_duplicate_history,
            "fuzzy_duplicates_removed": summary.fuzzy_duplicates_removed,
            "recovered_jobs_count": summary.recovered_jobs_count,
            "top_recovered_title_patterns": summary.recovered_title_patterns,
            "high_quality_sources_count": summary.high_quality_sources_count,
            "aggregator_excluded_count": summary.aggregator_excluded_count,
            "low_quality_filler_count": summary.low_quality_filler_count,
            "final_visible_jobs_count": summary.final_visible_jobs_count,
            "reason_if_under_60": summary.reason_if_under_60,
            "reason_if_under_50": summary.reason_if_under_50,
            "discovery_urls_found": summary.discovery_urls_found,
            "discovery_urls_parsed": summary.discovery_urls_parsed,
            "linkedin_urls_found": summary.linkedin_urls_found,
            "ats_urls_found": summary.ats_urls_found,
            "company_career_urls_found": summary.company_career_urls_found,
            "aggregator_urls_rejected": summary.aggregator_urls_rejected,
            "brightdata_urls_found": summary.brightdata_urls_found,
            "serpapi_urls_found": summary.serpapi_urls_found,
            "merged_urls": summary.merged_urls,
            "deduplicated_urls": summary.deduplicated_urls,
            "final_jobs_exported": summary.final_jobs_exported,
            "new_jobs_exported": summary.new_jobs_exported,
            "seen_unapplied_exported": summary.seen_unapplied_exported,
            "previously_seen_hidden": summary.previously_seen_hidden,
            "applied_hidden": summary.applied_hidden,
            "skipped_hidden": summary.skipped_hidden,
            "linkedin_jobs_used": summary.linkedin_jobs_used,
            "career_ats_jobs_used": summary.career_ats_jobs_used,
            "apply_count": summary.apply_count,
            "maybe_count": summary.maybe_count,
            "resume_a_count": summary.resume_a_count,
            "resume_b_count": summary.resume_b_count,
            "opt_high_count": summary.opt_high_count,
            "opt_medium_count": summary.opt_medium_count,
            "opt_low_count": summary.opt_low_count,
            "opt_reject_count": summary.opt_reject_count,
            "jobs_by_provider": summary.provider_counts or {},
            "employer_category_breakdown": summary.category_counts or {},
            "opt_practicality_breakdown": summary.opt_counts or {},
            "match_quality_breakdown": summary.match_counts or {},
            "source_quality_breakdown": summary.source_quality_counts or {},
            "top_rejection_reasons": summary.top_rejection_reasons or {},
            "message": summary.booster_message,
            "discovery": {
                "urls_discovered": summary.discovery_report.urls_discovered if summary.discovery_report else 0,
                "urls_successfully_parsed": summary.discovery_report.urls_successfully_parsed if summary.discovery_report else 0,
                "urls_rejected": summary.discovery_report.urls_rejected if summary.discovery_report else 0,
                "jobs_extracted": summary.discovery_report.jobs_extracted if summary.discovery_report else 0,
                "linkedin_urls_found": summary.discovery_report.linkedin_urls_found if summary.discovery_report else 0,
                "ats_urls_found": summary.discovery_report.ats_urls_found if summary.discovery_report else 0,
                "company_career_urls_found": summary.discovery_report.company_career_urls_found if summary.discovery_report else 0,
                "aggregator_urls_rejected": summary.discovery_report.aggregator_urls_rejected if summary.discovery_report else 0,
                "brightdata_urls_found": summary.discovery_report.brightdata_urls_found if summary.discovery_report else 0,
                "serpapi_urls_found": summary.discovery_report.serpapi_urls_found if summary.discovery_report else 0,
                "merged_urls": summary.discovery_report.merged_urls if summary.discovery_report else 0,
                "deduplicated_urls": summary.discovery_report.deduplicated_urls if summary.discovery_report else 0,
                "provider_failures": summary.discovery_report.provider_failures if summary.discovery_report else {},
            },
        }
        output_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    @staticmethod
    def _export_bucket_summary(bucket_summary: BucketSummary, output_path: Path) -> None:
        output_path.write_text(json.dumps(bucket_summary.as_dict(), indent=2), encoding="utf-8")

    def close(self) -> None:
        self.cache.close()
