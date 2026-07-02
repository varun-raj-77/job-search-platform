from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

try:
    from dotenv import load_dotenv
except Exception:  # pragma: no cover - dependency fallback
    load_dotenv = None


DEFAULT_USER_AGENT = "PersonalJobLinkCollector/1.0 (+https://example.com/contact)"


DEFAULT_EXCLUDED_KEYWORDS = [
    "unpaid",
    "commission-only",
    "C2C only",
    "principal",
    "staff",
    "lead",
    "manager",
    "director",
    "10+ years",
    "clearance required",
    "architect",
    "backend",
    "infrastructure",
    "devops",
    "data engineer",
    "machine learning",
    "ml engineer",
    "security engineer",
    "embedded",
    "firmware",
    "salesforce",
    "sap",
    "servicenow",
    "wordpress-only",
    "php-only",
]


DEFAULT_TARGET_KEYWORDS = [
    "Frontend Engineer",
    "Frontend Developer",
    "Software Engineer",
    "Software Developer",
    "React Developer",
    "UI Engineer",
    "JavaScript Developer",
    "TypeScript Developer",
    "Full Stack Developer",
    "Full Stack Engineer",
    "Web Developer",
    "React Native Developer",
    "W2 Contract Frontend Developer",
    "W2 Contract React Developer",
    "Contract Software Developer",
    "Contract-to-Hire Software Engineer",
]


@dataclass(frozen=True)
class DiscoverySettings:
    enabled: bool = True
    providers: dict[str, bool] = field(
        default_factory=lambda: {
            "serpapi": False,
            "brightdata": False,
            "google_custom_search": False,
            "bing": False,
            "brave": False,
        }
    )
    queries_per_keyword: int = 5
    max_discovered_urls: int = 500


@dataclass(frozen=True)
class CollectorSettings:
    source_toggles: dict[str, bool] = field(default_factory=dict)
    target_keywords: list[str] = field(default_factory=lambda: list(DEFAULT_TARGET_KEYWORDS))
    excluded_keywords: list[str] = field(default_factory=lambda: list(DEFAULT_EXCLUDED_KEYWORDS))
    discovery: DiscoverySettings = field(default_factory=DiscoverySettings)
    target_result_count: int = 150
    top_tier_company_cap_percent: int = 20
    include_staffing: bool = True
    include_contract: bool = True
    include_unknown_employment_type: bool = True
    include_unknown_posted_date: bool = True
    exclude_senior_roles: bool = True
    exclude_c2c_only: bool = True
    prefer_opt_practical_companies: bool = True


def load_env(path: str | Path = ".env") -> dict[str, str]:
    env_path = Path(path)
    if load_dotenv is not None:
        load_dotenv(env_path, override=False)
    if env_path.exists():
        for raw_line in env_path.read_text(encoding="utf-8-sig").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip().lstrip("\ufeff")
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value
    return dict(os.environ)


def load_startup_env(path: str | Path = ".env") -> dict[str, str]:
    return load_env(path)


def env_key_loaded(env: dict[str, str], key: str) -> bool:
    return bool(env.get(key, "").strip())


def env_int(env: dict[str, str], key: str, default: int) -> int:
    try:
        return int(env.get(key, default))
    except (TypeError, ValueError):
        return default


def env_list(env: dict[str, str], key: str, default: Iterable[str]) -> list[str]:
    raw = env.get(key, "").strip()
    base = list(default)
    if not raw:
        return base

    append = raw.startswith("+")
    if append:
        raw = raw[1:]
    values = [part.strip() for part in raw.split(",") if part.strip()]
    return base + values if append else values


