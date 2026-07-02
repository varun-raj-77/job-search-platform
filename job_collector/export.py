from __future__ import annotations

import csv
import html
from pathlib import Path
from typing import Iterable

from .models import CSV_COLUMNS, JobPosting


def export_csv(jobs: Iterable[JobPosting], output_path: str | Path) -> Path:
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [job.csv_row() for job in jobs]

    try:
        import pandas as pd

        pd.DataFrame(rows, columns=CSV_COLUMNS).to_csv(path, index=False)
    except Exception:
        with path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS)
            writer.writeheader()
            writer.writerows(rows)

    return path


RAW_DEBUG_COLUMNS = [
    "Company",
    "Job Title",
    "Location",
    "Source",
    "ATS Provider",
    "Apply Link",
    "Posted Date",
    "Employment Type",
    "Description Snippet",
]

REJECTED_DEBUG_COLUMNS = [
    "Company",
    "Job Title",
    "Location",
    "Source",
    "ATS Provider",
    "Apply Link",
    "Rejection Reason",
    "Description Snippet",
]

DISCOVERY_REPORT_COLUMNS = [
    "Provider",
    "Query",
    "URL",
    "Domain",
    "Platform Detected",
    "Parsed",
    "Rejection Reason",
]


def export_raw_debug(jobs: Iterable[JobPosting], output_path: str | Path) -> Path:
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        {
            "Company": job.company,
            "Job Title": job.title,
            "Location": job.location,
            "Source": job.source,
            "ATS Provider": job.ats_provider,
            "Apply Link": job.apply_link,
            "Posted Date": job.posted_at.date().isoformat() if job.posted_at else "Unknown",
            "Employment Type": job.employment_type,
            "Description Snippet": job.description_snippet or job.description[:240],
        }
        for job in jobs
    ]
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=RAW_DEBUG_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    return path


def export_rejected_debug(rows: Iterable[dict[str, str]], output_path: str | Path) -> Path:
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=REJECTED_DEBUG_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    return path


def export_stale_freshness_debug(rows: Iterable[dict[str, str]], output_path: str | Path) -> Path:
    stale_rows = [row for row in rows if row.get("Rejection Reason") == "stale_visible_posting"]
    path = Path(output_path)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=REJECTED_DEBUG_COLUMNS)
        writer.writeheader()
        writer.writerows(stale_rows)
    return path


def export_discovery_report(rows: Iterable[dict[str, str]], output_path: str | Path) -> Path:
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=DISCOVERY_REPORT_COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow({column: row.get(column, "") for column in DISCOVERY_REPORT_COLUMNS})
    return path


def debug_paths(csv_path: str | Path) -> tuple[Path, Path]:
    path = Path(csv_path)
    return path.with_name("debug_raw_jobs.csv"), path.with_name("debug_rejected_jobs.csv")


def export_split_csvs(jobs: Iterable[JobPosting], output_path: str | Path) -> dict[str, Path]:
    path = Path(output_path)
    job_list = list(jobs)
    splits = {
        "remote_jobs.csv": [job for job in job_list if job.work_mode == "Remote"],
        "hybrid_jobs.csv": [job for job in job_list if job.work_mode == "Hybrid"],
        "onsite_jobs.csv": [job for job in job_list if job.work_mode == "Onsite"],
        "contract_jobs.csv": [job for job in job_list if job.employment_type in {"Contract", "Contract-to-hire"}],
        "fulltime_jobs.csv": [job for job in job_list if job.employment_type == "Full-time"],
        "maybe_jobs.csv": [
            job
            for job in job_list
            if job.employment_type == "Unknown" or job.opt_practicality == "Unknown" or job.match_quality == "Low"
        ],
    }
    exported = {}
    for filename, split_jobs in splits.items():
        exported[filename] = export_csv(split_jobs, path.with_name(filename))
    return exported


