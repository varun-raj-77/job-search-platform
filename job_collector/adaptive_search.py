from __future__ import annotations

import csv
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .matcher import MatchResult
from .utils import normalize_space


@dataclass(frozen=True)
class CareerDNASignal:
    label: str
    patterns: tuple[str, ...]
    weight: int


@dataclass(frozen=True)
class LinkedInSearchInput:
    keyword: str
    location: str
    time_range: str


POSITIVE_SIGNALS = (
    CareerDNASignal("React", (r"\breact(?:\.js|js)?\b", r"\breact hooks\b"), 12),
    CareerDNASignal("TypeScript", (r"\btypescript\b",), 10),
    CareerDNASignal(
        "frontend architecture",
        (
            r"\bfront[- ]?end architecture\b",
            r"\barchitect(?:ing)? scalable ui\b",
            r"\bfrontend patterns\b",
            r"\bfront[- ]?end libraries and tooling\b",
            r"\bdesign patterns\b",
        ),
        10,
    ),
    CareerDNASignal(
        "product engineering",
        (
            r"\bproduct development\b",
            r"\bproduct engineer(?:ing)?\b",
            r"\bproduct owners?\b",
            r"\buser-facing\b",
            r"\bcustomer pain points\b",
        ),
        9,
    ),
    CareerDNASignal(
        "reusable components",
        (
            r"\breusable (?:ui )?components?\b",
            r"\bcomponent librar(?:y|ies)\b",
            r"\bui components?\b",
            r"\bux consistency\b",
            r"\bdesign system\b",
        ),
        9,
    ),
    CareerDNASignal("performance", (r"\bperformant\b", r"\bperformance\b", r"\boptimization\b", r"\bscalab(?:le|ility)\b"), 8),
    CareerDNASignal(
        "API integration",
        (
            r"\brest(?:ful)? apis?\b",
            r"\bapi integration\b",
            r"\bintegrat(?:e|ing|ion) (?:with )?(?:restful )?apis?\b",
            r"\bgraphql\b",
            r"\bbackend api\b",
            r"\bthird-party apis?\b",
        ),
        8,
    ),
    CareerDNASignal(
        "design/product collaboration",
        (
            r"\bcollaborat(?:e|ion).*design",
            r"\bdesigners?\b",
            r"\bproduct managers?\b",
            r"\bcross-functional\b",
            r"\bproduct owners?\b",
        ),
        7,
    ),
    CareerDNASignal(
        "SaaS/product company",
        (r"\bsaas\b", r"\bplatform\b", r"\bweb-based application\b", r"\bproduct development\b", r"\bapp\b"),
        6,
    ),
    CareerDNASignal(
        "AI/devtools/fintech/insurtech/education/geospatial products",
        (
            r"\bai\b",
            r"\bartificial intelligence\b",
            r"\bmachine learning\b",
            r"\bdev ?tools?\b",
            r"\bdeveloper tooling\b",
            r"\bfintech\b",
            r"\bfinancial\b",
            r"\binsurtech\b",
            r"\binsurance\b",
            r"\bedtech\b",
            r"\beducation\b",
            r"\bk-12\b",
            r"\bgeospatial\b",
            r"\bgis\b",
        ),
        6,
    ),
)

