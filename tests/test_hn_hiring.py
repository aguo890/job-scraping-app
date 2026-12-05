"""Fixture-based tests for the HN "Who is hiring?" lane (no network)."""

import sys
from pathlib import Path

root_dir = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root_dir))

import hn_hiring
from hn_hiring import (
    collect_hn_jobs,
    fetch_thread_comments,
    find_latest_threads,
    parse_comment,
    parse_thread_comments,
)

THREAD = {
    "thread_id": "50716606",
    "title": "Ask HN: Who is hiring? (December 2026)",
    "created_at": "2026-12-01T16:01:40+00:00",
}

# Header shapes observed in the live December 2026 thread (comments 50769237,
# 50760453, 50718487, 50738834). Text is HTML, escaped exactly like the API.
DOCSDOCS = {
    "id": 50769237,
    "by": "docsdocstech",
    "parent": 50716606,
    "text": (
        "DocsDocs Technologies | Software Engineer (AI &#x2F; Automation) | "
        "REMOTE (US or India) | Full-time | US: $20&#x2F;hr + equity | "
        "<a href=\"https:&#x2F;&#x2F;docs-docs.com\" rel=\"nofollow\">"
        "https:&#x2F;&#x2F;docs-docs.com</a><p>We build software that does US dental "
        "insurance work: eligibility checks, claims and payment posting."
    ),
}

GOVSTAR = {
    "id": 50760453,
    "by": "GOVSTAR",
    "parent": 50716606,
    "text": (
        "GovStar | <a href=\"https:&#x2F;&#x2F;govstar.us\" rel=\"nofollow\">"
        "https:&#x2F;&#x2F;govstar.us</a> | Remote (U.S. Eastern&#x2F;Central Time) | "
        "Data Engineer + Database Management Administrator | U.S. Citizens<p>"
        "GovStar is hiring data professionals supporting mission-critical systems."
    ),
}

TETHER_SENIOR = {
    "id": 50718487,
    "by": "lulitether",
    "parent": 50716606,
    "text": (
        "Tether &#x2F; Holepunch \u2013 Senior Node.js Software Engineer \u2013 "
        "100% Remote Worldwide<p>Tether is looking for a Senior Node.js Software "
        "Engineer to join the Holepunch team."
    ),
}

ARTIFICIAL_ANALYSIS = {
    "id": 50738834,
    "by": "Gcam",
    "parent": 50716606,
    "text": (
        "Artificial Analysis | <a href=\"https:&#x2F;&#x2F;artificialanalysis.ai\" "
        "rel=\"nofollow\">https:&#x2F;&#x2F;artificialanalysis.ai</a> | Full Stack "
        "Engineer, ML Engineer, Member of Technical Staff | Onsite in San Francisco "
        "or Melbourne, Australia | Competitive Salary + Equity<p>Artificial Analysis "
        "is an independent AI benchmarking and insights provider."
    ),
}

FUTO_NO_ROLE = {
    "id": 50717623,
    "by": "futohq",
    "parent": 50716606,
    "text": (
        "FUTO | <a href=\"https:&#x2F;&#x2F;futo.tech&#x2F;\" rel=\"nofollow\">"
        "https:&#x2F;&#x2F;futo.tech&#x2F;</a> | Austin, TX | REMOTE(Worldwide) or "
        "ONSITE | Full Time<p>FUTO is an organization dedicated to developing, both "
        "through internal engineering and investment, technologies that frustrate "
        "centralization and industry consolidation."
    ),
}

MODERATION_POST = {
    "id": 50733378,
    "by": "dang",
    "parent": 50716606,
    "text": (
        "Hi all: sorry this didn&#x27;t hit the frontpage on the usual day "
        "(yesterday). Looking into fixing that for the future. In the meantime we "
        "can have it on the frontpage today."
    ),
}

NO_LOCATION = {
    "id": 50790001,
    "by": "someone",
    "parent": 50716606,
    "text": (
        "Acme Robotics | Backend Engineer | Full-time | Visa sponsorship available"
        "<p>We build warehouse robots."
    ),
}

