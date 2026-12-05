import json
import logging
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import pytz

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from processor import JobProcessor

PUBLISHED_ISO = "2026-01-15T12:00:00-08:00"
UPDATED_AT_ISO = "2026-09-06T20:46:09-04:00"
POISON_DISPLAY = "2026-09-06 07:06 PM"
POISON_ISO = "2026-09-06T23:06:00+00:00"
T1 = datetime(2026, 9, 6, 18, 0, 0, tzinfo=pytz.utc)
T2 = datetime(2026, 9, 7, 18, 0, 0, tzinfo=pytz.utc)

@pytest.fixture
def processor(tmp_path):
    config = {
        'keywords': {
            'exclude': [],
            'high_priority': ['intern', 'new grad']
        },
        'filtering': {
            'is_enabled': True,
            'max_years_experience': 3
        }
    }
    
    mock_file = tmp_path / "mock_applied_jobs.json"
    mock_file.write_text("[]")
    tracking_file = tmp_path / "mock_tracking.json"
    tracking_file.write_text("{}")
    config['applied_jobs_path'] = str(mock_file)
    config['tracking_path'] = str(tracking_file)
    return JobProcessor(config)

def test_extract_yoe_valid(processor):
    """Test standard experience extraction."""
    texts = [
        "3 years of experience",
        "At least 5 years of work",
        "Minimum 2+ years of experience required",
        "3-5 years of work experience"
    ]
    expected = [3, 5, 2, 3] # Note: current regex takes the first group (\d+) then max()
    for text, exp in zip(texts, expected):
        assert processor.extract_min_years_experience(text) == exp

def test_extract_yoe_false_positives(processor):
    """Test that unrelated numbers and large years are ignored."""
    texts = [
        "Summer 2026",
        "10 years of personal growth", # Missing 'experience' or 'work' context in regex
        "Windows 10",
        "HTML5",
        "Join our team of 20 engineers"
    ]
    for text in texts:
        assert processor.extract_min_years_experience(text) == 0

def test_process_jobs_bypass(processor):
    """Test that Intern/New Grad titles bypass the YOE check."""
    jobs = [{
        "id": "1",
        "title": "Software Engineering Intern",
        "company": "TestCorp",
        "location": "Remote",
        "url": "http://test.com",
        "description": "Requires 10 years of experience" # High YOE in description
    }]
    
    # max_exp in fixture is 3
    processed = processor.process_jobs(jobs)
    assert len(processed) == 1
    # Check that the core title is correct (it might have a 🔥 icon)
    assert "Software Engineering Intern" in processed[0]['title']

def test_process_jobs_no_bypass_for_description(processor):
    """Test that keywords in description do NOT bypass the YOE check (prevent Senior bypass)."""
    jobs = [{
        "id": "2",
        "title": "Senior Software Engineer",
        "company": "TestCorp",
        "location": "Remote",
        "url": "http://test.com",
        "date_posted": "2024-01-01",
        "description": "Requires 8 years of experience. We also hire interns." 
    }]
    
    processed = processor.process_jobs(jobs)
    # Should be penalized because it requires 8 years and title is NOT entry-level
    assert len(processed) == 1
    assert processed[0]['score'] < 0  # Verify soft penalty was applied

def test_process_jobs_disqualification(processor):
    """Test that non-entry roles are disqualified by high YOE."""
    jobs = [{
        "id": "3",
        "title": "Software Engineer",
        "company": "TestCorp",
        "location": "Remote",
        "url": "http://test.com",
        "date_posted": "2024-01-01",
        "description": "Requires 5 years of experience"
    }]
    
    processed = processor.process_jobs(jobs)
    # Should be penalized because it requires 5 years and title is NOT entry-level
    assert len(processed) == 1
    assert processed[0]['score'] < 0  # Verify soft penalty was applied


def _base_job(job_id: str, title: str = "Software Engineer", **overrides) -> dict:
    job = {
        "id": job_id,
        "title": title,
        "company": "TestCorp",
        "location": "Remote",
        "url": f"http://test.com/{job_id}",
        "date_posted": "2024-01-01",
        "description": "Build software with teammates.",
    }
    job.update(overrides)
    return job


def _applied_processor(tmp_path, applied_records, tracking=None) -> JobProcessor:
    mock_file = tmp_path / "mock_applied_jobs.json"
    mock_file.write_text(json.dumps(applied_records), encoding="utf-8")
    tracking_file = tmp_path / "mock_tracking.json"
    tracking_file.write_text(json.dumps(tracking or {}), encoding="utf-8")
    return JobProcessor(
        config_input={
            "applied_jobs_path": str(mock_file),
            "tracking_path": str(tracking_file),
        },
        config_override={
            "titles": {"high_priority": [], "neutral": [], "exclude": []},
            "filtering": {
                "max_years_experience": 2,
                "strict_mode": False,
                "yoe_penalty_multiplier": -100,
            },
            "tiered_skills": {"tier1": [], "tier2": [], "tier3": []},
            "penalty_skills": [],
            "restrictions": {"enabled": False},
        },
    )


