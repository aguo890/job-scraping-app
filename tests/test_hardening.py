"""Hardening regressions for the 2026-12-05 fleet additions (no network).

Covers: Workday/SmartRecruiters/Oracle/Microsoft harvest honesty + id guards,
processor TRUTHFUL_DATE_SOURCES parity with fetchers.py, HN moderator skip +
inter-thread pacing + default-OFF wiring, and prefetch_questions location-guard
pronoun/hyphen edge cases.
"""

import asyncio
import inspect
import json
import sys
from pathlib import Path
from unittest.mock import patch

root_dir = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root_dir))
sys.path.insert(0, str(root_dir.parent / "scripts"))

from fetchers import (  # noqa: E402
    MicrosoftFetcher,
    OracleFetcher,
    SmartRecruitersFetcher,
    WorkdayFetcher,
)
from utils.harvest import OUTCOME_PARTIAL  # noqa: E402
from utils.network import JsonFetchResult  # noqa: E402

import hn_hiring  # noqa: E402
from hn_hiring import collect_hn_jobs, fetch_thread_comments, parse_comment  # noqa: E402

import prefetch_questions as pq  # noqa: E402


def _run(coro):
    return asyncio.run(coro)


def _keep(_payload):
    return True


class RouteClient:
    """Substring-routed stand-in for GET (fetch_json_result) + POST (post_json_result)."""

    def __init__(self, routes, default=None):
        self.routes = routes
        self.default = default
        self.urls = []

    async def fetch_json_result(self, url, max_retries=3):
        self.urls.append(url)
        for needle, value in self.routes:
            if needle.startswith("offset="):
                if needle in url:
                    return self._as_result(value() if callable(value) else value)
                continue
            if needle in url:
                return self._as_result(value() if callable(value) else value)
        if self.default is None:
            return JsonFetchResult(ok=False, status_code=404, error="http_404")
        return self._as_result(self.default)

    async def post_json_result(self, url, body):
        self.urls.append(url)
        offset = (body or {}).get("offset", 0)
        for needle, value in self.routes:
            if needle.startswith("offset="):
                if f"offset={offset}" == needle:
                    return self._as_result(value() if callable(value) else value)
                continue
            if needle in url:
                return self._as_result(value() if callable(value) else value)
        if self.default is None:
            return JsonFetchResult(ok=False, status_code=404, error="http_404")
        return self._as_result(self.default)

    @staticmethod
    def _as_result(value):
        if isinstance(value, JsonFetchResult):
            return value
        if value is None:
            return JsonFetchResult(ok=False, status_code=404, error="http_404")
        return JsonFetchResult(ok=True, status_code=200, payload=value)


# ---------------------------------------------------------------------------
# Workday
# ---------------------------------------------------------------------------

def _wd_posting(i):
    return {
        "externalPath": f"/job/City/Controls-Engineer_JR-{i}",
        "title": "Controls Engineer",
        "locationsText": "Santa Clara, CA",
        "postedOn": "3 days ago",
    }


WD_DETAIL = {
    "title": "Controls Engineer",
    "jobDescription": "<p>Own the controls stack.</p>",
    "startDate": "2026-12-04T10:00:00.000Z",
    "location": "Santa Clara, CA",
}

WD_BOARD = "https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite"


@patch("fetchers.job_filter.passes_hard_filters", side_effect=_keep)
def test_workday_cap_exhaustion_is_partial(_keep_filter):
    """Hitting MAX_LISTINGS with more rows available must not record a full harvest."""
    page = [_wd_posting(i) for i in range(20)]
    client = RouteClient([], default={"jobPostingInfo": WD_DETAIL})
    client.post_json_result = _make_wd_posts([(page, 40)])
    fetcher = WorkdayFetcher(client)
    fetcher.MAX_LISTINGS = 20
    fetcher.DETAIL_BATCH_PAUSE = 0
    jobs = _run(fetcher.fetch_jobs(WD_BOARD, "NVIDIA", set()))
    assert len(jobs) == 20  # rows still ingested; only the harvest is partial
    harvest = fetcher.last_harvests["nvidia"]
    assert harvest.outcome == OUTCOME_PARTIAL
    assert harvest.ok is False
    assert len(harvest.listed_ids) == 20


# Bind the helper properly (needs the client instance, not the class).
def _make_wd_posts(pages):
    async def _post(url, body):
        idx = (body or {}).get("offset", 0) // WorkdayFetcher.PAGE_SIZE
        if idx < len(pages):
            payload = pages[idx]
            if isinstance(payload, tuple):
                postings, total = payload
                payload = {"total": total, "jobPostings": postings}
            return JsonFetchResult(ok=True, status_code=200, payload=payload)
        return JsonFetchResult(
            ok=True, status_code=200, payload={"total": 0, "jobPostings": []}
        )

    return _post


