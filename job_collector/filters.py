from __future__ import annotations

import re
from datetime import datetime
from typing import Iterable
from urllib.parse import urlparse

from .models import JobPosting
from .utils import normalize_space


US_STATE_NAMES = {
    "alabama",
    "alaska",
    "arizona",
    "arkansas",
    "california",
    "colorado",
    "connecticut",
    "delaware",
    "florida",
    "georgia",
    "hawaii",
    "idaho",
    "illinois",
    "indiana",
    "iowa",
    "kansas",
    "kentucky",
    "louisiana",
    "maine",
    "maryland",
    "massachusetts",
    "michigan",
    "minnesota",
    "mississippi",
    "missouri",
    "montana",
    "nebraska",
    "nevada",
    "new hampshire",
    "new jersey",
    "new mexico",
    "new york",
    "north carolina",
    "north dakota",
    "ohio",
    "oklahoma",
    "oregon",
    "pennsylvania",
    "rhode island",
    "south carolina",
    "south dakota",
    "tennessee",
    "texas",
    "utah",
    "vermont",
    "virginia",
    "washington",
    "west virginia",
    "wisconsin",
    "wyoming",
    "district of columbia",
}

US_STATE_CODES = {
    "AL",
    "AK",
    "AZ",
    "AR",
    "CA",
    "CO",
    "CT",
    "DE",
    "FL",
    "GA",
    "HI",
    "ID",
    "IL",
    "IN",
    "IA",
    "KS",
    "KY",
    "LA",
    "ME",
    "MD",
    "MA",
    "MI",
    "MN",
    "MS",
    "MO",
    "MT",
    "NE",
    "NV",
    "NH",
    "NJ",
    "NM",
    "NY",
    "NC",
    "ND",
    "OH",
    "OK",
    "OR",
    "PA",
    "RI",
    "SC",
    "SD",
    "TN",
    "TX",
    "UT",
    "VT",
    "VA",
    "WA",
    "WV",
    "WI",
    "WY",
    "DC",
}

HIGH_PRIORITY_TITLE_PATTERNS = [
    r"\bfront[\s-]?end\b",
    r"\bfrontend\b",
    r"\breact\b",
    r"\bui engineer\b",
    r"\bui developer\b",
    r"\bweb developer\b",
    r"\bjavascript\b",
    r"\bjs developer\b",
    r"\btypescript\b",
    r"\breact native\b",
]

MEDIUM_PRIORITY_TITLE_PATTERNS = [
    r"\bsoftware engineer\b",
    r"\bsoftware developer\b",
    r"\bfull[\s-]?stack\b",
    r"\bfullstack\b",
]

RECOVERABLE_TITLE_PATTERNS = [
    r"\bearly career react ui developer\b",
    r"\bjunior full[\s-]?stack ui developer\b",
    r"\bremote ui developer\b",
    r"\bui angular developer\b",
    r"\bui software engineer\b",
    r"\bjavascript engineer\b",
    r"\btypescript engineer\b",
    r"\bproduct engineer\b",
    r"\bapplication developer\b",
    r"\bweb application developer\b",
    r"\bclient engineer\b",
    r"\bfrontend software engineer\b",
    r"\bfront[\s-]?end software engineer\b",
    r"\bsoftware engineer\b.*\b(ui|front[\s-]?end|frontend|web|react)\b",
    r"\bsoftware developer\b.*\b(web|react|ui|front[\s-]?end|frontend)\b",
    r"\b(ui|front[\s-]?end|frontend|web|react)\b.*\bsoftware engineer\b",
]

HARD_TITLE_EXCLUSION_PATTERNS = [
    r"\bsenior\b",
    r"\bsr\.?\b",
    r"\bstaff\b",
    r"\bprincipal\b",
    r"\blead\b",
    r"\bmanager\b",
    r"\bdirector\b",
    r"\bbackend\b",
    r"\bback[-\s]?end\b",
    r"\bdata engineer\b",
    r"\bdevops\b",
    r"\bsre\b",
    r"\bsite reliability\b",
    r"\bsecurity\b",
    r"\binfrastructure\b",
    r"\bsalesforce\b",
    r"\bsap\b",
    r"\bservicenow\b",
    r"\banaplan\b",
    r"\bc2c\b",
    r"\bclearance\b",
    r"\bwordpress\b",
    r"\bshopify\b",
    r"\bcrm\b",
    r"\bunity\b",
    r"\bmodel routing\b",
    r"\binference\b",
    r"\bdistributed systems\b",
    r"\btraffic\b",
    r"\bhiring immediately\b",
]

