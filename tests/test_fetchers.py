import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

root_dir = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root_dir))

from datetime import datetime, timezone

from fetchers import (
    DATE_POSTED_SOURCE_TRUTHFUL,
    AmazonFetcher,
    AshbyFetcher,
    GreenhouseFetcher,
    LeverFetcher,
    MicrosoftFetcher,
    OracleFetcher,
    SmartRecruitersFetcher,
    load_ingest_bypass_ids,
    publication_timestamp,
)
from utils.harvest import OUTCOME_EMPTY, OUTCOME_FAILED, OUTCOME_OK, OUTCOME_PARTIAL
from utils.network import JsonFetchResult
from utils.schemas import JobListing

GH_FIRST_PUBLISHED_UTC = "2026-01-15T20:00:00+00:00"

# Live-schema fixtures (Anduril/Vultr/Shield AI boards, 2026-09-06).
# Keys match the public ATS payloads — publishedAt not publishedDate,
# first_published not updated_at, createdAt as ms epoch.

ANDURIL_GH_JOB = {
    "id": 5135008007,
    "title": "Software Engineer",
    "absolute_url": "https://www.anduril.com/open-roles",
    "location": {"name": "Costa Mesa, CA"},
    "content": (
        "&lt;div class=&quot;title&quot;&gt;US Salary Range&lt;/div&gt;"
        "&lt;div class=&quot;pay-range&quot;&gt;&lt;span&gt;$146,000&lt;/span&gt;"
        "&lt;span class=&quot;divider&quot;&gt;&amp;mdash;&lt;/span&gt;"
        "&lt;span&gt;$194,000 USD&lt;/span&gt;&lt;/div&gt;"
    ),
    "first_published": "2026-01-15T12:00:00-08:00",
    "updated_at": "2026-09-06T20:46:09-04:00",
}

VULTR_ASHBY_JOB = {
    "id": "403c9f22-6392-489a-b216-27a02c3863dc",
    "title": "Software Engineer, Core Cloud Engineering",
    "jobUrl": "https://jobs.ashbyhq.com/vultr/403c9f22-6392-489a-b216-27a02c3863dc",
    "applyUrl": "https://jobs.ashbyhq.com/vultr/403c9f22-6392-489a-b216-27a02c3863dc/application",
    "location": "Remote",
    "publishedAt": "2026-04-20T22:16:37.112+00:00",
    "descriptionHtml": "<p>Compensation $80,000 - $95,000</p>",
    "descriptionPlain": "Compensation $80,000 - $95,000",
    "isListed": True,
    "compensation": {"compensationTiers": []},
}

SHIELD_LEVER_JOB = {
    "id": "41468aca-c1c2-4a7b-aec8-f499e64b6d1e",
    "text": "Software Engineer",
    "hostedUrl": "https://jobs.lever.co/shieldai/41468aca-c1c2-4a7b-aec8-f499e64b6d1e",
    "applyUrl": "https://jobs.lever.co/shieldai/41468aca-c1c2-4a7b-aec8-f499e64b6d1e/apply",
    "categories": {"location": "Remote"},
    "description": "<p>Lever html</p>",
    "descriptionPlain": "Pay range $120,000-$150,000",
    "createdAt": 1708336800000,
}


class FakeClient:
    def __init__(self, payload, result=None):
        self.payload = payload
        self.result = result
        self.urls = []

    async def fetch_json(self, url, max_retries=3):
        self.urls.append(url)
        if self.result is not None:
            return self.result.payload if self.result.ok is True else None
        return self.payload

    async def fetch_json_result(self, url, max_retries=3):
        self.urls.append(url)
        if self.result is not None:
            return self.result
        return JsonFetchResult(ok=True, status_code=200, payload=self.payload)


def _run(coro):
    return asyncio.run(coro)


def _keep(_payload):
    return True


# --- JobListing extras still ignored ---

def test_greenhouse_mapping_resilience():
    payload = {
        "id": "gh_test_gh_123",
        "title": "Software Engineer",
        "company": "GreenhouseCorp",
        "location": "Remote",
        "url": "https://job-boards.greenhouse.io/test/jobs/123?gh_jid=123",
        "description": "Description info",
        "date_posted": "2024-02-19T10:00:00Z",
        "source": "greenhouse",
        "raw_data": {"id": "gh_123"},
        "unexpected_extra": "this should be ignored",
    }
    job = JobListing.from_dict(payload)
    assert job.id == "gh_test_gh_123"
    assert job.company == "GreenhouseCorp"
    assert job.raw_data["id"] == "gh_123"
    assert not hasattr(job, "unexpected_extra")