@patch("fetchers.job_filter.passes_hard_filters", side_effect=_keep)
def test_workday_shape_change_is_not_ok_empty(_keep_filter):
    """A list payload without jobPostings is a shape change: never an OK-empty harvest."""
    client = RouteClient([], default={"jobPostingInfo": WD_DETAIL})
    client.post_json_result = _make_wd_posts([{"total": 5, "somethingElse": []}])
    fetcher = WorkdayFetcher(client)
    fetcher.DETAIL_BATCH_PAUSE = 0
    jobs = _run(fetcher.fetch_jobs(WD_BOARD, "NVIDIA", set()))
    assert jobs == []
    harvest = fetcher.last_harvests["nvidia"]
    assert harvest.ok is False


@patch("fetchers.job_filter.passes_hard_filters", side_effect=_keep)
def test_workday_empty_slug_postings_are_skipped(_keep_filter):
    """Postings without an externalPath slug contribute no listing and no crash."""
    postings = [dict(_wd_posting(1), externalPath=""), _wd_posting(2)]
    client = RouteClient([], default={"jobPostingInfo": WD_DETAIL})
    client.post_json_result = _make_wd_posts([(postings, 2)])
    fetcher = WorkdayFetcher(client)
    fetcher.DETAIL_BATCH_PAUSE = 0
    jobs = _run(fetcher.fetch_jobs(WD_BOARD, "NVIDIA", set()))
    assert [job["id"] for job in jobs] == ["wd_nvidia_Controls-Engineer_JR-2"]


# ---------------------------------------------------------------------------
# Oracle
# ---------------------------------------------------------------------------

ORA_BOARD = "https://egup.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX"


def _ora_requisition(i):
    return {
        "Id": f"2026{i:04d}",
        "Title": "Electrical Design Engineer",
        "PostedDate": "2026-12-05",
        "PrimaryLocation": "Delaware, OH, United States",
    }


ORA_DETAIL = {
    "Id": "20260001",
    "Title": "Electrical Design Engineer",
    "ExternalPostedStartDate": "2026-12-04T23:54:43+00:00",
    "ExternalDescriptionStr": "<p>Own electrical design.</p>",
}


@patch("fetchers.job_filter.passes_hard_filters", side_effect=_keep)
def test_oracle_missing_items_is_not_ok_empty(_keep_filter):
    """{"items": []} is anomalous for Oracle CX: never an OK-empty harvest."""
    client = RouteClient(
        [
            ("recruitingCEJobRequisitionDetails", {"items": [ORA_DETAIL]}),
            ("recruitingCEJobRequisitions", {"items": []}),
        ]
    )
    fetcher = OracleFetcher(client)
    jobs = _run(fetcher.fetch_jobs(ORA_BOARD, "Vertiv", set()))
    assert jobs == []
    harvest = fetcher.last_harvests["egup"]
    assert harvest.ok is False


@patch("fetchers.job_filter.passes_hard_filters", side_effect=_keep)
def test_oracle_short_pages_below_total_is_partial(_keep_filter):
    """An early empty page below the advertised total must stay partial."""
    page0 = [_ora_requisition(i) for i in range(200)]
    client = RouteClient(
        [
            ("recruitingCEJobRequisitionDetails", {"items": [ORA_DETAIL]}),
            ("offset=200", {"items": [{"requisitionList": [], "TotalJobsCount": 400}]}),
            (
                "recruitingCEJobRequisitions",
                {"items": [{"requisitionList": page0, "TotalJobsCount": 400}]},
            ),
        ]
    )
    fetcher = OracleFetcher(client)
    fetcher.DETAIL_BATCH_PAUSE = 0
    jobs = _run(fetcher.fetch_jobs(ORA_BOARD, "Vertiv", set()))
    assert len(jobs) > 0
    harvest = fetcher.last_harvests["egup"]
    assert harvest.outcome == OUTCOME_PARTIAL
    assert harvest.ok is False


# ---------------------------------------------------------------------------
# SmartRecruiters
# ---------------------------------------------------------------------------

SR_JOB = {
    "id": "744000165275664",
    "name": "Transmission Planning Engineer",
    "releasedDate": "2026-12-04T15:40:32.534Z",
    "location": {"city": "Columbus", "region": "OH", "country": "us"},
}

