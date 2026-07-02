# Personal Job Link Generator

One command produces a clean daily list of job links:

```powershell
.\.venv\Scripts\python run.py --hours 24 --limit 150 --output jobs.csv --open-html
```

The main outputs are intentionally simple:

- `jobs.csv`
- `jobs.html`

Debug files are separate:

- `debug_raw_jobs.csv`
- `debug_rejected_jobs.csv`
- `run_summary.json`

## Architecture

The pipeline is split into two engines:

- Job Collector: collects, normalizes, deduplicates, and stores jobs in SQLite.
- AI Decision Engine: reads SQLite jobs, evaluates them, ranks them, and writes the existing outputs.

See `docs/phase4_architecture.md` for the schema, migration notes, and extension path for new collectors.

## Windows Setup

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python run.py --hours 24 --limit 150 --output jobs.csv --open-html
```

## Main CSV Columns

`jobs.csv` contains only:

- Company
- Job Title
- Location
- Work Mode
- Employment Type
- Posted Date
- Source
- Apply Link

`jobs.html` is a clean card list with a search box, simple filters, and Apply buttons that open in a new tab.

## Sources

Free sources run by default:

- Greenhouse, Lever, Ashby, SmartRecruiters, Workday, Workable public pages
- Remotive, Arbeitnow, RemoteOK, Jobicy, The Muse
- We Work Remotely RSS
- Configurable GitHub raw job-list URLs
- Configurable company and staffing career pages

Optional boosters can be enabled in `config.yaml`. They skip cleanly unless the matching API key exists:

- Brave Search API
- SerpAPI Google Jobs
- Bing Web Search API
- Google Custom Search
- RapidAPI/JSearch
- RapidAPI Job Posting Feed API
- Adzuna
- Apify hook is configured in `.env.example`, but actor execution requires explicit approval because it runs a third-party actor.

## Config

Use `config.yaml` to turn sources on or off:

```yaml
sources:
  free_ats: true
  remotive: true
  arbeitnow: true
  remoteok: true
  jobicy: true
  themuse: true
  weworkremotely: true
  github_lists: true
  brave_search: false
  serpapi: true
  bing_search: false
  google_cse: false
  apify: false
  rapidapi: true
  job_posting_feed: false
  adzuna: false

discovery:
  enabled: true
  providers:
    serpapi: true
    google_custom_search: false
    bing: false
    brave: false
```

## Optional API Keys

Copy `.env.example` to `.env`:

```powershell
Copy-Item .env.example .env
```

Then fill only the keys you actually have:

```env
BRAVE_SEARCH_API_KEY=
SERPAPI_API_KEY=
SERPAPI_ENDPOINT=https://serpapi.com/search.json
SERPAPI_MAX_CALLS=20
SERPAPI_MAX_PAGES=2
SERPAPI_COST_PER_CALL=
DISCOVERY_ENABLED=true
DISCOVERY_PROVIDER=serpapi
DISCOVERY_MAX_QUERIES=60
DISCOVERY_MAX_RESULTS_PER_QUERY=10
DISCOVERY_MAX_URLS=300
BING_SEARCH_API_KEY=
GOOGLE_CSE_API_KEY=
GOOGLE_CSE_ID=
RAPIDAPI_KEY=
RAPIDAPI_HOST=jsearch.p.rapidapi.com
JSEARCH_API_PATH=/search-v2
RAPIDAPI_MAX_QUERIES=60
RAPIDAPI_NUM_PAGES=2
JSEARCH_COST_PER_CALL=
JOB_POSTING_FEED_API_KEY=
JOB_POSTING_FEED_API_HOST=job-posting-feed-api.p.rapidapi.com
JOB_POSTING_FEED_API_PATH=/search
JOB_POSTING_FEED_MAX_QUERIES=60
JOB_POSTING_FEED_PAGE_LIMIT=50
JOB_POSTING_FEED_COST_PER_CALL=
ADZUNA_APP_ID=
ADZUNA_APP_KEY=
ADZUNA_MAX_CALLS=8
ADZUNA_COST_PER_CALL=
```

## SerpAPI Google Jobs Booster

SerpAPI Google Jobs is the next recommended volume booster after JSearch.

1. Create a SerpAPI account and copy your private API key.
2. Paste it into `.env`:

```env
SERPAPI_API_KEY=your_serpapi_key_here
SERPAPI_ENDPOINT=https://serpapi.com/search.json
SERPAPI_MAX_CALLS=20
SERPAPI_MAX_PAGES=2
```

3. Make sure `config.yaml` has:

```yaml
sources:
  serpapi: true
