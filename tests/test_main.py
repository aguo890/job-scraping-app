import json
import pytest
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

# Provide absolute resolution logic
BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

# Import logic from main
import main as main_mod
from main import execute_scraping_run, LOCK_FILE, load_existing_jobs, process_with_harvest
from utils.harvest import BoardHarvest, OUTCOME_EMPTY, OUTCOME_FAILED, OUTCOME_OK

def test_scraper_lock_timeout_clears_stale_lock(monkeypatch):
    """
    Test that execute_scraping_run gracefully handles simulated lock offsets 
    that are older than 15 minutes.
    """
    # 1. Setup stale lock (older than 15 minutes)
    os.makedirs(LOCK_FILE.parent, exist_ok=True)
    stale_time = datetime.now() - timedelta(seconds=960)
    with open(LOCK_FILE, "w") as f:
        f.write(f"locked at {stale_time.isoformat()}")

    # 2. Prevent execute_scraping_run from actually scraping by mocking
    # asyncio.run, since we only want to test the lock clearing logic.
    monkeypatch.setattr('asyncio.run', lambda x: {"ingested_count": 0, "processed_count": 0})
    
    # Optional: Mock time.sleep to avoid jitter logic waiting in CI environments
    monkeypatch.setattr('time.sleep', lambda x: None)
    monkeypatch.setenv("GITHUB_ACTIONS", "false")

    try:
        # Run execution
        result = execute_scraping_run()

        # 3. Assertions
        # It shouldn't return the "Scraper failed: already running" message.
        # It should return "Success" (or whatever the mock completes with)
        assert "Success" in result["status"]
        assert not LOCK_FILE.exists() # The finally block or lock block will clear it
    finally:
        if LOCK_FILE.exists():
            LOCK_FILE.unlink()


def test_scraper_lock_fails_if_recent(monkeypatch):
    """
    Test that execute_scraping_run fails successfully returning an error if a lock is recent.
    """
    # 1. Setup fresh lock (younger than 15 minutes)
    os.makedirs(LOCK_FILE.parent, exist_ok=True)
    fresh_time = datetime.now() - timedelta(seconds=300) # 5 minutes ago
    with open(LOCK_FILE, "w") as f:
        f.write(f"locked at {fresh_time.isoformat()}")

    try:
        result = execute_scraping_run()
        
        # Should detect lock and fail
        assert "Failed: Scraper is already running in another process." in result["status"]
    finally:
        if LOCK_FILE.exists():
            LOCK_FILE.unlink()


ANDURIL_LIVE = "gh_andurilindustries_5135008007"
ANDURIL_LEAD = "gh_andurilindustries_9990007"


def _anduril_job(job_id, **extra):
    row = {
        "id": job_id,
        "title": "Software Engineer",
        "company": "Anduril",
        "status": "Active",
        "url": f"http://test/{job_id}",
        "source_active": True,
    }
    row.update(extra)
    return row


def _anduril_harvest(outcome, listed=(), kept=0, status=200, error=None):
    listed_ids = tuple(listed)
    return BoardHarvest(
        ok=outcome in (OUTCOME_OK, OUTCOME_EMPTY),
        id_prefix="gh_andurilindustries_",
        listed_ids=listed_ids,
        http_status=status,
        outcome=outcome,
        kept_count=kept,
    )


class _Processor:
    def __init__(self):
        self.kwargs = None

    def process_jobs(self, jobs, existing_jobs=None):
        self.kwargs = {"jobs": jobs, "existing_jobs": existing_jobs}
        return list(jobs)


class _HarvestAwareProcessor:
    def __init__(self):
        self.kwargs = None

    def process_jobs(self, jobs, existing_jobs=None, harvest_results=None):
        self.kwargs = {
            "jobs": jobs,
            "existing_jobs": existing_jobs,
            "harvest_results": harvest_results,
        }
        return list(jobs)


