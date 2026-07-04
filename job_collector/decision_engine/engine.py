from __future__ import annotations

import json
import logging
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from ..audit import export_rejected_title_audit, title_pattern
from ..adaptive_search import adaptive_search_enabled, career_dna_ranking_adjustment
from ..buckets import BUCKET_ORDER, BUCKET_TARGET, BucketSummary, classify_job_bucket
from ..cache import SQLiteCache
from ..classification import enrich_job
from ..config import CollectorSettings
from ..export import (
    debug_paths,
    default_html_path,
    export_csv,
    export_discovery_report,
    export_html,
    export_raw_debug,
    export_rejected_debug,
    export_stale_freshness_debug,
)
from ..filters import dedupe_key, matches_recoverable_title
from ..matcher import (
    MatchResult,
    export_all_matched_candidates_debug,
    export_matched_jobs,
    export_score_breakdown,
    match_jobs,
)
from ..memory import JobMemory, export_seen_jobs
from ..models import JobPosting
from ..pipeline_models import (
    FilterStats,
    RunResult,
    RunSummary,
    discovery_report_from_dict,
    filter_stats_from_dict,
)
from ..quality_engine import assess_quality, visible_quality_counts
from ..resume import load_resume_profiles
from ..utils import now_utc


@dataclass
class DecisionEvaluation:
    run_id: int
    window_label: str
    ranked_matches: list[MatchResult]
    match_results: list[MatchResult]
    memory_split: object
    stats: FilterStats
    discovery_report: object
    rejected_rows: list[dict[str, str]]
    metadata: dict
    analyzed_jobs: list[JobPosting]
    quality_hidden_reasons: dict[int, str]


