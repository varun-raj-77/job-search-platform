from __future__ import annotations

import unittest
from datetime import timedelta

from job_collector.classification import employer_category
from job_collector.buckets import BUCKET_A, BUCKET_B, BUCKET_C, UNCLASSIFIED, classify_job_bucket
from job_collector.filters import dedupe_key, is_malformed_title, job_is_eligible, location_looks_us, role_matches
from job_collector.fuzzy_dedupe import is_fuzzy_duplicate
from job_collector.models import JobPosting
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


if __name__ == "__main__":
    unittest.main()
