from __future__ import annotations

import argparse
import csv
import json
import logging
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from job_collector.cache import SQLiteCache
from job_collector.classification import enrich_job, sponsor_history_match
from job_collector.config import DEFAULT_USER_AGENT, env_int, load_env, load_settings
from job_collector.filters import infer_employment_type, infer_work_mode
from job_collector.http import HttpClient
from job_collector.models import JobPosting
from job_collector.resume import ResumeProfile, load_resume_profiles
from job_collector.sources import discover_source_adapters
from job_collector.sources.base import SourceContext
from job_collector.utils import normalize_space, now_utc, parse_datetime


DIRECT_SOURCE_NAMES = [
    "greenhouse",
    "ashby",
    "lever",
    "workday",
    "smartrecruiters",
    "icims",
    "company_pages",
]

TECH_PATTERNS = {
    "React": r"\breact(?:\.js|js)?\b",
    "TypeScript": r"\btypescript\b|\bts\b",
    "JavaScript": r"\bjavascript\b|\bjs\b",
    "Next.js": r"\bnext\.?js\b",
    "Angular": r"\bangular\b",
    "Vue": r"\bvue\b",
    "HTML": r"\bhtml\b",
    "CSS": r"\bcss\b",
    "Tailwind": r"\btailwind\b",
    "Node.js": r"\bnode(?:\.js|js)?\b",
    "GraphQL": r"\bgraphql\b",
    "REST": r"\brest(?:ful)?\b|\bapi\b",
    "AWS": r"\baws\b|\blambda\b|\bs3\b",
    "Docker": r"\bdocker\b",
    "Kubernetes": r"\bkubernetes\b|\bk8s\b",
    "Jest": r"\bjest\b",
    "Testing": r"\btesting\b|\bunit tests?\b|\bintegration tests?\b|\bcypress\b|\bplaywright\b",
    "Java": r"\bjava\b|\bjvm\b",
    "Spring": r"\bspring\b",
    "Python": r"\bpython\b",
    "Kafka": r"\bkafka\b",
    "Redis": r"\bredis\b",
}

KEEP_TITLE_RE = re.compile(
    r"\b(front[\s-]?end|frontend|react developer|react engineer|ui engineer|ui developer|"
    r"software engineer\b.*\b(frontend|front[\s-]?end|web|ui|react)|"
    r"software engineer web|javascript engineer|typescript engineer|product engineer|"
    r"web engineer|application engineer)\b",
    re.I,
)

SOFTWARE_FRONTEND_CONTEXT_RE = re.compile(
    r"\b(front[\s-]?end|frontend|react|typescript|javascript|ui|web|component|single page|spa)\b",
    re.I,
)

SENIOR_RE = re.compile(r"\b(senior|sr\.?|staff|lead|principal|architect|manager|director|vp)\b|\bmid-senior\b", re.I)
BACKEND_RE = re.compile(
    r"\b(backend|back[-\s]?end|java|spring|kafka|redis|cassandra|hadoop|scala|"
    r"microservices|linux|tomcat|bigquery|data pipeline)\b",
    re.I,
)
MOBILE_RE = re.compile(r"\b(react native|mobile|ios|android|swift|kotlin)\b", re.I)
QA_RE = re.compile(r"\b(sdet|qa engineer|quality assurance|test automation)\b", re.I)
CMS_RE = re.compile(r"\b(wordpress|shopify|drupal|aem|cms-only|cms|php|salesforce marketing cloud)\b", re.I)
DESIGN_ONLY_RE = re.compile(r"\b(ux designer|ui designer|product designer|visual designer|graphic designer)\b", re.I)
CITIZEN_RE = re.compile(r"\b(us citizen|u\.s\. citizen|citizenship required|citizens only|green card only)\b", re.I)
CLEARANCE_RE = re.compile(r"\b(clearance required|active clearance|security clearance|top secret|secret clearance)\b", re.I)
SPONSOR_NEGATIVE_RE = re.compile(r"\b(no|not|unable|cannot|will not)\b.{0,45}\b(sponsor|visa)\b", re.I)
SPONSOR_POSITIVE_RE = re.compile(r"\b(e-verify|everify|stem opt|h-?1b|visa sponsorship|sponsorship available)\b", re.I)
STAFFING_RE = re.compile(
    r"\b(staffing|recruit(?:ing|ment)?|talent|hire feed|fetchjobs|quik hire|"
    r"tsr consulting|ptr global|motion recruitment|randstad|kforce|teksystems|"
    r"insight global|collabera|kavaliro|judge group|bcforward|akkodis|experis|"
    r"brooksource|piper companies|eliassen|beacon hill|robert half|creative circle|"
    r"genesis10|infotech|staffing llc)\b",
    re.I,
)
DOMAIN_TERMS = [
    "fintech",
    "healthcare",
    "insurance",
    "education",
    "logistics",
    "retail",
    "developer tools",
    "saas",
    "payments",
    "banking",
]