def test_applied_does_not_add_score_bonus(tmp_path):
    applied_id = "applied-1"
    open_id = "open-1"
    processor = _applied_processor(tmp_path, [{"id": applied_id}])
    processed = processor.process_jobs(
        [_base_job(applied_id), _base_job(open_id)]
    )
    by_id = {job["id"]: job for job in processed}
    assert by_id[applied_id]["score"] == by_id[open_id]["score"]
    assert by_id[applied_id]["is_applied"] is True
    assert by_id[applied_id]["status"] == "Applied"
    assert by_id[open_id]["is_applied"] is False
    assert by_id[open_id]["status"] == "Active"


def test_applied_survives_strict_mode_drop(tmp_path):
    applied_id = "applied-yoe"
    open_id = "open-yoe"
    processor = _applied_processor(tmp_path, [{"id": applied_id}])
    processor.strict_mode = True
    landmine = "Requires 10 years of experience"
    processed = processor.process_jobs(
        [
            _base_job(applied_id, description=landmine),
            _base_job(open_id, description=landmine),
        ]
    )
    by_id = {job["id"]: job for job in processed}
    assert applied_id in by_id
    assert open_id not in by_id
    assert by_id[applied_id]["is_applied"] is True
    assert by_id[applied_id]["score"] >= 0


def test_ghost_restore_does_not_add_score_bonus(tmp_path):
    ghost = {
        "id": "ghost-1",
        "title": "Software Engineer",
        "company": "GhostCorp",
        "location": "Remote",
        "url": "http://ghost.test/ghost-1",
        "score": 50,
        "status": "Applied",
        "is_applied": True,
    }
    processor = _applied_processor(tmp_path, [ghost])
    processed = processor._evaluate_and_score([_base_job("other-1")])
    by_id = {job["id"]: job for job in processed}
    restored = by_id["ghost-1"]
    assert restored["status"] == "Applied"
    assert restored.get("is_ghost") is not True
    assert restored["status"] != "Applied (Closed)"
    assert restored["score"] == 50
    assert restored["score"] != 1050


def test_sync_refreshes_gold_ticket_scores(processor):
    existing = [
        {
            "id": "gold-1",
            "title": "Old Title",
            "company": "OldCo",
            "location": "Old City",
            "url": "http://old.test",
            "status": "Applied",
            "is_applied": True,
            "applied_at": "2024-06-01T00:00:00",
            "score": 2500,
        }
    ]
    new_jobs = [
        {
            "id": "gold-1",
            "title": "New Title",
            "company": "NewCo",
            "location": "New City",
            "url": "http://new.test",
            "status": "Active",
            "is_applied": False,
            "score": 400,
            "matched_tiers": {"tier1": ["PYTHON"], "tier2": [], "tier3": []},
            "fetch_date": "2026-09-05T00:00:00+00:00",
        }
    ]
    result = processor.sync_job_state(existing, new_jobs)
    row = next(job for job in result if job["id"] == "gold-1")
    assert row["score"] == 400
    assert row["status"] == "Applied"
    assert row["is_applied"] is True
    assert row["applied_at"] == "2024-06-01T00:00:00"
    assert row["title"] == "New Title"
    assert row["company"] == "NewCo"


def _is_unknown_posted(job: dict) -> bool:
    return job.get("date_posted") in (None, "") and job.get("date_posted_iso") in (
        None,
        "",
    )


def _freeze_utcnow(monkeypatch, when: datetime) -> None:
    monkeypatch.setattr("processor._utcnow", lambda: when)


def _row(jobs: list, job_id: str) -> dict:
    return next(job for job in jobs if job["id"] == job_id)


def test_missing_and_invalid_date_stay_unknown_across_two_scrapes(tmp_path, monkeypatch):
    processor = _applied_processor(tmp_path, [])
    missing = _base_job("missing-date", date_posted="")
    invalid = _base_job("invalid-date", date_posted="not-a-real-date")
    absent = _base_job("absent-date")
    del absent["date_posted"]

    _freeze_utcnow(monkeypatch, T1)
    first = processor.process_jobs([missing, invalid, absent])
    _freeze_utcnow(monkeypatch, T2)
    second = processor.process_jobs(
        [missing, invalid, absent], existing_jobs=first
    )

    assert len(second) == 3
    for job_id in ("missing-date", "invalid-date", "absent-date"):
        row = _row(second, job_id)
        assert _is_unknown_posted(row)
        assert "🔥" not in row["title"]
        assert row["first_seen"] == _row(first, job_id)["first_seen"]
        assert row["fetch_date"] != _row(first, job_id)["fetch_date"]


def test_same_job_later_scrape_keeps_published_and_first_seen(tmp_path, monkeypatch):
    processor = _applied_processor(tmp_path, [])
    raw = _base_job("stable-1", date_posted=PUBLISHED_ISO)
    _freeze_utcnow(monkeypatch, T1)
    first = processor.process_jobs([raw])
    _freeze_utcnow(monkeypatch, T2)
    second = processor.process_jobs([raw], existing_jobs=first)

    row1, row2 = first[0], second[0]
    assert row2["date_posted"] == row1["date_posted"]
    assert row2["date_posted_iso"] == row1["date_posted_iso"]
    assert row2["first_seen"] == row1["first_seen"] == T1.isoformat()
    assert row2["fetch_date"] != row1["fetch_date"]
    assert "🔥" not in row2["title"]


