from __future__ import annotations

import argparse
import logging

from job_collector.config import env_key_loaded, load_startup_env

STARTUP_ENV = load_startup_env(".env")

from job_collector.booster_compare import compare_boosters


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare paid job volume boosters on the same searches.")
    parser.add_argument("--hours", type=int, default=24)
    parser.add_argument("--limit", type=int, default=150)
    parser.add_argument("--max-calls", type=int, help="Maximum search calls per provider for safe smoke tests.")
    parser.add_argument("--output-csv", default="booster_comparison.csv")
    parser.add_argument("--output-json", default="booster_comparison.json")
    parser.add_argument("--no-link-verify", action="store_true")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    logging.getLogger("job_collector.compare_boosters").info(
        "SERPAPI_API_KEY loaded: %s", "yes" if env_key_loaded(STARTUP_ENV, "SERPAPI_API_KEY") else "no"
    )
    rows = compare_boosters(
        hours=args.hours,
        limit=args.limit,
        max_calls=args.max_calls,
        output_csv=args.output_csv,
        output_json=args.output_json,
        verify_links=not args.no_link_verify,
    )
    for row in rows:
        print(
            f"{row.provider}: raw={row.raw_jobs}, final={row.final_exported_jobs}, "
            f"calls={row.api_calls_consumed}, usable/call={row.usable_jobs_per_call}, "
            f"duplicates={row.duplicates}, dead={row.dead_links}, status={row.status}"
        )
    print(f"CSV: {args.output_csv}")
    print(f"JSON: {args.output_json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