def load_settings(path: str | Path = "config.yaml") -> CollectorSettings:
    config_path = Path(path)
    if not config_path.exists():
        return CollectorSettings()

    if config_path.suffix.lower() == ".json":
        data = json.loads(config_path.read_text(encoding="utf-8"))
    else:
        data = _parse_simple_yaml(config_path.read_text(encoding="utf-8"))

    sources = data.get("sources", {}) if isinstance(data, dict) else {}
    keywords = data.get("keywords", DEFAULT_TARGET_KEYWORDS) if isinstance(data, dict) else DEFAULT_TARGET_KEYWORDS
    excluded = data.get("excluded_keywords", DEFAULT_EXCLUDED_KEYWORDS) if isinstance(data, dict) else DEFAULT_EXCLUDED_KEYWORDS
    discovery_data = data.get("discovery", {}) if isinstance(data, dict) else {}
    providers = discovery_data.get("providers", {}) if isinstance(discovery_data, dict) else {}
    source_toggles = {str(key).strip().lower(): bool(value) for key, value in dict(sources).items()}
    provider_toggles = {
        "brave": source_toggles.get("brave_search", False),
        "serpapi": source_toggles.get("serpapi", False),
        "brightdata": source_toggles.get("brightdata", False),
        "bing": source_toggles.get("bing_search", False),
        "google_custom_search": source_toggles.get("google_cse", False),
    }
    default_discovery = DiscoverySettings()
    return CollectorSettings(
        source_toggles=source_toggles,
        target_keywords=[str(item).strip() for item in list(keywords) if str(item).strip()],
        excluded_keywords=[str(item).strip() for item in list(excluded) if str(item).strip()],
        discovery=DiscoverySettings(
            enabled=bool(discovery_data.get("enabled", default_discovery.enabled)) if isinstance(discovery_data, dict) else True,
            providers={
                **default_discovery.providers,
                **provider_toggles,
                **{str(key).strip().lower(): bool(value) for key, value in dict(providers).items()},
            },
            queries_per_keyword=_safe_int(discovery_data.get("queries_per_keyword"), default_discovery.queries_per_keyword)
            if isinstance(discovery_data, dict)
            else default_discovery.queries_per_keyword,
            max_discovered_urls=_safe_int(discovery_data.get("max_discovered_urls"), default_discovery.max_discovered_urls)
            if isinstance(discovery_data, dict)
            else default_discovery.max_discovered_urls,
        ),
        top_tier_company_cap_percent=_safe_int(data.get("top_tier_company_cap_percent"), 20)
        if isinstance(data, dict)
        else 20,
        target_result_count=_safe_int(data.get("target_result_count"), 150) if isinstance(data, dict) else 150,
        include_staffing=_safe_bool(data.get("include_staffing"), True) if isinstance(data, dict) else True,
        include_contract=_safe_bool(data.get("include_contract"), True) if isinstance(data, dict) else True,
        include_unknown_employment_type=_safe_bool(data.get("include_unknown_employment_type"), True)
        if isinstance(data, dict)
        else True,
        include_unknown_posted_date=_safe_bool(data.get("include_unknown_posted_date"), True)
        if isinstance(data, dict)
        else True,
        exclude_senior_roles=_safe_bool(data.get("exclude_senior_roles"), True) if isinstance(data, dict) else True,
        exclude_c2c_only=_safe_bool(data.get("exclude_c2c_only"), True) if isinstance(data, dict) else True,
        prefer_opt_practical_companies=_safe_bool(data.get("prefer_opt_practical_companies"), True)
        if isinstance(data, dict)
        else True,
    )


def _parse_simple_yaml(text: str) -> dict[str, Any]:
    root: dict[str, Any] = {}
    stack: list[tuple[int, dict[str, Any]]] = [(-1, root)]
    pending_list_key: tuple[int, dict[str, Any], str] | None = None

    for raw_line in text.splitlines():
        clean_line = raw_line.split("#", 1)[0].rstrip()
        if not clean_line.strip():
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        line = clean_line.strip()

        while stack and indent <= stack[-1][0]:
            stack.pop()
        parent = stack[-1][1]

        if line.startswith("-"):
            if not pending_list_key or pending_list_key[0] != indent:
                continue
            _, list_parent, key = pending_list_key
            if not isinstance(list_parent.get(key), list):
                list_parent[key] = []
            list_parent[key].append(line[1:].strip().strip('"').strip("'"))
            continue

        if ":" not in line:
            continue

        key, value = line.split(":", 1)
        key = key.strip()
        value = value.strip()
        if value:
            parent[key] = _parse_scalar(value)
            pending_list_key = None
        else:
            child: dict[str, Any] = {}
            parent[key] = child
            stack.append((indent, child))
            pending_list_key = (indent + 2, parent, key)
    return root


def _parse_scalar(value: str) -> Any:
    cleaned = value.strip().strip('"').strip("'")
    if cleaned.lower() in {"true", "yes", "on", "1"}:
        return True
    if cleaned.lower() in {"false", "no", "off", "0"}:
        return False
    try:
        return int(cleaned)
    except ValueError:
        pass
    return cleaned


def _safe_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _safe_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    cleaned = str(value).strip().lower()
    if cleaned in {"true", "yes", "on", "1"}:
        return True
    if cleaned in {"false", "no", "off", "0"}:
        return False
    return default
