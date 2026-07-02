from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from pathlib import Path

from .filters import (
    contains_citizenship_required,
    contains_clearance_required,
    contains_seniority_title,
    contains_visible_staleness,
)
from .models import CSV_COLUMNS, JobPosting
from .resume import ResumeProfile
from .utils import normalize_space


MATCH_COLUMNS = [
    *CSV_COLUMNS,
    "Match Score",
    "Selected Resume",
    "Decision",
    "Source Quality",
    "Sponsor Signal",
    "OPT Practicality",
    "Match Reason",
    "Risk Flags",
]

SCORE_BREAKDOWN_COLUMNS = [
    "Company",
    "Job Title",
    "Match Score",
    "Selected Resume",
    "Decision",
    "Title Score",
    "Skill Score",
    "Seniority Penalty",
    "Backend Penalty",
    "Domain Penalty",
    "Freshness Penalty",
    "Source Quality Penalty",
    "Source Quality",
    "Risk Flags",
    "Match Reason",
]

ALL_MATCHED_DEBUG_COLUMNS = [
    "Company",
    "Title",
    "URL",
    "Source",
    "Score",
    "Decision",
    "Selected Resume",
    "Risk Flags",
    "Match Reason",
    "Score Breakdown",
    "Why Hidden From jobs.csv",
]

FRONTEND_ROLE_RE = re.compile(
    r"\b(front[\s-]?end|frontend|react developer|react engineer|ui developer|ui engineer|web developer|javascript developer|typescript developer)\b",
    re.I,
)
SOFTWARE_SYSTEMS_RE = re.compile(r"\bsoftware (engineer|developer)\b|\bfull[\s-]?stack\b|\bfullstack\b", re.I)
FRONTEND_SKILL_RE = re.compile(r"\b(react|typescript|javascript|frontend|front[\s-]?end|ui|web|html|css|next\.?js|angular|vue)\b", re.I)
SYSTEMS_SKILL_RE = re.compile(r"\b(node|express|api|rest|graphql|mongodb|aws|docker|websocket|architecture|performance|workflow)\b", re.I)
FRONTEND_SYSTEM_TITLE_RE = re.compile(
    r"\bsoftware (engineer|developer)\b.*\b(front[\s-]?end|frontend|ui|web|react)\b|"
    r"\b(front[\s-]?end|frontend|ui|web|react)\b.*\bsoftware (engineer|developer)\b",
    re.I,
)
EARLY_CAREER_RE = re.compile(r"\b(early career|entry level|entry-level|junior|new grad|associate|university graduate)\b", re.I)
SENIORITY_TITLE_RE = re.compile(
    r"\b(engineer\s+iii|software engineer\s+3|senior|sr\.?|staff|principal|lead|manager|director|architect)\b",
    re.I,
)
HARD_MISMATCH_TITLE_RE = re.compile(
    r"\b(backend|back[-\s]?end|data engineer|devops|sre|security|infrastructure|embedded|firmware|salesforce|sap|servicenow|ios|android)\b",
    re.I,
)
FRONTEND_CORE_RE = re.compile(r"\b(react(?:\.js|js)?|front[\s-]?end|frontend)\b", re.I)
FRONTEND_SIGNAL_RE = re.compile(r"\b(react|typescript|javascript|front[\s-]?end|frontend|ui|web|html|css|next\.?js|angular|vue)\b", re.I)
DESIGN_HEAVY_RE = re.compile(
    r"\b(figma|prototype|prototyping|wireframe|hci|user interviews?|ux research|visual design|interaction design|design systems?)\b",
    re.I,
)
CREDIT_RISK_SUPPORT_RE = re.compile(r"\b(credit cards?|banking|risk|support experience)\b", re.I)
GENERIC_WEB_DEVELOPER_RE = re.compile(r"\bweb developer\b", re.I)
STRONG_FRONTEND_JD_RE = re.compile(
    r"\b(react|typescript|frontend engineering|component architecture|single[-\s]?page app|spa)\b|"
    r"\bjavascript\b.{0,80}\b(component|spa|single[-\s]?page|frontend)\b",
    re.I,
)
CMS_MARKETING_RE = re.compile(
    r"\b(drupal|aem|adobe experience manager|wordpress|php|salesforce marketing cloud|crm|google analytics|gtm|conversion tracking|marketing automation)\b",
    re.I,
)

