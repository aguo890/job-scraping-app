"""Hard-filter title/date gates and RestrictionEngine polarity."""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from utils.smart_filter import (
    RestrictionEngine,
    is_known_live,
    job_filter,
    title_is_excluded,
    title_is_relevant,
)

# Named still-open leads whose truthful publication dates are older than 14 days.
STILL_OPEN_LEADS = (
    ("Vultr", "2026-07-27T00:00:00+00:00"),
    ("Crusoe", "2026-03-27T00:00:00+00:00"),
    ("Anduril", "2026-02-15T00:00:00+00:00"),
)


INJECTED_CONFIG = {
    "filtering": {"max_days_old": 14},
    "titles": {
        "high_priority": [
            "Intern",
            "PLC",
            "PLC Programmer",
            "SCADA",
            "SCADA Specialist",
        ],
        "exclude": ["Senior", "Sr", "Sr."],
    },
    "title_blocklist": [],
    "locations": {
        "exclude": ["india", "mexico", "uk", "united kingdom", "global", "london"],
        "include": [
            "united states",
            "usa",
            "u.s.",
            "us remote",
            "remote - us",
            "new york",
            "san francisco",
        ],
    },
}


@pytest.fixture
def filt():
    original = job_filter.config
    original_days = job_filter.max_days_old
    job_filter.config = INJECTED_CONFIG
    job_filter.max_days_old = 14
    yield job_filter
    job_filter.config = original
    job_filter.max_days_old = original_days


def _job(**overrides) -> dict:
    payload = {
        "title": "Software Engineer Intern",
        "location": "San Francisco, CA",
        "date_posted": datetime.now(timezone.utc).isoformat(),
    }
    payload.update(overrides)
    return payload


def test_sr_exclude_does_not_drop_sre_intern() -> None:
    banned = ["Senior", "Sr", "Sr."]
    assert title_is_excluded("SRE Intern", banned) is False
    assert title_is_excluded("Sr Intern", banned) is True
    assert title_is_excluded("Sr. Engineer", banned) is True
    assert title_is_excluded("Senior Engineer", banned) is True


def test_high_priority_satisfies_relevance_not_exclusions() -> None:
    priority = ["PLC", "PLC Programmer", "SCADA", "SCADA Specialist"]
    assert title_is_relevant("PLC Programmer", priority) is True
    assert title_is_relevant("SCADA Specialist", priority) is True
    assert title_is_relevant("Account Coordinator", priority) is False


def test_sre_intern_passes_hard_filters(filt) -> None:
    assert filt.passes_hard_filters(_job(title="SRE Intern")) is True
    assert filt.passes_hard_filters(_job(title="Sr Intern")) is False
    assert filt.passes_hard_filters(_job(title="Sr. Engineer")) is False
    assert filt.passes_hard_filters(_job(title="Senior Engineer")) is False


def test_plc_scada_priority_titles_pass_relevance(filt) -> None:
    assert filt.passes_hard_filters(_job(title="PLC Programmer")) is True
    assert filt.passes_hard_filters(_job(title="SCADA Specialist")) is True


def test_high_priority_does_not_bypass_title_or_geo(filt) -> None:
    assert filt.passes_hard_filters(_job(title="Senior PLC Programmer")) is False
    assert filt.passes_hard_filters(_job(title="Sr. SCADA Specialist")) is False
    assert (
        filt.passes_hard_filters(
            _job(title="PLC Programmer", location="Bengaluru, India")
        )
        is False
    )
    assert (
        filt.passes_hard_filters(
            _job(title="SCADA Specialist", location="London, UK")
        )
        is False
    )


def test_multi_location_us_and_foreign_is_kept(filt) -> None:
    assert (
        filt.passes_hard_filters(
            _job(location="New York, NY; London, UK")
        )
        is True
    )
    assert (
        filt.passes_hard_filters(
            _job(location="San Francisco / Bengaluru, India")
        )
        is True
    )


def test_global_remote_with_structured_us_is_kept(filt) -> None:
    assert (
        filt.passes_hard_filters(
            _job(location="Global Remote", country="United States")
        )
        is True
    )
    assert filt.passes_hard_filters(_job(location="Global Remote")) is False


def test_unknown_date_and_location_are_kept(filt) -> None:
    assert filt.passes_hard_filters(_job(date_posted=None)) is True
    assert filt.passes_hard_filters(_job(date_posted="")) is True
    assert filt.passes_hard_filters(_job(date_posted="not-a-date")) is True
    assert filt.passes_hard_filters(_job(location="")) is True
    assert filt.passes_hard_filters(_job(location=None)) is True
    stale = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat()
    assert filt.passes_hard_filters(_job(date_posted=stale)) is False


def test_is_recent_does_not_invent_now(filt) -> None:
    assert filt.is_recent(None) is True
    assert filt.is_recent("") is True


