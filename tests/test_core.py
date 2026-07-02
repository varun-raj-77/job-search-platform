from __future__ import annotations

import csv
import json
import logging
import unittest
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from job_collector.classification import enrich_job, employer_category, source_quality
from job_collector.buckets import BUCKET_A, BUCKET_B, BUCKET_C, UNCLASSIFIED, classify_job_bucket
from job_collector.cache import SQLiteCache
from job_collector.decision_engine import AIDecisionEngine
from job_collector.discovery import DiscoveryReport
from job_collector.filters import (
    dedupe_key,
    evaluate_job,
    is_malformed_title,
    job_is_eligible,
    location_looks_us,
    role_matches,
    visible_page_rejection_reason,
)
from job_collector.fuzzy_dedupe import is_fuzzy_duplicate
from job_collector.matcher import match_job, select_resume
from job_collector.memory import JobMemory
from job_collector.models import CSV_COLUMNS, JobPosting
from job_collector.pipeline_models import FilterStats, discovery_report_as_dict
from job_collector.resume import ResumeProfile, extract_resume_text
from job_collector.sources import discover_source_adapters
from job_collector.sources.job_posting_feed import JobPostingFeedAdapter
from job_collector.utils import now_utc


class FilterTests(unittest.TestCase):
    def test_us_location_detection(self):
        self.assertTrue(location_looks_us("Remote, United States"))
        self.assertTrue(location_looks_us("New York, NY"))
        self.assertFalse(location_looks_us("Remote, Canada"))
        self.assertFalse(location_looks_us("EMEA"))

    def test_role_matching(self):
        self.assertTrue(role_matches("Frontend Engineer"))
        self.assertTrue(role_matches("Full Stack Developer", "React TypeScript UI-heavy product role"))
        self.assertFalse(role_matches("Full Stack Developer", "Backend infrastructure services"))
        self.assertFalse(role_matches("Software Engineer", "Backend infrastructure services"))
        self.assertTrue(role_matches("Software Engineer"))
        self.assertTrue(role_matches("Associate Software Engineer"))
        self.assertTrue(role_matches("Software Engineer", "React TypeScript web UI product role"))
        self.assertTrue(role_matches("Software Engineer II, Web", "React TypeScript web UI product role"))
        self.assertTrue(role_matches("UI Software Engineer"))
        self.assertTrue(role_matches("JavaScript Engineer"))
        self.assertTrue(role_matches("Product Engineer"))
        self.assertTrue(role_matches("Application Developer"))
        self.assertTrue(role_matches("Client Engineer"))
        self.assertFalse(role_matches("Product Engineer", "Backend infrastructure services"))
        self.assertTrue(role_matches("Early Career React UI Developer", "Mentions a manager in benefits text"))
        self.assertTrue(role_matches("Junior Full Stack UI Developer", "Python React web UI"))
        self.assertTrue(role_matches("Remote UI Developer", "React web app"))
        self.assertTrue(role_matches("Software Engineer II, Web", "Web application development"))
        self.assertFalse(role_matches("Software Engineer, Model Routing & Inference"))
        self.assertFalse(role_matches("Software Engineer, Traffic"))
        self.assertFalse(role_matches("Software Engineer, Distributed Systems"))
        self.assertFalse(role_matches("Full Stack Web Developer (WordPress, Shopify, CRM)"))
        self.assertFalse(role_matches("Software Engineer - Unity"))
        self.assertFalse(role_matches("Web Developer (Remote) (Hiring Immediately)"))
        self.assertFalse(role_matches("Software Engineer Intern"))
        self.assertFalse(role_matches("Software Engineer, Data Migration", "React TypeScript web UI product role"))

    def test_bucket_classification(self):
        base = dict(
            company="Example",
            location="Remote, United States",
            work_mode="Remote",
            employment_type="Full-time",
            posted_at=now_utc(),
            source="Test",
            apply_link="https://example.com/apply",
        )
        self.assertEqual(classify_job_bucket(JobPosting(title="Software Engineer II", description="", **base)), BUCKET_A)
        self.assertEqual(classify_job_bucket(JobPosting(title="Frontend Developer", description="", **base)), BUCKET_B)
        self.assertEqual(classify_job_bucket(JobPosting(title="React Developer", description="", **base)), BUCKET_C)
        self.assertEqual(
            classify_job_bucket(JobPosting(title="Full Stack Developer", description="React TypeScript web app", **base)),
            BUCKET_C,
        )
        self.assertEqual(
            classify_job_bucket(JobPosting(title="Full Stack Developer", description="Java backend cloud services", **base)),
            UNCLASSIFIED,
        )

    def test_malformed_title_detection(self):
        self.assertTrue(is_malformed_title('Cookie Setting ;return false;">javascript: Cookie Setting ;return false;'))
        self.assertTrue(is_malformed_title("<script>alert('x')</script>"))
        self.assertTrue(is_malformed_title("Skip to navigation"))
        self.assertFalse(is_malformed_title("Frontend Engineer"))

    def test_employer_category_uses_company_not_benefit_text(self):
        for company in ["Postman", "Asana", "LangChain", "MongoDB", "Klaviyo"]:
            job = JobPosting(
                company=company,
                title="Frontend Engineer",
                location="Remote, United States",
                work_mode="Remote",
                employment_type="Full-time",
                posted_at=now_utc(),
                source=f"Greenhouse:{company.lower()}",
                apply_link=f"https://example.com/{company}",
                description="Benefits include healthcare, medical, dental, and vision insurance.",
            )
            self.assertNotEqual(employer_category(job), "Healthcare")

    def test_source_quality_classification(self):
        base = dict(
            company="Example",
            title="Frontend Engineer",
            location="Remote, United States",
            work_mode="Remote",
            employment_type="Full-time",
            posted_at=now_utc(),
            description="React TypeScript frontend engineering",
        )
        greenhouse = JobPosting(
            source="Greenhouse:example",
            apply_link="https://job-boards.greenhouse.io/example/jobs/123",
            **base,
        )
        linkedin = JobPosting(
            source="SerpAPI:Google Jobs",
            apply_link="https://www.linkedin.com/jobs/view/123",
            **base,
        )
        monster = JobPosting(
            source="SerpAPI:Google Jobs",
            apply_link="https://www.monster.com/job-openings/frontend-engineer",
            **base,
        )
        self.assertEqual(source_quality(greenhouse), "High")
        self.assertEqual(source_quality(linkedin), "Medium-High")
        self.assertEqual(source_quality(monster), "Low")

    def test_job_eligibility_and_dedupe_key(self):
        job = JobPosting(
            company="Example",
            title="React Developer",
            location="Remote, United States",
            work_mode="Remote",
            employment_type="Full-time",
            posted_at=now_utc() - timedelta(hours=3),
            source="Test",
            apply_link="https://example.com/jobs/react-developer",
            description="React TypeScript product engineering",
        )

        self.assertTrue(job_is_eligible(job, now_utc() - timedelta(hours=48)))
        self.assertEqual(
            dedupe_key(job),
            "example|react developer|remote, united states|https://example.com/jobs/react-developer",
        )

    def test_visible_staleness_rejected(self):
        job = JobPosting(
            company="Example",
            title="React Developer",
            location="Remote, United States",
            work_mode="Remote",
            employment_type="Full-time",
            posted_at=now_utc(),
            source="Test",
            apply_link="https://example.com/jobs/react",
            description="Posted over 30 days ago",
        )
        eligible, reason = evaluate_job(job, now_utc() - timedelta(days=7))
        self.assertFalse(eligible)
        self.assertEqual(reason, "stale_visible_posting")
        self.assertEqual(visible_page_rejection_reason("This job is closed"), "stale_visible_posting")

    def test_fuzzy_dedupe_same_company_similar_title(self):
        first = JobPosting(
            company="Example Inc.",
            title="Software Engineer, Frontend",
            location="Remote, United States",
            work_mode="Remote",
            employment_type="Full-time",
            posted_at=now_utc(),
            source="A",
            apply_link="https://example.com/a",
        )
        second = JobPosting(
            company="Example",
            title="Frontend Software Engineer",
            location="New York, NY",
            work_mode="Onsite",
            employment_type="Full-time",
            posted_at=now_utc(),
            source="B",
            apply_link="https://example.com/b",
        )
        self.assertTrue(is_fuzzy_duplicate(second, [first]))

    def test_job_posting_feed_common_item_shape(self):
        data = {"data": [{"title": "React Developer", "company": "Example", "apply_url": "https://example.com/apply"}]}
        items = JobPostingFeedAdapter._items(data)
        link, direct = JobPostingFeedAdapter._apply_link(items[0])
        self.assertEqual(items[0]["title"], "React Developer")
        self.assertEqual(link, "https://example.com/apply")
        self.assertTrue(direct)


