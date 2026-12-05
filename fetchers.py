"""ATS fetchers (async).

date_posted: UTC ISO-8601 or None (never now, never updated_at).
date_posted_source: DATE_POSTED_SOURCE_TRUTHFUL or None.
GH: first_published|created_at. Ashby: publishedAt|publishedDate|createdAt. Lever: createdAt.
Workday: startDate|postedOn. SmartRecruiters: releasedDate. Oracle: ExternalPostedStartDate|PostedDate.
Amazon: posted_date. Microsoft/Eightfold: postedTs. Phenom: postedDate (added to
processor.TRUTHFUL_DATE_SOURCES 2026-12-05; the interim 'posted_date' relabel is gone).
url: identity-preserving (GH job-boards host + id).
"""
from __future__ import annotations

import logging
import asyncio
import json
import math
import aiohttp
from datetime import datetime, timezone
from html import unescape
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, urlencode, urlparse

from utils.harvest import (
    BoardHarvest,
    COMPLETE_OUTCOMES,
    OUTCOME_EMPTY,
    OUTCOME_FAILED,
    OUTCOME_OK,
    OUTCOME_PARTIAL,
)
from utils.network import JsonFetchResult, SafeSession
from utils.smart_filter import job_filter
from utils.schemas import JobListing
from pathlib import Path

logger = logging.getLogger(__name__)
BASE_DIR = Path(__file__).resolve().parent

_GH_JOB_HOSTS = ("job-boards.greenhouse.io", "boards.greenhouse.io")
DATE_POSTED_SOURCE_TRUTHFUL = frozenset({
    "first_published",
    "created_at",
    "publishedAt",
    "publishedDate",
    "createdAt",
    "startDate",
    "releasedDate",
    "ExternalPostedStartDate",
    "PostedDate",
    "posted_date",
    "postedTs",
})


def publication_timestamp(*values: Any) -> Optional[str]:
    """First usable publication instant as UTC ISO, or None. Never invents now()."""
    for value in values:
        iso = _coerce_utc_iso(value)
        if iso:
            return iso
    return None


def publication_from_fields(
    job: dict[str, Any], *field_names: str
) -> tuple[Optional[str], Optional[str]]:
    """Return (utc_iso, field_name) from the first truthful ATS field that parses."""
    for name in field_names:
        iso = _coerce_utc_iso(job.get(name))
        if iso:
            return iso, name
    return None, None


def _coerce_utc_iso(value: Any) -> Optional[str]:
    if value is None or value is False or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if not math.isfinite(value):
            return None
        return _unix_to_iso(float(value))
    text = str(value).strip()
    if not text:
        return None
    if text.isdigit():
        return _unix_to_iso(float(text))
    return _parse_iso_to_utc(text)


def _unix_to_iso(ts: float) -> Optional[str]:
    if not math.isfinite(ts):
        return None
    if ts > 10_000_000_000:
        ts /= 1000.0
    try:
        return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def _parse_iso_to_utc(text: str) -> Optional[str]:
    raw = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def _plain_description(*chunks: Any) -> str:
    parts = []
    for chunk in chunks:
        if not chunk:
            continue
        text = str(chunk)
        for _ in range(3):
            nxt = unescape(text)
            if nxt == text:
                break
            text = nxt
        parts.append(text)
    return "\n".join(parts)


def _greenhouse_job_url(board_token: str, job: dict[str, Any]) -> str:
    job_id = job.get("id")
    absolute = str(job.get("absolute_url") or "").strip()
    if job_id in (None, ""):
        return absolute
    canonical = (
        f"https://job-boards.greenhouse.io/{board_token}/jobs/{job_id}"
        f"?gh_jid={job_id}"
    )
    if _is_greenhouse_job_url(absolute, job_id):
        return canonical
    if _url_has_job_id(absolute, job_id) and not _is_generic_careers_url(absolute):
        return absolute
    return canonical or absolute


def _is_greenhouse_job_url(url: str, job_id: Any) -> bool:
    if not url or job_id in (None, ""):
        return False
    host = urlparse(url).netloc.lower()
    return host in _GH_JOB_HOSTS and _url_has_job_id(url, job_id)


def _is_generic_careers_url(url: str) -> bool:
    path = urlparse(url).path.rstrip("/").lower()
    return path.endswith("/open-roles") or path.endswith("/careers") or path.endswith("/jobs")


def _url_has_job_id(url: str, job_id: Any) -> bool:
    token = str(job_id)
    if not url or not token:
        return False
    parsed = urlparse(url)
    if token in parsed.path.split("/"):
        return True
    for values in parse_qs(parsed.query, keep_blank_values=True).values():
        if token in values:
            return True
    return False


def _greenhouse_location(job: dict[str, Any]) -> str:
    loc = job.get("location")
    if isinstance(loc, dict):
        return str(loc.get("name") or "").strip()
    if isinstance(loc, str):
        return loc.strip()
    return ""


def _lever_location(job: dict[str, Any]) -> str:
    categories = job.get("categories") or {}
    if not isinstance(categories, dict):
        return ""
    loc_data = categories.get("location")
    if isinstance(loc_data, str):
        return loc_data
    if isinstance(loc_data, list):
        parts = []
        for item in loc_data:
            if isinstance(item, dict):
                parts.append(item.get("name", ""))
            elif isinstance(item, str):
                parts.append(item)
        return ", ".join(p for p in parts if p)
    return ""


def _ashby_location(job: dict[str, Any]) -> str:
    location = job.get("location") or job.get("locationName") or ""
    if location:
        return str(location)
    address = job.get("address")
    if isinstance(address, dict):
        return str(address.get("placeName") or "")
    return ""


def _ashby_job_url(board_url: str, job: dict[str, Any]) -> str:
    job_id = job.get("id", job.get("jobId", ""))
    specific = str(job.get("jobUrl") or job.get("applyUrl") or "").strip()
    if job_id and specific and _url_has_job_id(specific, job_id):
        return specific
    if job_id:
        slug = str(board_url).rstrip("/").split("/")[-1]
        return f"https://jobs.ashbyhq.com/{slug}/{job_id}"
    return specific


def _should_ingest(job_id: str, gate: dict[str, Any], bypass_ids: set) -> bool:
    """Title/geo still apply. Live board rows skip max_days_old (age ≠ closed)."""
    if job_id in bypass_ids:
        return True
    if gate.get("is_active") is False:
        return False
    return job_filter.passes_hard_filters(gate)


async def fetch_board(client: Any, url: str) -> tuple[Any, str, Optional[int]]:
    result = await _client_json_result(client, url)
    if result.ok is not True:
        return None, OUTCOME_FAILED, result.status_code
    return result.payload, OUTCOME_OK, result.status_code


async def _client_json_result(client: Any, url: str) -> JsonFetchResult:
    direct = getattr(client, "fetch_json_result", None)
    if callable(direct):
        result = await direct(url)
        if isinstance(result, JsonFetchResult):
            return result
        return JsonFetchResult(ok=False, error="bad_result")
    legacy = getattr(client, "fetch_json", None)
    if not callable(legacy):
        return JsonFetchResult(ok=False, error="no_fetch")
    payload = await legacy(url)
    if payload is None:
        return JsonFetchResult(ok=False, error="empty")
    return JsonFetchResult(ok=True, status_code=200, payload=payload)


def _board_harvest(
    prefix: str,
    listed_ids: tuple[str, ...],
    outcome: str,
    http_status: Optional[int],
    kept_count: int = 0,
) -> BoardHarvest:
    ok = outcome in COMPLETE_OUTCOMES
    return BoardHarvest(
        ok=ok,
        id_prefix=prefix,
        listed_ids=listed_ids,
        http_status=http_status,
        outcome=outcome,
        checked_at=datetime.now(timezone.utc).isoformat() if ok else None,
        kept_count=kept_count,
    )


def _gh_raw_id(job: dict[str, Any]) -> Any:
    return job.get("id")


def _lever_raw_id(job: dict[str, Any]) -> Any:
    return job.get("id")


def _ashby_raw_id(job: dict[str, Any]) -> Any:
    return job.get("id", job.get("jobId"))


def _is_ashby_live(job: dict[str, Any]) -> bool:
    return job.get("isListed") is not False


def _always_live(_job: dict[str, Any]) -> bool:
    return True


def _jobs_from_dict_payload(payload: Any) -> Any:
    if not isinstance(payload, dict):
        return None
    jobs = payload.get("jobs")
    if not isinstance(jobs, list):
        return None
    return jobs


def _jobs_from_list_payload(payload: Any) -> Any:
    if not isinstance(payload, list):
        return None
    return payload


def _jobs_from_ashby_payload(payload: Any) -> Any:
    if isinstance(payload, list):
        return payload
    return _jobs_from_dict_payload(payload)


def _dict_jobs(jobs: list) -> list:
    return [item for item in jobs if isinstance(item, dict)]


def _try_list_job(
    item: Any, prefix: str, raw_id_of, is_live, seen: set[str]
) -> tuple[Optional[str], bool]:
    if not isinstance(item, dict):
        return None, True
    if not is_live(item):
        return None, False
    raw = raw_id_of(item)
    if raw is None or str(raw).strip() == "":
        return None, True
    full_id = f"{prefix}{raw}"
    if full_id in seen:
        return None, True
    return full_id, False


def _raw_listed_ids(
    jobs: list, prefix: str, raw_id_of, is_live
) -> tuple[tuple[str, ...], str]:
    listed: list[str] = []
    seen: set[str] = set()
    partial = False
    for item in jobs:
        added, bad = _try_list_job(item, prefix, raw_id_of, is_live, seen)
        if bad:
            partial = True
        if added:
            listed.append(added)
            seen.add(added)
    if partial:
        return tuple(listed), OUTCOME_PARTIAL
    if not listed:
        return (), OUTCOME_EMPTY
    return tuple(listed), OUTCOME_OK


def _greenhouse_harvest_jobs(
    payload: Any, outcome: str, prefix: str
) -> tuple[list, tuple[str, ...], str]:
    if outcome != OUTCOME_OK:
        return [], (), outcome
    jobs = _jobs_from_dict_payload(payload)
    if jobs is None:
        return [], (), OUTCOME_PARTIAL
    listed_ids, outcome = _raw_listed_ids(jobs, prefix, _gh_raw_id, _always_live)
    return _dict_jobs(jobs), listed_ids, outcome