CONTRACT_TITLE_PATTERNS = [
    r"\bw2\b.*\b(react|front[\s-]?end|frontend|ui|software)\b",
    r"\b(contract|contract[-\s]?to[-\s]?hire|c2h)\b.*\b(react|front[\s-]?end|frontend|ui|software)\b",
    r"\b(react|front[\s-]?end|frontend|ui|software)\b.*\b(contract|contract[-\s]?to[-\s]?hire|c2h|w2)\b",
]

FRONTEND_HEAVY_PATTERNS = [
    r"\bfront[\s-]?end\b",
    r"\bfrontend\b",
    r"\breact\b",
    r"\bjavascript\b",
    r"\bjs\b",
    r"\btypescript\b",
    r"\bnext\.?js\b",
    r"\bangular\b",
    r"\bvue\b",
    r"\bhtml\b",
    r"\bcss\b",
    r"\bui\b",
    r"\bweb\b",
]

MALFORMED_TITLE_PATTERNS = [
    r"javascript\s*:",
    r"return false",
    r"cookie",
    r"<[^>]+>",
    r"&lt;|&gt;",
    r"\b(script|noscript|iframe|style)\b",
    r"\b(skip to|privacy policy|terms of use|all jobs|job alert|sign in|log in|menu|navigation)\b",
]

TITLE_NOISE_PATTERNS = [
    r"\bdata\b",
    r"\bdata migration\b",
    r"\bdata automation\b",
    r"\bquery\b",
    r"\bagent\b",
    r"\bagents\b",
    r"\bplatform\b",
    r"\bmobile\b",
    r"\bcellular\b",
    r"\bautonomous\b",
    r"\bfreight\b",
]

EXCLUDE_PATTERNS = [
    r"\bvolunteer\b",
    r"\bunpaid\b",
    r"\bcommission[-\s]?only\b",
    r"\b10\+?\s*\+?\s*years\b",
    r"\bclearance required\b",
    r"\bactive clearance\b",
]

VISIBLE_STALE_PATTERNS = [
    r"\b30\+?\s*days?\s*ago\b",
    r"\b([1-9]|1[0-2])\s+months?\s+ago\b",
    r"\bposted\s+over\s+30\s+days?\s+ago\b",
    r"\bexpired\b",
    r"\bno longer accepting applications\b",
    r"\b(this job|this position|this role|posting|applications?)\s+(is\s+)?closed\b",
]

C2C_PATTERNS = [
    r"\bc2c only\b",
    r"\bcorp[-\s]?to[-\s]?corp only\b",
    r"\bno w2\b",
]

CITIZENSHIP_PATTERNS = [
    r"\bcandidates?\s+must\s+be\s+(an?\s+)?u\.?s\.?\s+citizens?\b",
    r"\bu\.?s\.?\s+citizens?\s+only\b",
]

CLEARANCE_PATTERNS = [
    r"\bsecurity\s+clearance\s+required\b",
    r"\bactive\s+clearance\s+required\b",
    r"\bclearance\s+required\b",
]

SENIORITY_TITLE_PATTERNS = [
    r"\bsenior\b",
    r"\bsr\.?\b",
    r"\bstaff\b",
    r"\bprincipal\b",
    r"\blead\b",
    r"\bmanager\b",
    r"\bdirector\b",
    r"\barchitect\b",
]

ALWAYS_NON_TARGET_TITLE_PATTERNS = [
    r"\bintern(ship)?\b",
    r"\bapprentice(ship)?\b",
    r"\bqa\b",
    r"\bquality assurance\b",
    r"\bsite reliability\b",
    r"\bsre\b",
    r"\bdevops\b",
    r"\bsecurity\b",
    r"\bsecurity engineer\b",
    r"\bdata engineer\b",
    r"\bmachine learning\b",
    r"\bml\b",
    r"\bml engineer\b",
    r"\bai\b",
    r"\bai engineer\b",
    r"\bgenerative ai\b",
    r"\bembedded\b",
    r"\bfirmware\b",
    r"\bsalesforce\b",
    r"\bsap\b",
    r"\bservicenow\b",
    r"\bwordpress[-\s]?only\b",
    r"\bphp[-\s]?only\b",
]

CONDITIONAL_NON_TARGET_TITLE_PATTERNS = [
    r"\bbackend\b",
    r"\bback[-\s]?end\b",
    r"\binfrastructure\b",
    r"\bplatform\b",
    r"\bdata platform\b",
    r"\bdeveloper productivity\b",
    r"\bagents?\b",
    r"\bstorage\b",
    r"\bdistributed systems\b",
]