def test_lever_mapping_resilience():
    job = JobListing.from_dict({
        "id": "lever_test_lv_456",
        "title": "Data Scientist",
        "company": "LeverCorp",
        "location": "New York",
        "url": "https://jobs.lever.co/test/456",
        "description": "Lever description",
        "date_posted": "2024-02-19T10:00:00+00:00",
        "source": "lever",
        "raw_data": SHIELD_LEVER_JOB,
    })
    assert job.id == "lever_test_lv_456"
    assert job.company == "LeverCorp"


def test_ashby_mapping_resilience():
    job = JobListing.from_dict({
        "id": "ashby_test_ash_789",
        "title": "Backend Engineer",
        "company": "AshbyCorp",
        "location": "Global Remote",
        "url": "https://jobs.ashbyhq.com/test/789",
        "description": "Ashby description",
        "date_posted": "2026-04-20T22:16:37.112+00:00",
        "source": "ashby",
        "raw_data": VULTR_ASHBY_JOB,
    })
    assert job.id == "ashby_test_ash_789"
    assert job.company == "AshbyCorp"


@patch("fetchers.job_filter.passes_hard_filters", side_effect=_keep)
def test_greenhouse_uses_first_published_not_updated_at(_keep_filter):
    client = FakeClient({"jobs": [ANDURIL_GH_JOB]})
    jobs = _run(GreenhouseFetcher(client).fetch_jobs(
        "andurilindustries", "Anduril", set()
    ))
    assert len(jobs) == 1
    assert jobs[0]["date_posted"] == GH_FIRST_PUBLISHED_UTC
    assert jobs[0]["date_posted_source"] == "first_published"
    assert jobs[0]["date_posted_source"] in DATE_POSTED_SOURCE_TRUTHFUL
    assert "2026-09-06" not in jobs[0]["date_posted"]
    assert jobs[0]["source"] == "greenhouse"


@patch("fetchers.job_filter.passes_hard_filters", side_effect=_keep)
def test_greenhouse_canonical_url_when_custom_board_drops_job_id(_keep_filter):
    client = FakeClient({"jobs": [ANDURIL_GH_JOB]})
    jobs = _run(GreenhouseFetcher(client).fetch_jobs(
        "andurilindustries", "Anduril", set()
    ))
    assert jobs[0]["url"] == (
        "https://job-boards.greenhouse.io/andurilindustries/jobs/5135008007"
        "?gh_jid=5135008007"
    )


@patch("fetchers.job_filter.passes_hard_filters", side_effect=_keep)
def test_greenhouse_keeps_identity_on_legacy_boards_host(_keep_filter):
    job = dict(ANDURIL_GH_JOB)
    job["absolute_url"] = (
        "https://boards.greenhouse.io/andurilindustries/jobs/5135008007"
        "?gh_jid=5135008007"
    )
    jobs = _run(GreenhouseFetcher(FakeClient({"jobs": [job]})).fetch_jobs(
        "andurilindustries", "Anduril", set()
    ))
    assert jobs[0]["url"] == (
        "https://job-boards.greenhouse.io/andurilindustries/jobs/5135008007"
        "?gh_jid=5135008007"
    )


@patch("fetchers.job_filter.passes_hard_filters", side_effect=_keep)
def test_greenhouse_escaped_salary_reaches_description(_keep_filter):
    jobs = _run(GreenhouseFetcher(FakeClient({"jobs": [ANDURIL_GH_JOB]})).fetch_jobs(
        "andurilindustries", "Anduril", set()
    ))
    desc = jobs[0]["description"]
    assert "146,000" in desc
    assert "194,000" in desc
    assert "US Salary Range" in desc
    assert "&lt;" not in desc
    assert "&amp;" not in desc


@patch("fetchers.job_filter.passes_hard_filters", side_effect=_keep)
def test_greenhouse_hard_filter_sees_publication_date(_keep_filter):
    seen = []

    def capture(payload):
        seen.append(payload)
        return True

    with patch("fetchers.job_filter.passes_hard_filters", side_effect=capture):
        _run(GreenhouseFetcher(FakeClient({"jobs": [ANDURIL_GH_JOB]})).fetch_jobs(
            "andurilindustries", "Anduril", set()
        ))
    assert seen[0]["is_active"] is True
    assert seen[0]["date_posted"] == GH_FIRST_PUBLISHED_UTC