def export_html(
    jobs: Iterable[JobPosting],
    output_path: str | Path,
    matched_rows: Iterable[dict[str, str]] | None = None,
) -> Path:
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = list(matched_rows) if matched_rows is not None else [job.csv_row() for job in jobs]
    work_modes = ["Remote", "Hybrid", "Onsite", "Unknown"]
    employment_filters = ["Full-time", "Contract", "Unknown"]
    cards = "\n".join(_html_card(row) for row in rows)
    source_options = "\n".join(
        f'<option value="{html.escape(source)}">{html.escape(source)}</option>'
        for source in sorted({row["Source"] for row in rows})
    )
    html_text = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Job Links</title>
  <style>
    :root {{
      color-scheme: light;
      --bg: #f5f7f9;
      --text: #17202a;
      --muted: #5f6b78;
      --line: #d9e0e7;
      --panel: #ffffff;
      --accent: #0f766e;
    }}
    body {{
      margin: 0;
      font-family: Arial, Helvetica, sans-serif;
      background: var(--bg);
      color: var(--text);
    }}
    header {{
      padding: 18px 24px 12px;
      border-bottom: 1px solid var(--line);
      background: var(--panel);
    }}
    h1 {{
      margin: 0 0 8px;
      font-size: 24px;
      line-height: 1.2;
    }}
    .meta {{
      color: var(--muted);
      font-size: 14px;
    }}
    .controls {{
      display: flex;
      flex-wrap: wrap;
      gap: 12px;
      align-items: center;
      padding: 14px 24px;
      background: var(--panel);
      border-bottom: 1px solid var(--line);
      position: sticky;
      top: 0;
      z-index: 1;
    }}
    input[type="search"], select {{
      min-height: 36px;
      border: 1px solid var(--line);
      border-radius: 6px;
      padding: 7px 10px;
      font-size: 14px;
      background: #fff;
    }}
    input[type="search"] {{
      width: min(420px, 100%);
      flex: 1 1 260px;
    }}
    label {{
      display: inline-flex;
      gap: 6px;
      align-items: center;
      color: var(--muted);
      font-size: 14px;
      white-space: nowrap;
    }}
    main {{
      padding: 16px 24px 32px;
      max-width: 980px;
      margin: 0 auto;
    }}
    .jobs {{
      display: grid;
      gap: 12px;
    }}
    .job-card {{
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 14px 16px;
    }}
    .job-top {{
      display: flex;
      justify-content: space-between;
      gap: 14px;
      align-items: flex-start;
    }}
    .company {{
      color: var(--muted);
      font-size: 13px;
      margin-bottom: 4px;
    }}
    .title {{
      margin: 0;
      font-size: 17px;
      line-height: 1.3;
    }}
    .details {{
      display: flex;
      flex-wrap: wrap;
      gap: 8px 12px;
      margin-top: 10px;
      color: var(--muted);
      font-size: 13px;
    }}
    .detail {{
      white-space: nowrap;
    }}
    a {{
      color: var(--accent);
      font-weight: 700;
      text-decoration: none;
    }}
    a:hover {{
      text-decoration: underline;
    }}
    .empty {{
      display: none;
      padding: 24px;
      color: var(--muted);
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 8px;
    }}
    .apply {{
      display: inline-flex;
      align-items: center;
      justify-content: center;
      min-height: 34px;
      padding: 0 14px;
      border: 1px solid var(--accent);
      border-radius: 6px;
      background: #f0fdfa;
      white-space: nowrap;
    }}
    @media (max-width: 640px) {{
      header, .controls {{
        padding-left: 16px;
        padding-right: 16px;
      }}
      main {{
        padding-left: 16px;
        padding-right: 16px;
      }}
      .job-top {{
        display: block;
      }}
      .apply {{
        margin-top: 12px;
      }}
    }}
  </style>