def test_newer_source_edit_does_not_move_posting_date(tmp_path, monkeypatch):
    processor = _applied_processor(tmp_path, [])
    _freeze_utcnow(monkeypatch, T1)
    first = processor.process_jobs(
        [_base_job("edit-1", date_posted=PUBLISHED_ISO)]
    )
    _freeze_utcnow(monkeypatch, T2)
    second = processor.process_jobs(
        [_base_job("edit-1", date_posted=UPDATED_AT_ISO)],
        existing_jobs=first,
    )
    assert second[0]["date_posted"] == first[0]["date_posted"]
    assert second[0]["date_posted_iso"] == first[0]["date_posted_iso"]
    assert second[0]["first_seen"] == first[0]["first_seen"]


def test_earlier_authoritative_source_repairs_poisoned_date(tmp_path, monkeypatch):
    processor = _applied_processor(tmp_path, [])
    poisoned = {
        "id": "poison-1",
        "title": "Software Engineer",
        "company": "TestCorp",
        "location": "Remote",
        "url": "http://test.com/poison-1",
        "score": 10,
        "status": "Active",
        "date_posted": POISON_DISPLAY,
        "date_posted_iso": POISON_ISO,
        "first_seen": "2026-08-01T00:00:00+00:00",
        "fetch_date": POISON_ISO,
        "extra_unmodeled": {"keep": True},
    }
    _freeze_utcnow(monkeypatch, T2)
    repaired = processor.process_jobs(
        [_base_job("poison-1", date_posted=PUBLISHED_ISO)],
        existing_jobs=[poisoned],
    )
    row = repaired[0]
    assert row["date_posted"] != POISON_DISPLAY
    assert "2026-01-15" in (row.get("date_posted_iso") or "")
    assert row["first_seen"] == "2026-08-01T00:00:00+00:00"
    assert row["extra_unmodeled"] == {"keep": True}


def test_fresh_real_publication_still_boosts(tmp_path, monkeypatch):
    processor = _applied_processor(tmp_path, [])
    _freeze_utcnow(monkeypatch, T1)
    fresh_iso = (T1 - timedelta(hours=2)).isoformat()
    processed = processor.process_jobs(
        [
            _base_job("fresh-1", date_posted=fresh_iso),
            _base_job("old-1", date_posted=PUBLISHED_ISO),
            _base_job("unknown-1", date_posted=""),
        ]
    )
    by_id = {job["id"]: job for job in processed}
    assert by_id["fresh-1"]["score"] == by_id["old-1"]["score"] + 50
    assert by_id["unknown-1"]["score"] == by_id["old-1"]["score"]
    assert "🔥" in by_id["fresh-1"]["title"]
    assert "🔥" not in by_id["old-1"]["title"]
    assert "🔥" not in by_id["unknown-1"]["title"]
    assert _is_unknown_posted(by_id["unknown-1"])


def test_timezone_repeat_parse_is_stable(tmp_path, monkeypatch):
    processor = _applied_processor(tmp_path, [])
    raw = _base_job("tz-1", date_posted=PUBLISHED_ISO)
    _freeze_utcnow(monkeypatch, T1)
    first = processor.process_jobs([raw])
    _freeze_utcnow(monkeypatch, T2)
    second = processor.process_jobs([raw], existing_jobs=first)
    replay = dict(raw)
    replay["date_posted"] = first[0]["date_posted"]
    third = processor.process_jobs([replay], existing_jobs=second)

    assert first[0]["date_posted"] == second[0]["date_posted"] == third[0]["date_posted"]
    assert first[0]["date_posted_iso"] == third[0]["date_posted_iso"]
    first_dt = datetime.fromisoformat(first[0]["date_posted_iso"])
    third_dt = datetime.fromisoformat(third[0]["date_posted_iso"])
    assert first_dt == third_dt
    assert abs((first_dt - third_dt).total_seconds()) < 1