@patch("fetchers.job_filter.passes_hard_filters", side_effect=_keep)
def test_ashby_uses_published_at_not_published_date(_keep_filter):
    assert "publishedDate" not in VULTR_ASHBY_JOB
    jobs = _run(AshbyFetcher(FakeClient({"jobs": [VULTR_ASHBY_JOB]})).fetch_jobs(
        "https://jobs.ashbyhq.com/vultr", "Vultr", set()
    ))
    assert len(jobs) == 1
    got = datetime.fromisoformat(jobs[0]["date_posted"]).astimezone(timezone.utc)
    want = datetime.fromisoformat("2026-04-20T22:16:37.112+00:00")
    assert got == want
    assert jobs[0]["date_posted_source"] == "publishedAt"
    assert jobs[0]["url"] == VULTR_ASHBY_JOB["jobUrl"]
    assert "80,000" in jobs[0]["description"]
    assert "95,000" in jobs[0]["description"]
    assert jobs[0]["source"] == "ashby"


def test_ashby_unlisted_excluded_unless_tracked():
    bare = {
        "id": "unlisted-1",
        "title": "Software Engineer",
        "isListed": False,
        "jobUrl": "https://jobs.ashbyhq.com/vultr/unlisted-1",
        "location": "Remote",
    }
    unlisted_client = FakeClient({"jobs": [bare]})
    unlisted_fetcher = AshbyFetcher(unlisted_client)
    jobs = _run(unlisted_fetcher.fetch_jobs("vultr", "Vultr", set()))
    assert jobs == []
    assert unlisted_fetcher.last_harvests["vultr"].listed_ids == ()
    tracked = {"ashby_vultr_unlisted-1"}
    kept_fetcher = AshbyFetcher(FakeClient({"jobs": [bare]}))
    kept = _run(kept_fetcher.fetch_jobs("vultr", "Vultr", tracked))
    assert len(kept) == 1
    assert kept[0]["id"] == "ashby_vultr_unlisted-1"
    assert kept_fetcher.last_harvests["vultr"].listed_ids == ()


def test_old_still_listed_true_date_is_retained():
    """Live board row older than max_days_old stays eligible; true publication kept."""
    job = dict(ANDURIL_GH_JOB)
    job["location"] = {"name": "Remote"}
    jobs = _run(GreenhouseFetcher(FakeClient({"jobs": [job]})).fetch_jobs(
        "andurilindustries", "Anduril", set()
    ))
    assert len(jobs) == 1
    assert jobs[0]["date_posted"] == GH_FIRST_PUBLISHED_UTC
    assert jobs[0]["date_posted_source"] == "first_published"


def test_ashby_missing_date_not_dropped_by_hard_filter():
    bare = {
        "id": "no-date",
        "title": "Software Engineer",
        "jobUrl": "https://jobs.ashbyhq.com/vultr/no-date",
        "location": "Remote",
    }
    jobs = _run(AshbyFetcher(FakeClient({"jobs": [bare]})).fetch_jobs(
        "vultr", "Vultr", set()
    ))
    assert len(jobs) == 1


@patch("fetchers.job_filter.passes_hard_filters", side_effect=_keep)
def test_lever_created_at_ms_becomes_utc_iso(_keep_filter):
    jobs = _run(LeverFetcher(FakeClient([SHIELD_LEVER_JOB])).fetch_jobs(
        "shieldai", "Shield AI", set()
    ))
    assert len(jobs) == 1
    assert jobs[0]["date_posted"].startswith("2024-02-19")
    assert jobs[0]["date_posted_source"] == "createdAt"
    assert jobs[0]["url"] == SHIELD_LEVER_JOB["hostedUrl"]
    assert "120,000" in jobs[0]["description"]
    assert jobs[0]["source"] == "lever"


@patch("fetchers.job_filter.passes_hard_filters", side_effect=_keep)
def test_greenhouse_updated_at_only_is_none(_keep_filter):
    job = dict(ANDURIL_GH_JOB)
    del job["first_published"]
    jobs = _run(GreenhouseFetcher(FakeClient({"jobs": [job]})).fetch_jobs(
        "andurilindustries", "Anduril", set()
    ))
    assert len(jobs) == 1
    assert jobs[0]["date_posted"] is None
    assert jobs[0]["date_posted_source"] is None


@patch("fetchers.job_filter.passes_hard_filters", side_effect=_keep)
def test_fetch_urls_request_full_content(_keep_filter):
    gh = FakeClient({"jobs": []})
    ash = FakeClient({"jobs": []})
    _run(GreenhouseFetcher(gh).fetch_jobs("andurilindustries", "Anduril", set()))
    _run(AshbyFetcher(ash).fetch_jobs("vultr", "Vultr", set()))
    assert "content=true" in gh.urls[0]
    assert "pay_transparency=true" in gh.urls[0]
    assert "includeCompensation=true" in ash.urls[0]


