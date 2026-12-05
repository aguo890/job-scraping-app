#!/usr/bin/env python3
"""
Main orchestration script for the job scraping application
"""
import os
import sys
import logging
import yaml
import asyncio
import time
import json
import inspect
from datetime import datetime
from pathlib import Path
import random

from fetchers import JobFetcherManager
from processor import JobProcessor
from reporter import JobReporter
from utils.harvest import reconcile_source_active, summarize_harvest


# Base directory for absolute path resolution
BASE_DIR = Path(__file__).resolve().parent

def setup_logging():
    """Configure logging"""
    log_format = '%(asctime)s - %(name)s - %(levelname)s - %(message)s'
    
    # Console handler
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(logging.INFO)
    console_handler.setFormatter(logging.Formatter(log_format))
    
    # File handler (Absolute path)
    log_dir = BASE_DIR / 'logs'
    log_dir.mkdir(exist_ok=True)
    
    log_file = log_dir / f"job_scraping_{datetime.now().strftime('%Y-%m-%d')}.log"
    file_handler = logging.FileHandler(log_file)
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(logging.Formatter(log_format))
    
    # Root logger
    root_logger = logging.getLogger()
    # Reset handlers to avoid duplication
    if root_logger.hasHandlers():
        root_logger.handlers.clear()
        
    root_logger.setLevel(logging.DEBUG)
    root_logger.addHandler(console_handler)
    root_logger.addHandler(file_handler)
    
    return root_logger


def load_config(config_file: str):
    """Load YAML configuration file.
    
    If the config file doesn't exist but a .example counterpart does,
    automatically initializes the config from the example template.
    This handles fresh clones where config/*.yaml is gitignored.
    """
    config_path = Path(config_file)

    # Auto-initialize from .example template if missing
    if not config_path.exists():
        example_path = config_path.with_suffix('.yaml.example')
        if example_path.exists():
            import shutil
            shutil.copy2(str(example_path), str(config_path))
            logging.getLogger().info(
                f"Initialized {config_path.name} from {example_path.name}"
            )
        else:
            logging.getLogger().error(f"Configuration file not found: {config_file}")
            raise FileNotFoundError(f"No such file or directory: '{config_file}'")

    try:
        with open(config_file, 'r', encoding='utf-8') as f:
            return yaml.safe_load(f)
    except yaml.YAMLError as e:
        logging.getLogger().error(f"Error parsing YAML configuration: {e}")
        raise


async def async_main(companies_filter: str = None, hn_lane: bool = False):
    """Core async execution logic"""
    logger = logging.getLogger()
    
    try:
        # Load configurations using absolute paths
        logger.info(f"Loading configurations from {BASE_DIR}/config...")
        companies_config = load_config(str(BASE_DIR / 'config' / 'companies.yaml'))
        app_config = load_config(str(BASE_DIR / 'config' / 'filtering.yaml'))
        
        companies = companies_config.get('companies', [])
        
        # Filter if argument provided
        if companies_filter:
            target_names = [name.strip().lower() for name in companies_filter.split(",")]
            companies = [c for c in companies if c['name'].lower() in target_names]
            logger.info(f"🔧 Filter active: Scraping {len(companies)} companies matching: {companies_filter}")
        
        logger.info(f"Loaded {len(companies)} companies")
        
        if not companies:
            logger.warning("No companies to scrape. Exiting.")
            return {"ingested_count": 0, "processed_count": 0}
            
        # Initialize components
        logger.info("Initializing components...")
        fetcher_manager = JobFetcherManager()
        processor = JobProcessor(app_config)
        reporter = JobReporter()
        
        # Fetch jobs
        logger.info("Fetching jobs from all sources...")
        raw_jobs = await fetcher_manager.fetch_all_jobs(companies)
        harvest_results = _manager_harvest_results(fetcher_manager)
        _log_harvest(logger, harvest_results)
        logger.info(f"Qualified {len(raw_jobs)} job postings (passed Hard Filters)")

        # Opt-in HN "Who is hiring?" lane (env HN_LANE=1 or --hn-lane). Default OFF.
        hn_counts = None
        if hn_lane:
            from hn_hiring import collect_hn_jobs

            logger.info("HN lane enabled: reading the latest 'Who is hiring?' threads...")
            hn_result = await asyncio.to_thread(collect_hn_jobs)
            hn_counts = hn_result.get("counts", {})
            logger.info(
                "HN lane: %s threads, %s comments, %s rows parsed, %s kept "
                "(hard filters); rows merge through the normal processor.",
                hn_counts.get("threads_found", 0),
                hn_counts.get("comments_found", 0),
                hn_counts.get("rows_parsed", 0),
                hn_counts.get("rows_kept", 0),
            )
            raw_jobs.extend(hn_result.get("jobs", []))

        existing_data = load_existing_jobs()

        if not raw_jobs and not existing_data:
            logger.warning("No jobs found and no existing state. Exiting.")
            return {"ingested_count": 0, "processed_count": 0}

        # Process jobs
        logger.info("Processing jobs (normalize, deduplicate, rank)...")
        processed_jobs = process_with_harvest(
            processor, raw_jobs, existing_data, harvest_results
        )
        logger.info(f"Processed to {len(processed_jobs)} unique jobs")
        
        # 4. ATOMIC SAVE & REPORTING
        if processed_jobs:
            restricted_count = sum(1 for j in processed_jobs if j.get('restriction_data', {}).get('restricted'))
            logger.info(f"📊 Scrape Summary: {len(processed_jobs)} total, {restricted_count} restricted (Visa/Clearance).")
            
            # ATOMIC PERSISTENCE: Save to jobs_agg.json
            reporter.save_jobs_json(processed_jobs)
            # Optional: Daily markdown report
            reporter.generate_markdown_report(processed_jobs)
        else:
            logger.error("❌ No jobs were successfully processed. Aborting save.")

        counts = {
            "ingested_count": len(raw_jobs),
            "processed_count": len(processed_jobs),
        }
        counts.update(summarize_harvest(harvest_results))
        if hn_counts is not None:
            counts["hn_threads"] = hn_counts.get("threads_found", 0)
            counts["hn_comments"] = hn_counts.get("comments_found", 0)
            counts["hn_rows"] = hn_counts.get("rows_kept", 0)
        return counts
    
    except Exception as e:
        logger.error(f"Error in async_main: {e}", exc_info=True)
        raise


