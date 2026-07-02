from __future__ import annotations

import re
from dataclasses import replace
from urllib.parse import urlparse

from .models import JobPosting
from .utils import normalize_space


TOP_TIER_COMPANIES = {
    "airbnb",
    "amazon",
    "apple",
    "brex",
    "chime",
    "coinbase",
    "databricks",
    "doordash",
    "figma",
    "google",
    "meta",
    "microsoft",
    "netflix",
    "openai",
    "reddit",
    "robinhood",
    "stripe",
    "tesla",
    "uber",
}

STAFFING_COMPANIES = {
    "akkodis",
    "apex systems",
    "bcforward",
    "beacon hill",
    "brooksource",
    "collabera",
    "creative circle",
    "dice",
    "eliassen",
    "experis",
    "genesis10",
    "insight global",
    "judge group",
    "kforce",
    "motion recruitment",
    "piper companies",
    "randstad",
    "robert half",
    "teksystems",
}

COMPANY_CATEGORY_RULES = {
    "asana": "Mid-size product",
    "carta": "Fintech",
    "checkr": "Enterprise",
    "confluent": "Mid-size product",
    "datadog": "Enterprise",
    "elastic": "Mid-size product",
    "factory": "Startup",
    "flexport": "Enterprise",
    "gitlab": "Mid-size product",
    "gusto": "Fintech",
    "harvey": "Startup",
    "instacart": "Enterprise",
    "klaviyo": "Mid-size product",
    "langchain": "Startup",
    "mercury": "Fintech",
    "mongodb": "Mid-size product",
    "postman": "Mid-size product",
    "samsara": "Enterprise",
    "scribe": "Startup",
    "sierra": "Startup",
    "statsig": "Mid-size product",
    "twitch": "Enterprise",
    "warp": "Startup",
    "webflow": "Mid-size product",
    "writer": "Startup",
}

DOMAIN_CATEGORY_RULES = {
    "health": "Healthcare",
    "healthcare": "Healthcare",
    "hospital": "Healthcare",
    "medical": "Healthcare",
    "clinic": "Healthcare",
    "pharma": "Healthcare",
    "biotech": "Healthcare",
    "insurance": "Insurance",
    "claims": "Insurance",
    "underwriting": "Insurance",
    "bank": "Fintech",
    "credit": "Fintech",
    "lending": "Fintech",
    "payments": "Fintech",
    "financial": "Fintech",
    "finance": "Fintech",
    "mortgage": "Fintech",
    "education": "Education",
    "learning": "Education",
    "school": "Education",
    "university": "Education",
    "college": "Education",
    "edtech": "Education",
    "logistics": "Enterprise",
    "retail": "Enterprise",
    "manufacturing": "Enterprise",
    "government": "Government",
    "federal": "Government",
}


def enrich_job(job: JobPosting) -> JobPosting:
    text = normalize_space(
        " ".join([job.company, job.title, job.location, job.employment_type, job.source, job.description])
    )
    category = employer_category(job, text)
    practicality = opt_practicality(job, text, category)
    quality = match_quality(job, text)
    reasons = reason_included(job, text, category)
    risks = risk_flags(job, text, category)
    return replace(
        job,
        ats_provider=infer_ats_provider(job),
        source_url=job.source_url or job.apply_link,
        discovered_from=job.discovered_from or job.source,
        description_snippet=description_snippet(job.description),
        employer_category=category,
        opt_practicality=practicality,
        match_quality=quality,
        reason_included="; ".join(reasons),
        risk_flags="; ".join(risks) if risks else "",
    )


def employer_category(job: JobPosting, text: str | None = None) -> str:
    company = normalize_space(job.company).lower()
    source = job.source.lower()
    link_host = urlparse(job.apply_link).netloc.lower()
    category_basis = normalize_space(f"{job.company} {job.source} {link_host}").lower()

    if "usajobs" in source:
        return "Government"
    if any(name in company or name in category_basis for name in STAFFING_COMPANIES):
        value = (text or "").lower()
        if re.search(r"\b(w2|contract|contract-to-hire|c2h|consultant|staffing)\b", value + " " + source):
            return "Staffing-W2"
        return "Consulting"
    if any(name in company for name in TOP_TIER_COMPANIES):
        return "Top-tier tech"

    for needle, category in COMPANY_CATEGORY_RULES.items():
        if needle in company:
            return category

    if "yc work at a startup" in source or source.startswith("yc:"):
        return "Startup"

    for needle, category in DOMAIN_CATEGORY_RULES.items():
        if re.search(rf"\b{re.escape(needle)}\b", category_basis):
            return category

    if re.search(r"\b(saas|software|cloud|analytics|developer tools|api|devtools)\b", category_basis):
        return "Mid-size product"
    return "Unknown"