class DiscoveryTests(unittest.TestCase):
    def test_source_adapters_are_discovered(self):
        adapters = discover_source_adapters()
        expected = {
            "greenhouse",
            "lever",
            "ashby",
            "workday",
            "remotive",
            "arbeitnow",
            "themuse",
            "adzuna",
            "rapidapi",
            "job_posting_feed",
            "usajobs",
            "smartrecruiters",
            "bamboohr",
            "breezyhr",
            "workable",
            "recruitee",
            "jazzhr",
            "jobvite",
            "icims",
            "yc",
            "wellfound",
            "remoteok",
            "jobicy",
            "weworkremotely",
            "rss_feeds",
            "staffing_pages",
        }
        self.assertTrue(expected.issubset(set(adapters)))


class EngineBoundaryTests(unittest.TestCase):
    def test_job_upsert_keeps_one_row_and_seen_timestamps(self):
        with TemporaryDirectory() as tmpdir:
            cache = SQLiteCache(Path(tmpdir) / "jobs.sqlite3")
            try:
                first = self._job(source="Greenhouse:example")
                run_id = cache.start_collector_run(source_names=["greenhouse"], window_label="24 hour(s)")
                cache.upsert_collected_jobs([first], run_id=run_id)
                cache.finish_collector_run(
                    run_id,
                    status="completed",
                    raw_count=1,
                    stored_count=1,
                    rejected_count=0,
                    metadata={},
                )

                second = JobPosting(**{**first.__dict__, "source": "Ashby:example"})
                second_run_id = cache.start_collector_run(source_names=["ashby"], window_label="24 hour(s)")
                cache.upsert_collected_jobs([second], run_id=second_run_id)

                row = cache._conn.execute(
                    "SELECT COUNT(*), source, first_seen, last_seen, status FROM jobs"
                ).fetchone()
                self.assertEqual(row[0], 1)
                self.assertEqual(row[1], "Ashby:example")
                self.assertLessEqual(row[2], row[3])
                self.assertEqual(row[4], "active")
            finally:
                cache.close()

    def test_decision_engine_reads_sqlite_and_keeps_csv_columns(self):
        with TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            resume_a = tmp_path / "resume_a.txt"
            resume_b = tmp_path / "resume_b.txt"
            resume_a.write_text("React TypeScript Node.js REST GraphQL AWS Docker", encoding="utf-8")
            resume_b.write_text("React TypeScript JavaScript HTML CSS frontend UI", encoding="utf-8")
            cache = SQLiteCache(tmp_path / "jobs.sqlite3")
            try:
                stats = FilterStats(total_found=1)
                run_id = cache.start_collector_run(source_names=["greenhouse"], window_label="24 hour(s)")
                cache.upsert_collected_jobs([self._job()], run_id=run_id)
                cache.finish_collector_run(
                    run_id,
                    status="completed",
                    raw_count=1,
                    stored_count=1,
                    rejected_count=0,
                    metadata={
                        "stats": stats.as_dict(),
                        "discovery_report": discovery_report_as_dict(DiscoveryReport()),
                        "rejected_rows": [],
                    },
                )

                engine = AIDecisionEngine(
                    env={"RESUME_A_PATH": str(resume_a), "RESUME_B_PATH": str(resume_b)},
                    cache=cache,
                    logger=logging.getLogger("test"),
                )
                result = engine.run(run_id=run_id, limit=10, output=str(tmp_path / "jobs.csv"))

                with result.csv_path.open(newline="", encoding="utf-8") as handle:
                    reader = csv.DictReader(handle)
                    self.assertEqual(reader.fieldnames, CSV_COLUMNS)
                    rows = list(reader)
                self.assertEqual(len(rows), 1)
                self.assertTrue(result.html_path.exists())
                self.assertEqual(json.loads(result.run_summary_path.read_text(encoding="utf-8"))["final_jobs_exported"], 1)
            finally:
                cache.close()

    @staticmethod
    def _job(source: str = "Greenhouse:example") -> JobPosting:
        return JobPosting(
            company="Example",
            title="React Developer",
            location="Remote, United States",
            work_mode="Remote",
            employment_type="Full-time",
            posted_at=now_utc(),
            source=source,
            apply_link="https://example.com/jobs/react-developer",
            description="React TypeScript JavaScript frontend UI engineering",
        )