def test_partial_scrape_retains_applied_saved_and_unrelated(tmp_path, monkeypatch):
    processor = _applied_processor(tmp_path, [])
    _freeze_utcnow(monkeypatch, T1)
    first = processor.process_jobs(
        [
            _base_job("applied-keep", date_posted=PUBLISHED_ISO),
            _base_job("saved-keep", date_posted=PUBLISHED_ISO),
            _base_job("unrelated-old", date_posted=PUBLISHED_ISO),
        ]
    )
    by_id = {job["id"]: job for job in first}
    by_id["applied-keep"]["status"] = "Applied"
    by_id["applied-keep"]["is_applied"] = True
    by_id["applied-keep"]["applied_at"] = "2026-08-01T00:00:00"
    by_id["applied-keep"]["cv_pdf_path"] = "/tmp/applied.pdf"
    by_id["saved-keep"]["status"] = "Saved"
    by_id["saved-keep"]["saved"] = True
    by_id["unrelated-old"]["extra_unmodeled"] = "stays"
    by_id["unrelated-old"]["notes"] = "user note"

    _freeze_utcnow(monkeypatch, T2)
    second = processor.process_jobs(
        [_base_job("brand-new", date_posted=PUBLISHED_ISO)],
        existing_jobs=first,
    )
    result = {job["id"]: job for job in second}
    assert set(result) == {
        "applied-keep",
        "saved-keep",
        "unrelated-old",
        "brand-new",
    }
    assert result["applied-keep"]["status"] == "Applied"
    assert result["applied-keep"]["applied_at"] == "2026-08-01T00:00:00"
    assert result["applied-keep"]["cv_pdf_path"] == "/tmp/applied.pdf"
    assert result["saved-keep"]["status"] == "Saved"
    assert result["saved-keep"]["saved"] is True
    assert result["unrelated-old"]["extra_unmodeled"] == "stays"
    assert result["unrelated-old"]["notes"] == "user note"


def test_empty_scrape_retains_existing_without_closure(tmp_path, monkeypatch):
    processor = _applied_processor(tmp_path, [])
    _freeze_utcnow(monkeypatch, T1)
    existing = processor.process_jobs(
        [_base_job("keep-empty", date_posted=PUBLISHED_ISO)]
    )
    _freeze_utcnow(monkeypatch, T2)
    retained = processor.process_jobs([], existing_jobs=existing)
    assert len(retained) == 1
    assert retained[0]["id"] == "keep-empty"
    assert retained[0]["status"] != "Applied (Closed)"
    assert retained[0]["date_posted"] == existing[0]["date_posted"]


def test_repeat_scrape_refreshes_salary_url_raw_keeps_user_fields(
    tmp_path, monkeypatch
):
    processor = _applied_processor(tmp_path, [])
    _freeze_utcnow(monkeypatch, T1)
    first = processor.process_jobs(
        [_base_job("pay-1", date_posted=PUBLISHED_ISO, url="http://old.test")]
    )
    first[0]["status"] = "Saved"
    first[0]["saved"] = True
    first[0]["cv_yaml_path"] = "/tmp/pay.yaml"
    first[0]["cv_pdf_path"] = "/tmp/pay.pdf"
    first[0]["salary_min"] = 1
    first[0]["extra_unmodeled"] = "keep"

    paid_raw = {
        "compensation": {
            "compensationTiers": [
                {
                    "components": [
                        {
                            "compensationType": "Salary",
                            "minValue": 180000,
                            "maxValue": 180000,
                            "interval": "1 YEAR",
                        }
                    ]
                }
            ]
        }
    }
    _freeze_utcnow(monkeypatch, T2)
    second = processor.process_jobs(
        [
            _base_job(
                "pay-1",
                date_posted=UPDATED_AT_ISO,
                url="http://new.test/pay-1",
                raw_data=paid_raw,
            )
        ],
        existing_jobs=first,
    )
    row = second[0]
    assert row["url"] == "http://new.test/pay-1"
    assert row["raw_data"] == paid_raw
    assert row["salary_min"] == 180000
    assert row["status"] == "Saved"
    assert row["saved"] is True
    assert row["cv_pdf_path"] == "/tmp/pay.pdf"
    assert row["cv_yaml_path"] == "/tmp/pay.yaml"
    assert row["extra_unmodeled"] == "keep"
    assert row["date_posted"] == first[0]["date_posted"]
    assert row["first_seen"] == first[0]["first_seen"]


def test_source_description_and_date_posted_source_retained(tmp_path, monkeypatch):
    processor = _applied_processor(tmp_path, [])
    _freeze_utcnow(monkeypatch, T1)
    raw = _base_job(
        "src-1",
        date_posted="2026-01-15T20:00:00+00:00",
        date_posted_source="publishedAt",
        source="ashby",
        description="Keep this JD compensation $80,000",
    )
    row = processor.process_jobs([raw])[0]
    assert row["source"] == "ashby"
    assert "Keep this JD" in row["description"]
    assert row["date_posted_source"] == "publishedAt"
    assert row["date_posted"].startswith("2026-01-15T20:00:00")


def test_canonical_iso_repeat_stable(tmp_path, monkeypatch):
    processor = _applied_processor(tmp_path, [])
    iso = "2026-01-15T20:00:00+00:00"
    raw = _base_job(
        "iso-1", date_posted=iso, date_posted_source="first_published", source="greenhouse"
    )
    _freeze_utcnow(monkeypatch, T1)
    first = processor.process_jobs([raw])
    _freeze_utcnow(monkeypatch, T2)
    second = processor.process_jobs([raw], existing_jobs=first)
    assert first[0]["date_posted"] == second[0]["date_posted"]
    assert first[0]["date_posted_iso"] == second[0]["date_posted_iso"]
    assert "+00:00" in first[0]["date_posted"]
    assert datetime.fromisoformat(first[0]["date_posted"]) == datetime.fromisoformat(iso)