@dataclass
class EvalRecord:
    job: JobPosting
    origin: str
    required_skills: list[str]
    preferred_skills: list[str]
    technologies: list[str]
    frontend_emphasis: str
    backend_emphasis: str
    react_depth: str
    typescript_depth: str
    javascript_depth: str
    system_design_emphasis: str
    api_emphasis: str
    cloud_emphasis: str
    graphql: str
    testing: str
    devops_expectations: str
    years_experience: str
    seniority: str
    domain: str
    citizenship_wording: str
    clearance_wording: str
    sponsorship_wording: str
    resume_selected: str
    resume_match: int
    ats_match: int
    recruiter_match: int
    opt_practicality: str
    sponsor_likelihood: str
    decision: str
    reasons: str
    rejection_reason: str


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate LinkedIn Jobs plus direct ATS/company sources without production integration.")
    parser.add_argument("--linkedin-csv", default="brightdata_linkedin_jobs_multi_test.csv")
    parser.add_argument("--output", default="combined_sources_eval.csv")
    parser.add_argument("--top-output", default="combined_sources_top70_preview.csv")
    parser.add_argument("--summary", default="combined_sources_summary.md")
    parser.add_argument("--cache", default=".cache/jobs.sqlite3")
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--hours", type=int, default=24)
    parser.add_argument("--limit", type=int, default=70)
    parser.add_argument("--max-workers", type=int, default=8)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", datefmt="%H:%M:%S")
    logger = logging.getLogger("combined_eval")
    env = load_env(".env")
    settings = load_settings(args.config)
    since = now_utc() - timedelta(hours=args.hours)

    linkedin_jobs = load_linkedin_jobs(args.linkedin_csv)
    career_jobs, source_counts = collect_direct_sources(env, settings, args.cache, args.max_workers, since, logger)
    all_jobs = linkedin_jobs + career_jobs
    unique_jobs, duplicate_count, overlap_count = dedupe_jobs(all_jobs)
    resumes = load_resume_profiles(
        resume_a_path=env.get("RESUME_A_PATH", ""),
        resume_b_path=env.get("RESUME_B_PATH", ""),
    )
    eval_records = [evaluate_job_for_phase3(enrich_job(job), resumes) for job in unique_jobs]
    ranked = sorted(eval_records, key=rank_key)
    top70 = [record for record in ranked if record.decision in {"Apply", "Maybe"}][: args.limit]

    write_eval_csv(eval_records, args.output)
    write_eval_csv(top70, args.top_output)
    write_summary(
        eval_records=eval_records,
        top70=top70,
        linkedin_jobs=linkedin_jobs,
        career_jobs=career_jobs,
        source_counts=source_counts,
        duplicate_count=duplicate_count,
        overlap_count=overlap_count,
        output_path=args.summary,
        limit=args.limit,
    )
    print(f"LinkedIn raw jobs: {len(linkedin_jobs)}")
    print(f"Career page raw jobs: {len(career_jobs)}")
    print(f"Combined unique jobs: {len(unique_jobs)}")
    print(f"Final Apply/Maybe preview jobs: {len(top70)}")
    print(f"CSV: {args.output}")
    print(f"Top {args.limit} preview: {args.top_output}")
    print(f"Summary: {args.summary}")
    return 0