BACKEND_HEAVY_BODY_PATTERNS = [
    r"\bbackend\b",
    r"\bback[-\s]?end\b",
    r"\binfrastructure\b",
    r"\bdevops\b",
    r"\bsre\b",
    r"\bsite reliability\b",
    r"\bdata engineer\b",
    r"\bmachine learning\b",
    r"\bml engineer\b",
    r"\bsecurity engineer\b",
    r"\bembedded\b",
    r"\bfirmware\b",
    r"\bsalesforce\b",
    r"\bsap\b",
    r"\bservicenow\b",
]

TITLE_ONLY_EXCLUSION_KEYWORDS = {
    "senior",
    "sr",
    "architect",
    "principal",
    "staff",
    "lead",
    "manager",
    "director",
    "backend",
    "infrastructure",
    "devops",
    "data engineer",
    "machine learning",
    "ml engineer",
    "security engineer",
    "ios",
    "android",
    "embedded",
    "firmware",
    "salesforce",
    "sap",
    "servicenow",
    "wordpress-only",
    "php-only",
}


def infer_work_mode(location: str, text: str = "") -> str:
    combined = f"{location} {text}".lower()
    if re.search(r"\bhybrid\b", combined):
        return "Hybrid"
    if re.search(r"\b(remote|work from home|wfh)\b", combined):
        return "Remote"
    if location and location_looks_us(location):
        return "Onsite"
    return "Unknown"


def infer_employment_type(text: str = "") -> str:
    value = text.lower()
    if re.search(r"\b(contract[-\s]?to[-\s]?hire|c2h|right[-\s]?to[-\s]?hire)\b", value):
        return "Contract-to-hire"
    if re.search(r"\b(w2 contract|contractor|contract)\b", value):
        return "Contract"
    if re.search(r"\b(full[-\s]?time|permanent|regular)\b", value):
        return "Full-time"
    return "Unknown"


def contains_excluded_keyword(text: str, excluded_keywords: Iterable[str] = ()) -> bool:
    value = normalize_space(text).lower()
    if any(re.search(pattern, value) for pattern in EXCLUDE_PATTERNS):
        return True
    for keyword in excluded_keywords:
        cleaned = normalize_space(keyword).lower()
        if cleaned and cleaned in value:
            return True
    return False


def contains_config_exclusion(title: str, text: str, excluded_keywords: Iterable[str] = ()) -> bool:
    title_value = normalize_space(title).lower()
    text_value = normalize_space(text).lower()
    for keyword in excluded_keywords:
        cleaned = normalize_space(keyword).lower()
        if not cleaned:
            continue
        haystack = title_value if cleaned in TITLE_ONLY_EXCLUSION_KEYWORDS else text_value
        if cleaned and cleaned in haystack:
            return True
    return False


def contains_c2c_only(text: str) -> bool:
    value = normalize_space(text).lower()
    return any(re.search(pattern, value) for pattern in C2C_PATTERNS)


def contains_visible_staleness(text: str) -> bool:
    value = normalize_space(text).lower()
    return any(re.search(pattern, value) for pattern in VISIBLE_STALE_PATTERNS)


def contains_citizenship_required(text: str) -> bool:
    value = normalize_space(text).lower()
    return any(re.search(pattern, value) for pattern in CITIZENSHIP_PATTERNS)


def contains_clearance_required(text: str) -> bool:
    value = normalize_space(text).lower()
    return any(re.search(pattern, value) for pattern in CLEARANCE_PATTERNS)


def visible_page_rejection_reason(text: str) -> str:
    value = normalize_space(text).lower()
    if contains_visible_staleness(value):
        return "stale_visible_posting"
    if contains_citizenship_required(value):
        return "citizenship_required"
    if contains_clearance_required(value):
        return "clearance_required"
    return ""


def contains_seniority_title(title: str) -> bool:
    value = normalize_space(title).lower()
    return any(re.search(pattern, value) for pattern in SENIORITY_TITLE_PATTERNS)


def is_malformed_title(title: str) -> bool:
    value = normalize_space(title)
    lower = value.lower()
    if len(value) < 3 or len(value) > 120:
        return True
    if value.count(";") >= 1 or value.count("{") or value.count("}"):
        return True
    if re.search(r"https?://|www\.", lower):
        return True
    return any(re.search(pattern, lower) for pattern in MALFORMED_TITLE_PATTERNS)


def _matches_any(patterns: Iterable[str], text: str) -> bool:
    return any(re.search(pattern, text) for pattern in patterns)