def test_publication_timestamp_rejects_invalid_values():
    assert publication_timestamp("not-a-date") is None
    assert publication_timestamp("2026-13-99") is None
    assert publication_timestamp(float("nan")) is None
    assert publication_timestamp(float("inf")) is None
    assert publication_timestamp(float("-inf")) is None
    assert publication_timestamp("2026-09-06 07:09 PM") is None
    assert publication_timestamp("") is None
    assert publication_timestamp(None) is None


@patch("fetchers.job_filter.passes_hard_filters", side_effect=_keep)
def test_greenhouse_keeps_list_pay_input_ranges(_keep_filter):
    job = dict(ANDURIL_GH_JOB)
    job["pay_input_ranges"] = [{
        "min_cents": 14600000,
        "max_cents": 19400000,
        "currency_type": "USD",
        "title": "US Salary Range",
    }]
    jobs = _run(GreenhouseFetcher(FakeClient({"jobs": [job]})).fetch_jobs(
        "andurilindustries", "Anduril", set()
    ))
    ranges = jobs[0]["raw_data"]["pay_input_ranges"]
    assert ranges[0]["min_cents"] == 14600000
    assert ranges[0]["max_cents"] == 19400000
    assert "146,000" in jobs[0]["description"]


def test_bypass_ids_union_tracking_and_legacy(tmp_path):
    (tmp_path / "applied_jobs.json").write_text(
        json.dumps([{"id": "legacy-1"}]), encoding="utf-8"
    )
    (tmp_path / "tracking.json").write_text(
        json.dumps({
            "saved-1": {"saved": True},
            "applied-1": {"saved": False, "status": "Applied"},
            "cv-1": {"cv_pdf_path": "/tmp/x.pdf"},
            "noise-1": {"saved": False},
        }),
        encoding="utf-8",
    )
    ids = load_ingest_bypass_ids(tmp_path)
    assert ids == {"legacy-1", "saved-1", "applied-1", "cv-1"}
    assert "noise-1" not in ids


def test_malformed_tracking_raises(tmp_path):
    (tmp_path / "tracking.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        load_ingest_bypass_ids(tmp_path)


def test_tracking_non_object_raises(tmp_path):
    (tmp_path / "tracking.json").write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match="object"):
        load_ingest_bypass_ids(tmp_path)


def test_harvest_http_500_is_failed_not_empty():
    result = JsonFetchResult(ok=False, status_code=500, error="http_500")
    fetcher = GreenhouseFetcher(FakeClient(None, result=result))
    jobs = _run(fetcher.fetch_jobs("andurilindustries", "Anduril", set()))
    harvest = fetcher.last_harvests["andurilindustries"]
    assert jobs == []
    assert harvest.ok is False
    assert harvest.outcome == OUTCOME_FAILED
    assert harvest.listed_ids == ()
    assert harvest.http_status == 500
    assert harvest.id_prefix == "gh_andurilindustries_"


def test_harvest_http_200_empty_is_ok_empty():
    fetcher = GreenhouseFetcher(FakeClient({"jobs": []}))
    jobs = _run(fetcher.fetch_jobs("andurilindustries", "Anduril", set()))
    harvest = fetcher.last_harvests["andurilindustries"]
    assert jobs == []
    assert harvest.ok is True
    assert harvest.outcome == OUTCOME_EMPTY
    assert harvest.listed_ids == ()
    assert harvest.http_status == 200
    assert harvest.id_prefix.endswith("_")
    checked = datetime.fromisoformat(harvest.checked_at)
    assert checked.tzinfo is not None
    assert checked.utcoffset() is not None


def test_harvest_title_filtered_job_still_listed():
    lead = dict(ANDURIL_GH_JOB)
    lead["id"] = 9990007
    lead["title"] = "Lead Software Engineer"
    fetcher = GreenhouseFetcher(FakeClient({"jobs": [lead, ANDURIL_GH_JOB]}))
    jobs = _run(fetcher.fetch_jobs("andurilindustries", "Anduril", set()))
    harvest = fetcher.last_harvests["andurilindustries"]
    live_id = "gh_andurilindustries_5135008007"
    lead_id = "gh_andurilindustries_9990007"
    assert harvest.ok is True
    assert harvest.outcome == OUTCOME_OK
    assert harvest.listed_ids == (lead_id, live_id)
    assert harvest.kept_count == 1
    assert [job["id"] for job in jobs] == [live_id]
    assert jobs[0]["title"] == "Software Engineer"