def load_linkedin_jobs(path: str | Path) -> list[JobPosting]:
    rows = read_csv(path)
    jobs: list[JobPosting] = []
    for row in rows:
        title = first_text(row.get("Job Title"))
        company = first_text(row.get("Company"))
        url = first_text(row.get("LinkedIn URL"), row.get("Apply Link"))
        if not title or not company or not url:
            continue
        summary = first_text(row.get("Summary"))
        location = first_text(row.get("Location"), "United States")
        employment = first_text(row.get("Employment Type"))
        text = f"{title} {location} {employment} {summary}"
        jobs.append(
            JobPosting(
                company=company,
                title=title,
                location=location,
                work_mode=infer_work_mode(location, text),
                employment_type=infer_employment_type(f"{employment} {summary}"),
                posted_at=parse_datetime(first_text(row.get("Posted Date"))),
                source="BrightData:LinkedInJobs",
                apply_link=url,
                description=summary,
            )
        )
    return jobs


def collect_direct_sources(
    env: dict[str, str],
    settings,
    cache_path: str,
    max_workers: int,
    since: datetime,
    logger: logging.Logger,
) -> tuple[list[JobPosting], dict[str, int]]:
    cache = SQLiteCache(cache_path)
    http = HttpClient(
        cache=cache,
        logger=logger,
        user_agent=env.get("JOB_COLLECTOR_USER_AGENT", DEFAULT_USER_AGENT),
        cache_ttl_seconds=env_int(env, "CACHE_TTL_SECONDS", 900),
    )
    context = SourceContext(
        http=http,
        cache=cache,
        logger=logger,
        env=env,
        max_workers=max_workers,
        target_keywords=settings.target_keywords,
        excluded_keywords=settings.excluded_keywords,
    )
    adapters = discover_source_adapters()
    jobs: list[JobPosting] = []
    source_counts: dict[str, int] = {}
    try:
        for source_name in DIRECT_SOURCE_NAMES:
            adapter_cls = adapters.get(source_name)
            if not adapter_cls:
                source_counts[source_name] = 0
                continue
            try:
                source_jobs = adapter_cls(context).collect(since, 5000)
            except Exception as exc:
                logger.warning("%s failed during eval: %s", source_name, exc)
                source_jobs = []
            source_counts[source_name] = len(source_jobs)
            jobs.extend(source_jobs)
            logger.info("%s returned %s raw job(s)", source_name, len(source_jobs))
    finally:
        cache.close()
    return jobs, source_counts


def evaluate_job_for_phase3(job: JobPosting, resumes: dict[str, ResumeProfile]) -> EvalRecord:
    text = normalize_space(f"{job.title} {job.location} {job.employment_type} {job.company} {job.description}")
    lower = text.lower()
    title = normalize_space(job.title)
    title_lower = title.lower()
    technologies = extract_technologies(text)
    preferred = preferred_skills(text)
    required = [tech for tech in technologies if tech not in preferred]
    frontend_count = count_matches(r"\b(front[\s-]?end|frontend|react|typescript|javascript|ui|web|html|css|component|spa)\b", lower)
    backend_count = count_matches(BACKEND_RE, lower)
    years = max_years(lower)
    rejection_reason = rejection_reason_for(job, lower, title_lower, frontend_count, backend_count)
    resume_selected = select_resume_eval(title_lower, lower)
    profile = resumes.get(resume_selected) or next(iter(resumes.values()))
    resume_match = score_resume_match(profile, technologies, title_lower, frontend_count, backend_count, years, rejection_reason)
    ats_match = score_ats_match(technologies, profile, lower, years, rejection_reason)
    recruiter_match = score_recruiter_match(title_lower, lower, job, frontend_count, backend_count, years, rejection_reason)
    opt, sponsor = opt_and_sponsor(job, lower)
    if rejection_reason or opt == "Reject":
        decision = "Skip"
    elif min(resume_match, ats_match, recruiter_match) >= 70 and opt in {"High", "Medium"}:
        decision = "Apply"
    elif min(resume_match, ats_match, recruiter_match) >= 55 and opt in {"High", "Medium", "Unknown"}:
        decision = "Maybe"
    else:
        decision = "Skip"
    reasons = reason_text(
        technologies=technologies,
        profile=profile,
        frontend_count=frontend_count,
        backend_count=backend_count,
        years=years,
        rejection_reason=rejection_reason,
        opt=opt,
        sponsor=sponsor,
    )
    return EvalRecord(
        job=job,
        origin="LinkedIn" if job.source == "BrightData:LinkedInJobs" else "Career Pages",
        required_skills=required,
        preferred_skills=preferred,
        technologies=technologies,
        frontend_emphasis=emphasis(frontend_count),
        backend_emphasis=emphasis(backend_count),
        react_depth=depth_for("React", technologies, lower),
        typescript_depth=depth_for("TypeScript", technologies, lower),
        javascript_depth=depth_for("JavaScript", technologies, lower),
        system_design_emphasis=emphasis(count_matches(r"\b(system design|architecture|scalable|distributed|performance|reliability)\b", lower)),
        api_emphasis=emphasis(count_matches(r"\b(api|rest|graphql|endpoint|service)\b", lower)),
        cloud_emphasis=emphasis(count_matches(r"\b(aws|cloud|lambda|s3|azure|gcp)\b", lower)),
        graphql="Yes" if "GraphQL" in technologies else "No",
        testing="Yes" if "Testing" in technologies or "Jest" in technologies else "No",
        devops_expectations=emphasis(count_matches(r"\b(devops|docker|kubernetes|ci/cd|terraform|jenkins)\b", lower)),
        years_experience=str(years) if years else "Unknown",
        seniority=seniority_for(title_lower, lower),
        domain=domain_for(lower),
        citizenship_wording="Yes" if CITIZEN_RE.search(lower) else "No",
        clearance_wording="Yes" if CLEARANCE_RE.search(lower) else "No",
        sponsorship_wording=sponsorship_wording(lower),
        resume_selected=resume_selected,
        resume_match=resume_match,
        ats_match=ats_match,
        recruiter_match=recruiter_match,
        opt_practicality=opt,
        sponsor_likelihood=sponsor,
        decision=decision,
        reasons=reasons,
        rejection_reason=rejection_reason,
    )