def test_process_with_harvest_500_keeps_active_anduril():
    processor = _Processor()
    existing = [_anduril_job(ANDURIL_LIVE, status="Applied")]
    harvest = _anduril_harvest(OUTCOME_FAILED, status=500, error="http_500")
    out = process_with_harvest(processor, [], existing, [harvest])
    assert processor.kwargs["jobs"] == []
    assert len(out) == 1
    assert out[0]["source_active"] is True
    assert out[0]["status"] == "Applied"


def test_process_with_harvest_200_empty_marks_inactive_keeps_row():
    processor = _Processor()
    existing = [_anduril_job(ANDURIL_LIVE, status="Saved")]
    harvest = _anduril_harvest(OUTCOME_EMPTY, listed=(), kept=0)
    out = process_with_harvest(processor, [], existing, [harvest])
    assert len(out) == 1
    assert out[0]["source_active"] is False
    assert out[0]["status"] == "Saved"


def test_process_with_harvest_title_filtered_stays_live():
    processor = _Processor()
    existing = [_anduril_job(ANDURIL_LEAD, title="Lead Engineer")]
    kept = [_anduril_job(ANDURIL_LIVE)]
    harvest = _anduril_harvest(OUTCOME_OK, listed=(ANDURIL_LIVE, ANDURIL_LEAD), kept=1)
    out = {job["id"]: job for job in process_with_harvest(processor, kept, existing, [harvest])}
    assert out[ANDURIL_LEAD]["source_active"] is True
    assert out[ANDURIL_LEAD]["title"] == "Lead Engineer"
    assert out[ANDURIL_LIVE]["source_active"] is True


def test_process_with_harvest_forwards_results_when_processor_accepts():
    processor = _HarvestAwareProcessor()
    harvest = _anduril_harvest(OUTCOME_OK, listed=(ANDURIL_LIVE,), kept=1)
    process_with_harvest(processor, [_anduril_job(ANDURIL_LIVE)], [], [harvest])
    assert processor.kwargs["harvest_results"] == [harvest]


def test_process_with_harvest_skips_reconcile_without_manager_results():
    processor = _Processor()
    existing = [_anduril_job(ANDURIL_LIVE)]
    out = process_with_harvest(processor, [], existing, None)
    assert out == []


def _write_jobs_agg(path: Path, jobs) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"jobs": jobs}), encoding="utf-8")


def test_load_existing_jobs_prefers_canonical_over_stale_root(tmp_path, monkeypatch):
    submodule = tmp_path / "job-scraping-app"
    _write_jobs_agg(submodule / "data" / "jobs_agg.json", [{"id": "canonical"}])
    _write_jobs_agg(tmp_path / "data" / "jobs_agg.json", [{"id": "stale-root"}])
    monkeypatch.setattr(main_mod, "BASE_DIR", submodule)
    assert load_existing_jobs() == [{"id": "canonical"}]


def test_load_existing_jobs_corrupt_canonical_raises_without_fallback(tmp_path, monkeypatch):
    submodule = tmp_path / "job-scraping-app"
    canonical = submodule / "data" / "jobs_agg.json"
    canonical.parent.mkdir(parents=True, exist_ok=True)
    canonical.write_text("{not-json", encoding="utf-8")
    _write_jobs_agg(tmp_path / "data" / "jobs_agg.json", [{"id": "legacy"}])
    monkeypatch.setattr(main_mod, "BASE_DIR", submodule)
    with pytest.raises(json.JSONDecodeError):
        load_existing_jobs()


def test_load_existing_jobs_legacy_fallback_when_canonical_absent(tmp_path, monkeypatch):
    submodule = tmp_path / "job-scraping-app"
    submodule.mkdir()
    _write_jobs_agg(tmp_path / "data" / "jobs_agg.json", [{"id": "legacy"}])
    monkeypatch.setattr(main_mod, "BASE_DIR", submodule)
    assert load_existing_jobs() == [{"id": "legacy"}]