def opt_practicality(job: JobPosting, text: str, category: str) -> str:
    lower = text.lower()
    if re.search(
        r"\bc2c only\b|\bcorp[-\s]?to[-\s]?corp only\b|\bclearance required\b|\bus citizen(ship)? required\b|\bgreen card only\b",
        lower,
    ):
        return "Low"
    if category == "Staffing-W2":
        return "High"
    if "e-verify" in lower or "everify" in lower or "stem opt" in lower:
        return "High"
    if "w2" in lower or "contract-to-hire" in lower or "c2h" in lower:
        return "High"
    if category in {"Enterprise", "Mid-size product", "Consulting", "Healthcare", "Insurance", "Fintech", "Education"}:
        return "Medium"
    if category == "Top-tier tech":
        return "Low"
    if job.employment_type in {"Contract", "Contract-to-hire"}:
        return "Medium"
    return "Unknown"


def reason_included(job: JobPosting, text: str, category: str) -> list[str]:
    lower = text.lower()
    reasons = []
    if re.search(r"\b(front[-\s]?end|frontend|react|typescript|javascript|ui|web developer|software developer|software engineer|full[-\s]?stack|react native)\b", lower):
        reasons.append("target role/title match")
    if job.employment_type in {"Contract", "Contract-to-hire"} or "w2" in lower:
        reasons.append("contract/W2-friendly")
    if category in {"Staffing-W2", "Consulting"}:
        reasons.append("staffing/consulting channel")
    if category in {"Enterprise", "Mid-size product", "Healthcare", "Insurance", "Fintech", "Education"}:
        reasons.append("OPT-practical employer category")
    if job.work_mode in {"Remote", "Hybrid", "Onsite"}:
        reasons.append(f"{job.work_mode.lower()} role")
    return reasons or ["valid direct apply link"]


def risk_flags(job: JobPosting, text: str, category: str) -> list[str]:
    lower = text.lower()
    risks = []
    if category == "Top-tier tech":
        risks.append("top-tier/competitive")
    if category == "Unknown":
        risks.append("unknown employer category")
    if job.employment_type == "Unknown":
        risks.append("employment type unknown")
    if "sponsorship" in lower and re.search(r"\b(no|not|unable|cannot)\b.{0,30}\bsponsor", lower):
        risks.append("No sponsorship")
    if re.search(r"\bus citizen(ship)? required\b|\bgreen card only\b", lower):
        risks.append("No sponsorship")
    if re.search(r"\bc2c only\b|\bcorp[-\s]?to[-\s]?corp only\b", lower):
        risks.append("C2C only")
    if "clearance" in lower:
        risks.append("Clearance")
    if re.search(r"\bvendor\b|\bclient\b", lower) and category in {"Staffing-W2", "Consulting"}:
        risks.append("Possible vendor")
    return risks


def match_quality(job: JobPosting, text: str) -> str:
    title = job.title.lower()
    combined = text.lower()
    frontend_signal = re.search(
        r"\b(front[-\s]?end|frontend|react|ui|web|javascript|typescript|next\.?js|angular|vue|html|css)\b",
        combined,
    )
    if re.search(
        r"\b(front[-\s]?end|frontend|react|ui developer|ui engineer|web developer|javascript|typescript|react native)\b",
        title,
    ):
        return "High"
    if re.search(r"\b(contract|w2|contract-to-hire|c2h)\b", combined) and frontend_signal:
        return "High"
    if re.search(r"\b(contract|w2|contract-to-hire|c2h)\b", combined) and re.search(
        r"\bsoftware (engineer|developer)\b", title
    ):
        return "Medium"
    if re.search(r"\b(software engineer|software developer|full[-\s]?stack|fullstack)\b", title) and frontend_signal:
        return "Medium"
    return "Low"


def infer_ats_provider(job: JobPosting) -> str:
    source = job.source.lower()
    url = job.apply_link.lower()
    mapping = [
        ("greenhouse", "Greenhouse"),
        ("lever", "Lever"),
        ("ashby", "Ashby"),
        ("workday", "Workday"),
        ("smartrecruiters", "SmartRecruiters"),
        ("bamboohr", "BambooHR"),
        ("breezy", "BreezyHR"),
        ("workable", "Workable"),
        ("recruitee", "Recruitee"),
        ("jazzhr", "JazzHR"),
        ("applytojob", "JazzHR"),
        ("jobvite", "Jobvite"),
        ("icims", "iCIMS"),
        ("rss", "RSS"),
        ("jobicy", "Jobicy"),
        ("remoteok", "RemoteOK"),
        ("remotive", "Remotive"),
        ("arbeitnow", "Arbeitnow"),
        ("themuse", "The Muse"),
        ("usajobs", "USAJobs"),
        ("adzuna", "Adzuna"),
        ("rapidapi", "RapidAPI"),
        ("jsearch", "JSearch"),
        ("jobpostingfeed", "Job Posting Feed"),
        ("job posting feed", "Job Posting Feed"),
    ]
    for needle, provider in mapping:
        if needle in source or needle in url:
            return provider
    host = urlparse(job.apply_link).netloc
    return host or "Unknown"


def description_snippet(text: str, max_length: int = 240) -> str:
    cleaned = normalize_space(text)
    if len(cleaned) <= max_length:
        return cleaned
    return cleaned[: max_length - 3].rstrip() + "..."