def rejection_reason_for(job: JobPosting, lower: str, title_lower: str, frontend_count: int, backend_count: int) -> str:
    if visible_stale(job, lower):
        return "Stale"
    if CITIZEN_RE.search(lower):
        return "Citizenship"
    if CLEARANCE_RE.search(lower):
        return "Clearance"
    if STAFFING_RE.search(f"{job.company} {job.source} {lower[:500]}"):
        return "Staffing"
    if SENIOR_RE.search(title_lower) or re.search(r"\bmid-senior\b", lower):
        return "Senior"
    if QA_RE.search(title_lower):
        return "QA"
    if CMS_RE.search(title_lower):
        return "CMS"
    if DESIGN_ONLY_RE.search(title_lower):
        return "Design-only"
    if mobile_only(title_lower, lower):
        return "Mobile"
    if backend_count >= max(frontend_count + 3, 4) and not strong_frontend_title(title_lower):
        return "Backend"
    if not target_title(title_lower, lower):
        return "Title mismatch"
    return ""


def score_resume_match(
    profile: ResumeProfile,
    technologies: list[str],
    title_lower: str,
    frontend_count: int,
    backend_count: int,
    years: int,
    rejection_reason: str,
) -> int:
    aliases = resume_aliases(profile)
    matched = sum(1 for tech in technologies if tech.lower() in aliases)
    score = 45 + min(matched * 8, 35)
    if strong_frontend_title(title_lower):
        score += 12
    if "frontend" in profile.role_focus and frontend_count >= 3:
        score += 8
    if "systems" in profile.role_focus and backend_count and frontend_count:
        score += 5
    if years >= 7:
        score -= 30
    elif years >= 5:
        score -= 18
    if rejection_reason:
        score -= 25
    return clamp(score)


def score_ats_match(technologies: list[str], profile: ResumeProfile, lower: str, years: int, rejection_reason: str) -> int:
    aliases = resume_aliases(profile)
    required_count = max(len(technologies), 1)
    matched = sum(1 for tech in technologies if tech.lower() in aliases)
    score = 50 + int((matched / required_count) * 35)
    if "React" in technologies and "react" in aliases:
        score += 8
    if "TypeScript" in technologies and "typescript" in aliases:
        score += 6
    if years >= 7:
        score -= 30
    elif years >= 5:
        score -= 18
    if re.search(r"\b(citizenship|required clearance|no sponsorship)\b", lower):
        score -= 35
    if rejection_reason:
        score -= 20
    return clamp(score)