def test_harvest_duplicate_ids_are_partial_not_closed():
    fetcher = GreenhouseFetcher(FakeClient({"jobs": [ANDURIL_GH_JOB, ANDURIL_GH_JOB]}))
    jobs = _run(fetcher.fetch_jobs("andurilindustries", "Anduril", set()))
    harvest = fetcher.last_harvests["andurilindustries"]
    assert harvest.ok is False
    assert harvest.outcome == OUTCOME_PARTIAL
    assert "gh_andurilindustries_5135008007" in harvest.listed_ids
    assert harvest.http_status == 200
    assert len(jobs) >= 1


def test_url_path_segment_rejects_prefix_id():
    job = dict(ANDURIL_GH_JOB)
    job["absolute_url"] = (
        "https://boards.greenhouse.io/andurilindustries/jobs/51350080070"
    )
    jobs = _run(GreenhouseFetcher(FakeClient({"jobs": [job]})).fetch_jobs(
        "andurilindustries", "Anduril", set()
    ))
    assert jobs[0]["url"] == (
        "https://job-boards.greenhouse.io/andurilindustries/jobs/5135008007"
        "?gh_jid=5135008007"
    )


def test_url_query_value_rejects_prefix_id():
    job = dict(ANDURIL_GH_JOB)
    job["absolute_url"] = "https://www.anduril.com/role?gh_jid=51350080070"
    jobs = _run(GreenhouseFetcher(FakeClient({"jobs": [job]})).fetch_jobs(
        "andurilindustries", "Anduril", set()
    ))
    assert jobs[0]["url"] == (
        "https://job-boards.greenhouse.io/andurilindustries/jobs/5135008007"
        "?gh_jid=5135008007"
    )


def test_ashby_generic_link_uses_canonical_host():
    job = dict(VULTR_ASHBY_JOB)
    job["jobUrl"] = "https://jobs.ashbyhq.com/vultr"
    job["applyUrl"] = "https://jobs.ashbyhq.com/vultr"
    jobs = _run(AshbyFetcher(FakeClient({"jobs": [job]})).fetch_jobs(
        "https://jobs.ashbyhq.com/vultr", "Vultr", set()
    ))
    assert jobs[0]["url"] == (
        "https://jobs.ashbyhq.com/vultr/403c9f22-6392-489a-b216-27a02c3863dc"
    )


# --- SmartRecruiters / Oracle / Amazon / Microsoft (live-schema fixtures) ---

SMARTRECRUITERS_JOB = {
    "id": "744000165275664",
    "name": "Transmission Planning Engineer",
    "uuid": "0f0e7e4e-2f8c-4e0b-9f6a-1c2d3e4f5a6b",
    "refNumber": "REF12345",
    "defaultJobAd": True,
    "releasedDate": "2026-12-04T15:40:32.534Z",
    "location": {
        "city": "Columbus",
        "region": "OH",
        "country": "us",
        "remote": False,
        "hybrid": True,
        "fullLocation": "Columbus, OH, United States",
    },
    "industry": {"id": "construction", "label": "Construction"},
    "department": {"id": "energy", "label": "Energy"},
    "function": {"id": "engineering", "label": "Engineering"},
    "typeOfEmployment": {"id": "fulltime", "label": "Full-time"},
    "experienceLevel": {"id": "mid", "label": "Mid-Senior Level"},
}

SMARTRECRUITERS_DETAIL = {
    "id": "744000165275664",
    "jobAd": {
        "sections": {
            "companyDescription": {
                "title": "Company Description",
                "text": "<p>AECOM builds things.</p>",
            },
            "jobDescription": {
                "title": "Job Description",
                "text": "<p>Design transmission lines.</p><div>Salary $95,000</div>",
            },
            "qualifications": {
                "title": "Qualifications",
                "text": "<ul><li>BSEE required</li></ul>",
            },
            "additionalInformation": {"title": "Additional Information", "text": "<p>Hybrid.</p>"},
        }
    },
}

ORACLE_REQUISITION = {
    "Id": "20260681",
    "Title": "Electrical Design Engineer",
    "PostedDate": "2026-12-05",
    "PrimaryLocation": "Delaware, OH, United States",
    "PrimaryLocationCountry": "US",
    "Category": "Engineering",
    "ShortDescriptionStr": "Design electrical systems for data centers.",
    "HotJobFlag": False,
    "secondaryLocations": [],
}

ORACLE_DETAIL = {
    "Id": "20260681",
    "Title": "Electrical Design Engineer",
    "ExternalPostedStartDate": "2026-12-04T23:54:43+00:00",
    "ExternalDescriptionStr": "<p>Own electrical design.</p>",
    "ExternalQualificationsStr": "<p>BSEE plus 2 years.</p>",
    "ExternalResponsibilitiesStr": "<p>Review one-lines.</p>",
    "PrimaryLocation": "Delaware, OH, United States",
    "Category": "Engineering",
    "JobFunction": "Engineering",
    "WorkplaceType": "Onsite",
}

