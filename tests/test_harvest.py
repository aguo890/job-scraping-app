import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from utils.harvest import (
    BoardHarvest,
    coerce_harvest,
    harvest_for_job,
    reconcile_source_active,
    OUTCOME_EMPTY,
    OUTCOME_FAILED,
    OUTCOME_OK,
    OUTCOME_PARTIAL,
)


ANDURIL_LIVE = "gh_andurilindustries_5135008007"
ANDURIL_LEAD = "gh_andurilindustries_9990007"
PREFIX = "gh_andurilindustries_"
CHECKED = "2026-09-06T18:00:00+00:00"


def _job(job_id, **extra):
    row = {
        "id": job_id,
        "title": "Software Engineer",
        "company": "Anduril",
        "status": "Active",
        "url": f"https://example.test/{job_id}",
        "source_active": True,
        "source_checked_at": "2026-08-01T00:00:00+00:00",
    }
    row.update(extra)
    return row


def _harvest(outcome, listed=(), kept=0, status=200):
    listed_ids = tuple(listed)
    return BoardHarvest(
        ok=outcome in (OUTCOME_OK, OUTCOME_EMPTY),
        id_prefix=PREFIX,
        listed_ids=listed_ids,
        http_status=status,
        outcome=outcome,
        checked_at=CHECKED,
        kept_count=kept,
    )


def test_http_500_does_not_close_or_drop_anduril():
    existing = [_job(ANDURIL_LIVE, status="Active")]
    harvest = _harvest(OUTCOME_FAILED, listed=(), status=500)
    out = reconcile_source_active(existing, [], [harvest])
    assert len(out) == 1
    assert out[0]["id"] == ANDURIL_LIVE
    assert out[0]["source_active"] is True
    assert out[0]["status"] == "Active"
    assert out[0]["source_checked_at"] == "2026-08-01T00:00:00+00:00"


def test_http_200_empty_closes_source_but_keeps_applied_row():
    existing = [_job(ANDURIL_LIVE, status="Applied")]
    harvest = _harvest(OUTCOME_EMPTY, listed=(), kept=0, status=200)
    out = reconcile_source_active(existing, [], [harvest])
    assert len(out) == 1
    assert out[0]["source_active"] is False
    assert out[0]["status"] == "Applied"
    assert out[0]["source_checked_at"] == CHECKED


def test_title_filtered_job_still_live_when_listed():
    existing = [_job(ANDURIL_LEAD, title="Lead Software Engineer")]
    processed = [_job(ANDURIL_LIVE)]
    harvest = _harvest(OUTCOME_OK, listed=(ANDURIL_LIVE, ANDURIL_LEAD), kept=1)
    out = {job["id"]: job for job in reconcile_source_active(existing, processed, [harvest])}
    assert set(out) == {ANDURIL_LIVE, ANDURIL_LEAD}
    assert out[ANDURIL_LEAD]["source_active"] is True
    assert out[ANDURIL_LEAD]["title"] == "Lead Software Engineer"
    assert out[ANDURIL_LIVE]["source_active"] is True
    assert out[ANDURIL_LEAD]["source_checked_at"] == CHECKED


def test_unexpected_shape_and_partial_never_close():
    existing = [_job(ANDURIL_LIVE)]
    unexpected = _harvest(OUTCOME_FAILED, listed=(), status=200)
    partial = _harvest(OUTCOME_PARTIAL, listed=(ANDURIL_LIVE,), status=200)
    for harvest in (unexpected, partial):
        out = reconcile_source_active(existing, [], [harvest])
        assert harvest.ok is False
        assert out[0]["source_active"] is True
        assert out[0]["status"] == "Active"
        assert out[0]["source_checked_at"] == "2026-08-01T00:00:00+00:00"


def test_missing_harvest_results_does_not_reattach_or_stamp():
    existing = [_job(ANDURIL_LIVE)]
    processed = [_job("gh_other_1")]
    out = reconcile_source_active(existing, processed, None)
    assert [job["id"] for job in out] == ["gh_other_1"]


def test_dict_harvest_ok_inferred_from_outcome():
    existing = [_job(ANDURIL_LIVE, status="Saved")]
    row = {
        "outcome": "empty",
        "id_prefix": PREFIX,
        "listed_ids": [],
        "http_status": 200,
        "checked_at": CHECKED,
    }
    out = reconcile_source_active(existing, [], [row])
    assert out[0]["source_active"] is False
    assert out[0]["status"] == "Saved"


def test_coerce_rejects_contradictory_status_for_closure():
    row = {
        "ok": True,
        "outcome": "empty",
        "id_prefix": PREFIX,
        "listed_ids": [],
        "http_status": 500,
        "checked_at": CHECKED,
    }
    harvest = coerce_harvest(row)
    assert harvest is not None
    assert harvest.ok is False
    out = reconcile_source_active([_job(ANDURIL_LIVE)], [], [row])
    assert out[0]["source_active"] is True
    assert out[0]["source_checked_at"] == "2026-08-01T00:00:00+00:00"


def test_prefix_must_end_with_underscore():
    harvest = BoardHarvest(
        ok=True,
        id_prefix="gh_andurilindustries",
        listed_ids=(),
        http_status=200,
        outcome=OUTCOME_EMPTY,
        checked_at=CHECKED,
    )
    assert harvest_for_job(ANDURIL_LIVE, [harvest]) is None
    out = reconcile_source_active([_job(ANDURIL_LIVE)], [], [harvest])
    assert out[0]["source_active"] is True
    assert out[0]["source_checked_at"] == "2026-08-01T00:00:00+00:00"


def test_duplicate_listed_ids_cannot_close():
    harvest = BoardHarvest(
        ok=True,
        id_prefix=PREFIX,
        listed_ids=(ANDURIL_LIVE, ANDURIL_LIVE),
        http_status=200,
        outcome=OUTCOME_OK,
        checked_at=CHECKED,
    )
    coerced = coerce_harvest(harvest)
    assert coerced is not None
    assert coerced.ok is False
    assert coerced.outcome == OUTCOME_PARTIAL
    out = reconcile_source_active([_job(ANDURIL_LIVE)], [], [harvest])
    assert out[0]["source_active"] is True
    assert out[0]["source_checked_at"] == "2026-08-01T00:00:00+00:00"