class AIDecisionEngine:
    def __init__(
        self,
        *,
        env: dict[str, str],
        cache: SQLiteCache,
        logger: logging.Logger,
        settings: CollectorSettings | None = None,
    ):
        self.env = env
        self.cache = cache
        self.logger = logger
        self.settings = settings or CollectorSettings()

    def run(
        self,
        *,
        run_id: int | None,
        limit: int,
        output: str,
        html_output: str | None = None,
        include_seen: bool = False,
        new_only: bool = False,
        rolling_windows_evaluated: list[str] | None = None,
    ) -> RunResult:
        evaluation = self.preview(
            run_id=run_id,
            limit=limit,
            include_seen=include_seen,
            new_only=new_only,
        )
        self.cache.upsert_analysis(evaluation.match_results)
        ranked_matches = evaluation.ranked_matches
        memory_split = evaluation.memory_split
        stats = evaluation.stats
        metadata = evaluation.metadata
        discovery_report = evaluation.discovery_report
        rejected_rows = evaluation.rejected_rows
        window_label = evaluation.window_label
        analyzed_jobs = evaluation.analyzed_jobs

        all_matched_candidates_debug_path = Path(output).with_name("all_matched_candidates_debug.csv")
        export_all_matched_candidates_debug(
            evaluation.match_results,
            all_matched_candidates_debug_path,
            self._match_hidden_reasons(
                evaluation.match_results,
                memory_split,
                ranked_matches,
                evaluation.quality_hidden_reasons,
            ),
        )
        memory = JobMemory(self.cache)
        memory.record_exported(ranked_matches)
        memory.touch_hidden(memory_split.seen_matches)
        self.cache.upsert_applications(ranked_matches)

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
        export_raw_debug(analyzed_jobs, raw_debug_path)
        export_rejected_debug(rejected_rows, rejected_debug_path)
        stale_freshness_debug_path = Path(output).with_name("stale_freshness_debug.csv")
        export_stale_freshness_debug(rejected_rows, stale_freshness_debug_path)
        seen_jobs_path = Path(output).with_name("seen_jobs.csv")
        export_seen_jobs(memory_split.seen_matches, seen_jobs_path)
        discovery_report_path = Path(output).with_name("discovery_report.csv")
        export_discovery_report(discovery_report.rows, discovery_report_path)
        rejected_title_audit_path = Path(output).with_name("rejected_title_audit.csv")
        export_rejected_title_audit(rejected_rows, rejected_title_audit_path)
        self.cache.record_jobs([(dedupe_key(job), job.source) for job in exported_jobs])

        summary = self._summary(exported_jobs, stats, window_label, discovery_report)
        summary.career_pages_indexed = int(metadata.get("career_pages_indexed") or self.cache.career_page_count())
        summary.career_pages_crawled = int(metadata.get("career_pages_crawled") or 0)
        summary.booster_message = self._booster_message(len(exported_jobs), limit)
        summary.discovery_urls_found = discovery_report.urls_discovered
        summary.discovery_urls_parsed = discovery_report.urls_successfully_parsed
        summary.linkedin_urls_found = discovery_report.linkedin_urls_found
        summary.ats_urls_found = discovery_report.ats_urls_found
        summary.company_career_urls_found = discovery_report.company_career_urls_found
        summary.aggregator_urls_rejected = discovery_report.aggregator_urls_rejected
        summary.brightdata_urls_found = discovery_report.brightdata_urls_found
        summary.serpapi_urls_found = discovery_report.serpapi_urls_found
        summary.merged_urls = discovery_report.merged_urls
        summary.deduplicated_urls = discovery_report.deduplicated_urls
        if len(exported_jobs) < 50:
            summary.reason_if_under_50 = (
                stats.reason_if_under_60
                or f"Only {len(exported_jobs)} Apply/Maybe jobs passed discovery, source quality, freshness, link, and role filters."
            )
        new_ids = {id(match) for match in memory_split.new_matches}
        summary.new_jobs_exported = sum(1 for match in ranked_matches if id(match) in new_ids)
        summary.seen_unapplied_exported = sum(
            1 for match in ranked_matches if id(match) not in new_ids
        )
        summary.previously_seen_hidden = memory_split.previously_seen_hidden
        summary.applied_hidden = memory_split.applied_hidden
        summary.skipped_hidden = memory_split.skipped_hidden
        self._attach_production_counts(summary, ranked_matches)
        self._attach_rolling_counts(summary, ranked_matches, limit)
        summary.rolling_windows_evaluated = rolling_windows_evaluated or [window_label]
        summary.rolling_window_used = window_label

        run_summary_path = Path(output).with_name("run_summary.json")
        bucket_summary_path = Path(output).with_name("bucket_summary.json")
        self._export_run_summary(summary, run_summary_path)
        self._export_bucket_summary(stats.bucket_summary, bucket_summary_path)
        self.logger.info("Wrote %s new job(s) to %s and %s", len(exported_jobs), csv_path, html_path)

        return RunResult(
            exported_jobs,
            csv_path,
            html_path,
            summary,
            stats,
            discovery_report,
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

    def preview(
        self,
        *,
        run_id: int | None,
        limit: int,
        include_seen: bool = False,
        new_only: bool = False,
    ) -> DecisionEvaluation:
        selected_run_id = run_id if run_id is not None else self.cache.latest_collector_run_id()
        if selected_run_id is None:
            raise RuntimeError("No completed collector run is available in SQLite.")

        collector_run = self.cache.collector_run(selected_run_id)
        metadata = dict(collector_run.get("metadata") or {})
        stats = filter_stats_from_dict(metadata.get("stats") if isinstance(metadata, dict) else {})
        discovery_report = discovery_report_from_dict(
            metadata.get("discovery_report") if isinstance(metadata, dict) else {}
        )
        rejected_rows = [
            dict(row)
            for row in list(metadata.get("rejected_rows") or [])
            if isinstance(row, dict)
        ]
        window_label = str(collector_run.get("window_label") or "unknown")
        stored_jobs = self.cache.jobs_for_run(selected_run_id)
        analyzed_jobs = [enrich_job(job) for job in stored_jobs]
        final_jobs = self._prepare_candidates(analyzed_jobs, limit, stats, rejected_rows)

        resume_profiles = load_resume_profiles(
            resume_a_path=self.env.get("RESUME_A_PATH", ""),
            resume_b_path=self.env.get("RESUME_B_PATH", ""),
        )
        match_results = match_jobs(final_jobs, resume_profiles)

        memory = JobMemory(self.cache)
        memory_split = memory.split(match_results, new_only=new_only and not include_seen)
        ranked_matches = self._quality_gate_matches(
            memory_split.new_matches,
            [match for match, _reason in memory_split.seen_unapplied_matches],
            limit,
            stats,
            adaptive_overlay_enabled=adaptive_search_enabled(self.env),
        )
        return DecisionEvaluation(
            run_id=selected_run_id,
            window_label=window_label,
            ranked_matches=ranked_matches,
            match_results=match_results,
            memory_split=memory_split,
            stats=stats,
            discovery_report=discovery_report,
            rejected_rows=rejected_rows,
            metadata=metadata,
            analyzed_jobs=analyzed_jobs,
            quality_hidden_reasons=dict(stats.quality_hidden_reasons),
        )

    def _prepare_candidates(
        self,
        jobs: list[JobPosting],
        limit: int,
        stats: FilterStats,
        rejected_rows: list[dict[str, str]],
    ) -> list[JobPosting]:
        eligible: list[JobPosting] = []
        for job in jobs:
            if not self.settings.include_staffing and job.employer_category in {"Staffing-W2", "Consulting"}:
                stats.record_rejection("excluded keywords")
                rejected_rows.append(self._rejected_row(job, "staffing disabled"))
                continue
            eligible.append(job)

        candidates = sorted(eligible, key=self._candidate_sort_key, reverse=True)
        candidates = self._apply_top_tier_cap(candidates, limit)
        candidates = self._balanced_candidates(candidates, limit, stats.bucket_summary)
        selected = candidates[:limit]
        self._record_exported_buckets(selected, stats.bucket_summary)
        self._record_recovered_jobs(selected, stats)
        return selected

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
        new_matches: list,
        seen_unapplied_matches: list,
        limit: int,
        stats: FilterStats,
        adaptive_overlay_enabled: bool = False,
    ) -> list:
        combined = [*new_matches, *seen_unapplied_matches]
        quality_result = assess_quality(combined)
        assessments = quality_result.assessments
        ranked = AIDecisionEngine._rank_with_memory_penalty(
            new_matches,
            seen_unapplied_matches,
            assessments,
            adaptive_overlay_enabled=adaptive_overlay_enabled,
        )
        eligible = [match for match in ranked if match.decision != "Skip"]
        hard_hidden = [
            match
            for match in eligible
            if assessments.get(id(match)) and assessments[id(match)].hard_hide
        ]
        stats.removed_by_quality_engine = len(hard_hidden)
        stats.demoted_by_quality_engine = sum(
            1
            for match in eligible
            if assessments.get(id(match))
            and not assessments[id(match)].hard_hide
            and assessments[id(match)].demotion_penalty
        )
        stats.quality_removed_categories = dict(
            Counter(
                category
                for match in hard_hidden
                for category in assessments[id(match)].categories
            ).most_common(10)
        )
        stats.quality_hidden_reasons = {
            id(match): assessments[id(match)].reason
            for match in hard_hidden
        }
        eligible = [match for match in eligible if id(match) not in stats.quality_hidden_reasons]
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
        visible_counts = visible_quality_counts(selected, assessments)
        stats.quality_good = visible_counts.get("Good", 0)
        stats.quality_risky = visible_counts.get("Risky", 0)
        stats.quality_reject = visible_counts.get("Reject", 0)
        stats.adaptive_search_apply_maybe = sum(
            1
            for match in selected
            if "brightdata:linkedinjobs:adaptive" in match.job.source.lower()
            and match.decision in {"Apply", "Maybe"}
        )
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
    def _rank_with_memory_penalty(
        new_matches: list[MatchResult],
        seen_unapplied_matches: list[MatchResult],
        quality_assessments: dict[int, object] | None = None,
        adaptive_overlay_enabled: bool = False,
    ) -> list[MatchResult]:
        decision_rank = {"Apply": 0, "Maybe": 1, "Skip": 2}
        seen_ids = {id(match) for match in seen_unapplied_matches}
        quality_assessments = quality_assessments or {}
        combined = [*new_matches, *seen_unapplied_matches]
        return sorted(
            combined,
            key=lambda match: (
                decision_rank.get(match.decision, 3),
                -(
                    match.match_score
                    - (4 if id(match) in seen_ids else 0)
                    - getattr(quality_assessments.get(id(match)), "demotion_penalty", 0)
                    + (
                        career_dna_ranking_adjustment(match, quality_assessments.get(id(match)))
                        if adaptive_overlay_enabled
                        else 0
                    )
                ),
                match.job.company.lower(),
            ),
        )

    @staticmethod
    def _match_hidden_reasons(
        match_results: list,
        memory_split,
        ranked_matches: list,
        quality_hidden_reasons: dict[int, str] | None = None,
    ) -> dict[int, str]:
        selected_ids = {id(match) for match in ranked_matches}
        quality_hidden_reasons = quality_hidden_reasons or {}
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
            elif match_id in quality_hidden_reasons:
                reasons[match_id] = quality_hidden_reasons[match_id]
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
    def _summary(
        jobs: list[JobPosting],
        stats: FilterStats,
        window_label: str,
        discovery_report=None,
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
            removed_by_quality_engine=stats.removed_by_quality_engine,
            demoted_by_quality_engine=stats.demoted_by_quality_engine,
            quality_good=stats.quality_good,
            quality_risky=stats.quality_risky,
            quality_reject=stats.quality_reject,
            quality_removed_categories=stats.quality_removed_categories,
            reason_if_under_60=stats.reason_if_under_60,
            provider_counts=dict(Counter(job.ats_provider for job in jobs)),
            category_counts=dict(Counter(job.employer_category for job in jobs)),
            opt_counts=dict(Counter(job.opt_practicality for job in jobs)),
            match_counts=dict(Counter(job.match_quality for job in jobs)),
            source_quality_counts=dict(Counter(job.source_quality for job in jobs)),
            top_rejection_reasons=dict(Counter(stats.rejection_reason_counts).most_common(10)),
            adaptive_search_enabled=stats.adaptive_search_enabled,
            adaptive_search_queries_run=stats.adaptive_search_queries_run,
            adaptive_search_raw_jobs=stats.adaptive_search_raw_jobs,
            adaptive_search_unique_jobs=stats.adaptive_search_unique_jobs,
            adaptive_search_new_jobs=stats.adaptive_search_new_jobs,
            adaptive_search_apply_maybe=stats.adaptive_search_apply_maybe,
            ats_quality_gate_raw_rows=stats.ats_quality_gate_raw_rows,
            ats_quality_gate_removed_rows=stats.ats_quality_gate_removed_rows,
            ats_quality_gate_retained_rows=stats.ats_quality_gate_retained_rows,
            ats_quality_gate_removed_by_reason=stats.ats_quality_gate_removed_by_reason,
            ats_quality_gate_by_source=stats.ats_quality_gate_by_source,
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
        summary.adaptive_search_apply_maybe = sum(
            1
            for match in ranked_matches
            if "brightdata:linkedinjobs:adaptive" in match.job.source.lower()
            and match.decision in {"Apply", "Maybe"}
        )
        if summary.ats_quality_gate_by_source:
            for entry in summary.ats_quality_gate_by_source.values():
                if isinstance(entry, dict):
                    entry["visible_jobs_retained"] = 0
            for match in ranked_matches:
                if "linkedin" in match.job.source.lower() or "linkedin.com" in match.job.apply_link.lower():
                    continue
                src = match.job.source.split(":", 1)[0] if ":" in match.job.source else (match.job.source or "Unknown")
                entry = summary.ats_quality_gate_by_source.get(src)
                if isinstance(entry, dict):
                    entry["visible_jobs_retained"] = int(entry.get("visible_jobs_retained") or 0) + 1

    @staticmethod
    def _attach_rolling_counts(summary: RunSummary, ranked_matches: list, limit: int) -> None:
        now = now_utc()
        ages: list[float] = []
        for match in ranked_matches:
            posted_at = match.job.posted_at
            if posted_at is None:
                continue
            age_hours = max(0.0, (now - posted_at).total_seconds() / 3600)
            ages.append(age_hours)
            if age_hours <= 24:
                summary.jobs_from_24h += 1
            elif age_hours <= 48:
                summary.jobs_from_48h += 1
            elif age_hours <= 24 * 7:
                summary.jobs_from_7d += 1
        if ages:
            summary.average_job_age_hours = round(sum(ages) / len(ages), 1)
        if len(ranked_matches) < limit:
            summary.reason_if_under_limit = (
                summary.reason_if_under_60
                or f"Only {len(ranked_matches)} Apply/Maybe jobs were available within the rolling window."
            )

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
            "removed_by_quality_engine": summary.removed_by_quality_engine,
            "demoted_by_quality_engine": summary.demoted_by_quality_engine,
            "quality_good": summary.quality_good,
            "quality_risky": summary.quality_risky,
            "quality_reject": summary.quality_reject,
            "quality_removed_categories": summary.quality_removed_categories,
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
            "jobs_from_24h": summary.jobs_from_24h,
            "jobs_from_48h": summary.jobs_from_48h,
            "jobs_from_7d": summary.jobs_from_7d,
            "average_job_age_hours": summary.average_job_age_hours,
            "rolling_windows_evaluated": summary.rolling_windows_evaluated,
            "rolling_window_used": summary.rolling_window_used,
            "reason_if_under_limit": summary.reason_if_under_limit,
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
            "adaptive_search_enabled": summary.adaptive_search_enabled,
            "adaptive_search_queries_run": summary.adaptive_search_queries_run,
            "adaptive_search_raw_jobs": summary.adaptive_search_raw_jobs,
            "adaptive_search_unique_jobs": summary.adaptive_search_unique_jobs,
            "adaptive_search_new_jobs": summary.adaptive_search_new_jobs,
            "adaptive_search_apply_maybe": summary.adaptive_search_apply_maybe,
            "ats_quality_gate_raw_rows": summary.ats_quality_gate_raw_rows,
            "ats_quality_gate_removed_rows": summary.ats_quality_gate_removed_rows,
            "ats_quality_gate_retained_rows": summary.ats_quality_gate_retained_rows,
            "ats_quality_gate_removed_by_reason": summary.ats_quality_gate_removed_by_reason,
            "ats_quality_gate_by_source": summary.ats_quality_gate_by_source,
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
