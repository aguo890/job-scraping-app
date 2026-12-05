"""Minimal per-board harvest (ACTIVE v1).

Fetcher (shared instance, concurrent boards):
    self.last_harvests[board_id] = BoardHarvest(ok=..., id_prefix=..., listed_ids=...)
Manager after gather:
    harvest_results = concat of each fetcher.last_harvests values
fetch_all_jobs still returns the kept listing list.

ok True  = complete board (HTTP 200, shape-valid, including empty list)
ok False = failed / partial / unexpected shape — never close, never purge

listed_ids = RAW ATS ids before title/geo/age policy (Ashby omits isListed=false).
source_active is listing liveness. Tracking status is never rewritten.
source_checked_at updates only when ok is True. Missing source_active = live.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Iterable, Optional

OUTCOME_OK = "ok"
OUTCOME_EMPTY = "empty"
OUTCOME_FAILED = "failed"
OUTCOME_PARTIAL = "partial"
COMPLETE_OUTCOMES = frozenset({OUTCOME_OK, OUTCOME_EMPTY})
SOURCE_ACTIVE = "source_active"
SOURCE_CHECKED_AT = "source_checked_at"


@dataclass(frozen=True)
class BoardHarvest:
    ok: bool
    id_prefix: str
    listed_ids: tuple[str, ...]
    http_status: Optional[int] = None
    outcome: Optional[str] = None
    checked_at: Optional[str] = None
    kept_count: int = 0

    @property
    def can_close_absent(self) -> bool:
        return self.ok is True


def coerce_harvest(row: Any) -> Optional[BoardHarvest]:
    harvest = _as_harvest(row)
    if harvest is None:
        return None
    return _normalized_harvest(harvest)


def _as_harvest(row: Any) -> Optional[BoardHarvest]:
    if isinstance(row, BoardHarvest):
        return row
    if not isinstance(row, dict):
        return None
    try:
        return _harvest_from_dict(row)
    except (TypeError, ValueError):
        return None


def _harvest_from_dict(row: dict[str, Any]) -> BoardHarvest:
    listed = _listed_tuple(row.get("listed_ids"))
    outcome = row.get("outcome")
    outcome_text = str(outcome) if outcome else None
    status = row.get("http_status")
    return BoardHarvest(
        ok=_ok_flag(row, outcome_text),
        id_prefix=str(row.get("id_prefix") or ""),
        listed_ids=listed,
        http_status=int(status) if status is not None else None,
        outcome=outcome_text,
        checked_at=row.get("checked_at"),
        kept_count=int(row.get("kept_count") or 0),
    )


def _ok_flag(row: dict[str, Any], outcome_text: Optional[str]) -> bool:
    flag = row.get("ok")
    if flag is True:
        return True
    if flag is False:
        return False
    if flag is None:
        return outcome_text in COMPLETE_OUTCOMES
    return False


def _listed_tuple(raw: Any) -> tuple[str, ...]:
    if not raw:
        return ()
    ids = []
    for item in raw:
        if item is None or item is False or item == "":
            ids.append("")
            continue
        ids.append(str(item))
    return tuple(ids)


def _ids_valid(listed_ids: tuple[str, ...]) -> bool:
    seen: set[str] = set()
    for item in listed_ids:
        if not item or item in seen:
            return False
        seen.add(item)
    return True


def _normalized_harvest(harvest: BoardHarvest) -> BoardHarvest:
    if harvest.ok is not True:
        return harvest
    if not _ids_valid(harvest.listed_ids):
        return replace(harvest, ok=False, outcome=OUTCOME_PARTIAL)
    if harvest.http_status not in (None, 200):
        return replace(harvest, ok=False, outcome=OUTCOME_FAILED)
    if harvest.outcome and harvest.outcome not in COMPLETE_OUTCOMES:
        return replace(harvest, ok=False)
    return harvest


def harvest_for_job(job_id: str, harvests: Iterable[BoardHarvest]) -> Optional[BoardHarvest]:
    matched = None
    matched_len = -1
    for harvest in harvests:
        prefix = harvest.id_prefix
        if not prefix.endswith("_"):
            continue
        if job_id.startswith(prefix) and len(prefix) > matched_len:
            matched = harvest
            matched_len = len(prefix)
    return matched


def summarize_harvest(harvests: Optional[Iterable[Any]]) -> dict[str, int]:
    summary = {
        "harvest_ok": 0,
        "harvest_empty": 0,
        "harvest_failed": 0,
        "harvest_partial": 0,
        "listed_count": 0,
        "kept_count": 0,
    }
    for row in harvests or []:
        _accumulate_harvest(summary, coerce_harvest(row))
    return summary


def _accumulate_harvest(summary: dict[str, int], harvest: Optional[BoardHarvest]) -> None:
    if harvest is None:
        summary["harvest_failed"] += 1
        return
    key = f"harvest_{_outcome_name(harvest)}"
    if key in summary:
        summary[key] += 1
    else:
        summary["harvest_failed"] += 1
    summary["listed_count"] += len(harvest.listed_ids)
    summary["kept_count"] += harvest.kept_count


def _outcome_name(harvest: BoardHarvest) -> str:
    if harvest.outcome:
        return harvest.outcome
    if harvest.ok:
        return OUTCOME_EMPTY if not harvest.listed_ids else OUTCOME_OK
    return OUTCOME_FAILED


def reconcile_source_active(
    existing_jobs: Optional[list[dict]],
    processed_jobs: Optional[list[dict]],
    harvest_results: Optional[Iterable[Any]],
) -> list[dict]:
    harvests = _usable_harvests(harvest_results)
    if not harvests:
        return list(processed_jobs or [])
    merged = _index_jobs(processed_jobs)
    _reattach_existing(merged, existing_jobs)
    live_ids = {harvest: set(harvest.listed_ids) for harvest in harvests}
    for job in merged.values():
        _stamp_source(job, harvests, live_ids)
    return list(merged.values())


def _usable_harvests(harvest_results: Optional[Iterable[Any]]) -> list[BoardHarvest]:
    harvests = []
    for row in harvest_results or []:
        harvest = coerce_harvest(row)
        if harvest is not None:
            harvests.append(harvest)
    return harvests


def _index_jobs(jobs: Optional[list[dict]]) -> dict[str, dict]:
    indexed: dict[str, dict] = {}
    for job in jobs or []:
        job_id = job.get("id")
        if job_id:
            indexed[job_id] = dict(job)
    return indexed


def _reattach_existing(merged: dict[str, dict], existing_jobs: Optional[list[dict]]) -> None:
    for job in existing_jobs or []:
        job_id = job.get("id")
        if job_id and job_id not in merged:
            merged[job_id] = dict(job)


def _stamp_source(
    job: dict,
    harvests: list[BoardHarvest],
    live_ids: dict[BoardHarvest, set[str]],
) -> None:
    job_id = job.get("id")
    if not job_id:
        return
    harvest = harvest_for_job(job_id, harvests)
    if harvest is None or harvest.ok is not True:
        return
    job[SOURCE_ACTIVE] = job_id in live_ids[harvest]
    if harvest.checked_at:
        job[SOURCE_CHECKED_AT] = harvest.checked_at