def _lever_harvest_jobs(
    payload: Any, outcome: str, prefix: str
) -> tuple[list, tuple[str, ...], str]:
    if outcome != OUTCOME_OK:
        return [], (), outcome
    jobs = _jobs_from_list_payload(payload)
    if jobs is None:
        return [], (), OUTCOME_PARTIAL
    listed_ids, outcome = _raw_listed_ids(jobs, prefix, _lever_raw_id, _always_live)
    return _dict_jobs(jobs), listed_ids, outcome


def _ashby_harvest_jobs(
    payload: Any, outcome: str, prefix: str
) -> tuple[list, tuple[str, ...], str]:
    if outcome != OUTCOME_OK:
        return [], (), outcome
    jobs = _jobs_from_ashby_payload(payload)
    if jobs is None:
        return [], (), OUTCOME_PARTIAL
    listed_ids, outcome = _raw_listed_ids(jobs, prefix, _ashby_raw_id, _is_ashby_live)
    return _dict_jobs(jobs), listed_ids, outcome


def _harvests_from_fetchers(*fetchers: Any) -> list:
    rows = []
    for fetcher in fetchers:
        rows.extend(fetcher.last_harvests.values())
    return rows


def _listing_dict(
    payload: dict[str, Any],
    extras: Optional[dict[str, Any]] = None,
) -> Optional[dict[str, Any]]:
    job_obj = JobListing.from_dict(payload)
    job_obj.sanitize()
    if not job_obj.is_valid():
        return None
    listing = job_obj.to_dict()
    if extras:
        listing.update(extras)
    return listing


class GreenhouseFetcher:
    """Async Fetcher for Greenhouse API"""

    BASE_URL = "https://boards-api.greenhouse.io/v1/boards"

    def __init__(self, client: SafeSession):
        self.client = client
        self.last_harvests: Dict[str, BoardHarvest] = {}

    async def fetch_jobs(
        self, board_token: str, company_name: str, applied_ids: set
    ) -> List[Dict[str, Any]]:
        """Fetch jobs from Greenhouse board asynchronously"""
        url = (
            f"{self.BASE_URL}/{board_token}/jobs"
            "?content=true&pay_transparency=true"
        )
        payload, outcome, status = await fetch_board(self.client, url)
        prefix = f"gh_{board_token}_"
        jobs, listed_ids, outcome = _greenhouse_harvest_jobs(
            payload, outcome, prefix
        )
        normalized_jobs = []
        for job in jobs:
            listing = self._map_job(job, board_token, company_name, applied_ids)
            if listing:
                normalized_jobs.append(listing)
        self.last_harvests[board_token] = _board_harvest(
            prefix, listed_ids, outcome, status, len(normalized_jobs)
        )
        logger.info(
            f"Qualified {len(normalized_jobs)} jobs from Greenhouse for {company_name}"
        )
        return normalized_jobs

    def _map_job(
        self,
        job: dict[str, Any],
        board_token: str,
        company_name: str,
        applied_ids: set,
    ) -> Optional[dict[str, Any]]:
        title = str(job.get("title") or "").strip()
        location = _greenhouse_location(job)
        job_id = f"gh_{board_token}_{job.get('id')}"
        date_posted, date_source = publication_from_fields(
            job, "first_published", "created_at"
        )
        gate = {
            "title": title,
            "location": location,
            "date_posted": date_posted,
            "is_active": True,
        }
        if not _should_ingest(job_id, gate, applied_ids):
            return None
        return _listing_dict(
            {
                "id": job_id,
                "title": title,
                "company": company_name,
                "location": location,
                "url": _greenhouse_job_url(board_token, job),
                "description": _plain_description(job.get("content")),
                "date_posted": date_posted,
                "source": "greenhouse",
                "raw_data": job,
            },
            extras={"date_posted_source": date_source},
        )


class LeverFetcher:
    """Async Fetcher for Lever API"""

    def __init__(self, client: SafeSession):
        self.client = client
        self.last_harvests: Dict[str, BoardHarvest] = {}

    async def fetch_jobs(
        self, board_token: str, company_name: str, applied_ids: set
    ) -> List[Dict[str, Any]]:
        """Fetch jobs from Lever API asynchronously"""
        api_url = f"https://api.lever.co/v0/postings/{board_token}"
        payload, outcome, status = await fetch_board(self.client, api_url)
        prefix = f"lever_{board_token}_"
        jobs, listed_ids, outcome = _lever_harvest_jobs(payload, outcome, prefix)
        normalized_jobs = []
        for job in jobs:
            listing = self._map_job(job, board_token, company_name, applied_ids)
            if listing:
                normalized_jobs.append(listing)
        self.last_harvests[board_token] = _board_harvest(
            prefix, listed_ids, outcome, status, len(normalized_jobs)
        )
        logger.info(
            f"Qualified {len(normalized_jobs)} jobs from Lever for {company_name}"
        )
        return normalized_jobs

    def _map_job(
        self,
        job: dict[str, Any],
        board_token: str,
        company_name: str,
        applied_ids: set,
    ) -> Optional[dict[str, Any]]:
        title = str(job.get("text") or "").strip()
        location = _lever_location(job)
        job_id = f"lever_{board_token}_{job.get('id')}"
        date_posted, date_source = publication_from_fields(job, "createdAt")
        gate = {
            "title": title,
            "location": location,
            "date_posted": date_posted,
            "is_active": True,
        }
        if not _should_ingest(job_id, gate, applied_ids):
            return None
        url = str(job.get("hostedUrl") or job.get("applyUrl") or "").strip()
        return _listing_dict(
            {
                "id": job_id,
                "title": title,
                "company": company_name,
                "location": location,
                "url": url,
                "description": _plain_description(
                    job.get("descriptionPlain"),
                    job.get("descriptionBodyPlain"),
                    job.get("description"),
                ),
                "date_posted": date_posted,
                "source": "lever",
                "raw_data": job,
            },
            extras={"date_posted_source": date_source},
        )


class AshbyFetcher:
    """Async Fetcher for Ashby job-board API"""

    def __init__(self, client: SafeSession):
        self.client = client
        self.last_harvests: Dict[str, BoardHarvest] = {}

    async def fetch_jobs(
        self, board_url: str, company_name: str, applied_ids: set
    ) -> List[Dict[str, Any]]:
        """Fetch jobs from Ashby posting API asynchronously"""
        if "ashbyhq.com" in board_url:
            company_slug = board_url.rstrip("/").split("/")[-1]
        else:
            company_slug = board_url

        api_url = (
            f"https://api.ashbyhq.com/posting-api/job-board/{company_slug}"
            "?includeCompensation=true"
        )
        payload, outcome, status = await fetch_board(self.client, api_url)
        prefix = f"ashby_{company_slug}_"
        jobs, listed_ids, outcome = _ashby_harvest_jobs(payload, outcome, prefix)
        normalized_jobs = []
        for job in jobs:
            listing = self._map_job(
                job, board_url, company_slug, company_name, applied_ids
            )
            if listing:
                normalized_jobs.append(listing)
        self.last_harvests[company_slug] = _board_harvest(
            prefix, listed_ids, outcome, status, len(normalized_jobs)
        )
        logger.info(
            f"Qualified {len(normalized_jobs)} jobs from Ashby for {company_name}"
        )
        return normalized_jobs

    def _map_job(
        self,
        job: dict[str, Any],
        board_url: str,
        company_slug: str,
        company_name: str,
        applied_ids: set,
    ) -> Optional[dict[str, Any]]:
        title = str(job.get("title") or "").strip()
        location = _ashby_location(job)
        job_id = f"ashby_{company_slug}_{job.get('id', job.get('jobId', ''))}"
        date_posted, date_source = publication_from_fields(
            job, "publishedAt", "publishedDate", "createdAt"
        )
        is_active = job.get("isListed") is not False
        gate = {
            "title": title,
            "location": location,
            "date_posted": date_posted,
            "is_active": is_active,
        }
        if not _should_ingest(job_id, gate, applied_ids):
            return None
        return _listing_dict(
            {
                "id": job_id,
                "title": title,
                "company": company_name,
                "location": location,
                "url": _ashby_job_url(board_url, job),
                "description": _plain_description(
                    job.get("descriptionPlain"),
                    job.get("descriptionHtml"),
                    job.get("description"),
                ),
                "date_posted": date_posted,
                "source": "ashby",
                "raw_data": job,
            },
            extras={"date_posted_source": date_source},
        )


def _workday_slug(external_path: Any) -> str:
    """Stable per-posting id: the trailing '_<req>' slug of externalPath.

    e.g. '/job/Ashburn/Senior-Controls-Engineer_JR-164031' -> 'Senior-Controls-Engineer_JR-164031'
    """
    tail = str(external_path or "").rstrip("/").rsplit("/", 1)[-1]
    return tail or ""


