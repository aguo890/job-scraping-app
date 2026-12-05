"""Hacker News "Ask HN: Who is hiring?" ingestion lane.

Monthly threads (author `whoishiring`) are found through the free Algolia API and
each top-level comment is turned into a pseudo-job. HN has no ATS payload, so the
first line of the comment is the header:
    Company | https://site | City, ST | REMOTE | Full Time
    Company – Role – 100% Remote
The header is split on "|" (else on en/em dashes); the first usable segment that
looks like a role becomes the title, the best location-like segment becomes the
location. Comments that yield no usable company/role/location are skipped.

Ids are `hn_<thread_id>_<comment_id>`. `date_posted` is the thread date (truthful
HN `created_at`), never scrape time. `raw_data` carries only thread/comment
provenance. Rows still pass `job_filter.passes_hard_filters` like ATS fetchers,
but they are not live ATS listings (`is_active=False`), so `max_days_old` applies.

Standalone dry run (never writes jobs_agg):
    python hn_hiring.py --dry-run
"""
from __future__ import annotations

import argparse
import logging
import re
import time
from datetime import datetime, timezone
from html import unescape
from typing import Any, Callable, Mapping, Optional

import requests

from fetchers import _listing_dict
from utils.smart_filter import job_filter

logger = logging.getLogger(__name__)

HN_ALGOLIA_URL = "https://hn.algolia.com/api/v1/search_by_date"
HN_FIREBASE_ITEM_URL = "https://hacker-news.firebaseio.com/v0/item/{item_id}.json"
HN_COMMENT_URL = "https://news.ycombinator.com/item?id={comment_id}"
HN_STORY_AUTHOR = "whoishiring"

MAX_THREADS = 2  # most recent monthly threads per run
ITEM_FETCH_PAUSE = 0.5  # seconds between Firebase item fetches (API politeness)
MAX_TITLE_CHARS = 120
REQUEST_TIMEOUT = 20
REQUEST_ATTEMPTS = 3

_HEADERS = {"User-Agent": "job-scraping-app/1.0 (HN who-is-hiring lane)"}
_MONTHLY_TITLE_RE = re.compile(
    r"^ask hn:\s*who is hiring\??.*\([A-Za-z]+\s+\d{4}\)\s*$", re.IGNORECASE
)
_TAG_RE = re.compile(r"<[^>]+>")
_BR_RE = re.compile(r"<\s*br\s*/?>", re.IGNORECASE)
_PARAGRAPH_RE = re.compile(r"<\s*/?p\s*>", re.IGNORECASE)
_ANCHOR_RE = re.compile(
    r"<a\s[^>]*href=\"([^\"]+)\"[^>]*>(.*?)</a>", re.IGNORECASE | re.DOTALL
)
_URL_RE = re.compile(r"^(?:https?://|www\.)\S+$", re.IGNORECASE)
_BARE_DOMAIN_RE = re.compile(
    r"^[\w.-]+\.(?:com|ai|io|dev|co|org|us|tech|net|so|app|xyz)(?:/\S*)?$", re.IGNORECASE
)
_DASH_SPLIT_RE = re.compile(r"\s+[\u2013\u2014]\s+")
_SPACE_RE = re.compile(r"[ \t]+")