AMAZON_JOB = {
    "id": "4f6a89f4-95ab-4d15-ae05-a32cdf9b3eca",
    "id_icims": "10621409",
    "title": "Data Center Controls Engineer",
    "job_path": "/en/jobs/10621409/data-center-controls-engineer",
    "location": "US, OR, Umatilla",
    "normalized_location": "Umatilla, Oregon, USA",
    "country_code": "USA",
    "posted_date": "December  4, 2026",
    "description": "<p>Own the controls stack.</p>",
    "basic_qualifications": "- 2+ years of controls experience",
    "preferred_qualifications": "- PLC and SCADA",
    "job_category": "Operations, IT, & Support Engineering",
    "job_family": "Data Center",
    "business_category": "amazon-web-services",
}

MSFT_POSITION = {
    "id": 1970393557115280,
    "displayJobId": "200070031",
    "name": "Data Center Engineer",
    "locations": ["United States, Washington, Redmond"],
    "standardizedLocations": ["Redmond, WA, US"],
    "postedTs": 1796423218,
    "department": "Cloud Operations + Innovation",
    "workLocationOption": "onsite",
    "positionUrl": "/careers/job/1970393557115280",
}

MSFT_DETAIL = {
    "id": 1970393557115280,
    "name": "Data Center Engineer",
    "jobDescription": "<b>Overview</b><br><p>Keep the cloud running.</p>",
    "postedTs": 1796423218,
    "publicUrl": "https://apply.careers.microsoft.com/careers/job/1970393557115280",
    "locations": ["United States, Washington, Redmond"],
}


class RouteClient:
    """Network-free client: first URL substring match wins."""

    def __init__(self, routes, default=None):
        self.routes = routes
        self.default = default
        self.urls = []

    async def fetch_json_result(self, url, max_retries=3):
        self.urls.append(url)
        for needle, value in self.routes:
            if needle in url:
                return self._as_result(value)
        if self.default is None:
            return JsonFetchResult(ok=False, status_code=404, error="http_404")
        return self._as_result(self.default)

    @staticmethod
    def _as_result(value):
        if isinstance(value, JsonFetchResult):
            return value
        return JsonFetchResult(ok=True, status_code=200, payload=value)


@patch("fetchers.job_filter.passes_hard_filters", side_effect=_keep)
def test_smartrecruiters_maps_list_and_detail(_keep_filter):
    client = RouteClient(
        [
            ("/postings/744000165275664", SMARTRECRUITERS_DETAIL),
            ("/postings?", {"offset": 0, "limit": 100, "totalFound": 1, "content": [SMARTRECRUITERS_JOB]}),
        ]
    )
    fetcher = SmartRecruitersFetcher(client)
    jobs = _run(fetcher.fetch_jobs("AECOM2", "AECOM", set()))
    assert len(jobs) == 1
    job = jobs[0]
    assert job["id"] == "sr_aecom2_744000165275664"
    assert job["company"] == "AECOM"
    assert job["location"] == "Columbus, OH, United States"
    assert job["url"] == "https://jobs.smartrecruiters.com/AECOM2/744000165275664"
    assert job["date_posted_source"] == "releasedDate"
    got = datetime.fromisoformat(job["date_posted"]).astimezone(timezone.utc)
    assert got == datetime.fromisoformat("2026-12-04T15:40:32.534+00:00")
    assert "Design transmission lines" in job["description"]
    assert "BSEE required" in job["description"]
    assert "<p>" not in job["description"]
    assert job["source"] == "smartrecruiters"
    harvest = fetcher.last_harvests["AECOM2"]
    assert harvest.ok is True
    assert harvest.outcome == OUTCOME_OK
    assert harvest.listed_ids == ("sr_aecom2_744000165275664",)


@patch("fetchers.job_filter.passes_hard_filters", side_effect=_keep)
def test_smartrecruiters_paginates_until_total(_keep_filter):
    page_one = [dict(SMARTRECRUITERS_JOB, id=f"a{i}") for i in range(100)]
    page_two = [dict(SMARTRECRUITERS_JOB, id=f"b{i}") for i in range(1)]
    client = RouteClient(
        [
            ("offset=100", {"totalFound": 101, "content": page_two}),
            ("offset=0", {"totalFound": 101, "content": page_one}),
            ("/postings/", SMARTRECRUITERS_DETAIL),
        ]
    )
    fetcher = SmartRecruitersFetcher(client)
    fetcher.MAX_DETAILS = 1
    jobs = _run(fetcher.fetch_jobs("AECOM2", "AECOM", set()))
    assert len(jobs) == 1
    harvest = fetcher.last_harvests["AECOM2"]
    assert harvest.outcome == OUTCOME_OK
    assert len(harvest.listed_ids) == 101
    assert any("offset=100" in url for url in client.urls)
    assert all("country=us" in url for url in client.urls if "/postings?" in url)