SR_DETAIL = {
    "id": "744000165275664",
    "jobAd": {"sections": {"jobDescription": {"text": "<p>Design lines.</p>"}}},
}


@patch("fetchers.job_filter.passes_hard_filters", side_effect=_keep)
def test_smartrecruiters_missing_content_is_not_ok_empty(_keep_filter):
    """A payload without 'content' is a shape change: never an OK/EMPTY harvest."""
    client = RouteClient([("/postings?", {})])
    fetcher = SmartRecruitersFetcher(client)
    jobs = _run(fetcher.fetch_jobs("AECOM2", "AECOM", set()))
    assert jobs == []
    harvest = fetcher.last_harvests["AECOM2"]
    assert harvest.ok is False


@patch("fetchers.job_filter.passes_hard_filters", side_effect=_keep)
def test_smartrecruiters_idless_posting_skipped(_keep_filter):
    """A posting without an id must not persist as '..._None'."""
    job = dict(SR_JOB)
    del job["id"]
    client = RouteClient(
        [
            ("/postings/744000165275664", SR_DETAIL),
            ("/postings?", {"totalFound": 1, "content": [job]}),
        ]
    )
    fetcher = SmartRecruitersFetcher(client)
    fetcher.DETAIL_BATCH_PAUSE = 0
    jobs = _run(fetcher.fetch_jobs("AECOM2", "AECOM", set()))
    assert all("None" not in job["id"] for job in jobs)
    assert jobs == []
    harvest = fetcher.last_harvests["AECOM2"]
    assert harvest.ok is False


# ---------------------------------------------------------------------------
# Microsoft
# ---------------------------------------------------------------------------

MSFT_POSITION = {
    "id": 1970393557115280,
    "name": "Data Center Engineer",
    "locations": ["United States, Washington, Redmond"],
    "postedTs": 1796423218,
}

MSFT_DETAIL = {
    "id": 1970393557115280,
    "name": "Data Center Engineer",
    "jobDescription": "<p>Keep the cloud running.</p>",
    "postedTs": 1796423218,
    "publicUrl": "https://apply.careers.microsoft.com/careers/job/1970393557115280",
    "locations": ["United States, Washington, Redmond"],
}


@patch("fetchers.job_filter.passes_hard_filters", side_effect=_keep)
def test_microsoft_idless_position_skipped(_keep_filter):
    """A position without an id must not persist as 'msft_None'."""
    position = dict(MSFT_POSITION)
    del position["id"]
    client = RouteClient(
        [
            ("position_details", {"data": MSFT_DETAIL}),
            ("pcsx/search", {"data": {"count": 1, "positions": [position]}}),
        ]
    )
    fetcher = MicrosoftFetcher(client)
    fetcher.DETAIL_BATCH_PAUSE = 0
    fetcher.SEARCH_PAUSE = 0
    jobs = _run(
        fetcher.fetch_jobs("https://apply.careers.microsoft.com/careers", "Microsoft", set())
    )
    assert all("None" not in job["id"] for job in jobs)
    assert jobs == []
    harvest = fetcher.last_harvests["apply.careers.microsoft.com"]
    assert harvest.ok is False


# ---------------------------------------------------------------------------
# processor: TRUTHFUL_DATE_SOURCES parity with fetchers.py
# ---------------------------------------------------------------------------

def test_truthful_date_sources_cover_new_ats():
    from processor import TRUTHFUL_DATE_SOURCES

    assert {
        "releasedDate",  # SmartRecruiters
        "ExternalPostedStartDate",  # Oracle detail
        "PostedDate",  # Oracle list
        "postedTs",  # Microsoft Eightfold
        "startDate",  # Workday detail
        "posted_date",  # Amazon
    } <= set(TRUTHFUL_DATE_SOURCES)


