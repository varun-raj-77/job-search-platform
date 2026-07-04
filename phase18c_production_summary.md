# Phase 18C Production Impact Audit

Analysis only. Production collectors, ATS gates, Decision Engine, Quality Engine, Career DNA, resume logic, adaptive search, filters, CSV schema, and HTML output were not modified.

## Inputs Used

- `run_summary.json` for the latest post-18B production result.
- `discovery_intelligence_summary.md` for latest query/source intelligence context.
- `ats_quality_gate_summary.md` for the Phase 18 simulation baseline.
- `jobs.csv` / `matched_jobs.csv` for latest visible source contribution.
- `pipeline_regression_summary.md` / `source_pipeline_breakdown.csv` for the pre-18B baseline.
- SQLite `collector_runs` history for pre/post raw, stored, rejected, and gate counters.

## Before Vs After

| Metric | Before Phase 18B | After Phase 18B | Delta |
| --- | ---: | ---: | ---: |
| Wall-clock runtime | 927.0 | 1079.7 | 152.7 |
| Raw jobs collected | 11956 | 11210 | -746.0 |
| Jobs entering Decision Engine | 93 | 64 | -29.0 |
| Final visible jobs | 24 | 31 | 7.0 |
| Apply | 12 | 19 | 7.0 |
| Maybe | 12 | 12 | 0.0 |
| Good | 11 | 18 | 7.0 |
| Risky | 13 | 13 | 0.0 |
| Reject | 0 | 0 | 0.0 |
| LinkedIn contribution | 19 | 23 | 4.0 |
| ATS/direct contribution | 5 | 8 | 3.0 |
| ATS rows processed | 11580 | 11078 | -502.0 |
| ATS rows removed early | 0 | 10430 | 10430.0 |
| ATS rows retained after early gate | 27 | 648 | 621.0 |

## Source Contribution

- Before: BrightData=19; Ashby=4; Greenhouse=1
- After: Ashby:Elicit=1; Ashby:Factory=1; Ashby:LangChain=1; Ashby:Ramp=1; Ashby:fluidstack=2; Ashby:whoop=1; BrightData:LinkedInJobs:Adaptive=23; Greenhouse:robinhood=1

## ATS Gate Telemetry

- Removed early: 10430 of 11078 ATS rows.
- Retained for normal downstream filtering/matching: 648 ATS rows.
- Raw ATS reduction versus pre-gate accepted path estimate: 10932 rows (94.4% of pre-gate ATS raw volume).

| Source | Raw | Removed Early | Retained | Visible Retained | Runtime Seconds |
| --- | ---: | ---: | ---: | ---: | ---: |
| SmartRecruiters | 802 | 795 | 7 | 0 | 46.874 |
| Ashby | 2814 | 2431 | 383 | 7 | 55.269 |
| Greenhouse | 7462 | 7204 | 258 | 1 | 66.882 |

## Answers

1. Did Phase 18B improve runtime?
No. The latest measured wall-clock runtime increased from about 927.0s to 1079.7s (+152.7s, +16.5%). The ATS row workload dropped sharply, but Bright Data polling/adaptive batches still dominate wall-clock time, and the code still fetches full ATS boards before applying post-fetch gates.

2. Did Phase 18B preserve quality?
Yes. Visible jobs improved from 24 to 31, Apply improved from 12 to 19, Good improved from 11 to 18, and ATS contribution improved from 5 to 8. Maybe held at 12, while Apply and Good increased.

3. Did Phase 18B introduce any regressions?
No quality regression is visible in the retained artifacts. The main regression risk is operational: wall-clock runtime did not improve, and source runtime telemetry shows the gate runs after network fetch, so it saves downstream processing more than elapsed time.

4. Did telemetry prove useful?
Yes. The new counters show exactly where ATS volume is being removed: early freshness, title calibration, and US/location. They also expose per-source retained/removed rows and runtime, which was missing before Phase 18B.

5. Is Phase 18B ready for production commit?
YES
Because it preserved or improved visible quality while removing 10,430 ATS rows before matching, and it added source-level telemetry. The commit should be framed as quality-gate instrumentation/downstream workload reduction, not wall-clock runtime optimization.

6. Single highest ROI engineering improvement:
Bright Data/adaptive search runtime control is now the highest ROI item. The ATS gate reduced downstream ATS workload, but wall-clock remains dominated by LinkedIn snapshot polling and repeated fallback batches.

## Top Five Remaining Opportunities

1. Bright Data adaptive runtime optimization: cache/reuse completed snapshots across rolling windows and stop/pause low-yield batches. Estimated impact: 5-8 minutes wall-clock saved with little visible-quality loss if guardrailed by latest successful query metrics.
2. Persist true stage/source wall-clock telemetry end-to-end. Estimated impact: no direct job increase, but prevents guessing and enables reliable runtime budgets per provider.
3. Query-level Bright Data evolution using Discovery Intelligence. Estimated impact: 10-25% fewer low-yield LinkedIn queries while preserving most Apply/Good output.
4. Review-gated company/source activation score, not a permanent hard skip. Estimated impact: 50-80% less low-yield ATS board volume when inactive sources are rotated/retested safely.
5. ATS location normalization improvements for ambiguous remote/company boards. Estimated impact: small direct job recovery, likely 1-3 extra useful ATS jobs per run, and lower false-negative risk.