ROLE_IN_BODY = {
    "id": 50790002,
    "by": "someone",
    "parent": 50716606,
    "text": (
        "Acme | <a href=\"https:&#x2F;&#x2F;acme.com\" rel=\"nofollow\">"
        "https:&#x2F;&#x2F;acme.com</a> | REMOTE (US only)<p>We are hiring a backend "
        "engineer to own our ingestion pipeline."
    ),
}

DELETED = {"id": 50790003, "parent": 50716606, "deleted": True}


def test_pipe_header_parses_company_role_location():
    row = parse_comment(DOCSDOCS, THREAD)
    assert row is not None
    assert row["company"] == "DocsDocs Technologies"
    assert row["title"] == "DocsDocs Technologies — Software Engineer (AI / Automation)"
    assert row["location"].lower().startswith("remote (us")
    assert row["source"] == "hn"
    assert row["description"].startswith("DocsDocs Technologies | Software Engineer")
    assert "<a href" not in row["description"]


def test_govstar_role_after_location_is_found():
    row = parse_comment(GOVSTAR, THREAD)
    assert row is not None
    assert row["company"] == "GovStar"
    assert "Data Engineer" in row["title"]
    assert "U.S. Eastern" in row["location"]


def test_dash_header_parses_and_keeps_senior_title():
    row = parse_comment(TETHER_SENIOR, THREAD)
    assert row is not None
    assert row["company"] == "Tether / Holepunch"
    assert "Senior Node.js Software Engineer" in row["title"]
    assert row["location"] == "100% Remote Worldwide"


def test_salary_and_equity_segment_is_not_a_role():
    row = parse_comment(ARTIFICIAL_ANALYSIS, THREAD)
    assert row is not None
    assert row["company"] == "Artificial Analysis"
    assert row["title"].startswith("Artificial Analysis — Full Stack Engineer")


def test_role_keyword_fallback_when_header_has_no_role():
    row = parse_comment(ROLE_IN_BODY, THREAD)
    assert row is not None
    assert row["title"] == "Acme — Backend Engineer"
    assert row["location"].lower() == "remote (us only)"


def test_stable_id_url_raw_data_and_thread_date():
    row = parse_comment(DOCSDOCS, THREAD)
    assert row["id"] == "hn_50716606_50769237"
    assert row["url"] == "https://news.ycombinator.com/item?id=50769237"
    assert row["date_posted"] == "2026-12-01T16:01:40+00:00"
    assert row["date_posted_source"] == "created_at"
    assert row["raw_data"] == {
        "thread_id": "50716606",
        "comment_id": "50769237",
        "author": "docsdocstech",
        "thread_title": "Ask HN: Who is hiring? (December 2026)",
    }


def test_skip_comment_without_role_company_or_text():
    assert parse_comment(FUTO_NO_ROLE, THREAD) is None
    assert parse_comment(MODERATION_POST, THREAD) is None
    assert parse_comment(NO_LOCATION, THREAD) is None
    assert parse_comment(DELETED, THREAD) is None


def test_thread_counts_keep_senior_out_via_hard_filters():
    comments = [
        DOCSDOCS,
        GOVSTAR,
        TETHER_SENIOR,
        ARTIFICIAL_ANALYSIS,
        FUTO_NO_ROLE,
        MODERATION_POST,
        NO_LOCATION,
        DELETED,
    ]
    rows, stats = parse_thread_comments(comments, THREAD)
    kept_ids = {row["id"] for row in rows}
    assert "hn_50716606_50718487" not in kept_ids  # "Senior" is a banned title token
    assert "hn_50716606_50738834" not in kept_ids  # "Staff" inside the role list
    assert "hn_50716606_50769237" in kept_ids
    assert stats["comments_found"] == len(comments)
    assert stats["rows_parsed"] == 4
    assert stats["rows_filtered"] == 2
    assert stats["rows_kept"] == 2
    assert stats["skipped_no_role"] == 1
    assert stats["skipped_no_company"] == 1
    assert stats["skipped_no_location"] == 1
    assert stats["skipped_deleted"] == 1


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