def matches_recoverable_title(title: str) -> bool:
    return _matches_any(RECOVERABLE_TITLE_PATTERNS, normalize_space(title).lower())


def has_hard_title_exclusion(title: str) -> bool:
    return _matches_any(HARD_TITLE_EXCLUSION_PATTERNS, normalize_space(title).lower())


def is_clean_recoverable_title(title: str, excluded_keywords: Iterable[str] = ()) -> bool:
    title_text = normalize_space(title).lower()
    return (
        matches_recoverable_title(title_text)
        and not has_hard_title_exclusion(title_text)
        and not contains_excluded_keyword(title_text, ())
        and not contains_config_exclusion(title_text, title_text, excluded_keywords)
    )


def has_frontend_signal(text: str) -> bool:
    value = normalize_space(text).lower()
    return _matches_any(FRONTEND_HEAVY_PATTERNS, value)


def _frontend_signal_count(text: str) -> int:
    value = normalize_space(text).lower()
    return sum(1 for pattern in FRONTEND_HEAVY_PATTERNS if re.search(pattern, value))


def _is_contract_software_title(title_text: str, combined: str) -> bool:
    contract_signal = re.search(r"\b(contract|contract[-\s]?to[-\s]?hire|c2h|w2|contractor)\b", title_text)
    if contract_signal and (
        _matches_any(HIGH_PRIORITY_TITLE_PATTERNS, title_text)
        or _matches_any(MEDIUM_PRIORITY_TITLE_PATTERNS, title_text)
    ):
        return True
    if _matches_any(MEDIUM_PRIORITY_TITLE_PATTERNS, title_text) and re.search(
        r"\b(contract|contract[-\s]?to[-\s]?hire|c2h|w2)\b", combined
    ):
        return True
    return False


def _has_non_target_title(title_text: str, combined: str) -> bool:
    if "react native" not in title_text and _matches_any([r"\bios\b", r"\bandroid\b"], title_text):
        return True
    if _matches_any(ALWAYS_NON_TARGET_TITLE_PATTERNS, title_text):
        return True
    if "react native" not in title_text and re.search(r"\bmobile\b", title_text):
        return True
    if _matches_any(TITLE_NOISE_PATTERNS, title_text) and not _matches_any(HIGH_PRIORITY_TITLE_PATTERNS, title_text):
        return True
    if _matches_any(CONDITIONAL_NON_TARGET_TITLE_PATTERNS, title_text) and not has_frontend_signal(combined):
        return True
    return False


def _is_generic_software_title(title_text: str) -> bool:
    if not re.search(r"\bsoftware (engineer|developer)\b", title_text):
        return False
    if _matches_any(HIGH_PRIORITY_TITLE_PATTERNS, title_text):
        return False
    if re.search(r"\b(web|front[\s-]?end|frontend|react|ui|javascript|typescript)\b", title_text):
        return False
    if re.search(r"\bfull[\s-]?stack|fullstack\b", title_text):
        return False
    return True


def _compact(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.lower())


def _target_keyword_matches(title_text: str, target_keywords: Iterable[str]) -> bool:
    compact_title = _compact(title_text)
    for keyword in target_keywords:
        cleaned = normalize_space(keyword).lower()
        if not cleaned:
            continue
        if cleaned in title_text:
            return True
        if _compact(cleaned) and _compact(cleaned) in compact_title:
            return True
    return False


def role_matches(
    title: str,
    description: str = "",
    excluded_keywords: Iterable[str] = (),
    target_keywords: Iterable[str] = (),
) -> bool:
    title_text = normalize_space(title).lower()
    body_text = normalize_space(description).lower()
    combined = f"{title_text} {body_text}"

    if is_malformed_title(title):
        return False
    if has_hard_title_exclusion(title_text):
        return False
    if contains_excluded_keyword(combined, ()) and not is_clean_recoverable_title(title_text):
        return False
    if contains_config_exclusion(title_text, combined, excluded_keywords) and not is_clean_recoverable_title(
        title_text, excluded_keywords
    ):
        return False

    if _has_non_target_title(title_text, combined):
        return False

    if _matches_any(RECOVERABLE_TITLE_PATTERNS, title_text):
        if _matches_any(BACKEND_HEAVY_BODY_PATTERNS, combined) and not has_frontend_signal(combined):
            return False
        return True

    if _matches_any(HIGH_PRIORITY_TITLE_PATTERNS, title_text):
        return True

    if _is_contract_software_title(title_text, combined):
        return True

    if _matches_any(MEDIUM_PRIORITY_TITLE_PATTERNS, title_text):
        if has_frontend_signal(title_text):
            return True
        if _is_generic_software_title(title_text):
            if _matches_any(BACKEND_HEAVY_BODY_PATTERNS, body_text) and not has_frontend_signal(body_text):
                return False
            return True
        return _frontend_signal_count(body_text) >= 2

    if target_keywords:
        keyword_match = _target_keyword_matches(title_text, target_keywords)
        if not keyword_match:
            return False
        if _matches_any(MEDIUM_PRIORITY_TITLE_PATTERNS, title_text):
            return has_frontend_signal(combined) or _is_contract_software_title(title_text, combined)
        return True

    return False