NEGATIVE_SIGNALS = (
    CareerDNASignal("clearance required", (r"\bclearance\b", r"\bsecret clearance\b", r"\btop secret\b", r"\bts/sci\b"), -35),
    CareerDNASignal(
        "no sponsorship",
        (
            r"\bnot able to provide visa sponsorship\b",
            r"\bwithout the need for sponsorship\b",
            r"\bsponsorship .* not available\b",
            r"\bno sponsorship\b",
            r"\bmust be currently authorized\b",
        ),
        -30,
    ),
    CareerDNASignal(
        "government/no sponsorship",
        (
            r"\bdepartment of transportation\b",
            r"\bstate of [a-z]+\b",
            r"\bpublic sector\b",
            r"\bfederal contractor\b",
            r"\bgovernment\b",
        ),
        -18,
    ),
    CareerDNASignal(
        "staffing/vendor",
        (
            r"\bstaffing\b",
            r"\brecruiting (?:firm|solutions|services)\b",
            r"\btalent group\b",
            r"\btalent services\b",
            r"\bit solutions and consulting\b",
            r"\bconsulting for various clients\b",
            r"\bcybercoders\b",
            r"\blasalle network\b",
            r"\btata consultancy services\b",
        ),
        -20,
    ),
    CareerDNASignal(
        "contract-only",
        (
            r"(?m)^\s*contract\s*$",
            r"\bjob type is contract\b",
            r"\bcontract[- ]only\b",
            r"\bcontract role\b",
            r"\bcontract position\b",
            r"\b\$\d{2,3}/hr\b",
            r"\b\$\d+\s+daily\b",
        ),
        -18,
    ),
    CareerDNASignal(
        "React Native/mobile-heavy",
        (r"\breact native\b", r"\bios\b", r"\bandroid\b", r"\bmobile applications?\b", r"\bcross-platform mobile\b"),
        -24,
    ),
    CareerDNASignal(".NET/Blazor", (r"(?<![A-Za-z0-9])\.net(?![A-Za-z0-9])", r"\bc#\b", r"\bblazor\b", r"\boracle forms\b"), -22),
    CareerDNASignal(
        "pure legacy/maintenance",
        (r"\blegacy codebase\b", r"\bmaintain and enhance existing applications\b", r"\bmaintenance\b", r"\boracle forms\b"),
        -12,
    ),
    CareerDNASignal(
        "vague consulting roles",
        (r"\bconsulting services\b", r"\bvarious clients\b", r"\btrusted federal contractor\b", r"\bjobid: linkedin\b"),
        -12,
    ),
)

LOCATIONS = ("United States", "Remote", "New York", "San Francisco", "Austin", "Seattle")


def adaptive_search_enabled(env: dict[str, str]) -> bool:
    return env.get("ENABLE_ADAPTIVE_SEARCH", "").strip().lower() in {"1", "true", "yes", "on"}


def generate_linkedin_search_inputs(
    *,
    time_range: str,
    max_queries: int,
    profile_path: str | Path = "career_dna_profile.md",
    seed_path: str | Path = "career_dna_seed_jobs.csv",
) -> list[LinkedInSearchInput]:
    seed_rows = _read_csv(Path(seed_path))
    profile_text = Path(profile_path).read_text(encoding="utf-8", errors="replace") if Path(profile_path).exists() else ""
    active_positive, _active_negative = active_signals(seed_rows)
    keywords = _generate_keywords(seed_rows, profile_text, active_positive)
    inputs: list[LinkedInSearchInput] = []
    for index, keyword in enumerate(keywords):
        if len(inputs) >= max_queries:
            break
        inputs.append(
            LinkedInSearchInput(
                keyword=keyword,
                location=LOCATIONS[index % len(LOCATIONS)],
                time_range=time_range,
            )
        )
    return inputs


def active_signals(seed_rows: list[dict[str, str]] | None = None) -> tuple[list[CareerDNASignal], list[CareerDNASignal]]:
    rows = seed_rows if seed_rows is not None else _read_csv(Path("career_dna_seed_jobs.csv"))
    positive_labels: Counter[str] = Counter()
    negative_labels: Counter[str] = Counter()
    for row in rows:
        classification = row.get("Classification", "")
        if classification != "Negative / Avoid":
            positive_labels.update(_split_signals(row.get("Positive Signals", "")))
        if classification != "Positive Fit":
            negative_labels.update(_split_signals(row.get("Negative Signals", "")))
    return (
        [signal for signal in POSITIVE_SIGNALS if positive_labels[signal.label] > 0],
        [signal for signal in NEGATIVE_SIGNALS if negative_labels[signal.label] > 0],
    )


def career_dna_score(match: MatchResult) -> int:
    active_positive, active_negative = active_signals()
    score, _positive, negative = _score_text(_match_text(match), active_positive, active_negative)
    hard_negative = {
        "clearance required",
        "no sponsorship",
        "government/no sponsorship",
        "React Native/mobile-heavy",
        ".NET/Blazor",
    }
    if any(label in hard_negative for label in negative):
        score = min(score, -20)
    return score


def career_dna_ranking_adjustment(match: MatchResult, quality_assessment: object | None) -> int:
    score = career_dna_score(match)
    if score <= -20:
        return max(score, -35)
    classification = getattr(quality_assessment, "classification", "")
    if classification == "Good" and score >= 20:
        return min(score, 25)
    return 0


