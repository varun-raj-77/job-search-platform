from __future__ import annotations

import argparse
import logging
import os
import webbrowser
from datetime import timedelta
from pathlib import Path

from .config import env_key_loaded, load_env, load_settings
from .orchestrator import JobCollector


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Collect recent US frontend/software job apply links.")
    window_group = parser.add_mutually_exclusive_group()
    window_group.add_argument("--hours", type=int, default=24, help="Initial lookback window in hours.")
    window_group.add_argument("--days", type=int, help="Initial lookback window in days.")
    parser.add_argument("--limit", type=int, default=150, help="Maximum number of rows to export.")
    parser.add_argument("--output", default="jobs.csv", help="CSV output path.")
    parser.add_argument("--html-output", help="HTML output path. Defaults to the CSV path with .html extension.")
    parser.add_argument("--cache", default=".cache/jobs.sqlite3", help="SQLite cache path.")
    parser.add_argument("--config", default="config.yaml", help="Source toggle and filter config path.")
    parser.add_argument("--sources", help="Comma-separated source names to run.")
    parser.add_argument("--no-auto-expand", action="store_true", help="Disable 24h -> 48h -> 7d fallback.")
    parser.add_argument("--include-seen", action="store_true", help="Include jobs already exported in previous runs.")
    parser.add_argument("--new-only", action="store_true", help="Show only jobs that have never been seen before.")
    parser.add_argument("--open-html", action="store_true", help="Open the generated jobs.html after the run finishes.")
    parser.add_argument("--refresh-career-index", action="store_true", help="Refresh the local career page index before collection.")
    parser.add_argument("--max-career-pages", type=int, help="Limit built-in career pages indexed during refresh.")
    parser.add_argument("--no-link-verify", action="store_true", help="Skip final apply-link reachability checks.")
    parser.add_argument("--export-debug", action="store_true", help="Keep debug exports enabled. Debug CSVs are exported by default.")
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging.")
    return parser.parse_args()


def configure_logging(verbose: bool) -> logging.Logger:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    return logging.getLogger("job_collector")


def build_windows(args: argparse.Namespace) -> list[tuple[str, timedelta]]:
    if args.days:
        initial = timedelta(days=args.days)
        return [(f"{args.days} day(s)", initial)]

    initial_hours = args.hours or 24
    windows = [(f"{initial_hours} hour(s)", timedelta(hours=initial_hours))]
    if args.no_auto_expand:
        return windows

    if initial_hours < 48:
        windows.append(("48 hour(s)", timedelta(hours=48)))
    if initial_hours < 24 * 7:
        windows.append(("7 day(s)", timedelta(days=7)))
    return windows


def main() -> int:
    args = parse_args()
    logger = configure_logging(args.verbose)
    env = load_env()
    logger.info("SERPAPI_API_KEY loaded: %s", "yes" if env_key_loaded(env, "SERPAPI_API_KEY") else "no")
    settings = load_settings(args.config)
    if args.limit == 150 and settings.target_result_count != 150:
        args.limit = settings.target_result_count
    sources = [part.strip() for part in args.sources.split(",")] if args.sources else None

    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    collector = JobCollector(env=env, cache_path=args.cache, logger=logger, settings=settings)
    if args.no_link_verify:
        collector.verify_links = False
    try:
        result = collector.run(
            windows=build_windows(args),
            limit=args.limit,
            output=args.output,
            html_output=args.html_output,
            sources=sources,
            include_seen=args.include_seen,
            new_only=args.new_only,
            refresh_index=args.refresh_career_index,
            max_career_pages=args.max_career_pages,
        )
        print()
        print("\n".join(result.summary.lines()))
        print(f"  CSV: {result.csv_path}")
        print(f"  Matched CSV: {result.matched_jobs_path}")
        print(f"  Score breakdown CSV: {result.score_breakdown_path}")
        print(f"  All matched candidates debug CSV: {result.all_matched_candidates_debug_path}")
        print(f"  HTML: {result.html_path}")
        print(f"  Debug raw CSV: {result.raw_debug_path}")
        print(f"  Debug rejected CSV: {result.rejected_debug_path}")
        print(f"  Seen jobs CSV: {result.seen_jobs_path}")
        print(f"  Stale freshness debug CSV: {result.stale_freshness_debug_path}")
        print(f"  Discovery report CSV: {result.discovery_report_path}")
        print(f"  Run summary JSON: {result.run_summary_path}")
        print(f"  Bucket summary JSON: {result.bucket_summary_path}")
        print(f"  Rejected title audit CSV: {result.rejected_title_audit_path}")
        if args.open_html:
            open_html(result.html_path, logger)
        return 0
    finally:
        collector.close()


def open_html(path: Path, logger: logging.Logger) -> None:
    resolved = path.resolve()
    try:
        if os.name == "nt":
            os.startfile(str(resolved))  # type: ignore[attr-defined]
        else:
            webbrowser.open(resolved.as_uri())
        logger.info("Opened %s", resolved)
    except Exception as exc:
        logger.warning("Could not open HTML automatically: %s", exc)