LOCK_FILE = BASE_DIR / "data" / "scraper.lock"


def load_existing_jobs() -> list:
    """Load jobs_agg from canonical submodule data/; root legacy only if absent."""
    canonical_path = BASE_DIR / "data" / "jobs_agg.json"
    legacy_root_path = BASE_DIR.parent / "data" / "jobs_agg.json"
    if canonical_path.exists():
        data_path = canonical_path
    elif legacy_root_path.exists():
        data_path = legacy_root_path
    else:
        return []
    try:
        with open(data_path, "r", encoding="utf-8") as handle:
            content = json.load(handle)
        if not isinstance(content, dict):
            raise ValueError(f"jobs_agg envelope is not an object: {data_path}")
        jobs = content.get("jobs")
        if not isinstance(jobs, list):
            raise ValueError(f"jobs_agg 'jobs' is not a list: {data_path}")
        logging.getLogger().info(
            f"📂 Loaded {len(jobs)} existing jobs from {data_path} for state-merge."
        )
        return jobs
    except Exception as exc:
        logging.getLogger().error(f"Failed to load existing state for merge: {exc}")
        raise


def _manager_harvest_results(manager) -> list | None:
    if not hasattr(manager, "harvest_results"):
        return None
    results = manager.harvest_results
    if results is None:
        return None
    return list(results)


def _log_harvest(logger, harvest_results) -> None:
    if harvest_results is None:
        return
    summary = summarize_harvest(harvest_results)
    logger.info(
        "Harvest: ok=%s empty=%s failed=%s partial=%s listed=%s kept=%s",
        summary["harvest_ok"],
        summary["harvest_empty"],
        summary["harvest_failed"],
        summary["harvest_partial"],
        summary["listed_count"],
        summary["kept_count"],
    )


def _accepts_harvest(processor) -> bool:
    try:
        params = inspect.signature(processor.process_jobs).parameters
    except (TypeError, ValueError):
        return False
    if "harvest_results" in params:
        return True
    return any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())


def _call_processor(processor, raw_jobs, existing_jobs, harvest_results):
    kwargs = {"existing_jobs": existing_jobs}
    if harvest_results is not None and _accepts_harvest(processor):
        kwargs["harvest_results"] = harvest_results
    return processor.process_jobs(raw_jobs, **kwargs)


def process_with_harvest(processor, raw_jobs, existing_jobs, harvest_results=None):
    """Score/merge, then stamp source_active from complete harvests only."""
    processed = _call_processor(processor, raw_jobs, existing_jobs, harvest_results)
    if harvest_results is None:
        return processed
    return reconcile_source_active(existing_jobs, processed, harvest_results)

