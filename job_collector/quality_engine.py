from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

from .matcher import MatchResult
from .utils import normalize_space


PRODUCT_COMPANIES = {
    "asana",
    "chime",
    "factory",
    "mercury",
    "pinterest",
    "sierra",
    "wispr flow",
}

US_REMOTE_RE = re.compile(r"\b(remote|united states|usa|u\.s\.|us)\b", re.I)
US_LOCATION_RE = re.compile(
    r"\b(united states|usa|u\.s\.|remote|"
    r"al|ak|az|ar|ca|co|ct|de|fl|ga|hi|id|il|in|ia|ks|ky|la|me|md|ma|mi|mn|ms|mo|mt|"
    r"ne|nv|nh|nj|nm|ny|nc|nd|oh|ok|or|pa|ri|sc|sd|tn|tx|ut|vt|va|wa|wv|wi|wy|dc)\b",
    re.I,
)
NON_US_RE = re.compile(
    r"\b(canada|toronto|vancouver|ontario|india|bengaluru|bangalore|hyderabad|pune|chennai|"
    r"mumbai|delhi|united kingdom|london|england|europe|emea|germany|berlin|france|paris|"
    r"netherlands|amsterdam|poland|warsaw|ireland|dublin|mexico|brazil|argentina|colombia|"
    r"australia|sydney|melbourne|singapore|philippines)\b",
    re.I,
)
VENDOR_RE = re.compile(
    r"\b(staffing|recruit(?:ing|ment)?|talent group|placement|consulting|consultant|solutions|"
    r"services|systems inc|technologies inc|motion recruitment|randstad|kforce|teksystems|"
    r"insight global|collabera|judge group|bcforward|akkodis|experis|brooksource|piper companies|"
    r"eliassen|beacon hill|robert half|creative circle|genesis10|apex systems|vaco|jobot|"
    r"cybercoders|synergisticit|kpg99|tata consultancy|tekfortune|aditi|cedent|inteletech|"
    r"quantam|ipolarity)\b",
    re.I,
)
SPAM_VENDOR_RE = re.compile(r"\b(hire feed|fetchjobs|fetchjobs\.co|codegeniusrecruit|quik hire|pirate staffing)\b", re.I)
CONTRACT_RE = re.compile(r"\b(contract|contractor|w2|c2c|corp[-\s]?to[-\s]?corp|temporary|temp|\$\d+/?hr)\b", re.I)
MOBILE_RE = re.compile(r"\b(react native|mobile|ios|android|swift|kotlin|flutter|xamarin)\b", re.I)
WEB_FRONTEND_RE = re.compile(
    r"\b(frontend|front[-\s]?end|web app|web application|react(?:\.js|js)?|typescript|javascript|"
    r"html|css|browser|single[-\s]?page|spa)\b",
    re.I,
)
DOTNET_RE = re.compile(r"\b(\.net|dotnet|blazor|c#|asp\.net|wpf|maui|xamarin)\b", re.I)
BACKEND_RE = re.compile(
    r"\b(backend|back[-\s]?end|java|jvm|spring|kafka|rabbitmq|cassandra|redis|microservices?|"
    r"kubernetes|devops|sre|data pipeline|distributed systems|golang)\b",
    re.I,
)


@dataclass(frozen=True)
class QualityAssessment:
    classification: str
    categories: tuple[str, ...] = ()
    hard_hide: bool = False
    demotion_penalty: int = 0
    reason: str = ""


@dataclass
class QualityGateResult:
    assessments: dict[int, QualityAssessment] = field(default_factory=dict)
    removed_count: int = 0
    demoted_count: int = 0
    good_count: int = 0
    risky_count: int = 0
    reject_count: int = 0
    removed_categories: Counter[str] = field(default_factory=Counter)


def assess_quality(matches: list[MatchResult]) -> QualityGateResult:
    title_counts = Counter(_title_key(match) for match in matches if _is_vendor(match))
    exact_counts = Counter(_company_title_key(match) for match in matches if _is_vendor(match))
    result = QualityGateResult()

    for match in matches:
        categories = _categories(match, title_counts, exact_counts)
        hard_hide = _hard_hide(match, categories)
        penalty = _demotion_penalty(match, categories, hard_hide)
        classification = _classification(categories, hard_hide)
        reason = _reason(categories, hard_hide, penalty)
        assessment = QualityAssessment(
            classification=classification,
            categories=tuple(categories),
            hard_hide=hard_hide,
            demotion_penalty=penalty,
            reason=reason,
        )
        result.assessments[id(match)] = assessment
        if hard_hide:
            result.removed_count += 1
            result.removed_categories.update(categories)
        elif penalty:
            result.demoted_count += 1

    return result


def visible_quality_counts(matches: list[MatchResult], assessments: dict[int, QualityAssessment]) -> Counter[str]:
    counts: Counter[str] = Counter()
    for match in matches:
        assessment = assessments.get(id(match))
        if assessment is None:
            counts["Good"] += 1
        else:
            counts[assessment.classification] += 1
    return counts


