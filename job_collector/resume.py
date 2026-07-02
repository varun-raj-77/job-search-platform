from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from .utils import normalize_space


KNOWN_TECHNOLOGIES = [
    "react",
    "react native",
    "next.js",
    "typescript",
    "javascript",
    "html",
    "css",
    "tailwind",
    "node.js",
    "node",
    "express",
    "rest",
    "graphql",
    "mongodb",
    "aws",
    "aws lambda",
    "docker",
    "jenkins",
    "websocket",
    "socket.io",
    "jest",
    "react testing library",
    "webpack",
    "zustand",
    "react query",
    "tanstack",
    "zod",
    "python",
    "java",
    "c#",
    ".net",
    "angular",
    "vue",
]

ROLE_FOCUS_SIGNALS = {
    "frontend": ["frontend", "front end", "front-end", "ui", "responsive", "component", "react", "web"],
    "full_stack": ["full stack", "node.js", "express", "api", "rest", "graphql", "mongodb"],
    "systems": ["architecture", "scalable", "performance", "real-time", "workflow", "reliability"],
    "mobile": ["react native", "mobile"],
}

DOMAIN_SIGNALS = [
    "insurance",
    "workflow",
    "real-time",
    "api-driven",
    "mobile",
    "booking",
    "policy",
    "analytics",
    "ai-assisted",
    "performance",
]


@dataclass(frozen=True)
class ResumeProfile:
    label: str
    path: Path
    text: str
    skills: set[str] = field(default_factory=set)
    role_focus: set[str] = field(default_factory=set)
    domain_signals: set[str] = field(default_factory=set)


def default_resume_paths() -> tuple[Path, Path]:
    desktop = Path.home() / "OneDrive" / "Desktop"
    return desktop / "Varunraj_Karthikeyan_Resume.pdf", desktop / "varunraj_karthikeyan.pdf"


def load_resume_profiles(
    resume_a_path: str | Path | None = None,
    resume_b_path: str | Path | None = None,
) -> dict[str, ResumeProfile]:
    default_a, default_b = default_resume_paths()
    path_a = Path(resume_a_path or os.environ.get("RESUME_A_PATH", "") or default_a)
    path_b = Path(resume_b_path or os.environ.get("RESUME_B_PATH", "") or default_b)
    return {
        "Resume A": parse_resume("Resume A", path_a),
        "Resume B": parse_resume("Resume B", path_b),
    }


def parse_resume(label: str, path: str | Path) -> ResumeProfile:
    resolved = Path(path)
    text = extract_resume_text(resolved)
    lowered = text.lower()
    skills = {skill for skill in KNOWN_TECHNOLOGIES if skill in lowered}
    role_focus = {
        focus
        for focus, signals in ROLE_FOCUS_SIGNALS.items()
        if any(signal in lowered for signal in signals)
    }
    domains = {signal for signal in DOMAIN_SIGNALS if signal in lowered}
    return ResumeProfile(label=label, path=resolved, text=text, skills=skills, role_focus=role_focus, domain_signals=domains)


def extract_resume_text(path: str | Path) -> str:
    resolved = Path(path)
    if not resolved.exists():
        return ""
    if resolved.suffix.lower() == ".txt":
        return resolved.read_text(encoding="utf-8", errors="replace")
    text = _extract_with_pypdf(resolved)
    if text:
        return text
    text = _extract_with_bundled_python(resolved)
    if text:
        return text
    return ""


def _extract_with_pypdf(path: Path) -> str:
    try:
        from pypdf import PdfReader
    except Exception:
        return ""
    try:
        reader = PdfReader(str(path))
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    except Exception:
        return ""


def _extract_with_bundled_python(path: Path) -> str:
    python_path = _bundled_python_path()
    if not python_path:
        return ""
    code = (
        "import json, sys\n"
        "from pypdf import PdfReader\n"
        "reader=PdfReader(sys.argv[1])\n"
        "text='\\n'.join(page.extract_text() or '' for page in reader.pages)\n"
        "print(json.dumps(text))\n"
    )
    try:
        result = subprocess.run(
            [str(python_path), "-c", code, str(path)],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
        return json.loads(result.stdout)
    except Exception:
        return ""


def _bundled_python_path() -> Path | None:
    candidates = [
        Path.home()
        / ".cache"
        / "codex-runtimes"
        / "codex-primary-runtime"
        / "dependencies"
        / "python"
        / "python.exe",
        Path(sys.executable),
    ]
    for candidate in candidates:
        if candidate.exists() and candidate != Path(sys.executable):
            return candidate
    return None


def compact_resume_summary(profile: ResumeProfile) -> str:
    parts = [
        f"{profile.label}: {profile.path.name}",
        f"skills={', '.join(sorted(profile.skills))}",
        f"focus={', '.join(sorted(profile.role_focus))}",
        f"domains={', '.join(sorted(profile.domain_signals))}",
    ]
    return normalize_space(" | ".join(parts))