</head>
<body>
  <header>
    <h1>Job Links</h1>
    <div class="meta"><span id="visibleCount">{len(rows)}</span> of {len(rows)} jobs shown</div>
  </header>
  <section class="controls" aria-label="Filters">
    <input id="search" type="search" placeholder="Search company, title, location, source">
    {''.join(_checkbox("work", mode, True) for mode in work_modes)}
    {''.join(_checkbox("employment", value, True) for value in employment_filters)}
    <select id="sourceFilter" aria-label="Source">
      <option value="">All sources</option>
      {source_options}
    </select>
  </section>
  <main>
    <div id="jobRows" class="jobs">
      {cards}
    </div>
    <div id="emptyState" class="empty">No jobs match the current filters.</div>
  </main>
  <script>
    const rows = Array.from(document.querySelectorAll(".job-card"));
    const search = document.querySelector("#search");
    const sourceFilter = document.querySelector("#sourceFilter");
    const visibleCount = document.querySelector("#visibleCount");
    const emptyState = document.querySelector("#emptyState");

    function checkedValues(name) {{
      return Array.from(document.querySelectorAll(`input[name="${{name}}"]:checked`)).map(input => input.value);
    }}

    function applyFilters() {{
      const query = search.value.trim().toLowerCase();
      const work = checkedValues("work");
      const employment = checkedValues("employment");
      const source = sourceFilter.value;
      let visible = 0;

      rows.forEach(row => {{
        const textMatch = !query || row.dataset.search.includes(query);
        const workMatch = work.includes(row.dataset.work);
        const employmentMatch = employment.includes(row.dataset.employment);
        const sourceMatch = !source || row.dataset.source === source;
        const show = textMatch && workMatch && employmentMatch && sourceMatch;
        row.hidden = !show;
        if (show) visible += 1;
      }});

      visibleCount.textContent = visible;
      emptyState.style.display = visible ? "none" : "block";
    }}

    document.querySelectorAll("input, select").forEach(control => {{
      control.addEventListener("input", applyFilters);
      control.addEventListener("change", applyFilters);
    }});
  </script>
</body>
</html>
"""
    path.write_text(html_text, encoding="utf-8")
    return path


def default_html_path(csv_path: str | Path) -> Path:
    return Path(csv_path).with_suffix(".html")


def _checkbox(name: str, value: str, checked: bool) -> str:
    checked_attr = " checked" if checked else ""
    return (
        f'<label><input type="checkbox" name="{html.escape(name)}" '
        f'value="{html.escape(value)}"{checked_attr}> {html.escape(value)}</label>'
    )


def _html_card(row: dict[str, str]) -> str:
    work_mode = row["Work Mode"]
    employment_type = row["Employment Type"]
    employment_filter = "Contract" if "Contract" in employment_type else employment_type
    search_text = " ".join(str(value) for value in row.values()).lower()
    safe_url = html.escape(row["Apply Link"], quote=True)
    match_details = ""
    if "Match Score" in row:
        match_details = (
            f'<span class="detail">Score {html.escape(row.get("Match Score", ""))}</span>'
            f'<span class="detail">{html.escape(row.get("Decision", ""))}</span>'
            f'<span class="detail">{html.escape(row.get("Selected Resume", ""))}</span>'
        )
    return (
        "<article class=\"job-card\" "
        f'data-search="{html.escape(search_text, quote=True)}" '
        f'data-work="{html.escape(work_mode, quote=True)}" '
        f'data-employment="{html.escape(employment_filter, quote=True)}" '
        f'data-source="{html.escape(row["Source"], quote=True)}"'
        ">"
        f'<div class="job-top"><div><div class="company">{html.escape(row["Company"])}</div>'
        f'<h2 class="title">{html.escape(row["Job Title"])}</h2></div>'
        f'<a class="apply" href="{safe_url}" target="_blank" rel="noopener noreferrer">Apply</a></div>'
        '<div class="details">'
        f'<span class="detail">{html.escape(row["Location"])}</span>'
        f'<span class="detail">{html.escape(row["Work Mode"])}</span>'
        f'<span class="detail">{html.escape(row["Employment Type"])}</span>'
        f'<span class="detail">{html.escape(row["Posted Date"])}</span>'
        f'<span class="detail">{html.escape(row["Source"])}</span>'
        f"{match_details}"
        '</div></article>'
    )