def test_old_generic_still_respects_max_days(filt) -> None:
    assert filt.max_days_old == 14
    for company, posted in STILL_OPEN_LEADS:
        job = _job(title="Software Engineer", date_posted=posted, company=company)
        decision = filt.ingest_decision(job)
        assert is_known_live(job) is False
        assert decision["is_active"] is False
        assert decision["date_ok"] is False
        assert decision["ingest"] is False
        assert filt.passes_hard_filters(job) is False


def test_old_known_live_is_kept(filt) -> None:
    for _company, posted in STILL_OPEN_LEADS:
        job = _job(title="Software Engineer", date_posted=posted, is_active=True)
        decision = filt.ingest_decision(job)
        assert is_known_live(job) is True
        assert decision["is_active"] is True
        assert decision["date_ok"] is True
        assert decision["ingest"] is True
        assert filt.passes_hard_filters(job) is True


def test_is_active_does_not_bypass_title_or_geo(filt) -> None:
    posted = STILL_OPEN_LEADS[0][1]
    senior = _job(title="Senior Engineer", date_posted=posted, is_active=True)
    india = _job(
        title="Software Engineer",
        location="Bengaluru, India",
        date_posted=posted,
        is_active=True,
    )
    assert filt.passes_hard_filters(senior) is False
    assert filt.ingest_decision(senior)["title_ok"] is False
    assert filt.passes_hard_filters(india) is False
    assert filt.ingest_decision(india)["location_ok"] is False


def test_non_bool_is_active_does_not_skip_age(filt) -> None:
    posted = STILL_OPEN_LEADS[1][1]
    for value in (1, "true", "True", "yes"):
        job = _job(title="Software Engineer", date_posted=posted, is_active=value)
        assert is_known_live(job) is False
        assert filt.passes_hard_filters(job) is False
    inactive = _job(title="Software Engineer", date_posted=posted, is_active=False)
    assert filt.passes_hard_filters(inactive) is False


def test_unknown_date_is_keep_not_freshness_boost(filt) -> None:
    unknown = _job(date_posted=None)
    snapshot = dict(unknown)
    decision = filt.ingest_decision(unknown)
    assert decision["ingest"] is True
    assert decision["date_ok"] is True
    assert decision["is_active"] is False
    assert unknown.get("date_posted") is None
    assert unknown == snapshot
    assert filt.is_recent(None) is True
    assert filt.is_recent("") is True


def test_live_config_known_live_vs_generic_age() -> None:
    # Assert against the COMMITTED default (.yaml.example), not the operator's
    # personal filtering.yaml (which may legitimately override max_days_old).
    import yaml as _yaml
    from pathlib import Path as _Path

    example = _Path(__file__).resolve().parents[1] / "config" / "filtering.yaml.example"
    expected = int(
        (_yaml.safe_load(example.read_text()) or {}).get("filtering", {}).get("max_days_old", 14)
    )
    assert job_filter.max_days_old >= expected  # personal config may widen, never narrow below committed default
    stale = _job(
        title="Software Engineer Intern",
        date_posted=STILL_OPEN_LEADS[0][1],
    )
    assert job_filter.passes_hard_filters(stale) is False
    stale["is_active"] = True
    assert job_filter.passes_hard_filters(stale) is True


def test_live_config_sre_and_ot_priorities() -> None:
    posted = datetime.now(timezone.utc).isoformat()
    assert job_filter.passes_hard_filters(
        _job(title="SRE Intern", date_posted=posted)
    ) is True
    assert job_filter.passes_hard_filters(
        _job(title="PLC Programmer", date_posted=posted)
    ) is True
    assert job_filter.passes_hard_filters(
        _job(title="SCADA Specialist", date_posted=posted)
    ) is True
    assert job_filter.passes_hard_filters(
        _job(title="Senior PLC Programmer", date_posted=posted)
    ) is False


def test_visa_sponsorship_polarity() -> None:
    engine = RestrictionEngine(
        {"needs_sponsorship": True, "no_clearance": False, "keywords": []}
    )
    available = engine.analyze("Visa sponsorship is available for this role")
    assert available["mobility_status"] == "FRIENDLY"
    assert available["restricted"] is False
    denied = engine.analyze("No visa sponsorship")
    assert denied["mobility_status"] == "RESTRICTED"
    not_available = engine.analyze("Visa sponsorship is not available")
    assert not_available["mobility_status"] == "RESTRICTED"
    offer_denied = engine.analyze("We do not offer visa sponsorship")
    assert offer_denied["mobility_status"] == "RESTRICTED"


def test_everify_is_not_no_sponsorship() -> None:
    engine = RestrictionEngine(
        {"needs_sponsorship": True, "no_clearance": False, "keywords": []}
    )
    result = engine.analyze("We participate in E-Verify")
    assert result["mobility_status"] == "NEUTRAL"
    assert result["restricted"] is False


def test_clearance_not_required_is_not_restricted() -> None:
    engine = RestrictionEngine(
        {"needs_sponsorship": False, "no_clearance": True, "keywords": []}
    )
    waived = engine.analyze("Secret clearance not required")
    assert waived["restricted"] is False
    required = engine.analyze("Requires a Top Secret clearance")
    assert required["mobility_status"] == "RESTRICTED"