class ResumeMatchingTests(unittest.TestCase):
    def test_resume_text_extraction_from_provided_pdf(self):
        path = Path.home() / "OneDrive" / "Desktop" / "Varunraj_Karthikeyan_Resume.pdf"
        if not path.exists():
            self.skipTest("Provided resume PDF is not available")
        text = extract_resume_text(path)
        self.assertIn("React", text)
        self.assertIn("TypeScript", text)

    def test_resume_selection(self):
        frontend_job = self._job("React Developer", "React TypeScript UI")
        software_job = self._job("Software Engineer, Frontend", "React TypeScript APIs")
        full_stack_job = self._job("Full Stack Developer", "React Node API")
        self.assertEqual(select_resume(frontend_job), "Resume B")
        self.assertEqual(select_resume(software_job), "Resume A")
        self.assertEqual(select_resume(full_stack_job), "Resume A")

    def test_match_scoring_and_decisions(self):
        resumes = self._resumes()
        react_job = self._job("React Developer", "React TypeScript JavaScript UI")
        backend_job = self._job("Backend Engineer", "Go infrastructure services")
        react_match = match_job(react_job, resumes)
        backend_match = match_job(backend_job, resumes)
        self.assertEqual(react_match.selected_resume, "Resume B")
        self.assertGreaterEqual(react_match.match_score, 75)
        self.assertEqual(react_match.decision, "Apply")
        self.assertEqual(backend_match.decision, "Skip")
        self.assertLess(backend_match.match_score, react_match.match_score)

    def test_backend_heavy_fullstack_is_capped(self):
        resumes = self._resumes()
        job = self._job(
            "Full Stack Developer",
            (
                "5+ years building Java JVM services with Spring, Kafka, RabbitMQ, Cassandra, Redis, "
                "Linux bash, Tomcat, BigQuery, microservices and React."
            ),
        )
        job = JobPosting(**{**job.__dict__, "company": "Aditi Consulting"})
        result = match_job(job, resumes)
        self.assertLessEqual(result.match_score, 69)
        self.assertIn(result.decision, {"Maybe", "Skip"})
        self.assertIn("backend-heavy cap", result.risk_flags)

    def test_citizenship_required_skips(self):
        resumes = self._resumes()
        job = self._job("React Developer", "React TypeScript. Candidates must be a U.S. citizen.")
        result = match_job(job, resumes)
        self.assertEqual(result.decision, "Skip")
        self.assertIn("citizenship required", result.risk_flags)

    def test_five_plus_years_caps_score(self):
        resumes = self._resumes()
        job = self._job("React Developer", "React TypeScript JavaScript UI. Requires 5+ years of experience.")
        result = match_job(job, resumes)
        self.assertLessEqual(result.match_score, 74)
        self.assertIn("5+ years cap", result.risk_flags)

    def test_credit_risk_support_domain_caps_without_frontend_title(self):
        resumes = self._resumes()
        job = self._job("Full Stack Software Engineer, Credit Cards & Banking", "React TypeScript APIs")
        result = match_job(job, resumes)
        self.assertLessEqual(result.match_score, 67)
        self.assertNotEqual(result.decision, "Apply")

    def test_frontend_and_javascript_roles_are_not_over_penalized(self):
        resumes = self._resumes()
        doordash = self._job(
            "Front-End Web Developer, B2B, Marketing Technology",
            "React TypeScript JavaScript UI web pages",
        )
        langchain = self._job("JavaScript Engineer (Open Source Team)", "JavaScript TypeScript React SDK web tooling")
        self.assertIn(match_job(doordash, resumes).decision, {"Apply", "Maybe"})
        self.assertIn(match_job(langchain, resumes).decision, {"Apply", "Maybe"})

    def test_low_quality_aggregator_is_capped(self):
        resumes = self._resumes()
        job = self._job("React Developer", "React TypeScript JavaScript frontend engineering")
        job = enrich_job(JobPosting(**{**job.__dict__, "source": "SerpAPI:Google Jobs", "apply_link": "https://www.monster.com/job-openings/react"}))
        result = match_job(job, resumes)
        self.assertLessEqual(result.match_score, 70)
        self.assertEqual(job.source_quality, "Low")
        self.assertIn("aggregator-source", result.risk_flags)

    def test_generic_cms_web_role_is_capped(self):
        resumes = self._resumes()
        job = self._job("Web Developer", "Drupal WordPress PHP Google Analytics GTM marketing automation")
        result = match_job(job, resumes)
        self.assertLessEqual(result.match_score, 67)
        self.assertIn("cms/marketing web cap", result.risk_flags)

    def test_job_memory_hides_seen_and_resurfaces_improved_score(self):
        resumes = self._resumes()
        job = self._job("React Developer", "React TypeScript JavaScript UI")
        first_match = match_job(job, resumes)
        with TemporaryDirectory() as tmpdir:
            cache = SQLiteCache(Path(tmpdir) / "jobs.sqlite3")
            try:
                memory = JobMemory(cache)
                split = memory.split([first_match])
                self.assertEqual(len(split.new_matches), 1)
                memory.record_exported(split.new_matches)

                memory = JobMemory(cache)
                split = memory.split([first_match])
                self.assertEqual(len(split.new_matches), 0)
                self.assertEqual(len(split.seen_unapplied_matches), 1)
                self.assertEqual(split.seen_unapplied_count, 1)

                memory = JobMemory(cache)
                split = memory.split([first_match], new_only=True)
                self.assertEqual(len(split.new_matches), 0)
                self.assertEqual(len(split.seen_unapplied_matches), 0)
                self.assertEqual(split.previously_seen_hidden, 1)
            finally:
                cache.close()

    def test_job_memory_hides_similar_company_title_repeat(self):
        resumes = self._resumes()
        first = match_job(self._job("Software Engineer Frontend", "React TypeScript web UI"), resumes)
        second_job = self._job("Frontend Software Engineer", "React TypeScript web UI")
        second_job = JobPosting(**{**second_job.__dict__, "location": "New York, NY", "apply_link": "https://example.com/second"})
        second = match_job(second_job, resumes)
        with TemporaryDirectory() as tmpdir:
            cache = SQLiteCache(Path(tmpdir) / "jobs.sqlite3")
            try:
                memory = JobMemory(cache)
                memory.record_exported([first])
                memory = JobMemory(cache)
                split = memory.split([second])
                self.assertEqual(len(split.new_matches), 0)
                self.assertEqual(len(split.seen_unapplied_matches), 1)
                self.assertEqual(split.seen_unapplied_matches[0][1], "fuzzy_company_title_match")
            finally:
                cache.close()

    @staticmethod
    def _resumes() -> dict[str, ResumeProfile]:
        resume_a = ResumeProfile(
            label="Resume A",
            path=Path("resume-a.pdf"),
            text="React TypeScript Node.js Express REST GraphQL MongoDB AWS Docker WebSocket architecture performance",
            skills={"react", "typescript", "node.js", "express", "rest", "graphql", "mongodb", "aws", "docker", "websocket"},
            role_focus={"frontend", "full_stack", "systems"},
            domain_signals={"workflow", "performance"},
        )
        resume_b = ResumeProfile(
            label="Resume B",
            path=Path("resume-b.pdf"),
            text="React TypeScript JavaScript HTML CSS Tailwind React Native frontend UI web performance",
            skills={"react", "typescript", "javascript", "html", "css", "tailwind", "react native"},
            role_focus={"frontend", "mobile"},
            domain_signals={"performance"},
        )
        return {"Resume A": resume_a, "Resume B": resume_b}

    @staticmethod
    def _job(title: str, description: str) -> JobPosting:
        return JobPosting(
            company="Example",
            title=title,
            location="Remote, United States",
            work_mode="Remote",
            employment_type="Full-time",
            posted_at=now_utc(),
            source="Test",
            apply_link="https://example.com/apply",
            description=description,
        )


if __name__ == "__main__":
    unittest.main()