def score_recruiter_match(
    title_lower: str,
    lower: str,
    job: JobPosting,
    frontend_count: int,
    backend_count: int,
    years: int,
    rejection_reason: str,
) -> int:
    score = 45
    if strong_frontend_title(title_lower):
        score += 28
    elif target_title(title_lower, lower):
        score += 18
    if frontend_count >= 5:
        score += 12
    elif frontend_count >= 2:
        score += 7
    if backend_count > frontend_count + 2:
        score -= 20
    if job.work_mode in {"Remote", "Hybrid", "Onsite"}:
        score += 4
    if years >= 7:
        score -= 28
    elif years >= 5:
        score -= 16
    if rejection_reason:
        score -= 24
    return clamp(score)


def opt_and_sponsor(job: JobPosting, lower: str) -> tuple[str, str]:
    company = job.company
    if CITIZEN_RE.search(lower) or CLEARANCE_RE.search(lower):
        return "Reject", "Reject"
    if SPONSOR_NEGATIVE_RE.search(lower):
        return "Low", "Negative"
    if sponsor_history_match(company):
        return "High", "Known sponsor"
    if SPONSOR_POSITIVE_RE.search(lower):
        return "High", "Likely sponsor"
    if STAFFING_RE.search(f"{company} {job.source} {lower[:500]}"):
        return "Low", "Unknown staffing/vendor"
    if job.employer_category in {"Enterprise", "Mid-size product", "Fintech", "Healthcare", "Insurance", "Education"}:
        return "Medium", "Likely sponsor"
    if job.employer_category == "Top-tier tech":
        return "Medium", "Likely sponsor"
    return "Unknown", "Unknown"


def dedupe_jobs(jobs: list[JobPosting]) -> tuple[list[JobPosting], int, int]:
    seen: dict[str, JobPosting] = {}
    seen_origin: dict[str, str] = {}
    duplicates = 0
    overlap = 0
    for job in jobs:
        key = canonical_key(job)
        origin = "LinkedIn" if job.source == "BrightData:LinkedInJobs" else "Career Pages"
        if key in seen:
            duplicates += 1
            if seen_origin.get(key) != origin:
                overlap += 1
                if seen[key].source == "BrightData:LinkedInJobs" and job.apply_link:
                    seen[key] = job
            continue
        seen[key] = job
        seen_origin[key] = origin
    return list(seen.values()), duplicates, overlap


def write_eval_csv(records: list[EvalRecord], output_path: str | Path) -> None:
    columns = [
        "Company",
        "Title",
        "Location",
        "Source",
        "Origin",
        "URL",
        "Posted Date",
        "Work Mode",
        "Employment Type",
        "Required Skills",
        "Preferred Skills",
        "Technologies",
        "Frontend Emphasis",
        "Backend Emphasis",
        "React Depth",
        "TypeScript Depth",
        "JavaScript Depth",
        "System Design Emphasis",
        "API Emphasis",
        "Cloud Emphasis",
        "GraphQL",
        "Testing",
        "DevOps Expectations",
        "Years Experience",
        "Seniority",
        "Domain",
        "Citizenship Wording",
        "Clearance Wording",
        "Sponsorship Wording",
        "Resume Match %",
        "ATS Match %",
        "Recruiter Match %",
        "OPT Practicality",
        "Sponsor Likelihood",
        "Resume Selected",
        "Decision",
        "Rejection Reason",
        "Reasons",
    ]
    with Path(output_path).open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        for record in records:
            writer.writerow(
                {
                    "Company": record.job.company,
                    "Title": record.job.title,
                    "Location": record.job.location,
                    "Source": record.job.source,
                    "Origin": record.origin,
                    "URL": record.job.apply_link,
                    "Posted Date": record.job.posted_at.date().isoformat() if record.job.posted_at else "Unknown",
                    "Work Mode": record.job.work_mode,
                    "Employment Type": record.job.employment_type,
                    "Required Skills": ", ".join(record.required_skills),
                    "Preferred Skills": ", ".join(record.preferred_skills),
                    "Technologies": ", ".join(record.technologies),
                    "Frontend Emphasis": record.frontend_emphasis,
                    "Backend Emphasis": record.backend_emphasis,
                    "React Depth": record.react_depth,
                    "TypeScript Depth": record.typescript_depth,
                    "JavaScript Depth": record.javascript_depth,
                    "System Design Emphasis": record.system_design_emphasis,
                    "API Emphasis": record.api_emphasis,
                    "Cloud Emphasis": record.cloud_emphasis,
                    "GraphQL": record.graphql,
                    "Testing": record.testing,
                    "DevOps Expectations": record.devops_expectations,
                    "Years Experience": record.years_experience,
                    "Seniority": record.seniority,
                    "Domain": record.domain,
                    "Citizenship Wording": record.citizenship_wording,
                    "Clearance Wording": record.clearance_wording,
                    "Sponsorship Wording": record.sponsorship_wording,
                    "Resume Match %": record.resume_match,
                    "ATS Match %": record.ats_match,
                    "Recruiter Match %": record.recruiter_match,
                    "OPT Practicality": record.opt_practicality,
                    "Sponsor Likelihood": record.sponsor_likelihood,
                    "Resume Selected": record.resume_selected,
                    "Decision": record.decision,
                    "Rejection Reason": record.rejection_reason,
                    "Reasons": record.reasons,
                }
            )