class WorkdayFetcher:
    """Async Fetcher for Workday (myworkdayjobs.com) career sites via the public cxs API.

    board_url format: https://{tenant}.wd{N}.myworkdayjobs.com/{site}
      list:   POST {base}/wday/cxs/{tenant}/{site}/jobs
              body {"appliedFacets": {}, "limit": 20, "offset": n, "searchText": ""}
      detail: GET  {base}/wday/cxs/{tenant}/{site}{externalPath}
              -> {"jobPostingInfo": {title, jobDescription (HTML), startDate, postedOn, location, ...}}

    The list endpoint is cheap and the detail endpoint is one request per posting, so
    titles/locations are hard-filter-gated BEFORE detail calls: only postings that pass
    _should_ingest get their description fetched (MAX_DETAILS cap). listed_ids for harvest
    reconciliation come from the full list enumeration regardless of the gate, so
    source_active bookkeeping stays truthful.
    """

    PAGE_SIZE = 20
    MAX_LISTINGS = 1500  # list pages are cheap; enumerate fully for liveness bookkeeping
    MAX_DETAILS = 40  # detail calls per board per run
    DETAIL_CONCURRENCY = 3  # Workday cxs throttles: keep parallel detail pressure low
    DETAIL_BATCH_PAUSE = 0.5  # seconds between detail batches (429 avoidance)

    def __init__(self, client: SafeSession):
        self.client = client
        self.last_harvests: Dict[str, BoardHarvest] = {}

    @staticmethod
    def _parse_board_url(board_url: str) -> Optional[tuple[str, str, str]]:
        """'https://qts.wd5.myworkdayjobs.com/QTS' -> ('https://qts.wd5.myworkdayjobs.com', 'qts', 'QTS')."""
        try:
            raw = board_url.strip().rstrip("/")
            base, site = raw.rsplit("/", 1)
            tenant = base.split("//", 1)[-1].split(".", 1)[0]
            if not site or ".myworkdayjobs.com" not in base:
                return None
            return base, tenant, site
        except Exception:
            return None

    async def _list_page(
        self, base: str, tenant: str, site: str, offset: int
    ) -> tuple[Optional[list], Optional[int], Optional[int]]:
        url = f"{base}/wday/cxs/{tenant}/{site}/jobs"
        result = await self.client.post_json_result(
            url,
            {"appliedFacets": {}, "limit": self.PAGE_SIZE, "offset": offset, "searchText": ""},
        )
        if result.ok is not True:
            return None, None, result.status_code
        payload = result.payload if isinstance(result.payload, dict) else {}
        postings = payload.get("jobPostings")
        if postings is None or not isinstance(postings, list):
            # Shape change (key missing/renamed): never an OK-empty harvest.
            return None, None, result.status_code
        return postings, payload.get("total"), result.status_code

    async def _detail(
        self, base: str, tenant: str, site: str, external_path: str
    ) -> Optional[dict]:
        url = f"{base}/wday/cxs/{tenant}/{site}{external_path}"
        payload, outcome, _ = await fetch_board(self.client, url)
        if outcome != OUTCOME_OK or not isinstance(payload, dict):
            return None
        return payload.get("jobPostingInfo") or None

    async def fetch_jobs(
        self, board_url: str, company_name: str, applied_ids: set
    ) -> List[Dict[str, Any]]:
        """Fetch jobs from a Workday career site asynchronously"""
        parsed = self._parse_board_url(board_url)
        if not parsed:
            logger.error(f"Invalid Workday board_url for {company_name}: {board_url}")
            return []
        base, tenant, site = parsed
        prefix = f"wd_{tenant}_"

        # 1) Enumerate the full listing (cheap POST pages) for liveness bookkeeping.
        all_postings: list = []
        total = None
        status = None
        outcome = OUTCOME_FAILED
        offset = 0
        while offset < self.MAX_LISTINGS:
            postings, page_total, page_status = await self._list_page(
                base, tenant, site, offset
            )
            if postings is None:
                break
            if status is None:
                status = page_status
            if total is None:
                total = page_total
            if not postings:
                outcome = OUTCOME_OK
                break
            all_postings.extend(postings)
            outcome = OUTCOME_OK
            if total is not None and len(all_postings) >= int(total):
                break
            offset += self.PAGE_SIZE
        else:
            # MAX_LISTINGS exhausted with rows still unlisted: cap, don't close.
            outcome = OUTCOME_PARTIAL
        if (
            outcome == OUTCOME_OK
            and total is not None
            and len(all_postings) < int(total)
        ):
            outcome = OUTCOME_PARTIAL
        listed_ids = tuple(
            f"{prefix}{_workday_slug(p.get('externalPath'))}"
            for p in all_postings
            if _workday_slug(p.get("externalPath"))
        )
        if not all_postings and outcome != OUTCOME_OK:
            # Board fetch itself failed: record the failure, ingest nothing.
            self.last_harvests[tenant] = _board_harvest(
                prefix, (), outcome, status, 0
            )
            logger.warning(f"No Workday payload for {company_name}")
            return []

        # 2) Pre-gate titles/locations BEFORE spending detail calls.
        gated: list = []
        for p in all_postings:
            title = str(p.get("title") or "").strip()
            location = str(p.get("locationsText") or "").strip()
            slug = _workday_slug(p.get("externalPath"))
            job_id = f"{prefix}{slug}"
            if not slug:
                continue
            gate = {
                "title": title,
                "location": location,
                "date_posted": None,
                "is_active": True,
            }
            if not _should_ingest(job_id, gate, applied_ids):
                continue
            p["_job_id"] = job_id
            gated.append(p)
        gated = gated[: self.MAX_DETAILS]

        # 3) Detail-fetch gated survivors in small concurrent batches.
        normalized_jobs: list = []
        for i in range(0, len(gated), self.DETAIL_CONCURRENCY):
            if i:
                await asyncio.sleep(self.DETAIL_BATCH_PAUSE)
            batch = gated[i : i + self.DETAIL_CONCURRENCY]
            details = await asyncio.gather(
                *(self._detail(base, tenant, site, p.get("externalPath")) for p in batch)
            )
            for p, info in zip(batch, details):
                listing = self._map_job(p, info, tenant, site, base, company_name)
                if listing:
                    normalized_jobs.append(listing)

        self.last_harvests[tenant] = _board_harvest(
            prefix, listed_ids, outcome, status, len(normalized_jobs)
        )
        logger.info(
            f"Qualified {len(normalized_jobs)} jobs from Workday for {company_name} "
            f"({len(all_postings)} listed, {len(gated)} gated, total={total})"
        )
        return normalized_jobs

    def _map_job(
        self,
        posting: dict[str, Any],
        info: Optional[dict],
        tenant: str,
        site: str,
        base: str,
        company_name: str,
    ) -> Optional[dict[str, Any]]:
        job_id = posting.get("_job_id")
        if not job_id:
            return None
        title = str(posting.get("title") or "").strip()
        if info:
            title = str(info.get("title") or title).strip()
        location = str(
            (info or {}).get("location") or posting.get("locationsText") or ""
        ).strip()
        # Detail carries a real ISO date (startDate); fall back to the list's fuzzy text.
        date_posted, date_source = publication_from_fields(
            info or {}, "startDate"
        )
        if not date_posted:
            fuzzy = str((info or posting).get("postedOn") or "").strip()
            if fuzzy:
                date_posted, date_source = fuzzy, "postedOn"
        return _listing_dict(
            {
                "id": job_id,
                "title": title,
                "company": company_name,
                "location": location,
                "url": f"{base}/en-US/{site}{posting.get('externalPath')}",
                "description": _plain_description((info or {}).get("jobDescription")),
                "date_posted": date_posted,
                "source": "workday",
                "raw_data": {
                    "jobReqId": (info or {}).get("jobReqId"),
                    "postedOn": (info or {}).get("postedOn") or posting.get("postedOn"),
                    "remoteType": (info or {}).get("remoteType"),
                    "timeType": (info or {}).get("timeType"),
                    "bulletFields": posting.get("bulletFields"),
                },
            },
            extras={"date_posted_source": date_source},
        )


async def _detail_batch(
    items: list, fetch_one, concurrency: int, pause: float
) -> list:
    """Fetch per-posting details in small batches (Workday 429 pattern)."""
    results: list = []
    for i in range(0, len(items), concurrency):
        if i:
            await asyncio.sleep(pause)
        batch = items[i : i + concurrency]
        results.extend(await asyncio.gather(*(fetch_one(item) for item in batch)))
    return results