class FakeSession:
    """Offline HTTP stand-in: `handler(url)` returns the JSON payload."""

    def __init__(self, handler):
        self.handler = handler
        self.urls = []

    def get(self, url, timeout=None, headers=None):
        self.urls.append(url)
        return FakeResponse(self.handler(url))


ALGOLIA_HITS = {
    "hits": [
        {
            "objectID": "50716606",
            "author": "whoishiring",
            "title": "Ask HN: Who is hiring? (December 2026)",
            "created_at": "2026-12-01T16:01:40Z",
        },
        {
            "objectID": "50564979",
            "author": "k_sze",
            "title": "Ask HN: Who Is Hiring? (November 2026 – We Give a Shit Edition)",
            "created_at": "2026-11-19T19:26:56Z",
        },
        {
            "objectID": "50338728",
            "author": "whoishiring",
            "title": "Ask HN: Who is hiring? (November 2026)",
            "created_at": "2026-11-02T16:01:37Z",
        },
        {
            "objectID": "50700000",
            "author": "whoishiring",
            "title": "Ask HN: Who is hiring right now?",
            "created_at": "2026-11-25T16:00:00Z",
        },
        {
            "objectID": "49922569",
            "author": "whoishiring",
            "title": "Ask HN: Who is hiring? (October 2026)",
            "created_at": "2026-10-01T15:02:07Z",
        },
    ]
}


def test_find_latest_threads_only_monthly_and_capped():
    session = FakeSession(lambda url: ALGOLIA_HITS)
    threads = find_latest_threads(2, session=session, sleep=lambda _s: None)
    assert [t["thread_id"] for t in threads] == ["50716606", "50338728"]
    assert threads[0]["created_at"] == "2026-12-01T16:01:40+00:00"
    assert "search_by_date" in session.urls[0]


def test_fetch_thread_comments_top_level_only_and_polite_pause():
    story_id = 50716606
    reply = {"id": 50800002, "parent": 50800001, "by": "x", "text": "reply"}
    items = {
        story_id: {"id": story_id, "kids": [50800001, 50800009]},
        50800001: {"id": 50800001, "parent": story_id, "by": "a", "text": "job"},
        50800002: reply,
        50800009: {"id": 50800009, "parent": story_id, "by": "b", "text": "job2"},
    }
    session = FakeSession(lambda url: items[int(url.rsplit("/", 1)[-1].split(".")[0])])
    pauses = []
    comments = fetch_thread_comments(
        dict(THREAD), session=session, sleep=pauses.append
    )
    assert [c["id"] for c in comments] == [50800001, 50800009]
    assert pauses == [hn_hiring.ITEM_FETCH_PAUSE, hn_hiring.ITEM_FETCH_PAUSE]


def test_collect_hn_jobs_end_to_end_offline():
    story_id = 50716606
    items = {
        story_id: {
            "id": story_id,
            "time": 1796140900,
            "kids": [DOCSDOCS["id"], MODERATION_POST["id"]],
        },
        DOCSDOCS["id"]: DOCSDOCS,
        MODERATION_POST["id"]: MODERATION_POST,
    }

    def handler(url):
        if "hn.algolia.com" in url:
            return ALGOLIA_HITS
        item_id = int(url.rsplit("/", 1)[-1].split(".")[0])
        return items[item_id]

    result = collect_hn_jobs(
        1, session=FakeSession(handler), sleep=lambda _s: None
    )
    assert result["counts"]["threads_found"] == 1
    assert result["counts"]["comments_found"] == 2
    assert result["counts"]["rows_parsed"] == 1
    assert result["counts"]["rows_kept"] == 1
    assert result["jobs"][0]["id"] == "hn_50716606_50769237"
    assert result["threads"][0]["title"].endswith("(December 2026)")