def test_poison_cleared_when_incoming_has_no_authoritative_date(tmp_path, monkeypatch):
    processor = _applied_processor(tmp_path, [])
    poisoned = {
        "id": "poison-clear",
        "title": "Software Engineer",
        "company": "TestCorp",
        "location": "Remote",
        "url": "http://test.com/poison-clear",
        "score": 10,
        "status": "Active",
        "date_posted": POISON_DISPLAY,
        "date_posted_iso": POISON_ISO,
        "fetch_date": POISON_ISO,
        "source": "ashby",
        "description": "old jd",
    }
    incoming = _base_job(
        "poison-clear",
        date_posted=None,
        date_posted_source=None,
        source="ashby",
        description="new jd",
    )
    _freeze_utcnow(monkeypatch, T2)
    row = processor.process_jobs([incoming], existing_jobs=[poisoned])[0]
    assert _is_unknown_posted(row)
    assert row.get("date_posted_source") in (None, "")
    assert row["description"] == "new jd"
    assert row["source"] == "ashby"


def test_truthful_publication_kept_when_incoming_missing(tmp_path, monkeypatch):
    processor = _applied_processor(tmp_path, [])
    existing = {
        "id": "keep-truth",
        "title": "Software Engineer",
        "company": "TestCorp",
        "location": "Remote",
        "url": "http://test.com/keep-truth",
        "score": 10,
        "status": "Active",
        "date_posted": "2026-01-15T20:00:00+00:00",
        "date_posted_iso": "2026-01-15T20:00:00+00:00",
        "date_posted_source": "first_published",
        "first_seen": "2026-02-01T00:00:00+00:00",
        "fetch_date": "2026-02-01T00:00:00+00:00",
        "source": "greenhouse",
        "description": "orig",
    }
    incoming = _base_job(
        "keep-truth",
        date_posted=None,
        date_posted_source=None,
        source="greenhouse",
        description="updated",
    )
    _freeze_utcnow(monkeypatch, T2)
    row = processor.process_jobs([incoming], existing_jobs=[existing])[0]
    assert "2026-01-15" in (row.get("date_posted") or "")
    assert row["date_posted_source"] == "first_published"
    assert row["first_seen"] == "2026-02-01T00:00:00+00:00"
    assert row["description"] == "updated"


def test_first_seen_inferred_from_fetch_date_not_publication(tmp_path, monkeypatch):
    processor = _applied_processor(tmp_path, [])
    existing = {
        "id": "seen-1",
        "title": "Software Engineer",
        "company": "TestCorp",
        "location": "Remote",
        "url": "http://test.com/seen-1",
        "score": 10,
        "status": "Active",
        "date_posted": "2026-01-15T20:00:00+00:00",
        "date_posted_iso": "2026-01-15T20:00:00+00:00",
        "date_posted_source": "publishedAt",
        "fetch_date": "2026-08-01T00:00:00+00:00",
        "source": "ashby",
        "description": "jd",
    }
    _freeze_utcnow(monkeypatch, T2)
    row = processor.process_jobs(
        [_base_job("seen-1", date_posted="2026-01-15T20:00:00+00:00",
                   date_posted_source="publishedAt", source="ashby")],
        existing_jobs=[existing],
    )[0]
    assert row["first_seen"] == "2026-08-01T00:00:00+00:00"
    assert row["date_posted"] != row["first_seen"]
    assert "2026-01-15" in row["date_posted"]


def test_tracking_json_protects_saved_and_applied_from_drop_and_retention(
    tmp_path, monkeypatch
):
    tracking = {
        "track-saved": {"saved": True},
        "track-applied": {
            "status": "Applied",
            "saved": True,
            "cv_pdf_path": "/tmp/applied.pdf",
        },
        "track-hidden": {"status": "Hidden"},
    }
    processor = _applied_processor(tmp_path, [], tracking=tracking)
    processor.strict_mode = True
    landmine = "Requires 10 years of experience"
    _freeze_utcnow(monkeypatch, T1)
    processed = processor.process_jobs(
        [
            _base_job("track-saved", description=landmine),
            _base_job("track-applied", description=landmine),
            _base_job("track-hidden", description=landmine),
            _base_job("untracked-drop", description=landmine),
        ]
    )
    by_id = {job["id"]: job for job in processed}
    assert "untracked-drop" not in by_id
    assert by_id["track-saved"]["is_applied"] is False
    assert by_id["track-saved"]["saved"] is True
    assert by_id["track-saved"]["status"] != "Applied"
    assert by_id["track-applied"]["is_applied"] is True
    assert by_id["track-applied"]["status"] == "Applied"
    assert by_id["track-applied"]["cv_pdf_path"] == "/tmp/applied.pdf"
    assert by_id["track-hidden"]["is_applied"] is False
    assert by_id["track-hidden"]["status"] == "Hidden"

    stale = dict(by_id["track-saved"])
    stale["fetch_date"] = (T1 - timedelta(days=200)).isoformat()
    stale["first_seen"] = stale["fetch_date"]
    _freeze_utcnow(monkeypatch, T1)
    retained = processor.process_jobs(
        [_base_job("fresh-unrelated", date_posted=PUBLISHED_ISO)],
        existing_jobs=[stale],
    )
    ids = {job["id"] for job in retained}
    assert "track-saved" in ids
    assert "fresh-unrelated" in ids