def write_summary(
    *,
    eval_records: list[EvalRecord],
    top70: list[EvalRecord],
    linkedin_jobs: list[JobPosting],
    career_jobs: list[JobPosting],
    source_counts: dict[str, int],
    duplicate_count: int,
    overlap_count: int,
    output_path: str | Path,
    limit: int,
) -> None:
    linkedin_unique = len({canonical_key(job) for job in linkedin_jobs})
    career_unique = len({canonical_key(job) for job in career_jobs})
    decision_counts = Counter(record.decision for record in eval_records)
    resume_counts = Counter(record.resume_selected for record in eval_records if record.decision in {"Apply", "Maybe"})
    opt_counts = Counter(record.opt_practicality for record in eval_records)
    removed = Counter(record.rejection_reason for record in eval_records if record.rejection_reason)
    top_companies = Counter(record.job.company for record in top70).most_common(20)
    tech_counts = Counter(tech for record in top70 for tech in record.technologies).most_common(20)
    title_patterns = Counter(title_pattern(record.job.title) for record in top70).most_common(20)
    sponsor_companies = Counter(record.job.company for record in top70 if record.sponsor_likelihood in {"Known sponsor", "Likely sponsor"}).most_common(20)
    apply_maybe_count = len(top70)
    answer = production_answer(apply_maybe_count, limit, eval_records, top70)
    lines = [
        "# Combined Sources Evaluation",
        "",
        "Evaluation only. The production collector, production discovery, scoring logic, resume matching logic, memory, resumes, jobs.csv, and jobs.html were not modified.",
        "",
        "## Sources",
        "",
        f"- LinkedIn raw jobs: {len(linkedin_jobs)}",
        f"- LinkedIn unique jobs: {linkedin_unique}",
        f"- Career Pages raw jobs: {len(career_jobs)}",
        f"- Career Pages unique jobs: {career_unique}",
        f"- Career source raw counts: `{json.dumps(source_counts, sort_keys=True)}`",
        f"- Overlap between LinkedIn and Career Pages: {overlap_count}",
        f"- Combined unique jobs: {len(eval_records)}",
        f"- Duplicate jobs removed: {duplicate_count}",
        "",
        "## Removed / Rejected",
        "",
        *[f"- {reason}: {count}" for reason, count in removed.most_common()],
        "",
        "## Resume Selection",
        "",
        *[f"- {resume}: {count}" for resume, count in resume_counts.most_common()],
        "",
        "## OPT",
        "",
        *[f"- {label}: {count}" for label, count in opt_counts.most_common()],
        "",
        "## Final Decisions",
        "",
        *[f"- {decision}: {count}" for decision, count in decision_counts.most_common()],
        f"- Top {limit} Apply/Maybe preview rows: {apply_maybe_count}",
        "",
        "## Top Companies",
        "",
        *[f"- {company}: {count}" for company, count in top_companies],
        "",
        "## Top Technologies",
        "",
        *[f"- {tech}: {count}" for tech, count in tech_counts],
        "",
        "## Top Title Patterns",
        "",
        *[f"- {title}: {count}" for title, count in title_patterns],
        "",
        "## Top Sponsor Companies",
        "",
        *[f"- {company}: {count}" for company, count in sponsor_companies],
        "",
        "## Most Important Question",
        "",
        answer,
        "",
    ]
    Path(output_path).write_text("\n".join(lines), encoding="utf-8")