@patch("fetchers.job_filter.passes_hard_filters", side_effect=_keep)
def test_smartrecruiters_detail_failure_keeps_listing(_keep_filter):
    client = RouteClient(
        [
            (
                "/postings/744000165275664",
                JsonFetchResult(ok=False, status_code=500, error="http_500"),
            ),
            ("/postings?", {"totalFound": 1, "content": [SMARTRECRUITERS_JOB]}),
        ]
    )
    fetcher = SmartRecruitersFetcher(client)
    jobs = _run(fetcher.fetch_jobs("AECOM2", "AECOM", set()))
    assert len(jobs) == 1
    assert jobs[0]["description"] == ""
    assert jobs[0]["date_posted_source"] == "releasedDate"


def test_smartrecruiters_http_500_is_failed_not_empty():
    client = RouteClient([], default=JsonFetchResult(ok=False, status_code=500, error="http_500"))
    fetcher = SmartRecruitersFetcher(client)
    jobs = _run(fetcher.fetch_jobs("AECOM2", "AECOM", set()))
    harvest = fetcher.last_harvests["AECOM2"]
    assert jobs == []
    assert harvest.ok is False
    assert harvest.outcome == OUTCOME_FAILED
    assert harvest.listed_ids == ()
    assert harvest.http_status == 500


def test_oracle_board_url_parse():
    parsed = OracleFetcher._parse_board_url(
        "https://egup.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX"
    )
    assert parsed == ("https://egup.fa.us2.oraclecloud.com", "egup.fa.us2.oraclecloud.com", "egup", "CX")
    assert OracleFetcher._parse_board_url("https://example.com/careers") is None


@patch("fetchers.job_filter.passes_hard_filters", side_effect=_keep)
def test_oracle_maps_detail_with_posted_start_date(_keep_filter):
    client = RouteClient(
        [
            ("recruitingCEJobRequisitionDetails", {"items": [ORACLE_DETAIL]}),
            (
                "recruitingCEJobRequisitions",
                {"items": [{"TotalJobsCount": 1, "requisitionList": [ORACLE_REQUISITION]}]},
            ),
        ]
    )
    fetcher = OracleFetcher(client)
    jobs = _run(fetcher.fetch_jobs(
        "https://egup.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX",
        "Vertiv",
        set(),
    ))
    assert len(jobs) == 1
    job = jobs[0]
    assert job["id"] == "ora_egup_20260681"
    assert job["url"] == (
        "https://egup.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX/job/20260681"
    )
    assert job["date_posted"].startswith("2026-12-04")
    assert job["date_posted_source"] == "ExternalPostedStartDate"
    assert "Own electrical design" in job["description"]
    assert "BSEE plus 2 years" in job["description"]
    assert job["source"] == "oracle"
    harvest = fetcher.last_harvests["egup"]
    assert harvest.ok is True
    assert harvest.listed_ids == ("ora_egup_20260681",)
    assert "expand=requisitionList" in client.urls[0]


@patch("fetchers.job_filter.passes_hard_filters", side_effect=_keep)
def test_oracle_detail_failure_falls_back_to_list_date(_keep_filter):
    client = RouteClient(
        [
            (
                "recruitingCEJobRequisitionDetails",
                JsonFetchResult(ok=False, status_code=500, error="http_500"),
            ),
            (
                "recruitingCEJobRequisitions",
                {"items": [{"TotalJobsCount": 1, "requisitionList": [ORACLE_REQUISITION]}]},
            ),
        ]
    )
    jobs = _run(OracleFetcher(client).fetch_jobs(
        "https://egup.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX",
        "Vertiv",
        set(),
    ))
    assert len(jobs) == 1
    assert jobs[0]["date_posted_source"] == "PostedDate"
    assert jobs[0]["date_posted"].startswith("2026-12-05")
    assert "Design electrical systems" in jobs[0]["description"]