def test_new_ats_sources_keep_date_when_fresh_is_missing(tmp_path):
    """A dateless re-scrape must not wipe a publication date from a truthful ATS source."""
    from processor import JobProcessor

    applied = tmp_path / "applied.json"
    applied.write_text("[]")
    tracking = tmp_path / "tracking.json"
    tracking.write_text("{}")
    processor = JobProcessor(
        {
            "applied_jobs_path": str(applied),
            "tracking_path": str(tracking),
            "titles": {"high_priority": [], "neutral": [], "exclude": []},
            "filtering": {"max_years_experience": 2, "strict_mode": False},
            "tiered_skills": {"tier1": [], "tier2": [], "tier3": []},
            "penalty_skills": [],
            "restrictions": {"enabled": False},
        }
    )
    for source in (
        "releasedDate",
        "ExternalPostedStartDate",
        "PostedDate",
        "postedTs",
    ):
        existing = {
            "id": f"src-{source}",
            "title": "Software Engineer",
            "company": "TestCorp",
            "location": "Remote",
            "url": "http://test.com/x",
            "score": 10,
            "status": "Active",
            "date_posted": "2026-12-04T15:40:32+00:00",
            "date_posted_iso": "2026-12-04T15:40:32+00:00",
            "date_posted_source": source,
            "first_seen": "2026-12-04T15:40:32+00:00",
            "fetch_date": "2026-12-04T15:40:32+00:00",
        }
        fresh = {
            "id": f"src-{source}",
            "title": "Software Engineer",
            "company": "TestCorp",
            "location": "Remote",
            "url": "http://test.com/x",
            "description": "Still here, detail call failed.",
            "source": "microsoft",
        }
        merged = processor.sync_job_state([existing], [fresh])
        row = next(job for job in merged if job["id"] == f"src-{source}")
        assert row["date_posted"] == "2026-12-04T15:40:32+00:00", source
        assert row["date_posted_source"] == source, source


# ---------------------------------------------------------------------------
# processor: yoe_overbar_ceiling lock-in (verified clean; pin the invariant)
# ---------------------------------------------------------------------------

def _clamp_processor(tmp_path, applied=None):
    from processor import JobProcessor

    applied_file = tmp_path / "applied.json"
    applied_file.write_text(json.dumps(applied or []))
    tracking_file = tmp_path / "tracking.json"
    tracking_file.write_text("{}")
    t1 = ['python', 'linux', 'git', 'docker', 'sql', 'bash', 'yaml', 'json', 'rest', 'mqtt']
    t2 = ['modbus', 'bacnet', 'ignition', 'rockwell', 'siemens', 'opcua', 'hmi', 'vfd', 'ethernet', 'rs485']
    t3 = ['scada', 'plc', 'dcs', 'controls', 'epms', 'bms', 'protection', 'relay', 'substation', 'commissioning']
    return JobProcessor(
        {
            "applied_jobs_path": str(applied_file),
            "tracking_path": str(tracking_file),
            "titles": {"high_priority": [], "neutral": [], "exclude": []},
            "filtering": {"max_years_experience": 2, "strict_mode": False},
            "tiered_skills": {"tier1": t1, "tier2": t2, "tier3": t3},
            "penalty_skills": [],
            "restrictions": {"enabled": False},
        }
    )


def _inflated_senior_yr_job(job_id, title):
    t1 = ['python', 'linux', 'git', 'docker', 'sql', 'bash', 'yaml', 'json', 'rest', 'mqtt']
    t2 = ['modbus', 'bacnet', 'ignition', 'rockwell', 'siemens', 'opcua', 'hmi', 'vfd', 'ethernet', 'rs485']
    t3 = ['scada', 'plc', 'dcs', 'controls', 'epms', 'bms', 'protection', 'relay', 'substation', 'commissioning']
    return {
        "id": job_id,
        "title": title,
        "company": "TestCorp",
        "location": "Remote",
        "url": f"http://test.com/{job_id}",
        "date_posted": "2024-01-01",
        "description": "Requires 7 years of experience. " + " ".join(t1 + t2 + t3)
        + " Salary $250,000 per year.",
    }


def test_yoe_overbar_clamp_pins_inflated_senior_role(tmp_path):
    processor = _clamp_processor(tmp_path)
    out = processor.process_jobs([_inflated_senior_yr_job("senior-1", "Data Center Controls Engineer")])
    assert out[0]["score"] == processor.yoe_overbar_ceiling == 150


def test_yoe_overbar_clamp_skips_bypass_titles_and_applied(tmp_path):
    processor = _clamp_processor(tmp_path)
    junior = processor.process_jobs(
        [_inflated_senior_yr_job("junior-1", "Junior Controls Engineer")]
    )[0]
    assert junior["score"] > processor.yoe_overbar_ceiling

    applied_processor = _clamp_processor(tmp_path, applied=[{"id": "senior-1"}])
    applied = applied_processor.process_jobs(
        [_inflated_senior_yr_job("senior-1", "Data Center Controls Engineer")]
    )
    row = next(job for job in applied if job["id"] == "senior-1")
    assert row["score"] > applied_processor.yoe_overbar_ceiling


THREAD = {
    "thread_id": "50716606",
    "title": "Ask HN: Who is hiring? (December 2026)",
    "created_at": "2026-12-01T16:01:40+00:00",
}

