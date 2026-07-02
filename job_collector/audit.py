from __future__ import annotations

import csv
import re
from collections import Counter
from pathlib import Path
from typing import Iterable

from .utils import normalize_space


AUDIT_COLUMNS = ["Rejection Reason", "Title Pattern", "Count", "Example Title"]


def export_rejected_title_audit(rows: Iterable[dict[str, str]], output_path: str | Path) -> Path:
    grouped: Counter[tuple[str, str, str]] = Counter()
    examples: dict[tuple[str, str], str] = {}
    for row in rows:
        reason = row.get("Rejection Reason", "")
        title = row.get("Job Title", "")
        pattern = title_pattern(title)
        key = (reason, pattern)
        examples.setdefault(key, title)
        grouped[(reason, pattern, examples[key])] += 1

    output_rows = [
        {
            "Rejection Reason": reason,
            "Title Pattern": pattern,
            "Count": count,
            "Example Title": example,
        }
        for (reason, pattern, example), count in grouped.items()
    ]
    output_rows.sort(key=lambda item: (item["Rejection Reason"], -int(item["Count"]), item["Title Pattern"]))

    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=AUDIT_COLUMNS)
        writer.writeheader()
        writer.writerows(output_rows)
    return path


def title_pattern(title: str) -> str:
    value = normalize_space(title).lower()
    value = re.sub(r"\b(i{1,3}|iv|v|vi{0,3}|[1-4])\b", "#", value)
    value = re.sub(r"\b\d+\+?\s*years?\b", "# years", value)
    value = re.sub(r"\([^)]*\)", "", value)
    value = re.sub(r"[-_/|]+", " ", value)
    value = re.sub(r"\s+", " ", value)
    return value.strip() or "unknown"
