import json
import sys
from datetime import datetime
from pathlib import Path

import pytz

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from processor import JobProcessor
from reporter import JobReporter

PUBLISHED_ISO = "2026-01-15T12:00:00-08:00"
T1 = datetime(2026, 9, 6, 18, 0, 0, tzinfo=pytz.utc)
T2 = datetime(2026, 9, 7, 18, 0, 0, tzinfo=pytz.utc)
ATS_HTML = "<div class='pay-range'>$180,000</div>"
PAID_RAW = {
    "id": "ats-1",
    "content": ATS_HTML,
    "compensation": {
        "compensationTiers": [
            {
                "components": [
                    {
                        "compensationType": "Salary",
                        "minValue": 180000,
                        "maxValue": 200000,
                        "interval": "1 YEAR",
                    }
                ]
            }
        ]
    },
}


def _processor(tmp_path) -> JobProcessor:
    applied = tmp_path / "applied_jobs.json"
    applied.write_text("[]", encoding="utf-8")
    return JobProcessor(
        config_input={"applied_jobs_path": str(applied)},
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


def _raw_job(**overrides) -> dict:
    job = {
        "id": "gh_test_pay_1",
        "title": "Software Engineer",
        "company": "TestCorp",
        "location": "Costa Mesa, CA",
        "url": "http://test.com/gh_test_pay_1",
        "date_posted": PUBLISHED_ISO,
        "date_posted_source": "first_published",
        "source": "greenhouse",
        "description": "Build software. Salary $180,000 - $200,000 per year.",
        "raw_data": dict(PAID_RAW),
        "untrusted_extra": "drop me",
    }
    job.update(overrides)
    return job


def _save_and_read(tmp_path, jobs: list) -> list:
    reporter = JobReporter(
        output_dir=str(tmp_path / "data"),
        report_dir=str(tmp_path / "report"),
    )
    reporter.save_jobs_json(jobs)
    payload = json.loads((tmp_path / "data" / "jobs_agg.json").read_text())
    return payload["jobs"]


def test_save_jobs_json_persists_canonical_fields(tmp_path):
    raw_data = dict(PAID_RAW)
    incoming = {
        "id": "gh_test_1",
        "title": "Software Engineer",
        "company": "TestCorp",
        "url": "http://test.com/1",
        "location": "",
        "description": "<p>Build software.</p>",
        "date_posted": "2026-01-15 03:00 PM",
        "date_posted_iso": "2026-01-15T20:00:00+00:00",
        "date_posted_source": "first_published",
        "first_seen": "2026-08-01T00:00:00+00:00",
        "fetch_date": "2026-09-06T18:00:00+00:00",
        "source": "greenhouse",
        "score": 42,
        "salary_min": 180000,
        "salary_max": 200000,
        "salary_display": "$180k–$200k",
        "status": "Saved",
        "is_applied": False,
        "is_ghost": False,
        "saved": True,
        "notes": "follow up",
        "cv_pdf_path": "/tmp/cv.pdf",
        "source_active": False,
        "source_checked_at": "2026-09-06T18:00:00+00:00",
        "raw_data": raw_data,
        "untrusted_extra": "drop me",
    }
    saved = _save_and_read(tmp_path, [incoming])[0]
    assert saved["location"] == "Unknown"
    assert saved["salary_min"] == 180000
    assert saved["salary_max"] == 200000
    assert saved["salary_display"] == "$180k–$200k"
    assert saved["date_posted_iso"] == "2026-01-15T20:00:00+00:00"
    assert saved["date_posted_source"] == "first_published"
    assert saved["first_seen"] == "2026-08-01T00:00:00+00:00"
    assert saved["status"] == "Saved"
    assert saved["is_applied"] is False
    assert saved["is_ghost"] is False
    assert saved["saved"] is True
    assert saved["notes"] == "follow up"
    assert saved["cv_pdf_path"] == "/tmp/cv.pdf"
    assert saved["source_active"] is False
    assert saved["source_checked_at"] == "2026-09-06T18:00:00+00:00"
    assert saved["raw_data"] == raw_data
    assert saved["raw_data"]["content"] == ATS_HTML
    assert "untrusted_extra" not in saved


def test_evaluate_save_read_sync_preserves_normalized_fields(tmp_path, monkeypatch):
    processor = _processor(tmp_path)
    raw = _raw_job()
    monkeypatch.setattr("processor._utcnow", lambda: T1)
    evaluated = processor._evaluate_and_score([raw])
    assert len(evaluated) == 1
    row = evaluated[0]
    row["status"] = "Saved"
    row["saved"] = True
    row["notes"] = "follow up"
    row["cv_pdf_path"] = "/tmp/cv.pdf"
    row["cv_yaml_path"] = "/tmp/cv.yaml"
    row["date_posted_source"] = "first_published"
    row["source"] = "greenhouse"
    row["untrusted_extra"] = "drop me"

    persisted = _save_and_read(tmp_path, evaluated)
    saved = persisted[0]
    assert saved["salary_min"] == 180000
    assert saved["salary_max"] == 200000
    assert saved["salary_display"]
    assert saved["salary_display"] != "N/A"
    assert saved["date_posted_iso"]
    assert saved["date_posted"]
    assert saved["first_seen"] == T1.isoformat()
    assert saved["fetch_date"] == T1.isoformat()
    assert saved["status"] == "Saved"
    assert saved["saved"] is True
    assert saved["notes"] == "follow up"
    assert saved["cv_pdf_path"] == "/tmp/cv.pdf"
    assert saved["date_posted_source"] == "first_published"
    assert saved["source"] == "greenhouse"
    assert saved["raw_data"]["content"] == ATS_HTML
    assert "untrusted_extra" not in saved

    monkeypatch.setattr("processor._utcnow", lambda: T2)
    second_eval = processor._evaluate_and_score([raw])
    synced = processor.sync_job_state(persisted, second_eval)
    resaved = _save_and_read(tmp_path, synced)[0]
    assert resaved["first_seen"] == T1.isoformat()
    assert resaved["fetch_date"] == T2.isoformat()
    assert resaved["date_posted_iso"] == saved["date_posted_iso"]
    assert resaved["salary_min"] == 180000
    assert resaved["status"] == "Saved"
    assert resaved["saved"] is True
    assert resaved["notes"] == "follow up"
    assert resaved["cv_pdf_path"] == "/tmp/cv.pdf"
    assert resaved["raw_data"]["content"] == ATS_HTML


def test_unknown_publication_survives_evaluate_save_sync(tmp_path, monkeypatch):
    processor = _processor(tmp_path)
    raw = _raw_job(date_posted="", date_posted_iso=None, date_posted_source=None)
    del raw["date_posted"]
    monkeypatch.setattr("processor._utcnow", lambda: T1)
    evaluated = processor._evaluate_and_score([raw])
    persisted = _save_and_read(tmp_path, evaluated)
    saved = persisted[0]
    assert saved["date_posted"] is None
    assert saved["date_posted_iso"] is None
    assert "🔥" not in saved["title"]
    assert saved["first_seen"] == T1.isoformat()

    monkeypatch.setattr("processor._utcnow", lambda: T2)
    second_eval = processor._evaluate_and_score([raw])
    synced = processor.sync_job_state(persisted, second_eval)
    resaved = _save_and_read(tmp_path, synced)[0]
    assert resaved["date_posted"] is None
    assert resaved["date_posted_iso"] is None
    assert resaved["first_seen"] == T1.isoformat()
    assert resaved["fetch_date"] == T2.isoformat()
    assert "🔥" not in resaved["title"]