BACKEND_HEAVY_PATTERNS = {
    "java/jvm": r"\b(java|jvm)\b",
    "spring": r"\bspring\b",
    "kafka": r"\bkafka\b",
    "rabbitmq": r"\brabbitmq\b",
    "cassandra": r"\bcassandra\b",
    "redis": r"\bredis\b",
    "linux/bash": r"\b(linux|bash|shell scripting)\b",
    "tomcat": r"\btomcat\b",
    "bigquery": r"\bbigquery\b",
    "hadoop": r"\bhadoop\b",
    "scala": r"\bscala\b",
    "kubernetes": r"\b(kubernetes|k8s)\b",
    "aws-heavy backend": r"\baws\b.{0,80}\b(backend|microservices|lambda|ecs|sqs|dynamodb|cloud)\b|\b(backend|microservices)\b.{0,80}\baws\b",
    "microservices-only": r"\bmicroservices?\b",
    "data pipeline": r"\bdata pipelines?\b",
}

TECH_ALIASES = {
    "react native": ["react native"],
    "react": ["react", "react.js", "reactjs"],
    "next.js": ["next.js", "nextjs", "next"],
    "typescript": ["typescript", "ts"],
    "javascript": ["javascript", "js"],
    "frontend": ["frontend", "front end", "front-end"],
    "ui": ["ui", "user interface"],
    "web": ["web"],
    "node.js": ["node.js", "nodejs", "node"],
    "express": ["express", "express.js"],
    "graphql": ["graphql"],
    "rest": ["rest", "rest api", "restful"],
    "mongodb": ["mongodb", "mongo"],
    "aws": ["aws", "lambda", "s3"],
    "docker": ["docker"],
    "websocket": ["websocket", "socket.io"],
    "jest": ["jest"],
    "react testing library": ["react testing library", "rtl"],
    "tailwind": ["tailwind"],
    "html": ["html"],
    "css": ["css"],
    "angular": ["angular"],
    "vue": ["vue"],
    "python": ["python"],
    "java": ["java"],
    ".net": [".net", "asp.net", "c#"],
    "spring": ["spring"],
    "kafka": ["kafka"],
    "redis": ["redis"],
    "kubernetes": ["kubernetes", "k8s"],
}


@dataclass(frozen=True)
class MatchResult:
    job: JobPosting
    match_score: int
    selected_resume: str
    decision: str
    match_reason: str
    risk_flags: str
    title_score: int = 0
    skill_score: int = 0
    seniority_penalty: int = 0
    backend_penalty: int = 0
    domain_penalty: int = 0
    freshness_penalty: int = 0
    source_quality_penalty: int = 0

    def csv_row(self) -> dict[str, str]:
        row = self.job.csv_row()
        row.update(
            {
                "Match Score": str(self.match_score),
                "Selected Resume": self.selected_resume,
                "Decision": self.decision,
                "Source Quality": self.job.source_quality,
                "Sponsor Signal": self.job.sponsor_signal,
                "OPT Practicality": self.job.opt_practicality,
                "Match Reason": self.match_reason,
                "Risk Flags": self.risk_flags,
            }
        )
        return row

    def score_breakdown_row(self) -> dict[str, str]:
        return {
            "Company": self.job.company,
            "Job Title": self.job.title,
            "Match Score": str(self.match_score),
            "Selected Resume": self.selected_resume,
            "Decision": self.decision,
            "Title Score": str(self.title_score),
            "Skill Score": str(self.skill_score),
            "Seniority Penalty": str(self.seniority_penalty),
            "Backend Penalty": str(self.backend_penalty),
            "Domain Penalty": str(self.domain_penalty),
            "Freshness Penalty": str(self.freshness_penalty),
            "Source Quality Penalty": str(self.source_quality_penalty),
            "Source Quality": self.job.source_quality,
            "Risk Flags": self.risk_flags,
            "Match Reason": self.match_reason,
        }


def match_jobs(jobs: list[JobPosting], resumes: dict[str, ResumeProfile]) -> list[MatchResult]:
    return [match_job(job, resumes) for job in jobs]