def _read_csv(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def _split_signals(value: str) -> list[str]:
    return [normalize_space(part) for part in str(value or "").split(";") if normalize_space(part)]


def _matches(signal: CareerDNASignal, text: str) -> bool:
    return any(re.search(pattern, text, flags=re.IGNORECASE | re.DOTALL) for pattern in signal.patterns)


def _score_text(
    text: str,
    active_positive: Iterable[CareerDNASignal],
    active_negative: Iterable[CareerDNASignal],
) -> tuple[int, list[str], list[str]]:
    positive = [signal for signal in active_positive if _matches(signal, text)]
    negative = [signal for signal in active_negative if _matches(signal, text)]
    return (
        sum(signal.weight for signal in positive) + sum(signal.weight for signal in negative),
        [signal.label for signal in positive],
        [signal.label for signal in negative],
    )


def _match_text(match: MatchResult) -> str:
    job = match.job
    return normalize_space(
        " ".join(
            [
                job.company,
                job.title,
                job.location,
                job.employment_type,
                job.source,
                job.description,
                job.employer_category,
                job.opt_practicality,
                job.sponsor_signal,
                match.match_reason,
                match.risk_flags,
            ]
        )
    )


def _generate_keywords(
    seed_rows: list[dict[str, str]],
    profile_text: str,
    active_positive: list[CareerDNASignal],
) -> list[str]:
    active_labels = {signal.label for signal in active_positive}
    title_counts = Counter(
        _canonical_title(row.get("Job Title", ""))
        for row in seed_rows
        if row.get("Classification") == "Positive Fit"
    )
    candidates: list[tuple[str, int]] = []

    def add(keyword: str, score: int) -> None:
        if keyword and keyword not in {item[0] for item in candidates}:
            candidates.append((keyword, score))

    for title, count in title_counts.most_common():
        add(title, 100 + count)

    if {"React", "TypeScript"} <= active_labels:
        add("React TypeScript Engineer", 95)
        add("TypeScript Frontend Engineer", 93)
        add("React TypeScript Product Engineer", 92)
    if "frontend architecture" in active_labels:
        add("Frontend Platform Engineer", 90)
        add("Web Platform Engineer", 88)
    if "product engineering" in active_labels:
        add("Product Engineer Frontend", 89)
        add("Software Engineer Frontend", 87)
    if "reusable components" in active_labels or "design/product collaboration" in active_labels:
        add("Design Systems Engineer", 86)
        add("UI Software Engineer", 85)
        add("UI Engineer", 84)
    if "React" in active_labels:
        add("JavaScript Engineer React", 83)
        add("Frontend Engineer", 82)

    seed_blob = normalize_space(
        " ".join(row.get("Raw Excerpt", "") for row in seed_rows if row.get("Classification") == "Positive Fit")
    ).lower()
    profile_lower = profile_text.lower()
    domain_queries = [
        ("Frontend Engineer AI", " ai " in f" {seed_blob} " or "machine learning" in seed_blob),
        ("Frontend Engineer SaaS", "saas" in seed_blob or "platform" in seed_blob or "saas" in profile_lower),
        ("Frontend Engineer Developer Tools", "developer tooling" in seed_blob or "dev ops" in seed_blob or "tooling" in seed_blob),
        ("Frontend Engineer FinTech", "financial" in seed_blob or "fintech" in seed_blob),
        ("Frontend Engineer Healthcare", "health" in seed_blob or "medical" in seed_blob),
        ("Frontend Engineer Education", "k-12" in seed_blob or "education" in seed_blob or "school" in seed_blob),
        ("Frontend Engineer Geospatial", "geospatial" in seed_blob or "gis" in seed_blob),
    ]
    for keyword, present in domain_queries:
        if present:
            add(keyword, 80)

    for keyword in (
        "Frontend Engineer",
        "Software Engineer Frontend",
        "Frontend Developer",
        "Product Engineer Frontend",
        "UI Engineer",
    ):
        add(keyword, 50)
    return [keyword for keyword, _score in sorted(candidates, key=lambda item: (-item[1], item[0]))]


def _canonical_title(title: str) -> str:
    value = normalize_space(title)
    lower = value.lower()
    if "front end software engineer" in lower or "frontend software engineer" in lower:
        return "Software Engineer Frontend"
    if "software engineer" in lower and ("frontend" in lower or "front-end" in lower or "front end" in lower or "ui" in lower):
        return "Software Engineer Frontend"
    if "frontend engineer" in lower or "front-end engineer" in lower or "front end engineer" in lower:
        return "Frontend Engineer"
    if "frontend developer" in lower or "front-end developer" in lower or "front end developer" in lower:
        return "Frontend Developer"
    if "react" in lower and "developer" in lower:
        return "React Developer"
    if "web developer" in lower:
        return "Web Developer"
    if "full stack" in lower:
        return "Full Stack Developer"
    return value