```

## RapidAPI JSearch Booster

JSearch is the first recommended volume booster.

1. Go to [RapidAPI JSearch](https://rapidapi.com/letscrape-6bRBa3QguO5/api/jsearch).
2. Sign in to RapidAPI.
3. Subscribe to a plan.
4. Open the API dashboard and copy your `X-RapidAPI-Key`.
5. Paste it into `.env`:

```env
RAPIDAPI_KEY=your_rapidapi_key_here
RAPIDAPI_HOST=jsearch.p.rapidapi.com
JSEARCH_API_PATH=/search-v2
RAPIDAPI_MAX_QUERIES=60
RAPIDAPI_NUM_PAGES=2
```

6. Make sure `config.yaml` has:

```yaml
sources:
  rapidapi: true
```

Run:

```powershell
.\.venv\Scripts\python run.py --hours 24 --limit 150 --output jobs.csv --open-html
```

JSearch uses broad national queries first and saves per-query performance to `jsearch_query_report.csv`. Queries that keep at least one usable job per call are promoted for future runs in `.cache/jsearch_high_performing_queries.json`.

With `RAPIDAPI_MAX_QUERIES=60` and `RAPIDAPI_NUM_PAGES=2`, the adapter uses the optimized high-yield query list instead of repeating many overlapping city searches.

## Booster Comparison

After adding keys, compare JSearch, SerpAPI Google Jobs, Job Posting Feed API, and Adzuna with the same filtering pipeline:

```powershell
.\.venv\Scripts\python compare_boosters.py --hours 24 --limit 150
```

Safe one-call JSearch smoke test:

```powershell
.\.venv\Scripts\python compare_boosters.py --hours 24 --limit 5 --max-calls 1
```

Outputs:

- `booster_comparison.csv`
- `booster_comparison.json`

The comparison reports:

- raw jobs
- frontend jobs
- React jobs
- duplicates
- dead links
- average freshness
- direct apply links
- final exported jobs
- execution time
- API calls consumed
- usable jobs per call
- cost per exported job

Set cost values in `.env` if you want cost-per-exported-job calculated:

```env
JSEARCH_COST_PER_CALL=0.001
SERPAPI_COST_PER_CALL=0.001
JOB_POSTING_FEED_COST_PER_CALL=0.001
ADZUNA_COST_PER_CALL=0.001
```

## Configurable Job Pages

Append known good company, staffing, RSS, or GitHub raw URLs without code changes:

```env
COMPANY_CAREER_PAGES=Example Co|https://example.com/careers
STAFFING_CAREER_PAGES=Example Staffing|https://staffing.example/jobs?q=react
JOB_RSS_FEEDS=Example Feed|https://example.com/jobs.rss
GITHUB_JOB_LIST_URLS=Example List|https://raw.githubusercontent.com/org/repo/main/jobs.csv
```

Use `;;` between multiple entries.

## Matching Rules

The collector focuses on:

- Frontend Developer / Frontend Engineer
- React Developer / React Engineer
- UI Developer / UI Engineer
- Web Developer
- JavaScript Developer / TypeScript Developer
- Software Developer or Software Engineer only when frontend/web/UI/React-related
- React/frontend-heavy Full Stack Developer
- W2 or contract frontend/react roles

It rejects senior/staff/principal/lead/manager/director roles by default, backend/data/ML/AI/DevOps/SRE/security/embedded/Salesforce/SAP/ServiceNow roles, C2C-only posts, unpaid/commission-only posts, clearance-required posts, and malformed scraped text.

## Volume Reality

If free sources cannot produce 100-150 clean links, `run_summary.json` includes:

```json
"message": "Free sources could not reach target volume. Enable Brave/SerpAPI/Apify/RapidAPI booster for more coverage."
```

The tool does not scrape LinkedIn, Indeed, or Google Jobs directly. Use only legal APIs or public pages.