_US_STATE_ABBREV_RE = re.compile(
    r",\s*(?:AL|AK|AZ|AR|CA|CO|CT|DE|DC|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|"
    r"MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|"
    r"WV|WI|WY)\b"
)
_US_TERMS = (
    "united states",
    "usa",
    "u.s.",
    "u.s.a.",
    "us only",
    "us-based",
    "us based",
    "us remote",
)
_US_REMOTE_RE = re.compile(r"\bremote\b[^|]*\bus\b", re.IGNORECASE)
_REMOTE_RE = re.compile(r"\b(remote|onsite|on-site|on site|hybrid)\b", re.IGNORECASE)
_HUB_TERMS = (
    "san francisco",
    "bay area",
    "new york",
    "nyc",
    "seattle",
    "austin",
    "boston",
    "chicago",
    "denver",
    "los angeles",
    "san diego",
    "atlanta",
    "miami",
    "dallas",
    "houston",
    "phoenix",
    "philadelphia",
    "pittsburgh",
    "washington",
    "mountain view",
    "sunnyvale",
    "santa clara",
    "california",
    "texas",
    "colorado",
    "massachusetts",
    "sf",
)
_SALARY_RE = re.compile(
    r"[$£€]|\b\d+\s*k\b|\bsalary\b|\bequity\b|\bcompensation\b|\bpay range\b",
    re.IGNORECASE,
)
_EMPLOYMENT_TERMS = (
    "full-time",
    "full time",
    "part-time",
    "part time",
    "contract",
    "interns welcome",
    "visa",
    "citizen",
    "clearance",
)
_ROLE_SEGMENT_RE = re.compile(
    r"\b(engineer|engineering|developer|devops|sre|scientist|researcher|designer|"
    r"analyst|architect|programmer|administrator|technician|specialist|consultant|"
    r"manager|intern|internship|fde|ml|ai|data|software|full[- ]?stack|front[- ]?end|"
    r"back[- ]?end|platform|security|quant|product|founding|cto|coo|qa|embedded|"
    r"robotics|controls|automation)\b",
    re.IGNORECASE,
)
_ROLE_FALLBACK_RE = re.compile(
    r"\b((?:(?:software|backend|back[- ]end|frontend|front[- ]end|full[- ]stack|data|ml|"
    r"machine learning|platform|security|devops|site reliability|infrastructure|"
    r"systems|cloud|mobile|embedded|controls|automation)\s+)?"
    r"(?:engineer|developer|scientist|designer|analyst|researcher|architect|programmer|"
    r"administrator|technician|specialist|sre|devops|intern)s?)\b",
    re.IGNORECASE,
)
_ACRONYMS = {
    "ai": "AI",
    "ml": "ML",
    "fde": "FDE",
    "sre": "SRE",
    "qa": "QA",
    "devops": "DevOps",
    "cto": "CTO",
    "coo": "COO",
    "ios": "iOS",
}


def _utc_iso(value: Any) -> Optional[str]:
    """UTC ISO from an HN ISO string or unix seconds; never now()."""
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value), tz=timezone.utc).isoformat()
        except (OverflowError, OSError, ValueError):
            return None
    raw = str(value).strip()
    if raw.isdigit():
        return _utc_iso(int(raw))
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat()


def _link_replacement(match: re.Match) -> str:
    href = match.group(1).strip()
    label = _TAG_RE.sub("", match.group(2)).strip()
    if not label or label == href:
        return href
    return f"{label} ({href})"


def _html_to_text(value: Any) -> str:
    """HN comment HTML to readable plain text (links keep their label/href)."""
    if not value:
        return ""
    text = str(value)
    for _ in range(3):
        unescaped = unescape(text)
        if unescaped == text:
            break
        text = unescaped
    text = _BR_RE.sub("\n", text)
    text = _PARAGRAPH_RE.sub("\n", text)
    text = _ANCHOR_RE.sub(_link_replacement, text)
    text = _TAG_RE.sub("", text).replace("\xa0", " ")
    lines = [_SPACE_RE.sub(" ", line).strip() for line in text.splitlines()]
    out: list[str] = []
    for line in lines:
        if not line and (not out or not out[-1]):
            continue
        out.append(line)
    return "\n".join(out).strip()


def _is_url(value: str) -> bool:
    text = (value or "").strip()
    return bool(_URL_RE.match(text) or _BARE_DOMAIN_RE.match(text))


def _split_segments(line: str) -> list[str]:
    if "|" in line:
        return [part.strip() for part in line.split("|") if part.strip()]
    if _DASH_SPLIT_RE.search(line):
        return [part.strip() for part in _DASH_SPLIT_RE.split(line) if part.strip()]
    return [line.strip()] if line.strip() else []


def _location_score(segment: str) -> int:
    """3 = explicit US signal, 1 = remote/onsite/hybrid only, 0 = not a location."""
    score = 0
    explicit = (
        bool(_US_STATE_ABBREV_RE.search(segment))
        or any(_token_in_text(segment, term) for term in _US_TERMS)
        or any(_token_in_text(segment, term) for term in _HUB_TERMS)
        or bool(_US_REMOTE_RE.search(segment))
    )
    if explicit:
        score = 3
    elif _REMOTE_RE.search(segment):
        score = 1
    return score


def _token_in_text(haystack: str, term: str) -> bool:
    token = (term or "").strip().lower()
    hay = (haystack or "").lower()
    if not token or not hay:
        return False
    pattern = r"(?<![a-z0-9])" + re.escape(token) + r"(?![a-z0-9])"
    return re.search(pattern, hay) is not None