def match_job(job: JobPosting, resumes: dict[str, ResumeProfile]) -> MatchResult:
    selected = select_resume(job)
    profile = resumes.get(selected) or next(iter(resumes.values()))
    text = normalize_space(f"{job.title} {job.description}").lower()
    title = normalize_space(job.title).lower()
    required = _mentioned_skills(text)
    matched = sorted(skill for skill in required if _resume_has_skill(profile, skill))
    missing = sorted(skill for skill in required if skill not in matched)

    title_score = _title_score(job)
    skill_score = _skill_score(text, matched, profile, selected)
    seniority_penalty = 0
    backend_penalty = 0
    domain_penalty = min(len(missing) * 4, 18)
    freshness_penalty = 0
    source_quality_penalty = _source_quality_penalty(job)
    caps: list[int] = []
    risks: list[str] = []

    if missing:
        risks.extend(f"missing: {skill}" for skill in missing[:6])

    if contains_visible_staleness(text):
        freshness_penalty = 45
        risks.append("hard: stale visible posting")
    if contains_citizenship_required(text):
        domain_penalty = max(domain_penalty, 45)
        caps.append(40)
        risks.append("hard: citizenship required")
    if contains_clearance_required(text):
        domain_penalty = max(domain_penalty, 45)
        caps.append(40)
        risks.append("hard: clearance required")

    if HARD_MISMATCH_TITLE_RE.search(title):
        domain_penalty = max(domain_penalty, 35)
        caps.append(60)
        risks.append(f"hard: {_first_match_label(HARD_MISMATCH_TITLE_RE, title)} title")

    max_years = _max_years_required(text)
    if max_years >= 7:
        seniority_penalty = max(seniority_penalty, 40)
        caps.append(60)
        risks.append("7+ years cap")
    elif max_years >= 5:
        seniority_penalty = max(seniority_penalty, 26)
        caps.append(74)
        risks.append("5+ years cap")

    if _seniority_title_cap_applies(title):
        seniority_penalty = max(seniority_penalty, 34)
        caps.append(64)
        risks.append("seniority title cap")
    elif contains_seniority_title(title) and not EARLY_CAREER_RE.search(title):
        seniority_penalty = max(seniority_penalty, 24)
        caps.append(70)
        risks.append("seniority signal")

    backend_labels = _backend_heavy_signals(text)
    frontend_core_count = _frontend_core_count(text)
    if len(backend_labels) >= 4 and frontend_core_count <= 2:
        backend_penalty = max(backend_penalty, min(46, 24 + len(backend_labels) * 5))
        caps.append(69)
        risks.append("backend-heavy cap")
        risks.extend(f"backend: {label}" for label in backend_labels[:5])
    elif len(backend_labels) >= 3 and _is_full_stack(title) and frontend_core_count <= 3:
        backend_penalty = max(backend_penalty, min(30, len(backend_labels) * 5))
        risks.extend(f"backend: {label}" for label in backend_labels[:4])

    design_count = len(DESIGN_HEAVY_RE.findall(text))
    frontend_signal_count = _frontend_signal_count(text)
    if design_count >= 4 and design_count > frontend_signal_count + 1:
        domain_penalty = max(domain_penalty, 20)
        caps.append(72)
        risks.append("design-heavy cap")

    if CREDIT_RISK_SUPPORT_RE.search(text) and not _strong_frontend_title(title):
        domain_penalty = max(domain_penalty, 24)
        caps.append(67)
        risks.append("credit/risk/support domain cap")

    if _generic_web_developer_cap_applies(title, text):
        domain_penalty = max(domain_penalty, 20)
        caps.append(67)
        risks.append("generic web developer cap")

    if _cms_marketing_cap_applies(title, text):
        domain_penalty = max(domain_penalty, 24)
        caps.append(67)
        risks.append("cms/marketing web cap")

    if job.source_quality == "Low":
        source_quality_penalty = max(source_quality_penalty, 24)
        caps.append(70)
        risks.append("aggregator-source")

    if job.opt_practicality == "Low":
        domain_penalty = max(domain_penalty, 18)
        risks.append("low OPT practicality")

    score = 20 + title_score + skill_score
    score -= seniority_penalty + backend_penalty + domain_penalty + freshness_penalty + source_quality_penalty
    if caps:
        score = min(score, min(caps))
    score = max(0, min(100, score))
    if score > 94 and not _is_exceptional_fit(
        title=title,
        title_score=title_score,
        skill_score=skill_score,
        backend_labels=backend_labels,
        max_years=max_years,
        risks=risks,
    ):
        score = 94

    decision = _decision(score, risks)
    reason_parts = []
    if matched:
        reason_parts.append(f"Matched skills: {', '.join(matched[:8])}")
    else:
        reason_parts.append("No explicit resume skill overlap found")
    reason_parts.append(f"Selected {selected} for {_role_reason(job)}")
    if missing:
        reason_parts.append(f"Missing/unclear: {', '.join(missing[:6])}")
    if caps:
        reason_parts.append(f"Applied score cap: {min(caps)}")
    if backend_penalty:
        reason_parts.append(f"Backend-heavy signals: {', '.join(backend_labels[:5])}")

    return MatchResult(
        job=job,
        match_score=score,
        selected_resume=selected,
        decision=decision,
        match_reason="; ".join(reason_parts),
        risk_flags=", ".join(dict.fromkeys(risks)) if risks else "",
        title_score=title_score,
        skill_score=skill_score,
        seniority_penalty=seniority_penalty,
        backend_penalty=backend_penalty,
        domain_penalty=domain_penalty,
        freshness_penalty=freshness_penalty,
        source_quality_penalty=source_quality_penalty,
    )