def execute_scraping_run(companies_filter: str = None, hn_lane: bool = False):
    """
    Core logic meant to be imported by the Streamlit UI or other scripts.
    Returns a dictionary summary.
    """
    setup_logging()
    logger = logging.getLogger()

    # Opt-in HN lane: env var or explicit argument. Default OFF.
    hn_lane = bool(hn_lane) or os.getenv("HN_LANE") == "1"

    # 1. Check for existing lock
    if LOCK_FILE.exists():
        try:
            with open(LOCK_FILE, "r") as f:
                content = f.read().strip()
                if content.startswith("locked at "):
                    lock_time_str = content.replace("locked at ", "")
                    lock_time = datetime.fromisoformat(lock_time_str)
                    # AGENT_NOTE: Timeout synchronized to 900s (15m) to match global standard in utils/data_manager.py
                    if (datetime.now() - lock_time).total_seconds() > 900: # 15 minutes
                        logger.warning("Stale lock file detected (older than 15 minutes). Clearing it.")
                        LOCK_FILE.unlink()
                    else:
                        return {
                            "status": "Failed: Scraper is already running in another process.", 
                            "jobs_found": 0, 
                            "duration_seconds": 0
                        }
        except Exception as e:
            logger.warning(f"Could not parse lock file date, assuming valid lock: {e}")
            return {
                "status": "Failed: Scraper is already running in another process.", 
                "jobs_found": 0, 
                "duration_seconds": 0
            }
    
    # [SRE: ANTI-BOT JITTER]
    # To avoid a consistent "Heartbeat" signature on job boards.
    if os.getenv("GITHUB_ACTIONS") == "true":
        import random
        jitter = random.randint(60, 600)  # 1-10 minutes
        logger.info(f"⏳ CI Environment detected. Jitter: Sleeping for {jitter}s...")
        time.sleep(jitter)

    logger.info("=" * 80)
    logger.info("Starting Job Scraping Run")
    logger.info("=" * 80)
    
    start_time = time.time()
    
    # Handle Windows event loop policy if needed
    if sys.platform == 'win32':
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        
    try:
        # 2. Create the lock file
        LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(LOCK_FILE, "w") as f:
            f.write(f"locked at {datetime.now().isoformat()}")

        # Use asyncio.run to execute the async logic synchronously
        # returns a dict with ingested_count and processed_count
        counts = asyncio.run(async_main(companies_filter, hn_lane=hn_lane))
        jobs_found = counts["processed_count"]
        ingested_count = counts["ingested_count"]
        duration = time.time() - start_time
        
        # [BUG FIX] Return separate counts for transparency (Ingested vs Processed)
        result = {
            "status": "Success",
            "ingested": ingested_count,
            "processed": jobs_found,
            "jobs_found": jobs_found, # Backwards compatibility
            "duration_seconds": round(duration, 2)
        }
        for key in (
            "harvest_ok",
            "harvest_empty",
            "harvest_failed",
            "harvest_partial",
            "listed_count",
            "kept_count",
            "hn_threads",
            "hn_comments",
            "hn_rows",
        ):
            if key in counts:
                result[key] = counts[key]
        
        logger.info("=" * 80)
        logger.info(f"Run Complete: {result['status']}")
        logger.info(f"  - Ingested: {result['ingested']}")
        logger.info(f"  - Processed: {result['processed']}")
        logger.info(f"  - Duration: {result['duration_seconds']}s")
        logger.info("=" * 80)
        
        return result
        
    except Exception as e:
        duration = time.time() - start_time
        logger.error(f"Scraping run failed: {e}")
        return {
            "status": f"Failed: {str(e)}",
            "jobs_found": 0,
            "duration_seconds": round(duration, 2)
        }
    finally:
        # 3. Always release the lock
        if LOCK_FILE.exists():
            try:
                os.remove(LOCK_FILE)
            except Exception as e:
                logger.error(f"Failed to remove lock file: {e}")

def main():
    """CLI Entry Point"""
    import argparse
    parser = argparse.ArgumentParser(description="Job Dashboard Scraper (CLI)")
    parser.add_argument("--companies", type=str, help="Comma-separated list of companies to scrape")
    parser.add_argument("--output", type=str, help="Path to write the output result JSON")
    parser.add_argument(
        "--hn-lane",
        action="store_true",
        help="Opt in to the Hacker News 'Who is hiring?' lane (also HN_LANE=1)",
    )
    args = parser.parse_args()
    
    print("🚀 Starting Job Scraper CLI...")
    result = execute_scraping_run(args.companies, hn_lane=args.hn_lane)
    
    if args.output:
        import json
        try:
            with open(args.output, "w") as f:
                json.dump(result, f)
        except Exception as e:
            print(f"Failed to write output to {args.output}: {e}")
    
    if "Success" in result["status"]:
        print(f"✅ Success! Found {result['jobs_found']} jobs in {result['duration_seconds']}s.")
        return 0
    else:
        print(f"❌ Error: {result['status']}")
        return 1

if __name__ == "__main__":
    sys.exit(main())
