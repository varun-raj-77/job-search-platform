# Bright Data SERP Evaluation

Standalone evaluation only. The main collector, scoring, memory, and jobs.csv were not modified.

## Queries

- `site:linkedin.com/jobs/view "Frontend Developer" "United States"`
- `site:linkedin.com/jobs/view "React Developer" "United States"`
- `site:greenhouse.io "Frontend Engineer" "United States"`
- `site:ashbyhq.com "React Developer" "United States"`
- `site:lever.co "Frontend Developer" "United States"`

## Provider Summary

| Provider | Total URLs | Unique URLs | Duplicate URLs | LinkedIn Jobs | Greenhouse | Ashby | Lever | Workday | SmartRecruiters | iCIMS | Company Career | Other ATS | Aggregators | Avg URLs / Query | Likely Usable |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Bright Data SERP | 50 | 45 | 5 | 20 | 10 | 10 | 10 | 0 | 0 | 0 | 0 | 0 | 0 | 10.00 | 50 |
| SerpAPI | 50 | 45 | 5 | 20 | 10 | 10 | 10 | 0 | 0 | 0 | 0 | 0 | 0 | 10.00 | 50 |

## Comparison

- More URLs: Tie
- More ATS pages: Tie
- More LinkedIn jobs: Tie
- Fewer aggregators: Tie
- More unique jobs/URLs: Tie

## Recommendation

**Use both together**. The providers appear complementary enough that deduping across both is likely better than replacing one.