def evaluate_job(
    job: JobPosting,
    since: datetime,
    excluded_keywords: Iterable[str] = (),
    target_keywords: Iterable[str] = (),
    *,
    include_contract: bool = True,
    include_unknown_employment_type: bool = True,
    include_unknown_posted_date: bool = True,
    exclude_senior_roles: bool = True,
    exclude_c2c_only: bool = True,
) -> tuple[bool, str]:
    combined = f"{job.title} {job.location} {job.employment_type} {job.description}"
    if not job.company or not job.title:
        return False, "missing company/title"
    if is_malformed_title(job.title):
        return False, "malformed title"
    if not job.apply_link or not has_working_link_shape(job.apply_link):
        return False, "missing apply link"
    if not job.posted_at and not include_unknown_posted_date:
        return False, "freshness"
    if job.posted_at and job.posted_at < since:
        return False, "freshness"
    if not location_looks_us(job.location):
        return False, "US/location"
    if contains_visible_staleness(combined) and "brightdata:linkedinjobs" not in job.source.lower():
        return False, "stale_visible_posting"
    if contains_citizenship_required(combined):
        return False, "citizenship_required"
    if contains_clearance_required(combined):
        return False, "clearance_required"
    if exclude_c2c_only and contains_c2c_only(combined):
        return False, "C2C-only"
    if has_hard_title_exclusion(job.title):
        return False, "title/role mismatch"
    if exclude_senior_roles and contains_seniority_title(job.title):
        return False, "seniority"
    excluded_hit = contains_excluded_keyword(combined, ()) or contains_config_exclusion(
        job.title, combined, excluded_keywords
    )
    if excluded_hit and not is_clean_recoverable_title(job.title, excluded_keywords):
        return False, "excluded keywords"
    if _has_non_target_title(job.title.lower(), combined.lower()):
        return False, "title/role mismatch"
    if not role_matches(job.title, job.description, (), target_keywords):
        return False, "title/role mismatch"
    if job.employment_type in {"Contract", "Contract-to-hire"} and not include_contract:
        return False, "employment type"
    if job.employment_type == "Unknown" and not include_unknown_employment_type:
        return False, "employment type"
    if job.employment_type not in {"Full-time", "Contract", "Contract-to-hire", "Unknown"}:
        return False, "employment type"
    return True, ""


def location_looks_us(location: str) -> bool:
    value = normalize_space(location)
    if not value:
        return False

    lower = value.lower()
    if any(token in lower for token in ["united states", "u.s.", "usa", "u.s.a.", " us ", "remote us", "remote, us"]):
        return True
    if lower in {"us", "u.s", "usa", "remote - us", "remote us", "remote, us"}:
        return True
    if "worldwide" in lower or "anywhere" in lower or "global" in lower:
        return False
    if "canada" in lower or "europe" in lower or "emea" in lower or "apac" in lower:
        return False
    if any(re.search(rf"\b{re.escape(state)}\b", lower) for state in US_STATE_NAMES):
        return True
    if re.search(r",\s*(" + "|".join(sorted(US_STATE_CODES)) + r")\b", value):
        return True
    if re.search(r"\b(" + "|".join(sorted(US_STATE_CODES)) + r")\s*,?\s*(United States|USA|US)\b", value):
        return True
    return False


def has_working_link_shape(url: str) -> bool:
    parsed = urlparse(url.strip())
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def job_is_eligible(
    job: JobPosting,
    since: datetime,
    excluded_keywords: Iterable[str] = (),
    target_keywords: Iterable[str] = (),
) -> bool:
    eligible, _ = evaluate_job(job, since, excluded_keywords, target_keywords)
    return eligible


def dedupe_key(job: JobPosting) -> str:
    parts = [job.company, job.title, job.location, job.apply_link]
    return "|".join(normalize_space(part).lower() for part in parts)