def production_answer(apply_maybe_count: int, limit: int, records: list[EvalRecord], top70: list[EvalRecord]) -> str:
    high_opt = sum(1 for record in top70 if record.opt_practicality in {"High", "Medium"})
    linkedin_top = sum(1 for record in top70 if record.origin == "LinkedIn")
    career_top = sum(1 for record in top70 if record.origin == "Career Pages")
    if apply_maybe_count >= limit:
        return (
            f"YES, based on observed data this combined source strategy can produce approximately {limit} high-quality "
            f"Apply/Maybe jobs in a day. The evaluator found {apply_maybe_count} ranked Apply/Maybe preview rows, "
            f"with {linkedin_top} from LinkedIn and {career_top} from direct ATS/company sources. "
            f"{high_opt} of the preview rows had High or Medium OPT practicality. The key caveat is that LinkedIn rows "
            "currently provide LinkedIn URLs rather than direct apply links, so production needs a direct-apply resolver "
            "or must intentionally accept LinkedIn URLs as application links."
        )
    if apply_maybe_count >= 45:
        return (
            f"SOME DAYS YES / SOME DAYS NO. Observed data produced {apply_maybe_count} Apply/Maybe preview rows, which is "
            f"below the {limit} target but close enough that daily variance may cross the threshold. The limiting factors "
            "are senior/mid-senior titles, staffing/vendor noise, and missing direct apply links from LinkedIn records."
        )
    return (
        f"NO, based on observed data this run produced only {apply_maybe_count} Apply/Maybe preview rows. Missing pieces are "
        "more fresh direct ATS jobs, cleaner LinkedIn title/seniority targeting, and direct apply links for LinkedIn results."
    )