def select_resume(job: JobPosting) -> str:
    title = normalize_space(job.title).lower()
    combined = normalize_space(f"{job.title} {job.description}").lower()
    if SOFTWARE_SYSTEMS_RE.search(title):
        return "Resume A"
    if FRONTEND_ROLE_RE.search(title) or FRONTEND_SKILL_RE.search(combined):
        return "Resume B"
    return "Resume A"


def export_matched_jobs(matches: list[MatchResult], output_path: str | Path) -> Path:
    path = Path(output_path)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=MATCH_COLUMNS)
        writer.writeheader()
        writer.writerows(match.csv_row() for match in matches)
    return path


def export_score_breakdown(matches: list[MatchResult], output_path: str | Path) -> Path:
    path = Path(output_path)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=SCORE_BREAKDOWN_COLUMNS)
        writer.writeheader()
        writer.writerows(match.score_breakdown_row() for match in matches)
    return path


def export_all_matched_candidates_debug(
    matches: list[MatchResult],
    output_path: str | Path,
    hidden_reasons: dict[int, str] | None = None,
) -> Path:
    hidden_reasons = hidden_reasons or {}
    path = Path(output_path)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=ALL_MATCHED_DEBUG_COLUMNS)
        writer.writeheader()
        for match in matches:
            writer.writerow(
                {
                    "Company": match.job.company,
                    "Title": match.job.title,
                    "URL": match.job.apply_link,
                    "Source": match.job.source,
                    "Score": str(match.match_score),
                    "Decision": match.decision,
                    "Selected Resume": match.selected_resume,
                    "Risk Flags": match.risk_flags,
                    "Match Reason": match.match_reason,
                    "Score Breakdown": (
                        f"title={match.title_score}; skill={match.skill_score}; "
                        f"seniority_penalty={match.seniority_penalty}; "
                        f"backend_penalty={match.backend_penalty}; "
                        f"domain_penalty={match.domain_penalty}; "
                        f"freshness_penalty={match.freshness_penalty}; "
                        f"source_quality_penalty={match.source_quality_penalty}"
                    ),
                    "Why Hidden From jobs.csv": hidden_reasons.get(id(match), ""),
                }
            )
    return path


def sort_matches_for_html(matches: list[MatchResult]) -> list[MatchResult]:
    decision_rank = {"Apply": 0, "Maybe": 1, "Skip": 2}
    return sorted(matches, key=lambda item: (decision_rank.get(item.decision, 3), -item.match_score, item.job.company.lower()))