def _month_day_year_to_iso(value: Any) -> Optional[str]:
    """Amazon posted_date is 'December  4, 2026'; return UTC ISO or None."""
    text = " ".join(str(value or "").split())
    if not text:
        return None
    for fmt in ("%B %d, %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc).isoformat()
        except ValueError:
            continue
    return None


def _location_with_country(parts: list) -> str:
    """Join city/region/country, upper-casing a two-letter country code."""
    out = []
    for part in parts:
        text = str(part or "").strip()
        if not text:
            continue
        if len(text) == 2:
            text = text.upper()
        out.append(text)
    return ", ".join(out)


def _smartrecruiters_location(job: dict[str, Any]) -> str:
    loc = job.get("location")
    if isinstance(loc, str):
        return loc.strip()
    if not isinstance(loc, dict):
        return ""
    full = str(loc.get("fullLocation") or "").strip()
    if full:
        return full
    return _location_with_country(
        [loc.get("city"), loc.get("region"), loc.get("country")]
    )


def _smartrecruiters_description(detail: Optional[dict]) -> str:
    if not isinstance(detail, dict):
        return ""
    sections = (detail.get("jobAd") or {}).get("sections") or {}
    if not isinstance(sections, dict):
        return ""
    chunks = []
    for name in (
        "jobDescription",
        "qualifications",
        "additionalInformation",
        "companyDescription",
    ):
        section = sections.get(name)
        if isinstance(section, dict):
            chunks.append(section.get("text"))
    return _plain_description(*chunks)


class SmartRecruitersFetcher:
    """Async Fetcher for the SmartRecruiters public postings API.

    list:   GET https://api.smartrecruiters.com/v1/companies/{company}/postings
                 ?limit=100&offset=n[&country=us]
            -> {"totalFound": n, "content": [{id, name, releasedDate,
                location{fullLocation,...}, ...}]}
    detail: GET .../companies/{company}/postings/{id}
            -> {"jobAd": {"sections": {"jobDescription": {"text": html}, ...}}}

    The list payload carries no description, so detail is fetched only for postings
    that already pass the title/geo gate (MAX_DETAILS cap). listed_ids come from the
    full country-scoped list, so source_active bookkeeping stays truthful.
    """

    BASE_URL = "https://api.smartrecruiters.com/v1/companies"
    JOB_URL = "https://jobs.smartrecruiters.com"
    PAGE_SIZE = 100
    MAX_LISTINGS = 2000  # 20 list pages; a capped scan records a partial harvest
    MAX_DETAILS = 40  # detail calls per board per run
    DETAIL_CONCURRENCY = 3
    DETAIL_BATCH_PAUSE = 0.5

    def __init__(self, client: SafeSession):
        self.client = client
        self.last_harvests: Dict[str, BoardHarvest] = {}

    async def _enumerate(
        self, company: str
    ) -> tuple[list, Optional[int], Optional[int], str]:
        items: list = []
        total = None
        status = None
        outcome = OUTCOME_OK
        offset = 0
        while offset < self.MAX_LISTINGS:
            url = (
                f"{self.BASE_URL}/{company}/postings"
                f"?{urlencode({'limit': self.PAGE_SIZE, 'offset': offset, 'country': 'us'})}"
            )
            result = await self.client.fetch_json_result(url)
            if result.ok is not True:
                if status is None:
                    status = result.status_code
                outcome = OUTCOME_FAILED if not items else OUTCOME_PARTIAL
                break
            status = result.status_code
            payload = result.payload
            if not isinstance(payload, dict):
                outcome = OUTCOME_PARTIAL
                break
            if total is None:
                total = payload.get("totalFound")
            content = payload.get("content")
            if content is None or not isinstance(content, list):
                # Shape change (key missing/renamed): never an OK-empty harvest.
                outcome = OUTCOME_PARTIAL
                break
            if not content:
                break
            items.extend(item for item in content if isinstance(item, dict))
            offset += self.PAGE_SIZE
            if total is not None and len(items) >= int(total):
                break
        else:
            outcome = OUTCOME_PARTIAL
        if outcome == OUTCOME_OK and total is not None and len(items) < int(total):
            outcome = OUTCOME_PARTIAL
        return items, total, status, outcome

    async def _detail(self, company: str, posting_id: Any) -> Optional[dict]:
        url = f"{self.BASE_URL}/{company}/postings/{posting_id}"
        payload, outcome, _ = await fetch_board(self.client, url)
        if outcome != OUTCOME_OK or not isinstance(payload, dict):
            return None
        return payload

    async def fetch_jobs(
        self, board_token: str, company_name: str, applied_ids: set
    ) -> List[Dict[str, Any]]:
        """Fetch jobs from SmartRecruiters asynchronously"""
        company = str(board_token or "").strip().strip("/")
        if not company:
            logger.error(f"Invalid SmartRecruiters board_token for {company_name}")
            return []
        prefix = f"sr_{company.lower()}_"
        items, total, status, outcome = await self._enumerate(company)
        if not items and outcome != OUTCOME_OK:
            self.last_harvests[company] = _board_harvest(
                prefix, (), outcome, status, 0
            )
            logger.warning(f"No SmartRecruiters payload for {company_name}")
            return []

        gated: list = []
        for job in items:
            if job.get("id") in (None, ""):
                # Id-less rows cannot reconcile: skip the listing, keep the
                # harvest partial via _raw_listed_ids below.
                continue
            title = str(job.get("name") or "").strip()
            location = _smartrecruiters_location(job)
            job_id = f"{prefix}{job.get('id')}"
            date_posted, _ = publication_from_fields(job, "releasedDate")
            gate = {
                "title": title,
                "location": location,
                "date_posted": date_posted,
                "is_active": True,
            }
            if not _should_ingest(job_id, gate, applied_ids):
                continue
            gated.append(job)
        gated = gated[: self.MAX_DETAILS]

        details = await _detail_batch(
            gated,
            lambda job: self._detail(company, job.get("id")),
            self.DETAIL_CONCURRENCY,
            self.DETAIL_BATCH_PAUSE,
        )
        normalized_jobs = []
        for job, detail in zip(gated, details):
            listing = self._map_job(job, detail, company, company_name)
            if listing:
                normalized_jobs.append(listing)

        listed_ids, list_outcome = _raw_listed_ids(
            items, prefix, lambda job: job.get("id"), _always_live
        )
        if outcome == OUTCOME_OK:
            outcome = list_outcome
        self.last_harvests[company] = _board_harvest(
            prefix, listed_ids, outcome, status, len(normalized_jobs)
        )
        logger.info(
            f"Qualified {len(normalized_jobs)} jobs from SmartRecruiters for "
            f"{company_name} ({len(items)} listed, total={total})"
        )
        return normalized_jobs

    def _map_job(
        self,
        job: dict[str, Any],
        detail: Optional[dict],
        company: str,
        company_name: str,
    ) -> Optional[dict[str, Any]]:
        title = str(job.get("name") or "").strip()
        location = _smartrecruiters_location(job)
        job_id = f"sr_{company.lower()}_{job.get('id')}"
        date_posted, date_source = publication_from_fields(job, "releasedDate")
        return _listing_dict(
            {
                "id": job_id,
                "title": title,
                "company": company_name,
                "location": location,
                "url": f"{self.JOB_URL}/{company}/{job.get('id')}",
                "description": _smartrecruiters_description(detail),
                "date_posted": date_posted,
                "source": "smartrecruiters",
                "raw_data": {
                    "id": job.get("id"),
                    "refNumber": job.get("refNumber"),
                    "releasedDate": job.get("releasedDate"),
                    "department": job.get("department"),
                    "function": job.get("function"),
                    "industry": job.get("industry"),
                    "typeOfEmployment": job.get("typeOfEmployment"),
                    "experienceLevel": job.get("experienceLevel"),
                    "location": job.get("location"),
                },
            },
            extras={"date_posted_source": date_source},
        )


class OracleFetcher:
    """Async Fetcher for Oracle Recruiting Cloud (OracleCloud HCM CX) career sites.

    board_url format: https://{host}/hcmUI/CandidateExperience/en/sites/{site}
      e.g. https://egup.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX

    list:   GET {origin}/hcmRestApi/resources/latest/recruitingCEJobRequisitions
                 ?onlyData=true&expand=requisitionList.secondaryLocations,...&finder=findReqs;
                 siteNumber={site},limit=200,offset=n,sortBy=POSTING_DATES_DESC
            -> items[0].requisitionList [{Id, Title, PostedDate, PrimaryLocation, ...}]
            (the expand param is required; without it requisitionList is absent)
    detail: GET {origin}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails
                 ?expand=all&onlyData=true&finder=ById;Id="{id}",siteNumber={site}
            -> items[0] {ExternalDescriptionStr, ExternalQualificationsStr,
                         ExternalPostedStartDate, ...}

    Titles/locations are gated BEFORE detail calls (MAX_DETAILS cap). The full list
    enumeration feeds listed_ids even when a posting is filtered out, so
    source_active reconciliation stays truthful.
    """

    LIST_URL = "hcmRestApi/resources/latest/recruitingCEJobRequisitions"
    DETAIL_URL = "hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails"
    PAGE_SIZE = 200
    MAX_LISTINGS = 3000
    MAX_DETAILS = 40
    DETAIL_CONCURRENCY = 3
    DETAIL_BATCH_PAUSE = 0.5

    def __init__(self, client: SafeSession):
        self.client = client
        self.last_harvests: Dict[str, BoardHarvest] = {}

    @staticmethod
    def _parse_board_url(
        board_url: str,
    ) -> Optional[tuple[str, str, str, str]]:
        """(.../sites/CX) -> (origin, host, tenant, site)."""
        try:
            parsed = urlparse(str(board_url or "").strip().rstrip("/"))
            path = parsed.path
            if not parsed.netloc or "/sites/" not in path:
                return None
            site = path.split("/sites/", 1)[1].split("/")[0]
            tenant = parsed.netloc.split(".")[0]
            if not site or not tenant:
                return None
            return f"{parsed.scheme or 'https'}://{parsed.netloc}", parsed.netloc, tenant, site
        except Exception:
            return None

    async def _list_page(
        self, origin: str, site: str, offset: int
    ) -> tuple[Optional[list], Optional[int], Optional[int]]:
        finder = (
            f"findReqs;siteNumber={site},limit={self.PAGE_SIZE},"
            f"offset={offset},sortBy=POSTING_DATES_DESC"
        )
        url = (
            f"{origin}/{self.LIST_URL}?onlyData=true"
            "&expand=requisitionList.secondaryLocations,flexFieldsFacet.values"
            f"&finder={finder}"
        )
        result = await self.client.fetch_json_result(url)
        if result.ok is not True:
            return None, None, result.status_code
        payload = result.payload if isinstance(result.payload, dict) else {}
        items = payload.get("items")
        if not isinstance(items, list) or not items or not isinstance(items[0], dict):
            # Shape change (wrapper missing): never an OK-empty harvest.
            return None, None, result.status_code
        first = items[0]
        requisition_list = first.get("requisitionList")
        if requisition_list is None or not isinstance(requisition_list, list):
            return None, None, result.status_code
        return (
            requisition_list,
            first.get("TotalJobsCount"),
            result.status_code,
        )

    async def _detail(
        self, origin: str, site: str, requisition_id: Any
    ) -> Optional[dict]:
        finder = f'ById;Id="{requisition_id}",siteNumber={site}'
        url = f"{origin}/{self.DETAIL_URL}?expand=all&onlyData=true&finder={finder}"
        payload, outcome, _ = await fetch_board(self.client, url)
        if outcome != OUTCOME_OK or not isinstance(payload, dict):
            return None
        items = payload.get("items") or []
        if items and isinstance(items[0], dict):
            return items[0]
        return None

    async def fetch_jobs(
        self, board_url: str, company_name: str, applied_ids: set
    ) -> List[Dict[str, Any]]:
        """Fetch jobs from an Oracle Recruiting career site asynchronously"""
        parsed = self._parse_board_url(board_url)
        if not parsed:
            logger.error(f"Invalid Oracle board_url for {company_name}: {board_url}")
            return []
        origin, _host, tenant, site = parsed
        prefix = f"ora_{tenant}_"

        all_postings: list = []
        total = None
        status = None
        outcome = OUTCOME_OK
        offset = 0
        while offset < self.MAX_LISTINGS:
            postings, page_total, page_status = await self._list_page(
                origin, site, offset
            )
            if postings is None:
                if status is None:
                    status = page_status
                outcome = OUTCOME_FAILED if not all_postings else OUTCOME_PARTIAL
                break
            if status is None:
                status = page_status
            if total is None:
                total = page_total
            if not postings:
                break
            all_postings.extend(p for p in postings if isinstance(p, dict))
            offset += self.PAGE_SIZE
            if total is not None and len(all_postings) >= int(total):
                break
        else:
            outcome = OUTCOME_PARTIAL
        if not all_postings and outcome != OUTCOME_OK:
            self.last_harvests[tenant] = _board_harvest(
                prefix, (), outcome, status, 0
            )
            logger.warning(f"No Oracle payload for {company_name}")
            return []
        if (
            outcome == OUTCOME_OK
            and total is not None
            and len(all_postings) < int(total)
        ):
            # Early empty page below the advertised total: cap, don't close.
            outcome = OUTCOME_PARTIAL

        gated: list = []
        for posting in all_postings:
            requisition_id = str(posting.get("Id") or "").strip()
            if not requisition_id:
                continue
            title = str(posting.get("Title") or "").strip()
            location = str(posting.get("PrimaryLocation") or "").strip()
            date_posted, _ = publication_from_fields(posting, "PostedDate")
            gate = {
                "title": title,
                "location": location,
                "date_posted": date_posted,
                "is_active": True,
            }
            if not _should_ingest(f"ora_{tenant}_{requisition_id}", gate, applied_ids):
                continue
            gated.append(posting)
        gated = gated[: self.MAX_DETAILS]

        details = await _detail_batch(
            gated,
            lambda posting: self._detail(origin, site, posting.get("Id")),
            self.DETAIL_CONCURRENCY,
            self.DETAIL_BATCH_PAUSE,
        )
        normalized_jobs = []
        for posting, info in zip(gated, details):
            listing = self._map_job(posting, info, tenant, site, origin, company_name)
            if listing:
                normalized_jobs.append(listing)

        listed_ids, list_outcome = _raw_listed_ids(
            all_postings, prefix, lambda p: str(p.get("Id") or "") or None, _always_live
        )
        if outcome == OUTCOME_OK:
            outcome = list_outcome
        self.last_harvests[tenant] = _board_harvest(
            prefix, listed_ids, outcome, status, len(normalized_jobs)
        )
        logger.info(
            f"Qualified {len(normalized_jobs)} jobs from Oracle for {company_name} "
            f"({len(all_postings)} listed, {len(gated)} gated, total={total})"
        )
        return normalized_jobs

    def _map_job(
        self,
        posting: dict[str, Any],
        info: Optional[dict],
        tenant: str,
        site: str,
        origin: str,
        company_name: str,
    ) -> Optional[dict[str, Any]]:
        requisition_id = str(posting.get("Id") or "").strip()
        if not requisition_id:
            return None
        job_id = f"ora_{tenant}_{requisition_id}"
        title = str((info or {}).get("Title") or posting.get("Title") or "").strip()
        location = str(
            (info or {}).get("PrimaryLocation") or posting.get("PrimaryLocation") or ""
        ).strip()
        date_posted, date_source = publication_from_fields(
            info or {}, "ExternalPostedStartDate"
        )
        if not date_posted:
            date_posted, date_source = publication_from_fields(posting, "PostedDate")
        description = _plain_description(
            (info or {}).get("ExternalDescriptionStr"),
            (info or {}).get("ExternalQualificationsStr"),
            (info or {}).get("ExternalResponsibilitiesStr"),
        )
        if not description:
            description = _plain_description(posting.get("ShortDescriptionStr"))
        return _listing_dict(
            {
                "id": job_id,
                "title": title,
                "company": company_name,
                "location": location,
                "url": f"{origin}/hcmUI/CandidateExperience/en/sites/{site}/job/{requisition_id}",
                "description": description,
                "date_posted": date_posted,
                "source": "oracle",
                "raw_data": {
                    "Id": requisition_id,
                    "Category": (info or {}).get("Category") or posting.get("Category"),
                    "JobFunction": (info or {}).get("JobFunction"),
                    "WorkplaceType": (info or {}).get("WorkplaceType"),
                    "PrimaryLocationCountry": posting.get("PrimaryLocationCountry"),
                    "PostedDate": posting.get("PostedDate"),
                    "HotJobFlag": posting.get("HotJobFlag"),
                },
            },
            extras={"date_posted_source": date_source},
        )


def _amazon_raw_id(job: dict[str, Any]) -> Any:
    value = job.get("id_icims") or job.get("id")
    return str(value).strip() if value not in (None, "") else None


class AmazonFetcher:
    """Async Fetcher for the (unofficial but stable) amazon.jobs search JSON.

    GET https://www.amazon.jobs/en/search.json
        ?base_query={q}&country=USA&offset=n&result_limit=100
        -> {"hits": n, "jobs": [{id, id_icims, title, job_path, location,
            posted_date ("December  4, 2026"), description, basic_qualifications,
            preferred_qualifications, ...}]}

    The payload already carries the full JD, so no detail calls are needed. The
    board is far too large to enumerate whole (~10k US postings), so a fixed set of
    role queries is scanned and the harvest is recorded as PARTIAL: absence from a
    query slice must never close a row.
    """

    SEARCH_URL = "https://www.amazon.jobs/en/search.json"
    JOB_URL = "https://www.amazon.jobs"
    PAGE_SIZE = 100
    PAGES_PER_QUERY = 2
    SEARCH_PAUSE = 0.4
    PREFIX = "amz_"
    QUERIES = (
        "controls engineer",
        "electrical engineer",
        "facilities engineer",
        "critical environment",
        "commissioning",
        "power systems",
        "data center",
    )

    def __init__(self, client: SafeSession):
        self.client = client
        self.last_harvests: Dict[str, BoardHarvest] = {}

    async def _search(self, query: str, offset: int) -> tuple[Optional[list], Optional[int]]:
        url = f"{self.SEARCH_URL}?{urlencode({'base_query': query, 'country': 'USA', 'offset': offset, 'result_limit': self.PAGE_SIZE})}"
        result = await self.client.fetch_json_result(url)
        if result.ok is not True:
            return None, result.status_code
        payload = result.payload if isinstance(result.payload, dict) else {}
        jobs = payload.get("jobs")
        if not isinstance(jobs, list):
            return None, result.status_code
        return jobs, result.status_code

    async def fetch_jobs(
        self, board_token: str, company_name: str, applied_ids: set
    ) -> List[Dict[str, Any]]:
        """Fetch jobs from amazon.jobs asynchronously"""
        board = str(board_token or "amazon").strip() or "amazon"
        by_id: Dict[str, dict] = {}
        status = None
        failed = 0
        attempted = 0
        for query in self.QUERIES:
            for page in range(self.PAGES_PER_QUERY):
                if attempted:
                    await asyncio.sleep(self.SEARCH_PAUSE)
                attempted += 1
                jobs, page_status = await self._search(query, page * self.PAGE_SIZE)
                if jobs is None:
                    if status is None:
                        status = page_status
                    failed += 1
                    break
                status = page_status
                for job in jobs:
                    if not isinstance(job, dict):
                        continue
                    raw_id = _amazon_raw_id(job)
                    if raw_id and raw_id not in by_id:
                        by_id[raw_id] = job
                if len(jobs) < self.PAGE_SIZE:
                    break

        if not by_id:
            outcome = OUTCOME_FAILED if failed else OUTCOME_PARTIAL
            self.last_harvests[board] = _board_harvest(
                self.PREFIX, (), outcome, status, 0
            )
            logger.warning(f"No Amazon payload for {company_name} ({failed} failed pages)")
            return []

        normalized_jobs = []
        for job in by_id.values():
            listing = self._map_job(job, company_name, applied_ids)
            if listing:
                normalized_jobs.append(listing)

        listed_ids = tuple(f"{self.PREFIX}{raw_id}" for raw_id in by_id)
        self.last_harvests[board] = _board_harvest(
            self.PREFIX, listed_ids, OUTCOME_PARTIAL, status, len(normalized_jobs)
        )
        logger.info(
            f"Qualified {len(normalized_jobs)} jobs from Amazon for {company_name} "
            f"({len(listed_ids)} listed across {len(self.QUERIES)} queries)"
        )
        return normalized_jobs

    def _map_job(
        self, job: dict[str, Any], company_name: str, applied_ids: set
    ) -> Optional[dict[str, Any]]:
        raw_id = _amazon_raw_id(job)
        if not raw_id:
            return None
        job_id = f"{self.PREFIX}{raw_id}"
        title = str(job.get("title") or "").strip()
        location = str(
            job.get("location") or job.get("normalized_location") or ""
        ).strip()
        date_posted, date_source = publication_from_fields(job, "posted_date")
        if not date_posted:
            iso = _month_day_year_to_iso(job.get("posted_date"))
            if iso:
                date_posted, date_source = iso, "posted_date"
        gate = {
            "title": title,
            "location": location,
            "date_posted": date_posted,
            "is_active": True,
        }
        if not _should_ingest(job_id, gate, applied_ids):
            return None
        job_path = str(job.get("job_path") or "").strip()
        url = f"{self.JOB_URL}{job_path}" if job_path else f"{self.JOB_URL}/en/jobs/{raw_id}"
        return _listing_dict(
            {
                "id": job_id,
                "title": title,
                "company": company_name,
                "location": location,
                "url": url,
                "description": _plain_description(
                    job.get("description"),
                    job.get("basic_qualifications"),
                    job.get("preferred_qualifications"),
                ),
                "date_posted": date_posted,
                "source": "amazon",
                "raw_data": {
                    "id": job.get("id"),
                    "id_icims": job.get("id_icims"),
                    "job_category": job.get("job_category"),
                    "job_family": job.get("job_family"),
                    "business_category": job.get("business_category"),
                    "posted_date": job.get("posted_date"),
                    "normalized_location": job.get("normalized_location"),
                },
            },
            extras={"date_posted_source": date_source},
        )


class MicrosoftFetcher:
    """Async Fetcher for Microsoft careers (Eightfold PCSX search API).

    The pre-2026 gcsservices.careers.microsoft.com endpoint is dead (its TLS cert
    no longer matches the host); careers now runs on Eightfold.

    search: GET https://apply.careers.microsoft.com/api/pcsx/search
                ?domain=microsoft.com&query=&location=United States&start=n&num=10
                &sort_by=timestamp
            -> {"data": {"count": n, "positions": [{id, name, locations,
                postedTs (epoch s), positionUrl, ...}]}}
            (page size is fixed at 10 regardless of num)
    detail: GET https://apply.careers.microsoft.com/api/pcsx/position_details
                ?position_id={id}&domain=microsoft.com&hl=en
            -> {"data": {jobDescription, postedTs, publicUrl, ...}}

    Only the newest MAX_LISTINGS US postings are scanned, so the harvest is recorded
    as PARTIAL when the board holds more: absence from the recent slice must never
    close a row.
    """

    SEARCH_URL = "https://apply.careers.microsoft.com/api/pcsx/search"
    DETAIL_URL = "https://apply.careers.microsoft.com/api/pcsx/position_details"
    JOB_URL = "https://apply.careers.microsoft.com/careers/job"
    DOMAIN = "microsoft.com"
    LOCATION = "United States"
    PAGE_SIZE = 10
    MAX_LISTINGS = 300
    SEARCH_PAUSE = 0.5
    MAX_DETAILS = 40
    DETAIL_CONCURRENCY = 3
    DETAIL_BATCH_PAUSE = 0.5
    PREFIX = "msft_"

    def __init__(self, client: SafeSession):
        self.client = client
        self.last_harvests: Dict[str, BoardHarvest] = {}

    async def _search(self, start: int) -> tuple[Optional[list], Optional[int], Optional[int]]:
        url = f"{self.SEARCH_URL}?{urlencode({'domain': self.DOMAIN, 'query': '', 'location': self.LOCATION, 'start': start, 'num': self.PAGE_SIZE, 'sort_by': 'timestamp'})}"
        result = await self.client.fetch_json_result(url)
        if result.ok is not True:
            return None, None, result.status_code
        payload = result.payload if isinstance(result.payload, dict) else {}
        data = payload.get("data") or {}
        positions = data.get("positions")
        if not isinstance(positions, list):
            return None, None, result.status_code
        return positions, data.get("count"), result.status_code

    async def _detail(self, position_id: Any) -> Optional[dict]:
        url = f"{self.DETAIL_URL}?{urlencode({'position_id': position_id, 'domain': self.DOMAIN, 'hl': 'en'})}"
        payload, outcome, _ = await fetch_board(self.client, url)
        if outcome != OUTCOME_OK or not isinstance(payload, dict):
            return None
        data = payload.get("data")
        return data if isinstance(data, dict) else None

    async def fetch_jobs(
        self, board_url: str, company_name: str, applied_ids: set
    ) -> List[Dict[str, Any]]:
        """Fetch jobs from Microsoft careers asynchronously"""
        board = urlparse(str(board_url or "").strip()).netloc or self.DOMAIN
        positions: list = []
        total = None
        status = None
        outcome = OUTCOME_OK
        start = 0
        while start < self.MAX_LISTINGS:
            page, page_total, page_status = await self._search(start)
            if page is None:
                if status is None:
                    status = page_status
                outcome = OUTCOME_FAILED if not positions else OUTCOME_PARTIAL
                break
            if status is None:
                status = page_status
            if total is None:
                total = page_total
            if not page:
                break
            positions.extend(p for p in page if isinstance(p, dict))
            start += self.PAGE_SIZE
            if total is not None and len(positions) >= int(total):
                break
            await asyncio.sleep(self.SEARCH_PAUSE)
        else:
            outcome = OUTCOME_PARTIAL
        if not positions and outcome != OUTCOME_OK:
            self.last_harvests[board] = _board_harvest(
                self.PREFIX, (), outcome, status, 0
            )
            logger.warning(f"No Microsoft payload for {company_name}")
            return []
        if outcome == OUTCOME_OK and total is not None and len(positions) < int(total):
            outcome = OUTCOME_PARTIAL

        gated: list = []
        for position in positions:
            if position.get("id") in (None, ""):
                # Id-less rows cannot reconcile: skip the listing, keep the
                # harvest partial via _raw_listed_ids below.
                continue
            position["_job_id"] = f"{self.PREFIX}{position.get('id')}"
            title = str(position.get("name") or "").strip()
            location = "; ".join(
                str(loc).strip() for loc in (position.get("locations") or []) if str(loc).strip()
            )
            date_posted, _ = publication_from_fields(position, "postedTs")
            gate = {
                "title": title,
                "location": location,
                "date_posted": date_posted,
                "is_active": True,
            }
            if not _should_ingest(position["_job_id"], gate, applied_ids):
                continue
            gated.append(position)
        gated = gated[: self.MAX_DETAILS]

        details = await _detail_batch(
            gated,
            lambda position: self._detail(position.get("id")),
            self.DETAIL_CONCURRENCY,
            self.DETAIL_BATCH_PAUSE,
        )
        normalized_jobs = []
        for position, info in zip(gated, details):
            listing = self._map_job(position, info, company_name)
            if listing:
                normalized_jobs.append(listing)

        listed_ids, list_outcome = _raw_listed_ids(
            positions, self.PREFIX, lambda p: p.get("id"), _always_live
        )
        if outcome == OUTCOME_OK:
            outcome = list_outcome
        self.last_harvests[board] = _board_harvest(
            self.PREFIX, listed_ids, outcome, status, len(normalized_jobs)
        )
        logger.info(
            f"Qualified {len(normalized_jobs)} jobs from Microsoft for {company_name} "
            f"({len(positions)} listed, {len(gated)} gated, total={total})"
        )
        return normalized_jobs

    def _map_job(
        self, position: dict[str, Any], info: Optional[dict], company_name: str
    ) -> Optional[dict[str, Any]]:
        job_id = position.get("_job_id")
        if not job_id:
            return None
        title = str((info or {}).get("name") or position.get("name") or "").strip()
        locations = (info or {}).get("locations") or position.get("locations") or []
        location = "; ".join(str(loc).strip() for loc in locations if str(loc).strip())
        date_posted, date_source = publication_from_fields(
            info or {}, "postedTs"
        )
        if not date_posted:
            date_posted, date_source = publication_from_fields(position, "postedTs")
        url = str(
            (info or {}).get("publicUrl")
            or position.get("publicUrl")
            or f"{self.JOB_URL}/{position.get('id')}"
        ).strip()
        return _listing_dict(
            {
                "id": job_id,
                "title": title,
                "company": company_name,
                "location": location,
                "url": url,
                "description": _plain_description((info or {}).get("jobDescription")),
                "date_posted": date_posted,
                "source": "microsoft",
                "raw_data": {
                    "id": position.get("id"),
                    "displayJobId": position.get("displayJobId"),
                    "department": position.get("department"),
                    "workLocationOption": position.get("workLocationOption"),
                    "standardizedLocations": position.get("standardizedLocations"),
                },
            },
            extras={"date_posted_source": date_source},
        )


def _portal_tenant(host: str) -> str:
    """Tenant label from a portal host: skip generic portal subdomains.

    careers.abb -> abb; jobs.danaher.com -> danaher;
    eaton.eightfold.ai -> eaton; apply.careers.microsoft.com -> microsoft.
    """
    parts = [p for p in str(host or "").split(".") if p]
    generic = {"careers", "career", "jobs", "job", "apply"}
    for part in parts:
        if part.lower() not in generic:
            return part
    return parts[0] if parts else ""


def _extract_ddo_job(text: str) -> Optional[dict]:
    """Parse the phApp.ddo job blob from a Phenom detail page.

    The blob is one large JSON object (jobDetail + sibling DDOs); a regex to
    the first '};' truncates it whenever a nested string contains that
    sequence, so match braces with string/escape awareness instead.
    """
    anchor = text.find("phApp.ddo")
    if anchor < 0:
        return None
    start = text.find("{", anchor)
    if start < 0:
        return None
    depth = 0
    in_str = False
    esc = False
    for pos in range(start, len(text)):
        char = text[pos]
        if in_str:
            if esc:
                esc = False
            elif char == "\\":
                esc = True
            elif char == '"':
                in_str = False
            continue
        if char == '"':
            in_str = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                try:
                    ddo = json.loads(text[start : pos + 1])
                except (json.JSONDecodeError, ValueError):
                    return None
                detail = (ddo.get("jobDetail") or {}).get("data") or {}
                job = detail.get("job")
                return job if isinstance(job, dict) else None
    return None


def _phenom_location(job: dict[str, Any]) -> str:
    multi = job.get("multi_location")
    if isinstance(multi, list):
        parts = []
        for item in multi:
            if isinstance(item, dict):
                # Detail embeds carry location objects, not strings.
                text = str(
                    item.get("cityStateCountry")
                    or item.get("cityState")
                    or ", ".join(
                        p
                        for p in (
                            item.get("city"),
                            item.get("state"),
                            item.get("country"),
                        )
                        if str(p or "").strip()
                    )
                ).strip()
            else:
                text = str(item or "").strip()
            if text:
                parts.append(text)
        if parts:
            return "; ".join(parts)
    return _location_with_country(
        [job.get("city"), job.get("state"), job.get("country")]
    )


class PhenomFetcher:
    """Async Fetcher for Phenom People career portals (ABB, Danaher, Trane).

    board_url format: https://{portal}/{country}/{lang}/search-results
      e.g. https://careers.abb/us/en/search-results (lang en_us, country us)
           https://jobs.danaher.com/global/en/search-results (en_global, global)

    list:   POST {origin}/widgets
              {"lang": lang, "deviceType": "desktop", "country": country,
               "pageName": "search-results", "ddoKey": "refineSearch",
               "sortBy": "", "subsearch": "", "from": n, "jobs": true,
               "counts": true, "all_fields": [...], "keywords": "",
               "size": 50}
            -> {"refineSearch": {"data": {"jobs": [{jobSeqNo, title, city,
                state, country, postedDate (ISO), descriptionTeaser, ...}],
                "aggregations": [{field: "country", value: {...}}]}}}
            (no totalHits field; the search page embeds the total in
            eagerLoadRefineSearch. The widgets query is portal-scoped, not
            country-filtered — non-US rows are dropped by the title/geo gate)
    detail: GET {origin}{locale_path}/job/{jobSeqNo} (HTML)
            -> embedded phApp.ddo = {"jobDetail": {"data": {"job":
               {"description": html, ...}}}} (full JD; falls back to the
               list teaser when the embed is absent)

    Titles/locations are hard-gate filtered BEFORE detail calls
    (MAX_DETAILS cap, concurrency 3 + 0.5s pause). The full list enumeration
    feeds listed_ids even when a posting is filtered out, so source_active
    reconciliation stays truthful. Ids: phn_{tenant}_{jobSeqNo}.
    """

    PAGE_SIZE = 50
    # The widgets query is portal-scoped, not country-filtered (ABB 2086 /
    # Danaher 1510 / Trane 1303 global rows); enumerate it whole. Non-US rows
    # are dropped by the title/geo gate, but the full enumeration still feeds
    # listed_ids so liveness stays truthful. A scan past the cap is partial.
    MAX_LISTINGS = 2500
    MAX_DETAILS = 40  # detail calls per board per run
    DETAIL_CONCURRENCY = 3
    DETAIL_BATCH_PAUSE = 0.5

    def __init__(self, client: SafeSession):
        self.client = client
        self.last_harvests: Dict[str, BoardHarvest] = {}

    @staticmethod
    def _parse_board_url(
        board_url: str,
    ) -> Optional[tuple[str, str, str, str, str, str]]:
        """('https://careers.abb/us/en/search-results') -> (origin, host, tenant, lang, country, locale_path)."""
        try:
            parsed = urlparse(str(board_url or "").strip().rstrip("/"))
            if not parsed.netloc:
                return None
            tenant = _portal_tenant(parsed.netloc)
            if not tenant:
                return None
            origin = f"{parsed.scheme or 'https'}://{parsed.netloc}"
            segs = [s for s in parsed.path.split("/") if s]
            if len(segs) >= 2:
                country, lang_seg = segs[0], segs[1]
                return (
                    origin,
                    parsed.netloc,
                    tenant,
                    f"{lang_seg}_{country}",
                    country,
                    f"/{country}/{lang_seg}",
                )
            return origin, parsed.netloc, tenant, "en_us", "us", ""
        except Exception:
            return None

    async def _list_page(
        self, origin: str, lang: str, country: str, offset: int
    ) -> tuple[Optional[list], Optional[int]]:
        url = f"{origin}/widgets"
        body = {
            "lang": lang,
            "deviceType": "desktop",
            "country": country,
            "pageName": "search-results",
            "ddoKey": "refineSearch",
            "sortBy": "",
            "subsearch": "",
            "from": offset,
            "jobs": True,
            "counts": True,
            "all_fields": ["category", "country", "state", "city"],
            "keywords": "",
            "size": self.PAGE_SIZE,
        }
        result = await self.client.post_json_result(url, body)
        if result.ok is not True:
            return None, result.status_code
        payload = result.payload if isinstance(result.payload, dict) else {}
        refine = payload.get("refineSearch")
        data = refine.get("data") if isinstance(refine, dict) else None
        jobs = (data or {}).get("jobs")
        if not isinstance(jobs, list):
            # Shape change (wrapper missing/renamed): never an OK-empty harvest.
            return None, result.status_code
        return jobs, result.status_code

    async def _detail(
        self, origin: str, locale_path: str, job_seq_no: Any
    ) -> Optional[dict]:
        url = f"{origin}{locale_path}/job/{job_seq_no}"
        try:
            text = await self.client.fetch_text(url)
        except Exception:
            return None
        if not text:
            return None
        return _extract_ddo_job(text)

    async def fetch_jobs(
        self, board_url: str, company_name: str, applied_ids: set
    ) -> List[Dict[str, Any]]:
        """Fetch jobs from a Phenom People career portal asynchronously"""
        parsed = self._parse_board_url(board_url)
        if not parsed:
            logger.error(f"Invalid Phenom board_url for {company_name}: {board_url}")
            return []
        origin, host, tenant, lang, country, locale_path = parsed
        prefix = f"phn_{tenant}_"

        all_postings: list = []
        status = None
        outcome = OUTCOME_OK
        offset = 0
        while offset < self.MAX_LISTINGS:
            jobs, page_status = await self._list_page(origin, lang, country, offset)
            if jobs is None:
                if status is None:
                    status = page_status
                outcome = OUTCOME_FAILED if not all_postings else OUTCOME_PARTIAL
                break
            if status is None:
                status = page_status
            if not jobs:
                break
            all_postings.extend(j for j in jobs if isinstance(j, dict))
            if len(jobs) < self.PAGE_SIZE:
                # Short page: enumeration is complete.
                break
            offset += self.PAGE_SIZE
        else:
            outcome = OUTCOME_PARTIAL
        if not all_postings and outcome != OUTCOME_OK:
            self.last_harvests[host] = _board_harvest(
                prefix, (), outcome, status, 0
            )
            logger.warning(f"No Phenom payload for {company_name}")
            return []

        gated: list = []
        for job in all_postings:
            if job.get("jobSeqNo") in (None, ""):
                # Id-less rows cannot reconcile: skip the listing, keep the
                # harvest partial via _raw_listed_ids below.
                continue
            title = str(job.get("title") or "").strip()
            location = _phenom_location(job)
            job_id = f"{prefix}{job.get('jobSeqNo')}"
            date_posted, _ = publication_from_fields(job, "postedDate")
            gate = {
                "title": title,
                "location": location,
                "date_posted": date_posted,
                "is_active": True,
            }
            if not _should_ingest(job_id, gate, applied_ids):
                continue
            gated.append(job)
        gated = gated[: self.MAX_DETAILS]

        details = await _detail_batch(
            gated,
            lambda job: self._detail(origin, locale_path, job.get("jobSeqNo")),
            self.DETAIL_CONCURRENCY,
            self.DETAIL_BATCH_PAUSE,
        )
        normalized_jobs = []
        for job, info in zip(gated, details):
            listing = self._map_job(job, info, tenant, origin, locale_path, company_name)
            if listing:
                normalized_jobs.append(listing)

        listed_ids, list_outcome = _raw_listed_ids(
            all_postings,
            prefix,
            lambda p: str(p.get("jobSeqNo") or "") or None,
            _always_live,
        )
        if outcome == OUTCOME_OK:
            outcome = list_outcome
        self.last_harvests[host] = _board_harvest(
            prefix, listed_ids, outcome, status, len(normalized_jobs)
        )
        logger.info(
            f"Qualified {len(normalized_jobs)} jobs from Phenom for {company_name} "
            f"({len(all_postings)} listed, {len(gated)} gated)"
        )
        return normalized_jobs

    def _map_job(
        self,
        job: dict[str, Any],
        info: Optional[dict],
        tenant: str,
        origin: str,
        locale_path: str,
        company_name: str,
    ) -> Optional[dict[str, Any]]:
        seq_no = str(job.get("jobSeqNo") or "").strip()
        if not seq_no:
            return None
        job_id = f"phn_{tenant}_{seq_no}"
        title = str((info or {}).get("title") or job.get("title") or "").strip()
        location = _phenom_location(job)
        if isinstance(info, dict):
            detail_location = _phenom_location(info)
            if detail_location:
                location = detail_location
        date_posted, _ = publication_from_fields(job, "postedDate")
        if not date_posted and isinstance(info, dict):
            date_posted, _ = publication_from_fields(info, "postedDate")
        # TRUTHFUL_DATE_SOURCES now includes 'postedDate' (2026-12-05 handoff
        # completed): the real publication instant keeps its own name.
        date_source = "postedDate" if date_posted else None
        description = _plain_description(
            (info or {}).get("description"), job.get("descriptionTeaser")
        )
        return _listing_dict(
            {
                "id": job_id,
                "title": title,
                "company": company_name,
                "location": location,
                "url": f"{origin}{locale_path}/job/{seq_no}",
                "description": description,
                "date_posted": date_posted,
                "source": "phenom",
                "raw_data": {
                    "jobSeqNo": seq_no,
                    "jobId": job.get("jobId"),
                    "reqId": job.get("reqId"),
                    "category": job.get("category"),
                    "postedDate": job.get("postedDate"),
                    "dateCreated": job.get("dateCreated"),
                    "multi_location": job.get("multi_location"),
                },
            },
            extras={"date_posted_source": date_source},
        )


class EightfoldFetcher:
    """Async Fetcher for Eightfold PCSX career portals (Eaton; same platform
    family as Microsoft careers, which keeps its own MicrosoftFetcher).

    board_url format: https://{tenant}.eightfold.ai/careers (or apply.{tenant}.com)
      e.g. https://eaton.eightfold.ai/careers (domain eaton.com)

    search: GET {origin}/api/pcsx/search
                ?domain={domain}&query=&location=United States&start=n&num=10
                &sort_by=timestamp
            -> {"data": {"count": n, "positions": [{id, name, locations,
                postedTs (epoch s), positionUrl, ...}]}}
            (page size is fixed at 10 regardless of num)
    detail: GET {origin}/api/pcsx/position_details
                ?position_id={id}&domain={domain}&hl=en
            -> {"data": {jobDescription, postedTs, publicUrl, ...}}

    Only the newest MAX_LISTINGS US postings are scanned, so the harvest is
    recorded as PARTIAL when the board holds more: absence from the recent
    slice must never close a row. Ids: 8f_{tenant}_{id}.
    """

    PAGE_SIZE = 10
    MAX_LISTINGS = 300
    SEARCH_PAUSE = 0.5
    MAX_DETAILS = 40
    DETAIL_CONCURRENCY = 3
    DETAIL_BATCH_PAUSE = 0.5

    def __init__(self, client: SafeSession):
        self.client = client
        self.last_harvests: Dict[str, BoardHarvest] = {}

    @staticmethod
    def _parse_board_url(
        board_url: str,
    ) -> Optional[tuple[str, str, str]]:
        """('https://eaton.eightfold.ai/careers') -> (origin, host, tenant)."""
        try:
            parsed = urlparse(str(board_url or "").strip().rstrip("/"))
            host = parsed.netloc
            if not host:
                return None
            tenant = _portal_tenant(host)
            if not tenant:
                return None
            return f"{parsed.scheme or 'https'}://{host}", host, tenant
        except Exception:
            return None

    async def _search(
        self, origin: str, domain: str, start: int
    ) -> tuple[Optional[list], Optional[int], Optional[int]]:
        url = f"{origin}/api/pcsx/search?{urlencode({'domain': domain, 'query': '', 'location': 'United States', 'start': start, 'num': self.PAGE_SIZE, 'sort_by': 'timestamp'})}"
        result = await self.client.fetch_json_result(url)
        if result.ok is not True:
            return None, None, result.status_code
        payload = result.payload if isinstance(result.payload, dict) else {}
        data = payload.get("data") or {}
        positions = data.get("positions")
        if not isinstance(positions, list):
            return None, None, result.status_code
        return positions, data.get("count"), result.status_code

    async def _detail(
        self, origin: str, domain: str, position_id: Any
    ) -> Optional[dict]:
        url = f"{origin}/api/pcsx/position_details?{urlencode({'position_id': position_id, 'domain': domain, 'hl': 'en'})}"
        payload, outcome, _ = await fetch_board(self.client, url)
        if outcome != OUTCOME_OK or not isinstance(payload, dict):
            return None
        data = payload.get("data")
        return data if isinstance(data, dict) else None

    async def fetch_jobs(
        self,
        board_url: str,
        company_name: str,
        applied_ids: set,
        domain: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Fetch jobs from an Eightfold PCSX career portal asynchronously"""
        parsed = self._parse_board_url(board_url)
        if not parsed:
            logger.error(f"Invalid Eightfold board_url for {company_name}: {board_url}")
            return []
        origin, host, tenant = parsed
        # The PCSX API is keyed by the employer's mail domain; default to
        # {tenant}.com (verified for Eaton) unless the company row overrides.
        api_domain = (domain or f"{tenant}.com").strip() or f"{tenant}.com"
        prefix = f"8f_{tenant}_"

        positions: list = []
        total = None
        status = None
        outcome = OUTCOME_OK
        start = 0
        while start < self.MAX_LISTINGS:
            page, page_total, page_status = await self._search(origin, api_domain, start)
            if page is None:
                if status is None:
                    status = page_status
                outcome = OUTCOME_FAILED if not positions else OUTCOME_PARTIAL
                break
            if status is None:
                status = page_status
            if total is None:
                total = page_total
            if not page:
                break
            positions.extend(p for p in page if isinstance(p, dict))
            start += self.PAGE_SIZE
            if total is not None and len(positions) >= int(total):
                break
            await asyncio.sleep(self.SEARCH_PAUSE)
        else:
            outcome = OUTCOME_PARTIAL
        if not positions and outcome != OUTCOME_OK:
            self.last_harvests[host] = _board_harvest(
                prefix, (), outcome, status, 0
            )
            logger.warning(f"No Eightfold payload for {company_name}")
            return []
        if outcome == OUTCOME_OK and total is not None and len(positions) < int(total):
            outcome = OUTCOME_PARTIAL

        gated: list = []
        for position in positions:
            if position.get("id") in (None, ""):
                # Id-less rows cannot reconcile: skip the listing, keep the
                # harvest partial via _raw_listed_ids below.
                continue
            position["_job_id"] = f"{prefix}{position.get('id')}"
            title = str(position.get("name") or "").strip()
            location = "; ".join(
                str(loc).strip() for loc in (position.get("locations") or []) if str(loc).strip()
            )
            date_posted, _ = publication_from_fields(position, "postedTs")
            gate = {
                "title": title,
                "location": location,
                "date_posted": date_posted,
                "is_active": True,
            }
            if not _should_ingest(position["_job_id"], gate, applied_ids):
                continue
            gated.append(position)
        gated = gated[: self.MAX_DETAILS]

        details = await _detail_batch(
            gated,
            lambda position: self._detail(origin, api_domain, position.get("id")),
            self.DETAIL_CONCURRENCY,
            self.DETAIL_BATCH_PAUSE,
        )
        normalized_jobs = []
        for position, info in zip(gated, details):
            listing = self._map_job(position, info, tenant, origin, company_name)
            if listing:
                normalized_jobs.append(listing)

        listed_ids, list_outcome = _raw_listed_ids(
            positions, prefix, lambda p: p.get("id"), _always_live
        )
        if outcome == OUTCOME_OK:
            outcome = list_outcome
        self.last_harvests[host] = _board_harvest(
            prefix, listed_ids, outcome, status, len(normalized_jobs)
        )
        logger.info(
            f"Qualified {len(normalized_jobs)} jobs from Eightfold for {company_name} "
            f"({len(positions)} listed, {len(gated)} gated, total={total})"
        )
        return normalized_jobs

    def _map_job(
        self,
        position: dict[str, Any],
        info: Optional[dict],
        tenant: str,
        origin: str,
        company_name: str,
    ) -> Optional[dict[str, Any]]:
        job_id = position.get("_job_id")
        if not job_id:
            return None
        title = str((info or {}).get("name") or position.get("name") or "").strip()
        locations = (info or {}).get("locations") or position.get("locations") or []
        location = "; ".join(str(loc).strip() for loc in locations if str(loc).strip())
        date_posted, date_source = publication_from_fields(
            info or {}, "postedTs"
        )
        if not date_posted:
            date_posted, date_source = publication_from_fields(position, "postedTs")
        url = str(
            (info or {}).get("publicUrl")
            or position.get("publicUrl")
            or f"{origin}/careers/job/{position.get('id')}"
        ).strip()
        return _listing_dict(
            {
                "id": job_id,
                "title": title,
                "company": company_name,
                "location": location,
                "url": url,
                "description": _plain_description((info or {}).get("jobDescription")),
                "date_posted": date_posted,
                "source": "eightfold",
                "raw_data": {
                    "id": position.get("id"),
                    "displayJobId": position.get("displayJobId"),
                    "department": position.get("department"),
                    "workLocationOption": position.get("workLocationOption"),
                    "standardizedLocations": position.get("standardizedLocations"),
                },
            },
            extras={"date_posted_source": date_source},
        )


def load_ingest_bypass_ids(data_dir: Optional[Path] = None) -> set[str]:
    """Union tracking-protected ids with legacy applied_jobs.json ids."""
    folder = data_dir or (BASE_DIR / "data")
    return _legacy_applied_ids(folder) | _tracking_protected_ids(folder)


def _legacy_applied_ids(data_dir: Path) -> set[str]:
    path = data_dir / "applied_jobs.json"
    if not path.exists():
        return set()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        logger.exception("Malformed applied_jobs.json at %s", path)
        raise
    if not isinstance(data, list):
        raise ValueError(f"applied_jobs.json must be a list, got {type(data).__name__}")
    return {row["id"] for row in data if isinstance(row, dict) and row.get("id")}


def _tracking_protected_ids(data_dir: Path) -> set[str]:
    path = data_dir / "tracking.json"
    if not path.exists():
        return set()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        logger.exception("Malformed tracking.json at %s", path)
        raise
    if not isinstance(data, dict):
        logger.error("tracking.json must be an object, got %s", type(data).__name__)
        raise ValueError(f"tracking.json must be an object, got {type(data).__name__}")
    return {jid for jid, entry in data.items() if _tracking_row_protected(entry)}


def _tracking_row_protected(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    if entry.get("saved") is True:
        return True
    status = entry.get("status")
    if status and status != "New":
        return True
    if entry.get("cv_pdf_path") or entry.get("cv_yaml_path"):
        return True
    cv_status = entry.get("cv_status")
    return bool(cv_status and cv_status != "Generic")


class JobFetcherManager:
    """Manages all job fetchers with concurrency control"""

    def __init__(self):
        # LIMIT CONCURRENCY via Config
        # We need to peek at the config here or use a safe default
        # Since we don't have the client session yet, we can check the file directly
        # or just use the default.
        # Ideally, we should use the same source of truth.
        try:
            import yaml
            config_path = BASE_DIR / "config" / "filtering.yaml"
            with open(config_path, "r") as f:
                data = yaml.safe_load(f)
                limit = data.get("system", {}).get("concurrency_limit", 5)
        except:
            limit = 5

        self.semaphore = asyncio.Semaphore(limit)
        self.harvest_results: list = []

    async def fetch_all_jobs(self, companies_config: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Fetch jobs from all configured companies concurrently"""

        bypass_ids = load_ingest_bypass_ids()

        async with aiohttp.ClientSession() as session:
            safe_client = SafeSession(session)

            # Instantiate fetchers
            greenhouse = GreenhouseFetcher(safe_client)
            lever = LeverFetcher(safe_client)
            ashby = AshbyFetcher(safe_client)
            workday = WorkdayFetcher(safe_client)
            smartrecruiters = SmartRecruitersFetcher(safe_client)
            oracle = OracleFetcher(safe_client)
            amazon = AmazonFetcher(safe_client)
            microsoft = MicrosoftFetcher(safe_client)
            phenom = PhenomFetcher(safe_client)
            eightfold = EightfoldFetcher(safe_client)

            tasks = []
            for company in companies_config:
                tasks.append(self._bounded_fetch(
                    company,
                    greenhouse, lever, ashby, workday,
                    smartrecruiters, oracle, amazon, microsoft,
                    phenom, eightfold,
                    bypass_ids
                ))

            # Run all fetch tasks
            logger.info(f"Starting async fetch for {len(companies_config)} companies...")
            results = await asyncio.gather(*tasks, return_exceptions=True)
            self.harvest_results = _harvests_from_fetchers(
                greenhouse, lever, ashby, workday,
                smartrecruiters, oracle, amazon, microsoft,
                phenom, eightfold
            )

            # Flatten results
            all_jobs = []
            for res in results:
                if isinstance(res, list):
                    all_jobs.extend(res)
                elif isinstance(res, Exception):
                    logger.error(f"Task failed with exception: {res}")

            logger.info(f"Total jobs qualified (passed Hard Filters): {len(all_jobs)}")
            return all_jobs

    async def _bounded_fetch(self, company: Dict[str, Any], gh, lev, ash, wdy, sr, ora, amz, msft, phn, ef8, applied_ids: set) -> List[Dict[str, Any]]:
        """
        Acquires a semaphore lock before making the network request.
        """
        company_name = company.get('name')
        ats_type = company.get('ats', '').lower()

        async with self.semaphore:
            try:
                if ats_type == 'greenhouse':
                    board_token = company.get('board_token') or company.get('token')
                    if board_token:
                        results = await gh.fetch_jobs(board_token, company_name, applied_ids)
                    else:
                        results = []

                elif ats_type == 'lever':
                    board_token = company.get('board_token') or company.get('token')
                    if board_token:
                        results = await lev.fetch_jobs(board_token, company_name, applied_ids)
                    else:
                        results = []

                elif ats_type == 'ashby':
                    scraping_url = company.get('board_url', company.get('url'))
                    if scraping_url:
                        results = await ash.fetch_jobs(scraping_url, company_name, applied_ids)
                    else:
                        results = []

                elif ats_type == 'workday':
                    # board_url: https://{tenant}.wd{N}.myworkdayjobs.com/{site}
                    scraping_url = company.get('board_url', company.get('url'))
                    if scraping_url:
                        results = await wdy.fetch_jobs(scraping_url, company_name, applied_ids)
                    else:
                        results = []

                elif ats_type == 'smartrecruiters':
                    board_token = company.get('board_token') or company.get('token')
                    if board_token:
                        results = await sr.fetch_jobs(board_token, company_name, applied_ids)
                    else:
                        results = []

                elif ats_type == 'oracle':
                    # board_url: https://{host}/hcmUI/CandidateExperience/en/sites/{site}
                    scraping_url = company.get('board_url', company.get('url'))
                    if scraping_url:
                        results = await ora.fetch_jobs(scraping_url, company_name, applied_ids)
                    else:
                        results = []

                elif ats_type == 'amazon':
                    board_token = company.get('board_token') or 'amazon'
                    results = await amz.fetch_jobs(board_token, company_name, applied_ids)

                elif ats_type == 'microsoft':
                    scraping_url = company.get('board_url', company.get('url'))
                    if scraping_url:
                        results = await msft.fetch_jobs(scraping_url, company_name, applied_ids)
                    else:
                        results = []

                elif ats_type == 'phenom':
                    # board_url: https://{portal}/{country}/{lang}/search-results
                    scraping_url = company.get('board_url', company.get('url'))
                    if scraping_url:
                        results = await phn.fetch_jobs(scraping_url, company_name, applied_ids)
                    else:
                        results = []

                elif ats_type == 'eightfold':
                    # board_url: https://{tenant}.eightfold.ai/careers (or apply.{tenant}.com)
                    scraping_url = company.get('board_url', company.get('url'))
                    if scraping_url:
                        results = await ef8.fetch_jobs(
                            scraping_url, company_name, applied_ids,
                            company.get('domain'),
                        )
                    else:
                        results = []

                else:
                    logger.warning(f"Unknown ATS type '{ats_type}' for {company_name}")
                    return []

                # Enrich results with company-level UI info
                for job in results:
                    job['job_board_url'] = company.get('job_board_url')
                    job['careers_page'] = company.get('careers_page')
                    job['enrichment'] = company.get('enrichment')

                return results

            except Exception as e:
                logger.error(f"Error fetching {company_name}: {e}")
                return []

            return []
