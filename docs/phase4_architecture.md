# Phase 4 Architecture

## New Folder Structure

```text
job_collector/
  collector_engine/
    __init__.py
    engine.py
  decision_engine/
    __init__.py
    engine.py
  sources/
    brightdata_linkedin_jobs.py
    greenhouse.py
    ashby.py
    lever.py
    workday.py
    smartrecruiters.py
    icims.py
    company_pages.py
    ...
  cache.py
  pipeline_models.py
  orchestrator.py
  classification.py
  matcher.py
  resume.py
  export.py
  filters.py
```

`job_collector.orchestrator.JobCollector` remains as a compatibility facade for `run.py` and the CLI. Internally it now composes two engines:

- `JobCollectorEngine`: collect, normalize, deduplicate, store in SQLite.
- `AIDecisionEngine`: read SQLite jobs, analyze, match resumes, rank, export.

## SQLite Schema

Domain tables added to the existing SQLite database:

```sql
companies(
  company_key TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  first_seen REAL NOT NULL,
  last_seen REAL NOT NULL,
  status TEXT NOT NULL DEFAULT 'active'
);

collector_runs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  started_at REAL NOT NULL,
  finished_at REAL,
  status TEXT NOT NULL DEFAULT 'running',
  source TEXT NOT NULL DEFAULT '',
  source_names TEXT NOT NULL DEFAULT '',
  window_label TEXT NOT NULL DEFAULT '',
  raw_count INTEGER NOT NULL DEFAULT 0,
  stored_count INTEGER NOT NULL DEFAULT 0,
  rejected_count INTEGER NOT NULL DEFAULT 0,
  metadata_json TEXT NOT NULL DEFAULT '{}'
);

jobs(
  dedupe_key TEXT PRIMARY KEY,
  company_key TEXT NOT NULL,
  company TEXT NOT NULL,
  title TEXT NOT NULL,
  location TEXT NOT NULL,
  work_mode TEXT NOT NULL,
  employment_type TEXT NOT NULL,
  posted_at TEXT,
  source TEXT NOT NULL,
  apply_link TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  ats_provider TEXT NOT NULL DEFAULT 'Unknown',
  source_url TEXT NOT NULL DEFAULT '',
  discovered_from TEXT NOT NULL DEFAULT '',
  description_snippet TEXT NOT NULL DEFAULT '',
  employer_category TEXT NOT NULL DEFAULT 'Unknown',
  opt_practicality TEXT NOT NULL DEFAULT 'Unknown',
  match_quality TEXT NOT NULL DEFAULT 'Unknown',
  source_quality TEXT NOT NULL DEFAULT 'Unknown',
  sponsor_signal TEXT NOT NULL DEFAULT 'Unknown',
  reason_included TEXT NOT NULL DEFAULT '',
  risk_flags TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'active',
  first_seen REAL NOT NULL,
  last_seen REAL NOT NULL,
  collector_run_id INTEGER,
  rejection_reason TEXT NOT NULL DEFAULT ''
);

analysis(
  job_key TEXT PRIMARY KEY,
  analyzed_at REAL NOT NULL,
  selected_resume TEXT NOT NULL DEFAULT '',
  match_score INTEGER NOT NULL DEFAULT 0,
  ats_score INTEGER,
  recruiter_score INTEGER,
  decision TEXT NOT NULL DEFAULT '',
  source_quality TEXT NOT NULL DEFAULT '',
  sponsor_signal TEXT NOT NULL DEFAULT '',
  opt_practicality TEXT NOT NULL DEFAULT '',
  match_reason TEXT NOT NULL DEFAULT '',
  risk_flags TEXT NOT NULL DEFAULT '',
  score_breakdown_json TEXT NOT NULL DEFAULT '{}'
);

applications(
  job_key TEXT PRIMARY KEY,
  status TEXT NOT NULL DEFAULT 'seen_unapplied',
  first_seen REAL NOT NULL,
  last_seen REAL NOT NULL,
  selected_resume TEXT NOT NULL DEFAULT '',
  match_score INTEGER NOT NULL DEFAULT 0,
  decision TEXT NOT NULL DEFAULT '',
  applied_at REAL,
  notes TEXT NOT NULL DEFAULT ''
);
```

`jobs.dedupe_key` is the UPSERT key. Repeated collector runs update `last_seen`, `status`, `source`, and job details without changing `first_seen`.

## Architecture Diagram

```mermaid
flowchart TD
  A["Collectors: Bright Data LinkedIn Jobs, Greenhouse, Ashby, Lever, Workday, SmartRecruiters, iCIMS, Company Career Pages"] --> B["Normalize"]
  B --> C["Deduplicate"]
  C --> D["SQLite: jobs, companies, collector_runs"]
  D --> E["AI Decision Engine"]
  E --> F["JD Intelligence and technology extraction"]
  F --> G["Resume A/B selection and matching"]
  G --> H["ATS, recruiter, OPT, and sponsorship evaluation"]
  H --> I["Ranking and top jobs"]
  I --> J["jobs.csv"]
  I --> K["jobs.html"]
  I --> L["run_summary.json"]
  E --> M["SQLite: analysis, applications"]
```

## Migration Strategy

1. Keep existing CLI usage through `run.py` and `JobCollector`.
2. On startup, `SQLiteCache` creates the new tables with `CREATE TABLE IF NOT EXISTS`.
3. Collector runs write normalized jobs to SQLite with UPSERT semantics.
4. The decision engine reads the latest/current `collector_run_id` from SQLite and produces the existing output files.
5. Existing `seen_jobs`, `job_memory`, `http_cache`, and `career_pages` tables remain compatible.
6. Existing scoring, resume matching, OPT classification, CSV columns, and HTML layout are reused rather than rewritten.

## Files Moved

- Collection and adapter selection moved from `job_collector/orchestrator.py` to `job_collector/collector_engine/engine.py`.
- Decision, matching, ranking, memory, and export orchestration moved from `job_collector/orchestrator.py` to `job_collector/decision_engine/engine.py`.
- Shared run/result models moved from `job_collector/orchestrator.py` to `job_collector/pipeline_models.py`.
- `job_collector/orchestrator.py` is now a compatibility facade that composes both engines.

## Files Unchanged

The behavior-heavy modules remain in place:

- `job_collector/matcher.py`
- `job_collector/resume.py`
- `job_collector/classification.py`
- `job_collector/export.py`
- `job_collector/filters.py`
- Existing source adapters under `job_collector/sources/`

## Adding Future Collectors

Add a new adapter under `job_collector/sources/` that subclasses `SourceAdapter` and returns `JobPosting` objects. The collector engine discovers adapters through the existing registry, normalizes/deduplicates their output, and writes jobs to SQLite.

The AI decision engine does not import collector adapters and does not need to change for new sources. Its only contract is the SQLite `jobs` table.
