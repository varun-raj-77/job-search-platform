from job_collector.config import load_startup_env

load_startup_env(".env")

from job_collector.cli import main


if __name__ == "__main__":
    raise SystemExit(main())
