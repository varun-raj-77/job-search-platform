# Combined Sources Evaluation

Evaluation only. The production collector, production discovery, scoring logic, resume matching logic, memory, resumes, jobs.csv, and jobs.html were not modified.

## Sources

- LinkedIn raw jobs: 104
- LinkedIn unique jobs: 90
- Career Pages raw jobs: 10733
- Career Pages unique jobs: 10542
- Career source raw counts: `{"ashby": 2486, "company_pages": 0, "greenhouse": 7444, "icims": 0, "lever": 0, "smartrecruiters": 803, "workday": 0}`
- Overlap between LinkedIn and Career Pages: 1
- Combined unique jobs: 10631
- Duplicate jobs removed: 206

## Removed / Rejected

- Stale: 4357
- Senior: 3214
- Title mismatch: 2415
- Staffing: 299
- Backend: 44
- Mobile: 34
- Design-only: 24
- Clearance: 21
- Citizenship: 16
- QA: 2

## Resume Selection

- Resume A: 99
- Resume B: 4

## OPT

- Medium: 5232
- Unknown: 4321
- High: 629
- Low: 385
- Reject: 64

## Final Decisions

- Skip: 10528
- Maybe: 73
- Apply: 30
- Top 70 Apply/Maybe preview rows: 70

## Top Companies

- OpenAI: 19
- Mongodb: 13
- Stripe: 6
- Twilio: 4
- Flexport: 3
- Airbnb: 2
- Twitch: 2
- Factory: 2
- Gamma: 2
- Coinbase: 1
- Roblox: 1
- XChange Software Inc: 1
- Postman: 1
- Robinhood: 1
- Statsig: 1
- Mercury: 1
- Chime: 1
- Pinterest: 1
- Faire: 1
- Elicit: 1

## Top Technologies

- TypeScript: 46
- React: 41
- JavaScript: 35
- REST: 29
- AWS: 28
- Java: 27
- Testing: 26
- Python: 23
- Node.js: 14
- Kubernetes: 13
- CSS: 7
- Docker: 5
- Next.js: 5
- HTML: 4
- Spring: 3
- Kafka: 3
- GraphQL: 2
- Angular: 2
- Vue: 2
- Tailwind: 2

## Top Title Patterns

- software engineer: 5
- software engineer #: 5
- software engineer #, devtools: 2
- software engineer, memberships: 2
- software engineer , query: 2
- frontend engineer: 2
- frontend developer: 2
- frontend software engineer: 1
- software engineer, user sharing: 1
- full stack react developer: 1
- frontend engineer, quality platform: 1
- frontend engineer, observability: 1
- software engineer #, customer observability: 1
- software engineer #, atlas growth #: 1
- full stack software engineer, chatgpt finances: 1
- software engineer, product security data platforms: 1
- software engineer #, app analysis & modelling: 1
- software engineer #, autonomous freight systems: 1
- full-stack software engineer, compute foundations: 1
- frontend engineer, chatgpt engineering: 1

## Top Sponsor Companies

- OpenAI: 19
- Mongodb: 13
- Stripe: 6
- Twilio: 4
- Flexport: 3
- Airbnb: 2
- Twitch: 2
- Coinbase: 1
- Roblox: 1
- XChange Software Inc: 1
- Postman: 1
- Robinhood: 1
- Statsig: 1
- Mercury: 1
- Chime: 1

## Most Important Question

YES, based on observed data this combined source strategy can produce approximately 70 high-quality Apply/Maybe jobs in a day. The evaluator found 70 ranked Apply/Maybe preview rows, with 6 from LinkedIn and 64 from direct ATS/company sources. 57 of the preview rows had High or Medium OPT practicality. The key caveat is that LinkedIn rows currently provide LinkedIn URLs rather than direct apply links, so production needs a direct-apply resolver or must intentionally accept LinkedIn URLs as application links.