def test_empty_scrape_does_not_close_tracked_jobs(tmp_path, monkeypatch):
    tracking = {"track-applied": {"status": "Applied", "saved": True}}
    processor = _applied_processor(tmp_path, [], tracking=tracking)
    _freeze_utcnow(monkeypatch, T1)
    existing = processor.process_jobs(
        [_base_job("track-applied", date_posted=PUBLISHED_ISO)]
    )
    _freeze_utcnow(monkeypatch, T2)
    retained = processor.process_jobs([], existing_jobs=existing)
    assert retained[0]["id"] == "track-applied"
    assert retained[0]["status"] == "Applied"
    assert retained[0]["status"] != "Applied (Closed)"
    assert retained[0].get("is_ghost") is not True


def test_processor_reporter_load_roundtrip_keeps_identity_fields(tmp_path, monkeypatch):
    from reporter import JobReporter

    processor = _applied_processor(tmp_path, [])
    _freeze_utcnow(monkeypatch, T1)
    processed = processor.process_jobs(
        [
            _base_job(
                "round-1",
                date_posted="2026-04-20T22:16:37.112+00:00",
                date_posted_source="publishedAt",
                source="ashby",
                description="Compensation $80,000 - $95,000",
            )
        ]
    )
    row = processed[0]
    assert row["source"] == "ashby"
    assert "80,000" in row["description"]
    assert row["date_posted_source"] == "publishedAt"

    out_dir = tmp_path / "agg"
    out_dir.mkdir()
    reporter = JobReporter(output_dir=str(out_dir), report_dir=str(tmp_path / "rep"))
    saved_path = reporter.save_jobs_json(processed)
    loaded = json.loads(Path(saved_path).read_text(encoding="utf-8"))["jobs"][0]
    assert loaded["source"] == "ashby"
    assert "80,000" in (loaded.get("description") or "")
    assert loaded.get("date_posted") in (row["date_posted"], row["date_posted_iso"])
    for key in ("date_posted_source", "date_posted_iso", "first_seen"):
        if key in loaded:
            assert loaded[key] == row[key]


ANDURIL_LIVE = "gh_andurilindustries_5135008007"
ANDURIL_LEAD = "gh_andurilindustries_9990007"


def _anduril_harvest(outcome, listed=(), status=200):
    from utils.harvest import BoardHarvest, OUTCOME_EMPTY, OUTCOME_OK

    return BoardHarvest(
        ok=outcome in (OUTCOME_OK, OUTCOME_EMPTY),
        id_prefix="gh_andurilindustries_",
        listed_ids=tuple(listed),
        http_status=status,
        outcome=outcome,
        checked_at=T1.isoformat(),
    )


def test_harvest_500_does_not_close_or_purge(tmp_path, monkeypatch):
    from utils.harvest import OUTCOME_FAILED

    processor = _applied_processor(tmp_path, [])
    _freeze_utcnow(monkeypatch, T1)
    existing = processor.process_jobs(
        [_base_job(ANDURIL_LIVE, date_posted=PUBLISHED_ISO)]
    )
    existing[0]["status"] = "Applied"
    existing[0]["is_applied"] = True
    _freeze_utcnow(monkeypatch, T2)
    out = processor.process_jobs(
        [_base_job("gh_other_1", date_posted=PUBLISHED_ISO)],
        existing_jobs=existing,
        harvest_results=[_anduril_harvest(OUTCOME_FAILED, listed=(), status=500)],
    )
    by_id = {job["id"]: job for job in out}
    assert ANDURIL_LIVE in by_id
    assert by_id[ANDURIL_LIVE]["source_active"] is True
    assert by_id[ANDURIL_LIVE]["status"] == "Applied"
    assert by_id[ANDURIL_LIVE]["status"] != "Applied (Closed)"


def test_harvest_200_empty_marks_source_inactive_keeps_row(tmp_path, monkeypatch):
    from utils.harvest import OUTCOME_EMPTY

    processor = _applied_processor(tmp_path, [])
    _freeze_utcnow(monkeypatch, T1)
    existing = processor.process_jobs(
        [_base_job(ANDURIL_LIVE, date_posted=PUBLISHED_ISO)]
    )
    existing[0]["status"] = "Saved"
    existing[0]["saved"] = True
    _freeze_utcnow(monkeypatch, T2)
    out = processor.process_jobs(
        [],
        existing_jobs=existing,
        harvest_results=[_anduril_harvest(OUTCOME_EMPTY, listed=())],
    )
    assert len(out) == 1
    assert out[0]["source_active"] is False
    assert out[0]["status"] == "Saved"
    assert out[0]["source_checked_at"] == T1.isoformat()


