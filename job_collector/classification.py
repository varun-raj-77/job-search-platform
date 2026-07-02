from __future__ import annotations

import re
import csv
from dataclasses import replace
from functools import lru_cache
from pathlib import Path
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

HIGH_QUALITY_ATS = {
    "greenhouse",
    "ashby",
    "lever",
    "workday",
    "smartrecruiters",
    "icims",
    "bamboohr",
    "breezyhr",
    "workable",
    "recruitee",
    "jazzhr",
    "jobvite",
}

LOW_QUALITY_HOSTS = {
    "monster.com",
    "www.monster.com",
    "jooble.org",
    "www.jooble.org",
    "talent.com",
    "www.talent.com",
    "devitjobs.com",
    "www.devitjobs.com",
    "bebee.com",
    "www.bebee.com",
    "jobleads.com",
    "www.jobleads.com",
    "lensa.com",
    "www.lensa.com",
    "simplyhired.com",
    "www.simplyhired.com",
    "career.io",
    "www.career.io",
    "optnation.com",
    "www.optnation.com",
    "iitjobs.com",
    "www.iitjobs.com",
    "builtin.com",
    "www.builtin.com",
    "builtinnyc.com",
    "www.builtinnyc.com",
    "builtinboston.com",
    "www.builtinboston.com",
    "digitalhire.com",
    "jobs.digitalhire.com",
    "mediabistro.com",
    "www.mediabistro.com",
}

LOW_QUALITY_SOURCE_RE = re.compile(
    r"\b(monster|jooble|talent\.com|devitjobs|bebee|jobleads|lensa|simplyhired|optnation|iitjobs|career\.io|builtin|mediabistro)\b",
    re.I,
)

SPONSOR_POSITIVE_RE = re.compile(r"\b(e-verify|everify|stem opt|h-?1b|sponsorship available|visa sponsorship)\b", re.I)
SPONSOR_NEGATIVE_RE = re.compile(
    r"\b(no|not|unable|cannot|will not)\b.{0,40}\b(sponsor|visa)\b|\b(us citizen|u\.s\. citizen|green card only|clearance required)\b",
    re.I,
)
DEFENSE_GOV_RE = re.compile(
    r"\b(defense|dod|department of defense|federal contractor|government contractor|clearance|secret clearance|top secret|citizenship required)\b",
    re.I,
)


def enrich_job(job: JobPosting) -> JobPosting:
    text = normalize_space(
        " ".join([job.company, job.title, job.location, job.employment_type, job.source, job.description])
    )
    category = employer_category(job, text)
    practicality = opt_practicality(job, text, category)
    quality = match_quality(job, text)
    source_quality_value = source_quality(job, text, category)
    sponsor_signal_value = sponsor_signal(job, text)
    reasons = reason_included(job, text, category)
    risks = risk_flags(job, text, category, source_quality_value, sponsor_signal_value)
    return replace(
        job,
        ats_provider=infer_ats_provider(job),
        source_url=job.source_url or job.apply_link,
        discovered_from=job.discovered_from or job.source,
        description_snippet=description_snippet(job.description),
        employer_category=category,
        opt_practicality=practicality,
        match_quality=quality,
        source_quality=source_quality_value,
        sponsor_signal=sponsor_signal_value,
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
    if sponsor_history_match(job.company):
        return "High"
    if re.search(
        r"\bc2c only\b|\bcorp[-\s]?to[-\s]?corp only\b|\bclearance required\b|\bus citizen(ship)? required\b|\bgreen card only\b",
        lower,
    ):
        return "Low"
    if DEFENSE_GOV_RE.search(lower):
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


def source_quality(job: JobPosting, text: str = "", category: str = "Unknown") -> str:
    source = normalize_space(job.source).lower()
    host = urlparse(job.apply_link).netloc.lower()
    combined = normalize_space(f"{job.source} {job.ats_provider} {job.apply_link} {text}").lower()
    source_basis = normalize_space(f"{job.source} {job.ats_provider} {job.apply_link}").lower()

    if any(needle in source or needle in host or needle in source_basis for needle in HIGH_QUALITY_ATS):
        return "High"
    if host.endswith("linkedin.com") or "linkedin.com/jobs" in combined:
        return "Medium-High"
    if host in LOW_QUALITY_HOSTS or LOW_QUALITY_SOURCE_RE.search(combined):
        return "Low"
    if "more jobs like this" in combined or "similar jobs" in combined:
        return "Low"
    if category == "Staffing-W2" and re.search(r"\b(w2|contract-to-hire|c2h|contract)\b", combined):
        return "Medium"
    if category == "Consulting" and re.search(r"\b(w2|contract-to-hire|c2h|contract)\b", combined):
        return "Medium"
    if "company_pages" in source or "careers" in host or "jobs." in host:
        return "Medium-High"
    if "serpapi" in source or "rapidapi" in source or "jsearch" in source:
        return "Medium"
    return "Medium"


def sponsor_signal(job: JobPosting, text: str = "") -> str:
    lower = normalize_space(f"{job.company} {text}").lower()
    if sponsor_history_match(job.company):
        return "Sponsor history"
    if SPONSOR_NEGATIVE_RE.search(lower):
        return "Negative"
    if SPONSOR_POSITIVE_RE.search(lower):
        return "E-Verify/STEM-friendly"
    return "Unknown"


@lru_cache(maxsize=1)
def sponsor_companies() -> set[str]:
    path = Path("sponsor_data.csv")
    if not path.exists():
        return set()
    companies: set[str] = set()
    try:
        with path.open(newline="", encoding="utf-8-sig") as handle:
            reader = csv.DictReader(handle)
            for row in reader:
                values = [str(value or "") for value in row.values()]
                if not values:
                    continue
                companies.add(_company_token(values[0]))
    except Exception:
        return set()
    return {company for company in companies if company}


def sponsor_history_match(company: str) -> bool:
    token = _company_token(company)
    return bool(token and token in sponsor_companies())


def _company_token(value: str) -> str:
    text = normalize_space(value).lower()
    text = re.sub(r"\b(inc|llc|ltd|corp|corporation|company|co)\b\.?", "", text)
    return re.sub(r"[^a-z0-9]+", "", text)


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


def risk_flags(
    job: JobPosting,
    text: str,
    category: str,
    source_quality_value: str | None = None,
    sponsor_signal_value: str | None = None,
) -> list[str]:
    lower = text.lower()
    risks = []
    if category == "Top-tier tech":
        risks.append("top-tier/competitive")
    if category == "Unknown":
        risks.append("unknown employer category")
    if (source_quality_value or job.source_quality) == "Low":
        risks.append("aggregator-source")
    if (sponsor_signal_value or job.sponsor_signal) == "Negative":
        risks.append("No sponsorship")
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