@patch("fetchers.job_filter.passes_hard_filters", side_effect=_keep)
def test_amazon_month_date_and_url(_keep_filter):
    client = RouteClient([], default={"hits": 1, "jobs": [AMAZON_JOB]})
    fetcher = AmazonFetcher(client)
    fetcher.QUERIES = ("controls engineer",)
    fetcher.PAGES_PER_QUERY = 1
    jobs = _run(fetcher.fetch_jobs("amazon", "Amazon", set()))
    assert len(jobs) == 1
    job = jobs[0]
    assert job["id"] == "amz_10621409"
    assert job["url"] == "https://www.amazon.jobs/en/jobs/10621409/data-center-controls-engineer"
    assert job["date_posted"] == "2026-12-04T00:00:00+00:00"
    assert job["date_posted_source"] == "posted_date"
    assert "Own the controls stack" in job["description"]
    assert "PLC and SCADA" in job["description"]
    assert job["source"] == "amazon"
    harvest = fetcher.last_harvests["amazon"]
    assert harvest.ok is False  # queried slice, never a full board
    assert harvest.outcome == OUTCOME_PARTIAL
    assert harvest.listed_ids == ("amz_10621409",)


@patch("fetchers.job_filter.passes_hard_filters", side_effect=_keep)
def test_amazon_dedupes_queries_and_marks_partial(_keep_filter):
    payload = {"hits": 1, "jobs": [AMAZON_JOB]}
    client = RouteClient([], default=payload)
    fetcher = AmazonFetcher(client)
    fetcher.QUERIES = ("controls engineer", "electrical engineer")
    fetcher.PAGES_PER_QUERY = 1
    fetcher.SEARCH_PAUSE = 0
    jobs = _run(fetcher.fetch_jobs("amazon", "Amazon", set()))
    assert [job["id"] for job in jobs] == ["amz_10621409"]
    harvest = fetcher.last_harvests["amazon"]
    assert harvest.listed_ids == ("amz_10621409",)
    assert harvest.outcome == OUTCOME_PARTIAL
    assert len(client.urls) == 2


def test_amazon_all_requests_failed_is_failed_not_empty():
    client = RouteClient([], default=JsonFetchResult(ok=False, status_code=503, error="http_503"))
    fetcher = AmazonFetcher(client)
    fetcher.QUERIES = ("controls engineer",)
    fetcher.PAGES_PER_QUERY = 1
    fetcher.SEARCH_PAUSE = 0
    jobs = _run(fetcher.fetch_jobs("amazon", "Amazon", set()))
    harvest = fetcher.last_harvests["amazon"]
    assert jobs == []
    assert harvest.ok is False
    assert harvest.outcome == OUTCOME_FAILED
    assert harvest.listed_ids == ()


@patch("fetchers.job_filter.passes_hard_filters", side_effect=_keep)
def test_microsoft_maps_search_and_detail(_keep_filter):
    client = RouteClient(
        [
            ("position_details", {"status": 200, "data": MSFT_DETAIL}),
            (
                "pcsx/search",
                {"status": 200, "data": {"count": 1, "positions": [MSFT_POSITION]}},
            ),
        ]
    )
    fetcher = MicrosoftFetcher(client)
    jobs = _run(fetcher.fetch_jobs(
        "https://apply.careers.microsoft.com/careers", "Microsoft", set()
    ))
    assert len(jobs) == 1
    job = jobs[0]
    assert job["id"] == "msft_1970393557115280"
    assert job["location"] == "United States, Washington, Redmond"
    assert job["url"] == MSFT_DETAIL["publicUrl"]
    assert job["date_posted_source"] == "postedTs"
    got = datetime.fromisoformat(job["date_posted"])
    assert got == datetime.fromtimestamp(1796423218, tz=timezone.utc)
    assert "Keep the cloud running" in job["description"]
    assert job["source"] == "microsoft"
    harvest = fetcher.last_harvests["apply.careers.microsoft.com"]
    assert harvest.ok is True
    assert harvest.outcome == OUTCOME_OK
    assert harvest.listed_ids == ("msft_1970393557115280",)


@patch("fetchers.job_filter.passes_hard_filters", side_effect=_keep)
def test_microsoft_capped_scan_is_partial(_keep_filter):
    client = RouteClient(
        [
            ("position_details", {"status": 200, "data": MSFT_DETAIL}),
            (
                "pcsx/search",
                {"status": 200, "data": {"count": 1247, "positions": [MSFT_POSITION]}},
            ),
        ]
    )
    fetcher = MicrosoftFetcher(client)
    fetcher.MAX_LISTINGS = 10
    fetcher.SEARCH_PAUSE = 0
    jobs = _run(fetcher.fetch_jobs(
        "https://apply.careers.microsoft.com/careers", "Microsoft", set()
    ))
    assert len(jobs) == 1
    harvest = fetcher.last_harvests["apply.careers.microsoft.com"]
    assert harvest.ok is False
    assert harvest.outcome == OUTCOME_PARTIAL
    assert harvest.listed_ids == ("msft_1970393557115280",)
    assert "sort_by=timestamp" in client.urls[0]