def test_harvest_title_filtered_listed_id_stays_live(tmp_path, monkeypatch):
    from utils.harvest import OUTCOME_OK

    processor = _applied_processor(tmp_path, [])
    _freeze_utcnow(monkeypatch, T1)
    existing = processor.process_jobs(
        [_base_job(ANDURIL_LEAD, title="Lead Software Engineer", date_posted=PUBLISHED_ISO)]
    )
    _freeze_utcnow(monkeypatch, T2)
    kept = [_base_job(ANDURIL_LIVE, date_posted=PUBLISHED_ISO)]
    out = {
        job["id"]: job
        for job in processor.process_jobs(
            kept,
            existing_jobs=existing,
            harvest_results=[
                _anduril_harvest(OUTCOME_OK, listed=(ANDURIL_LIVE, ANDURIL_LEAD))
            ],
        )
    }
    assert ANDURIL_LEAD in out
    assert out[ANDURIL_LEAD]["source_active"] is True
    assert out[ANDURIL_LIVE]["source_active"] is True
    assert out[ANDURIL_LEAD]["status"] != "Applied (Closed)"


def test_stale_untracked_row_is_not_auto_purged(tmp_path, monkeypatch):
    processor = _applied_processor(tmp_path, [])
    _freeze_utcnow(monkeypatch, T1)
    existing = processor.process_jobs(
        [_base_job("stale-1", date_posted=PUBLISHED_ISO)]
    )
    existing[0]["fetch_date"] = (T1 - timedelta(days=200)).isoformat()
    _freeze_utcnow(monkeypatch, T2)
    out = processor.process_jobs(
        [_base_job("fresh-1", date_posted=PUBLISHED_ISO)],
        existing_jobs=existing,
    )
    assert {job["id"] for job in out} == {"stale-1", "fresh-1"}


# --- Repost / sibling detection -------------------------------------------

REDWOOD_DEAD_ID = "gh_redwoodmaterials_6097367004"
REDWOOD_NEW_ID = "gh_redwoodmaterials_6248625004"
REDWOOD_TITLE = "Software Engineer - Site Controller"


def _dead_row(job_id: str, title: str, company: str = "Redwood Materials", **overrides) -> dict:
    row = {
        "id": job_id,
        "title": title,
        "company": company,
        "location": "Reno, NV",
        "url": f"http://test.com/{job_id}",
        "score": 120,
        "status": "Active",
        "description": "Controls engineering for the site.",
        "source_active": False,
        "source_checked_at": "2026-11-01T00:00:00+00:00",
        "fetch_date": "2026-11-01T00:00:00+00:00",
        "first_seen": "2026-09-01T00:00:00+00:00",
    }
    row.update(overrides)
    return row


def _repost_job(job_id: str, title: str = REDWOOD_TITLE, **overrides) -> dict:
    job = _base_job(
        job_id, title=title, company="Redwood Materials", date_posted=PUBLISHED_ISO
    )
    job.update(overrides)
    return job


def test_normalize_title_for_repost_strips_levels_and_punctuation():
    from processor import normalize_title_for_repost

    assert normalize_title_for_repost("  Senior Software Engineer II ") == "software engineer"
    assert normalize_title_for_repost("Software Engineer – Site Controller") == (
        "software engineer site controller"
    )
    assert normalize_title_for_repost(REDWOOD_TITLE + " - 6248625004") == (
        "software engineer site controller"
    )
    assert normalize_title_for_repost("") == ""


def test_find_repost_of_exact_then_fuzzy_then_none():
    from processor import find_repost_of

    dead = [
        {"id": "dead-1", "title": "Software Engineer - Site Controller"},
        {"id": "dead-2", "title": "Sales Operations Analyst"},
    ]
    exact = find_repost_of("Senior Software Engineer II - Site Controller", dead)
    assert exact["id"] == "dead-1"

    fuzzy = find_repost_of("Software Engineer - Site Controller (Remote)", dead)
    assert fuzzy["id"] == "dead-1"

    assert find_repost_of("Data Center Technician", dead) is None
    assert find_repost_of("", dead) is None


def test_repost_detection_links_new_req_to_dead_row(tmp_path, monkeypatch, caplog):
    processor = _applied_processor(tmp_path, [])
    dead = _dead_row(REDWOOD_DEAD_ID, REDWOOD_TITLE)
    _freeze_utcnow(monkeypatch, T2)

    with caplog.at_level(logging.INFO, logger="processor"):
        out = processor.process_jobs(
            [_repost_job(REDWOOD_NEW_ID)], existing_jobs=[dead]
        )

    by_id = {job["id"]: job for job in out}
    assert by_id[REDWOOD_NEW_ID]["repost_of"] == REDWOOD_DEAD_ID
    assert by_id[REDWOOD_DEAD_ID]["reposted_as"] == REDWOOD_NEW_ID
    assert "♻️ Repost detected" in caplog.text
    assert REDWOOD_DEAD_ID in caplog.text
    assert REDWOOD_TITLE in caplog.text

    # A later scrape of the same new id keeps the link (fresh rows never carry it).
    _freeze_utcnow(monkeypatch, T2 + timedelta(days=1))
    again = processor.process_jobs(
        [_repost_job(REDWOOD_NEW_ID)], existing_jobs=out
    )
    again_by_id = {job["id"]: job for job in again}
    assert again_by_id[REDWOOD_NEW_ID]["repost_of"] == REDWOOD_DEAD_ID
    assert again_by_id[REDWOOD_DEAD_ID]["reposted_as"] == REDWOOD_NEW_ID