def read_csv(path: str | Path) -> list[dict[str, str]]:
    with Path(path).open(newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def first_text(*values: Any) -> str:
    for value in values:
        if value is None:
            continue
        text = normalize_space(str(value))
        if text:
            return text
    return ""


def extract_technologies(text: str) -> list[str]:
    found = []
    for tech, pattern in TECH_PATTERNS.items():
        if re.search(pattern, text, re.I):
            found.append(tech)
    return found


def preferred_skills(text: str) -> list[str]:
    preferred_text = " ".join(re.findall(r"(?:preferred|nice[-\s]?to[-\s]?have|bonus).{0,500}", text, flags=re.I | re.S))
    return extract_technologies(preferred_text)


def count_matches(pattern: str | re.Pattern[str], text: str) -> int:
    return len(re.findall(pattern, text, flags=0 if isinstance(pattern, re.Pattern) else re.I))


def max_years(text: str) -> int:
    years = [int(match.group(1)) for match in re.finditer(r"\b(\d{1,2})\s*\+?\s*(?:years|yrs)\b", text, re.I)]
    return max(years) if years else 0


def visible_stale(job: JobPosting, lower: str) -> bool:
    if re.search(r"\b(expired|closed|no longer accepting|30\+ days ago|posted over 30 days|[2-9]\s+months? ago)\b", lower):
        return True
    if job.posted_at and job.posted_at < now_utc() - timedelta(days=7):
        return True
    return False


def target_title(title_lower: str, lower: str) -> bool:
    if KEEP_TITLE_RE.search(title_lower):
        return True
    if re.search(r"\bsoftware engineer\b|\bsoftware developer\b|\bproduct engineer\b|\bapplication engineer\b", title_lower):
        return bool(SOFTWARE_FRONTEND_CONTEXT_RE.search(lower))
    return False


def strong_frontend_title(title_lower: str) -> bool:
    return bool(
        re.search(
            r"\b(front[\s-]?end|frontend|react developer|react engineer|ui engineer|ui developer|"
            r"software engineer.*(frontend|front[\s-]?end|web|ui|react)|javascript engineer|typescript engineer)\b",
            title_lower,
            re.I,
        )
    )


def mobile_only(title_lower: str, lower: str) -> bool:
    if not MOBILE_RE.search(title_lower):
        return False
    return not re.search(r"\b(front[\s-]?end|frontend|web|ui|javascript|typescript)\b", title_lower)


def select_resume_eval(title_lower: str, lower: str) -> str:
    systems_signal = re.search(r"\b(api|node|backend|architecture|systems|graphql|aws|cloud|full[\s-]?stack)\b", lower, re.I)
    if strong_frontend_title(title_lower) and not systems_signal:
        return "Resume B"
    return "Resume A"


def resume_aliases(profile: ResumeProfile) -> set[str]:
    aliases = {skill.lower() for skill in profile.skills}
    if "node" in aliases:
        aliases.add("node.js")
    if "frontend" in profile.role_focus:
        aliases.update({"react", "typescript", "javascript", "html", "css"})
    return aliases


def emphasis(count: int) -> str:
    if count >= 8:
        return "High"
    if count >= 3:
        return "Medium"
    if count >= 1:
        return "Low"
    return "None"


def depth_for(tech: str, technologies: list[str], lower: str) -> str:
    if tech not in technologies:
        return "None"
    pattern = TECH_PATTERNS[tech]
    return emphasis(count_matches(pattern, lower))


def seniority_for(title_lower: str, lower: str) -> str:
    if SENIOR_RE.search(title_lower) or "mid-senior" in lower:
        return "Senior"
    if re.search(r"\b(junior|entry|early career|new grad|associate|engineer i\b|engineer ii\b)\b", lower, re.I):
        return "Early/Mid"
    return "Unknown"


def domain_for(lower: str) -> str:
    for term in DOMAIN_TERMS:
        if term in lower:
            return term.title()
    return "Unknown"


def sponsorship_wording(lower: str) -> str:
    if SPONSOR_NEGATIVE_RE.search(lower):
        return "Negative"
    if SPONSOR_POSITIVE_RE.search(lower):
        return "Positive"
    return "Unknown"


def reason_text(**kwargs) -> str:
    technologies = kwargs["technologies"]
    profile = kwargs["profile"]
    frontend_count = kwargs["frontend_count"]
    backend_count = kwargs["backend_count"]
    years = kwargs["years"]
    rejection_reason = kwargs["rejection_reason"]
    opt = kwargs["opt"]
    sponsor = kwargs["sponsor"]
    matched = [tech for tech in technologies if tech.lower() in resume_aliases(profile)]
    parts = []
    if matched:
        parts.append(f"Resume overlap: {', '.join(matched[:8])}")
    if technologies:
        parts.append(f"JD tech: {', '.join(technologies[:10])}")
    parts.append(f"frontend signals={frontend_count}; backend signals={backend_count}")
    if years:
        parts.append(f"years requirement={years}")
    parts.append(f"OPT={opt}; sponsor={sponsor}")
    if rejection_reason:
        parts.append(f"Rejected: {rejection_reason}")
    return "; ".join(parts)


def canonical_key(job: JobPosting) -> str:
    company = re.sub(r"[^a-z0-9]+", "", normalize_space(job.company).lower())
    title = normalize_space(job.title).lower()
    title = re.sub(r"\b(remote|hybrid|onsite|contract|w2|full time|full-time)\b", " ", title)
    title = re.sub(r"[^a-z0-9]+", " ", title)
    location = normalize_space(job.location).lower()
    location = re.sub(r"\b(united states|usa|us|remote)\b", " ", location)
    location = re.sub(r"[^a-z0-9]+", " ", location)
    return "|".join([company, normalize_space(title), normalize_space(location)])


def rank_key(record: EvalRecord):
    decision_rank = {"Apply": 0, "Maybe": 1, "Skip": 2}
    opt_rank = {"High": 0, "Medium": 1, "Unknown": 2, "Low": 3, "Reject": 4}
    return (
        decision_rank.get(record.decision, 3),
        opt_rank.get(record.opt_practicality, 5),
        -record.resume_match,
        -record.ats_match,
        -record.recruiter_match,
        record.rejection_reason,
        record.job.company.lower(),
    )


def title_pattern(title: str) -> str:
    value = normalize_space(title).lower()
    value = re.sub(r"\b(remote|hybrid|onsite|contract|w2|full-time|full time)\b", "", value)
    value = re.sub(r"\([^)]*\)", "", value)
    value = re.sub(r"\b(i|ii|iii|iv|[0-9]+)\b", "#", value)
    return normalize_space(value)


def clamp(value: int) -> int:
    return max(0, min(100, int(value)))


if __name__ == "__main__":
    raise SystemExit(main())