def _categories(
    match: MatchResult,
    title_counts: Counter[str],
    exact_counts: Counter[str],
) -> list[str]:
    job = match.job
    text = _text(match)
    title = normalize_space(job.title)
    location = normalize_space(job.location)
    categories: list[str] = []

    if _non_us(job):
        categories.append("non_us")
    if _mobile_only(match):
        categories.append("mobile_react_native")
    if DOTNET_RE.search(text):
        categories.append("dotnet_blazor")
    if SPAM_VENDOR_RE.search(text):
        categories.append("staffing_vendor")
        categories.append("vendor_spam")
    elif _is_vendor(match):
        categories.append("staffing_vendor")
    if _contract_only(match):
        categories.append("contract_only")
    if _backend_heavy_weak_frontend(match):
        categories.append("backend_heavy")
    if _weak_opt(match, categories):
        categories.append("weak_opt")
    if _is_vendor(match) and (title_counts[_title_key(match)] > 1 or exact_counts[_company_title_key(match)] > 1):
        categories.append("duplicate_vendor")

    return _ordered_unique(categories)


def _hard_hide(match: MatchResult, categories: list[str]) -> bool:
    company = match.job.company.strip().lower()
    if company in PRODUCT_COMPANIES and categories == ["contract_only"]:
        return False
    return any(
        category in categories
        for category in (
            "non_us",
            "mobile_react_native",
            "dotnet_blazor",
            "vendor_spam",
            "duplicate_vendor",
        )
    )


def _demotion_penalty(match: MatchResult, categories: list[str], hard_hide: bool) -> int:
    if hard_hide:
        return 0
    penalty = 0
    if "contract_only" in categories:
        penalty += 18
    if "staffing_vendor" in categories:
        penalty += 16
    if "backend_heavy" in categories:
        penalty += 12
    if "weak_opt" in categories:
        penalty += 10
    return penalty


def _classification(categories: list[str], hard_hide: bool) -> str:
    if hard_hide:
        return "Reject"
    if categories:
        return "Risky"
    return "Good"


def _reason(categories: list[str], hard_hide: bool, penalty: int) -> str:
    if not categories:
        return "quality_good"
    prefix = "quality_reject" if hard_hide else f"quality_demoted:{penalty}"
    return f"{prefix}:{','.join(categories)}"


def _non_us(job) -> bool:
    location = normalize_space(job.location)
    if not location:
        return False
    if NON_US_RE.search(location):
        return not (job.work_mode == "Remote" and US_REMOTE_RE.search(location))
    return not US_LOCATION_RE.search(location)


def _mobile_only(match: MatchResult) -> bool:
    title = normalize_space(match.job.title)
    text = _text(match)
    if re.search(r"\b(react native|mobile|ios|android)\b", title, re.I):
        return True
    if MOBILE_RE.search(text) and not WEB_FRONTEND_RE.search(text.replace("react native", "")):
        return True
    if "react native" in text.lower() and "frontend" not in text.lower() and "web" not in text.lower():
        return True
    return False


def _contract_only(match: MatchResult) -> bool:
    job = match.job
    return job.employment_type.lower().startswith("contract") or bool(CONTRACT_RE.search(_text(match)))


def _backend_heavy_weak_frontend(match: MatchResult) -> bool:
    text = _text(match)
    if not BACKEND_RE.search(text):
        return False
    return match.title_score < 35 or not WEB_FRONTEND_RE.search(match.job.title)


def _weak_opt(match: MatchResult, categories: list[str]) -> bool:
    opt = match.job.opt_practicality.lower()
    sponsor = match.job.sponsor_signal.lower()
    risk = match.risk_flags.lower()
    if opt in {"low", "reject"}:
        return True
    if "no sponsorship" in sponsor or "citizenship" in risk:
        return True
    return opt in {"unknown", ""} and any(category in categories for category in ("staffing_vendor", "contract_only"))


def _is_vendor(match: MatchResult) -> bool:
    job = match.job
    text = " ".join([job.company, job.source, job.apply_link, job.description[:500]])
    return job.employer_category in {"Staffing-W2", "Consulting"} or bool(VENDOR_RE.search(text))


def _text(match: MatchResult) -> str:
    job = match.job
    return " ".join(
        [
            job.company,
            job.title,
            job.location,
            job.employment_type,
            job.source,
            job.apply_link,
            job.description[:1200],
            match.risk_flags,
            match.match_reason,
        ]
    )


def _title_key(match: MatchResult) -> str:
    title = re.sub(r"\b(remote|hybrid|onsite|contract|w2|full time|full-time)\b", " ", match.job.title, flags=re.I)
    return re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()


def _company_title_key(match: MatchResult) -> str:
    company = re.sub(r"[^a-z0-9]+", " ", match.job.company.lower()).strip()
    return f"{company}|{_title_key(match)}"


def _ordered_unique(categories: list[str]) -> list[str]:
    order = [
        "staffing_vendor",
        "contract_only",
        "mobile_react_native",
        "non_us",
        "backend_heavy",
        "dotnet_blazor",
        "weak_opt",
        "duplicate_vendor",
        "vendor_spam",
    ]
    values = set(categories)
    return [category for category in order if category in values]