def test_repost_detection_normalizes_level_suffixes(tmp_path):
    processor = _applied_processor(tmp_path, [])
    dead = _dead_row("gh_x_1", "Senior Software Engineer II")
    out = processor.sync_job_state(
        [dead], [_repost_job("gh_x_2", title="Software Engineer")]
    )
    by_id = {job["id"]: job for job in out}
    assert by_id["gh_x_2"]["repost_of"] == "gh_x_1"
    assert by_id["gh_x_1"]["reposted_as"] == "gh_x_2"


def test_repost_detection_fuzzy_above_threshold(tmp_path):
    processor = _applied_processor(tmp_path, [])
    dead = _dead_row("gh_x_1", REDWOOD_TITLE)
    out = processor.sync_job_state(
        [dead],
        [_repost_job("gh_x_2", title="Software Engineer - Site Controls")],
    )
    by_id = {job["id"]: job for job in out}
    assert by_id["gh_x_2"]["repost_of"] == "gh_x_1"


def test_repost_detection_skips_dissimilar_and_cross_company(tmp_path):
    processor = _applied_processor(tmp_path, [])
    dead = _dead_row("gh_x_1", REDWOOD_TITLE)
    out = processor.sync_job_state(
        [dead],
        [
            _repost_job("gh_x_2", title="Data Center Technician"),
            _repost_job("gh_x_3", title=REDWOOD_TITLE, company="OtherCo"),
        ],
    )
    by_id = {job["id"]: job for job in out}
    assert "repost_of" not in by_id["gh_x_2"]
    assert "repost_of" not in by_id["gh_x_3"]
    assert "reposted_as" not in by_id["gh_x_1"]


def test_repost_detection_ignores_live_rows(tmp_path):
    processor = _applied_processor(tmp_path, [])
    live = _dead_row("gh_live_1", REDWOOD_TITLE, source_active=True)
    out = processor.sync_job_state([live], [_repost_job("gh_new_1")])
    by_id = {job["id"]: job for job in out}
    assert "repost_of" not in by_id["gh_new_1"]
    assert "reposted_as" not in by_id["gh_live_1"]


def test_repost_detection_claims_each_dead_row_once(tmp_path):
    processor = _applied_processor(tmp_path, [])
    dead = _dead_row("gh_dead_1", REDWOOD_TITLE)
    out = processor.sync_job_state(
        [dead],
        [_repost_job("gh_new_1"), _repost_job("gh_new_2")],
    )
    by_id = {job["id"]: job for job in out}
    linked = [
        job_id
        for job_id in ("gh_new_1", "gh_new_2")
        if by_id[job_id].get("repost_of") == "gh_dead_1"
    ]
    assert len(linked) == 1
    assert by_id["gh_dead_1"]["reposted_as"] == linked[0]


def test_repost_scan_caps_dead_rows_per_company(tmp_path, monkeypatch, caplog):
    import processor as processor_module

    monkeypatch.setattr(processor_module, "MAX_DEAD_ROWS_PER_COMPANY", 2)
    processor = _applied_processor(tmp_path, [])
    existing = [
        _dead_row("gh_dead_1", "Unrelated Role One"),
        _dead_row("gh_dead_2", "Unrelated Role Two"),
        _dead_row("gh_dead_target", REDWOOD_TITLE),
    ]

    with caplog.at_level(logging.INFO, logger="processor"):
        out = processor.sync_job_state(existing, [_repost_job("gh_new_1")])

    by_id = {job["id"]: job for job in out}
    assert "repost_of" not in by_id["gh_new_1"]
    assert "reposted_as" not in by_id["gh_dead_target"]
    assert "sampling first 2" in caplog.text


def test_repost_links_survive_reporter_roundtrip(tmp_path, monkeypatch):
    from reporter import JobReporter

    processor = _applied_processor(tmp_path, [])
    dead = _dead_row(REDWOOD_DEAD_ID, REDWOOD_TITLE)
    _freeze_utcnow(monkeypatch, T2)
    out = processor.process_jobs([_repost_job(REDWOOD_NEW_ID)], existing_jobs=[dead])

    out_dir = tmp_path / "agg"
    out_dir.mkdir()
    reporter = JobReporter(output_dir=str(out_dir), report_dir=str(tmp_path / "rep"))
    saved_path = reporter.save_jobs_json(out)
    loaded = {
        job["id"]: job
        for job in json.loads(Path(saved_path).read_text(encoding="utf-8"))["jobs"]
    }
    assert loaded[REDWOOD_NEW_ID]["repost_of"] == REDWOOD_DEAD_ID
    assert loaded[REDWOOD_DEAD_ID]["reposted_as"] == REDWOOD_NEW_ID
    assert loaded[REDWOOD_DEAD_ID]["source_active"] is False