def _looks_like_role(segment: str) -> bool:
    text = (segment or "").strip()
    if not text or len(text) > 120 or _is_url(text):
        return False
    if _location_score(text) > 0:
        return False
    if _SALARY_RE.search(text):
        return False
    low = text.lower()
    if any(term in low for term in _EMPLOYMENT_TERMS):
        return False
    return bool(_ROLE_SEGMENT_RE.search(text))


def _display_role(text: str) -> str:
    words = []
    for word in text.split():
        clean = word.strip(".,")
        words.append(_ACRONYMS.get(clean.lower(), clean[:1].upper() + clean[1:]))
    return " ".join(words).strip() or text


def _first_role_segment(segments: list[str]) -> Optional[str]:
    for segment in segments:
        if _looks_like_role(segment):
            return _SPACE_RE.sub(" ", segment).strip()[:MAX_TITLE_CHARS]
    return None


def _first_role_keyword(body: str) -> Optional[str]:
    match = _ROLE_FALLBACK_RE.search(body or "")
    if not match:
        return None
    return _display_role(match.group(1))[:MAX_TITLE_CHARS]


def _best_location(segments: list[str]) -> Optional[str]:
    best: Optional[str] = None
    best_score = 0
    for segment in segments:
        score = _location_score(segment)
        if score > best_score:
            best, best_score = segment, score
    return best[:100] if best else None


def _location_from_body(lines: list[str]) -> Optional[str]:
    for line in lines:
        if not _REMOTE_RE.search(line):
            continue
        text = line.strip()
        return (text[:100] if len(text) <= 100 else "Remote")
    return None


def _clean_company(value: str) -> Optional[str]:
    text = (value or "").strip().strip("*_` ")
    text = re.sub(r"^[^\w\[\(]+", "", text).strip()
    if not text or len(text) > 80 or _is_url(text) or "http" in text.lower():
        return None
    if text.lower() in {"remote", "onsite", "on-site", "hiring", "job"}:
        return None
    return text


def _parse_header(body: str) -> tuple[Optional[str], Optional[str], Optional[str]]:
    lines = [line for line in (body or "").splitlines() if line.strip()]
    if not lines:
        return None, None, None
    segments = _split_segments(lines[0])
    if not segments:
        return None, None, None
    company = _clean_company(segments[0])
    if not company:
        return None, None, None
    rest = segments[1:]
    role = _first_role_segment(rest) or _first_role_keyword(body)
    location = _best_location(rest) or _location_from_body(lines[:4])
    return company, role, location


def _build_listing(
    comment: Mapping[str, Any], thread: Mapping[str, Any]
) -> tuple[Optional[dict[str, Any]], str]:
    if not isinstance(comment, Mapping):
        return None, "skipped_not_comment"
    if comment.get("deleted") or comment.get("dead"):
        return None, "skipped_deleted"
    if comment.get("by") == HN_STORY_AUTHOR:
        # Thread-administration comments from the Who-is-hiring account are
        # never job postings (reminders, edits, moderation notes).
        return None, "skipped_moderator"
    text = comment.get("text")
    if not text:
        return None, "skipped_no_text"
    comment_id = comment.get("id")
    thread_id = thread.get("thread_id")
    if comment_id in (None, "") or thread_id in (None, ""):
        return None, "skipped_missing_id"

    body = _html_to_text(text)
    company, role, location = _parse_header(body)
    if not company:
        return None, "skipped_no_company"
    if not role:
        return None, "skipped_no_role"
    if not location:
        return None, "skipped_no_location"

    title = f"{company} — {role}"[:MAX_TITLE_CHARS]
    listing = _listing_dict(
        {
            "id": f"hn_{thread_id}_{comment_id}",
            "title": title,
            "company": company,
            "location": location,
            "url": HN_COMMENT_URL.format(comment_id=comment_id),
            "description": body,
            "date_posted": thread.get("created_at"),
            "source": "hn",
            "raw_data": {
                "thread_id": str(thread_id),
                "comment_id": str(comment_id),
                "author": comment.get("by"),
                "thread_title": thread.get("title"),
            },
        },
        extras={"date_posted_source": "created_at"},
    )
    if listing is None:
        return None, "skipped_invalid_listing"
    return listing, "parsed"


