# Hybrid SERP Discovery Test

Evaluation only. The main collector, scoring, memory, and jobs.csv were not modified.

Queries run: 50
Provider calls: 100

## Overall Results

- Total URLs: 761
- Unique URLs: 437
- Duplicate URLs: 324
- Bright-only: 79
- SerpAPI-only: 74
- Overlap: 284
- LinkedIn count: 78
- ATS count: 359
- Workday/SmartRecruiters/iCIMS count: 156
- Estimated usable job URLs: 437

## Provider Breakdown

| Provider | Total URLs | Unique URLs | LinkedIn | ATS | Aggregators | Estimated Usable |
|---|---:|---:|---:|---:|---:|---:|
| Bright Data SERP | 384 | 363 | 60 | 303 | 0 | 363 |
| SerpAPI | 377 | 358 | 60 | 298 | 0 | 358 |

## Recommendation

**Integrate hybrid**. The combined pool is large enough and the providers add meaningful non-overlapping URLs.

## Query Set

- `site:ashbyhq.com "Frontend Developer" "New York"`
- `site:ashbyhq.com "Frontend Engineer" "Remote"`
- `site:ashbyhq.com "JavaScript Developer" "San Francisco"`
- `site:ashbyhq.com "React Developer" "United States"`
- `site:ashbyhq.com "Software Engineer Frontend" "Remote"`
- `site:ashbyhq.com "Software Engineer I" "United States"`
- `site:ashbyhq.com "TypeScript Developer" "New York"`
- `site:ashbyhq.com "UI Engineer" "Seattle"`
- `site:greenhouse.io "Frontend Developer" "Remote"`
- `site:greenhouse.io "Frontend Engineer" "United States"`
- `site:greenhouse.io "JavaScript Developer" "New York"`
- `site:greenhouse.io "Software Engineer Frontend" "United States"`
- `site:greenhouse.io "TypeScript Developer" "Remote"`
- `site:greenhouse.io "UI Developer" "Seattle"`
- `site:greenhouse.io "UI Engineer" "San Francisco"`
- `site:icims.com "JavaScript Developer" "United States"`
- `site:icims.com "React Developer" "Seattle"`
- `site:icims.com "React Engineer" "San Francisco"`
- `site:icims.com "Software Engineer I" "Seattle"`
- `site:icims.com "UI Developer" "New York"`
- `site:icims.com "UI Engineer" "Remote"`
- `site:lever.co "Frontend Developer" "San Francisco"`
- `site:lever.co "Frontend Engineer" "New York"`
- `site:lever.co "JavaScript Developer" "Seattle"`
- `site:lever.co "React Developer" "Remote"`
- `site:lever.co "React Engineer" "United States"`
- `site:lever.co "Software Engineer Frontend" "New York"`
- `site:lever.co "Software Engineer I" "Remote"`
- `site:lever.co "TypeScript Developer" "San Francisco"`
- `site:linkedin.com/jobs/view "Frontend Developer" "United States"`
- `site:linkedin.com/jobs/view "JavaScript Developer" "Remote"`
- `site:linkedin.com/jobs/view "React Engineer" "Seattle"`
- `site:linkedin.com/jobs/view "TypeScript Developer" "United States"`
- `site:linkedin.com/jobs/view "UI Developer" "San Francisco"`
- `site:linkedin.com/jobs/view "UI Engineer" "New York"`
- `site:myworkdayjobs.com "Frontend Developer" "Seattle"`
- `site:myworkdayjobs.com "Frontend Engineer" "San Francisco"`
- `site:myworkdayjobs.com "React Developer" "New York"`
- `site:myworkdayjobs.com "React Engineer" "Remote"`
- `site:myworkdayjobs.com "Software Engineer Frontend" "San Francisco"`
- `site:myworkdayjobs.com "Software Engineer I" "New York"`
- `site:myworkdayjobs.com "TypeScript Developer" "Seattle"`
- `site:myworkdayjobs.com "UI Developer" "United States"`
- `site:smartrecruiters.com "Frontend Engineer" "Seattle"`
- `site:smartrecruiters.com "React Developer" "San Francisco"`
- `site:smartrecruiters.com "React Engineer" "New York"`
- `site:smartrecruiters.com "Software Engineer Frontend" "Seattle"`
- `site:smartrecruiters.com "Software Engineer I" "San Francisco"`
- `site:smartrecruiters.com "UI Developer" "Remote"`
- `site:smartrecruiters.com "UI Engineer" "United States"`