MOD_COMMENT = {
    "id": 50790010,
    "by": "whoishiring",
    "parent": 50716606,
    "text": (
        "Acme Controls | Senior Controls Engineer | Remote (US) | Full-time<p>"
        "A quick reminder to include location info, engineers."
    ),
}


def test_thread_author_comments_are_skipped_as_moderation():
    listing = parse_comment(MOD_COMMENT, THREAD)
    assert listing is None


def test_thread_author_comments_counted_as_moderation():
    rows, stats = hn_hiring.parse_thread_comments([MOD_COMMENT], THREAD)
    assert rows == []
    assert stats.get("skipped_moderator") == 1


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, handler):
        self.handler = handler
        self.urls = []

    def get(self, url, timeout=None, headers=None):
        self.urls.append(url)
        return FakeResponse(self.handler(url))


def test_collect_hn_jobs_paces_between_threads():
    story_ids = [111, 222]

    def handler(url):
        if "hn.algolia.com" in url:
            return {
                "hits": [
                    {
                        "objectID": str(sid),
                        "author": "whoishiring",
                        "title": "Ask HN: Who is hiring? (December 2026)",
                        "created_at": "2026-12-01T16:01:40Z",
                    }
                    for sid in story_ids
                ]
            }
        item_id = int(url.rsplit("/", 1)[-1].split(".")[0])
        if item_id in story_ids:
            return {"id": item_id, "kids": [item_id * 10], "time": 1796140900}
        return {
            "id": item_id,
            "parent": item_id // 10,
            "by": "someone",
            "text": "Acme | Engineer | Remote (US)<p>Body with engineer work.",
        }

    session = FakeSession(handler)
    events = []

    def sleep(s):
        events.append(("sleep", s))

    orig_get = session.get

    def get(url, timeout=None, headers=None):
        events.append(("get", url))
        return orig_get(url, timeout=timeout, headers=headers)

    session.get = get
    # thread 2 has no parseable role on purpose; pacing is what matters here
    result = collect_hn_jobs(2, session=session, sleep=sleep)
    assert result["counts"]["threads_found"] == 2
    story_idx = [
        i for i, e in enumerate(events) if e[0] == "get" and "firebaseio" in e[1]
        and int(e[1].rsplit("/", 1)[-1].split(".")[0]) in story_ids
    ]
    assert len(story_idx) == 2
    # The second story fetch must itself be paced: a pause immediately before it,
    # not just the per-comment pauses inside thread 1.
    assert events[story_idx[1] - 1][0] == "sleep", events
    assert sum(1 for e in events if e[0] == "sleep") == 3, events


def test_hn_lane_defaults_off():
    import main as main_mod

    assert (
        inspect.signature(main_mod.execute_scraping_run).parameters["hn_lane"].default
        is False
    )
    assert (
        inspect.signature(main_mod.async_main).parameters["hn_lane"].default is False
    )


# ---------------------------------------------------------------------------
# prefetch_questions: location guard edge cases
# ---------------------------------------------------------------------------

def _suggest(text, location, options=("Yes", "No"), qtype="select"):
    return pq.suggest_answer(text, list(options), qtype, location)


def test_pronoun_us_does_not_count_as_country_mention():
    """'Tell us ...' must not satisfy the U.S. question-text guard on a UK posting."""
    text = (
        "Are you legally authorized to work in the country where the job is located? "
        "Tell us about your status."
    )
    assert pq._mentions_us(text) is False
    assert _suggest(text, "London, United Kingdom") is None


def test_explicit_us_mention_still_answers():
    text = "Are you legally authorized to work in the US?"
    assert pq._mentions_us(text) is True
    assert _suggest(text, "London, United Kingdom") == "Yes"
    assert _suggest(text, "Austin, TX, USA") == "Yes"


def test_dotted_us_abbreviation_still_counts():
    assert pq._mentions_us("Are you a U.S. citizen?") is True
    assert pq._mentions_us("USA work authorization") is True
    assert pq._mentions_us("Tell us about yourself") is False
    assert pq._mentions_us("Join us in building robots") is False


def test_hyphenated_non_us_country_withholds_suggestion():
    """'UK-based' must read as a non-U.S. mention for sponsor/work-auth questions."""
    text = "Will you now or in the future require UK-based sponsorship for employment?"
    assert pq._mentions_non_us(text) is True
    assert _suggest(text, "London, United Kingdom") is None


def test_us_location_still_suggests_for_generic_question():
    text = "Are you legally authorized to work in the country where the job is located?"
    assert _suggest(text, "Austin, TX, USA") == "Yes"