def parse_comment(
    comment: Mapping[str, Any], thread: Mapping[str, Any]
) -> Optional[dict[str, Any]]:
    """One top-level HN comment -> pseudo-job listing, or None if unusable."""
    listing, _reason = _build_listing(comment, thread)
    return listing


def _passes_hard_filters(listing: Mapping[str, Any]) -> bool:
    """Same gate as the ATS fetchers; HN rows are not live ATS listings."""
    return job_filter.passes_hard_filters(
        {
            "title": listing.get("title"),
            "location": listing.get("location"),
            "date_posted": listing.get("date_posted"),
            "is_active": False,
        }
    )


def parse_thread_comments(
    comments: list[Mapping[str, Any]], thread: Mapping[str, Any]
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Parse + hard-filter a thread's top-level comments into rows and counts."""
    rows: list[dict[str, Any]] = []
    stats = {
        "comments_found": 0,
        "rows_parsed": 0,
        "rows_filtered": 0,
        "rows_kept": 0,
    }
    for comment in comments or []:
        stats["comments_found"] += 1
        listing, reason = _build_listing(comment, thread)
        if listing is None:
            stats[reason] = stats.get(reason, 0) + 1
            continue
        stats["rows_parsed"] += 1
        if not _passes_hard_filters(listing):
            stats["rows_filtered"] += 1
            continue
        rows.append(listing)
        stats["rows_kept"] += 1
    return rows, stats


def _get_json(
    url: str,
    *,
    session: Any = None,
    timeout: int = REQUEST_TIMEOUT,
    attempts: int = REQUEST_ATTEMPTS,
    sleep: Callable[[float], None] = time.sleep,
) -> Optional[Any]:
    client = session or requests
    for attempt in range(attempts):
        try:
            response = client.get(url, timeout=timeout, headers=_HEADERS)
            response.raise_for_status()
            return response.json()
        except Exception as exc:  # network / HTTP / JSON
            if attempt >= attempts - 1:
                logger.error("HN fetch failed (%s): %s", url, exc)
                return None
            sleep(2 ** attempt)
    return None


def _is_monthly_thread(hit: Mapping[str, Any]) -> bool:
    if str(hit.get("author") or "") != HN_STORY_AUTHOR:
        return False
    return bool(_MONTHLY_TITLE_RE.match(str(hit.get("title") or "")))


def find_latest_threads(
    max_threads: int = MAX_THREADS,
    *,
    session: Any = None,
    sleep: Callable[[float], None] = time.sleep,
) -> list[dict[str, Any]]:
    """Most recent monthly `whoishiring` threads via the Algolia API."""
    params = (
        f"?query=%22Ask%20HN%3A%20Who%20is%20hiring%22&tags=story"
        f"&hitsPerPage={max(10, max_threads * 5)}"
    )
    payload = _get_json(HN_ALGOLIA_URL + params, session=session, sleep=sleep)
    hits = (payload or {}).get("hits") if isinstance(payload, dict) else None
    threads: list[dict[str, Any]] = []
    for hit in hits or []:
        if not isinstance(hit, Mapping) or not _is_monthly_thread(hit):
            continue
        threads.append(
            {
                "thread_id": str(hit.get("objectID") or hit.get("story_id") or ""),
                "title": hit.get("title"),
                "created_at": _utc_iso(hit.get("created_at")),
            }
        )
        if len(threads) >= max_threads:
            break
    return threads


def fetch_thread_comments(
    thread: Mapping[str, Any],
    *,
    session: Any = None,
    sleep: Callable[[float], None] = time.sleep,
    max_comments: Optional[int] = None,
) -> list[dict[str, Any]]:
    """Fetch the story item and its top-level comments (0.5s between items)."""
    story = _get_json(
        HN_FIREBASE_ITEM_URL.format(item_id=thread.get("thread_id")),
        session=session,
        sleep=sleep,
    )
    if not isinstance(story, Mapping):
        return []
    if not thread.get("created_at"):
        thread = dict(thread)
        thread["created_at"] = _utc_iso(story.get("time"))
    kid_ids = [kid for kid in (story.get("kids") or []) if kid not in (None, "")]
    if max_comments is not None:
        kid_ids = kid_ids[:max_comments]
    comments: list[dict[str, Any]] = []
    fetched_any = True  # the story item already counted as an item fetch
    for kid_id in kid_ids:
        if fetched_any:
            sleep(ITEM_FETCH_PAUSE)
        fetched_any = True
        item = _get_json(
            HN_FIREBASE_ITEM_URL.format(item_id=kid_id),
            session=session,
            sleep=sleep,
        )
        if not isinstance(item, Mapping) or item.get("parent") != story.get("id"):
            continue
        comments.append(dict(item))
    return comments


def collect_hn_jobs(
    max_threads: int = MAX_THREADS,
    *,
    session: Any = None,
    sleep: Callable[[float], None] = time.sleep,
    max_comments: Optional[int] = None,
) -> dict[str, Any]:
    """Fetch the latest threads, parse comments, and return rows + counts.

    Never touches jobs_agg. The caller feeds `jobs` through the normal
    processor pipeline; the merge path handles id dedupe.
    """
    threads = find_latest_threads(max_threads, session=session, sleep=sleep)
    if not threads:
        logger.warning("HN lane: no monthly 'Who is hiring?' thread found.")
        return {"jobs": [], "threads": [], "counts": {"threads_found": 0}}

    jobs: list[dict[str, Any]] = []
    per_thread: list[dict[str, Any]] = []
    totals = {
        "threads_found": len(threads),
        "comments_found": 0,
        "rows_parsed": 0,
        "rows_filtered": 0,
        "rows_kept": 0,
    }
    for index, thread in enumerate(threads):
        if index:
            # Pace story-item fetches across threads like the per-comment
            # pauses inside fetch_thread_comments.
            sleep(ITEM_FETCH_PAUSE)
        comments = fetch_thread_comments(
            thread, session=session, sleep=sleep, max_comments=max_comments
        )
        rows, stats = parse_thread_comments(comments, thread)
        jobs.extend(rows)
        for key in ("comments_found", "rows_parsed", "rows_filtered", "rows_kept"):
            totals[key] += stats.get(key, 0)
        for key, value in stats.items():
            if key.startswith("skipped_"):
                totals[key] = totals.get(key, 0) + value
        per_thread.append(
            {
                "thread_id": thread.get("thread_id"),
                "title": thread.get("title"),
                "created_at": thread.get("created_at"),
                "comments_found": stats.get("comments_found", 0),
                "rows_parsed": stats.get("rows_parsed", 0),
                "rows_kept": stats.get("rows_kept", 0),
            }
        )
    logger.info(
        "HN lane: %s threads, %s comments, %s rows parsed, %s kept",
        totals["threads_found"],
        totals["comments_found"],
        totals["rows_parsed"],
        totals["rows_kept"],
    )
    return {"jobs": jobs, "threads": per_thread, "counts": totals}


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Hacker News 'Who is hiring?' ingestion lane"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="fetch + parse and print counts only (never writes jobs_agg)",
    )
    parser.add_argument(
        "--threads",
        type=int,
        default=MAX_THREADS,
        help=f"most recent monthly threads to read (default {MAX_THREADS})",
    )
    parser.add_argument(
        "--max-comments",
        type=int,
        default=None,
        help="cap comments per thread (verification shortcut; default all)",
    )
    parser.add_argument(
        "--samples", type=int, default=5, help="sample titles to print (default 5)"
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
    )
    result = collect_hn_jobs(
        max_threads=max(1, args.threads), max_comments=args.max_comments
    )
    counts = result.get("counts", {})
    for thread in result.get("threads", []):
        print(
            f"thread {thread['thread_id']} {thread['title']} "
            f"({thread['created_at']}): {thread['comments_found']} comments, "
            f"{thread['rows_parsed']} rows parsed, {thread['rows_kept']} kept"
        )
    print(
        "TOTAL: {threads_found} threads, {comments_found} comments, "
        "{rows_parsed} rows parsed, {rows_filtered} filtered, {rows_kept} kept".format(
            **{key: counts.get(key, 0) for key in (
                "threads_found",
                "comments_found",
                "rows_parsed",
                "rows_filtered",
                "rows_kept",
            )}
        )
    )
    skipped = {
        key: value for key, value in counts.items() if key.startswith("skipped_")
    }
    if skipped:
        print("skipped: " + ", ".join(f"{k[8:]}={v}" for k, v in sorted(skipped.items())))
    for listing in result.get("jobs", [])[: max(0, args.samples)]:
        print(f"  - {listing['title']} | {listing['location']} | {listing['url']}")
    if not args.dry_run:
        print("Read-only lane: rows are only persisted by main.py (HN_LANE=1).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