def _mentioned_skills(text: str) -> set[str]:
    skills = set()
    for canonical, aliases in TECH_ALIASES.items():
        for alias in aliases:
            if re.search(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", text):
                skills.add(canonical)
                break
    return skills


def _resume_has_skill(profile: ResumeProfile, skill: str) -> bool:
    if skill in profile.skills:
        return True
    if skill == "node.js" and "node" in profile.skills:
        return True
    if skill in {"frontend", "ui", "web"} and "frontend" in profile.role_focus:
        return True
    return False


def _title_score(job: JobPosting) -> int:
    title = normalize_space(job.title).lower()
    if HARD_MISMATCH_TITLE_RE.search(title):
        return 4
    if FRONTEND_SYSTEM_TITLE_RE.search(title):
        return 34
    if FRONTEND_ROLE_RE.search(title):
        return 36
    if _is_full_stack(title):
        return 28 if FRONTEND_SKILL_RE.search(normalize_space(f"{job.title} {job.description}")) else 20
    if SOFTWARE_SYSTEMS_RE.search(title):
        return 24
    if FRONTEND_SKILL_RE.search(title):
        return 22
    return 10


def _skill_score(text: str, matched: list[str], profile: ResumeProfile, selected_resume: str) -> int:
    score = min(len(matched) * 5, 25)
    if "react" in matched:
        score += 8
    if "typescript" in matched:
        score += 7
    if "javascript" in matched:
        score += 5
    if "frontend" in matched or "ui" in matched or "web" in matched:
        score += 4
    score += min(_frontend_signal_count(text) * 2, 12)
    if selected_resume == "Resume B" and "frontend" in profile.role_focus and FRONTEND_SKILL_RE.search(text):
        score += 6
    if selected_resume == "Resume A" and "systems" in profile.role_focus and SYSTEMS_SKILL_RE.search(text):
        score += 4
    return min(score, 45)


def _source_quality_penalty(job: JobPosting) -> int:
    source_text = normalize_space(f"{job.source} {job.apply_link}").lower()
    if job.source_quality == "Low":
        return 24
    if job.source_quality == "Medium":
        return 4
    if "linkedin" in source_text:
        return 0
    if "outlier" in source_text or "hiring immediately" in source_text:
        return 10
    return 0


def _decision(score: int, risks: list[str]) -> str:
    if any(flag.startswith("hard:") for flag in risks):
        return "Skip"
    if score >= 82:
        return "Apply"
    if score >= 60:
        return "Maybe"
    return "Skip"


def _role_reason(job: JobPosting) -> str:
    title = normalize_space(job.title).lower()
    if FRONTEND_ROLE_RE.search(title) and not SOFTWARE_SYSTEMS_RE.search(title):
        return "pure frontend/UI/React/web role"
    if SOFTWARE_SYSTEMS_RE.search(title):
        return "software/full-stack or frontend-plus-systems role"
    return "general software role"


def _backend_heavy_signals(text: str) -> list[str]:
    labels = []
    for label, pattern in BACKEND_HEAVY_PATTERNS.items():
        if re.search(pattern, text, re.I | re.S):
            labels.append(label)
    return labels


def _frontend_core_count(text: str) -> int:
    return len(FRONTEND_CORE_RE.findall(text))


def _frontend_signal_count(text: str) -> int:
    return len(FRONTEND_SIGNAL_RE.findall(text))


def _is_full_stack(title: str) -> bool:
    return bool(re.search(r"\bfull[\s-]?stack|fullstack\b", title, re.I))


def _max_years_required(text: str) -> int:
    values = []
    for match in re.finditer(r"\b(\d{1,2})\s*\+?\s*(?:years|yrs)\b", text, re.I):
        values.append(int(match.group(1)))
    for match in re.finditer(r"\b(?:minimum|min\.?|at least)\s+(\d{1,2})\s*\+?\s*(?:years|yrs)\b", text, re.I):
        values.append(int(match.group(1)))
    return max(values) if values else 0


def _seniority_title_cap_applies(title: str) -> bool:
    return bool(SENIORITY_TITLE_RE.search(title) and not EARLY_CAREER_RE.search(title))


def _first_match_label(pattern: re.Pattern[str], text: str) -> str:
    match = pattern.search(text)
    return normalize_space(match.group(1)).lower() if match else "mismatch"


def _is_exceptional_fit(
    *,
    title: str,
    title_score: int,
    skill_score: int,
    backend_labels: list[str],
    max_years: int,
    risks: list[str],
) -> bool:
    if title_score < 34 or skill_score < 34:
        return False
    if max_years >= 5 or len(backend_labels) >= 3:
        return False
    if SENIORITY_TITLE_RE.search(title) and not EARLY_CAREER_RE.search(title):
        return False
    if any(flag.startswith("hard:") for flag in risks):
        return False
    return bool(FRONTEND_ROLE_RE.search(title) or FRONTEND_SYSTEM_TITLE_RE.search(title))


def _strong_frontend_title(title: str) -> bool:
    return bool(FRONTEND_ROLE_RE.search(title) or FRONTEND_SYSTEM_TITLE_RE.search(title))


def _generic_web_developer_cap_applies(title: str, text: str) -> bool:
    if not GENERIC_WEB_DEVELOPER_RE.search(title):
        return False
    if re.search(r"\b(front[\s-]?end|frontend|react|javascript|typescript|software engineer|software developer)\b", title, re.I):
        return False
    return not STRONG_FRONTEND_JD_RE.search(text)


def _cms_marketing_cap_applies(title: str, text: str) -> bool:
    if not CMS_MARKETING_RE.search(text):
        return False
    if _strong_frontend_title(title) and re.search(r"\b(react|typescript|component architecture|frontend engineering)\b", text, re.I):
        return False
    return True
