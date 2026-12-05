"""Match Master CV projects against a job description for scoring."""
from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Optional

import yaml

logger = logging.getLogger(__name__)

SPACEXAI_CLUSTER = "SpaceXAI — Controls Engineering Intern"
_CLUSTERS: Optional[list[dict[str, str]]] = None


def _plain(value: Any) -> str:
    return str(value or "").replace("**", "").strip()


def _cluster_text(name: str, summary: Any, highlights: Any) -> str:
    bits = [name, _plain(summary)]
    if isinstance(highlights, list):
        bits.extend(_plain(item) for item in highlights)
    return " ".join(bit for bit in bits if bit)


def _from_projects(entries: Any) -> list[dict[str, str]]:
    clusters: list[dict[str, str]] = []
    if not isinstance(entries, list):
        return clusters
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        name = _plain(entry.get("name"))
        if not name:
            continue
        text = _cluster_text(name, entry.get("summary"), entry.get("highlights"))
        clusters.append({"name": name, "text": text})
    return clusters


def _from_experience(entries: Any) -> list[dict[str, str]]:
    clusters: list[dict[str, str]] = []
    if not isinstance(entries, list):
        return clusters
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if str(entry.get("company") or "") != "SpaceXAI":
            continue
        name = SPACEXAI_CLUSTER
        text = _cluster_text(name, entry.get("summary"), entry.get("highlights"))
        clusters.append({"name": name, "text": text})
    return clusters


def _parse_clusters(data: Any) -> list[dict[str, str]]:
    if not isinstance(data, dict):
        return []
    sections = (data.get("cv") or {}).get("sections") or {}
    if not isinstance(sections, dict):
        return []
    return _from_projects(sections.get("projects")) + _from_experience(
        sections.get("experience")
    )


def _master_cv_path() -> Optional[Path]:
    candidates = [
        Path(__file__).resolve().parents[2] / "rendercv" / "Master_CV.yaml",
        Path("/app/rendercv/Master_CV.yaml"),
    ]
    for path in candidates:
        if path.is_file():
            return path
    return None


def _read_master_cv() -> dict[str, Any]:
    path = _master_cv_path()
    if path is None:
        logger.warning("Master CV not found; project matching disabled")
        return {}
    try:
        with path.open(encoding="utf-8") as handle:
            loaded = yaml.safe_load(handle)
    except (OSError, yaml.YAMLError) as exc:
        logger.warning("Failed to load Master CV for project matching: %s", exc)
        return {}
    return loaded if isinstance(loaded, dict) else {}


def load_clusters() -> list[dict[str, str]]:
    global _CLUSTERS
    if _CLUSTERS is not None:
        return _CLUSTERS
    _CLUSTERS = _parse_clusters(_read_master_cv())
    return _CLUSTERS


def skill_in_text(skill: str, text: str) -> bool:
    token = (skill or "").strip().lower()
    hay = (text or "").lower()
    if not token or not hay:
        return False
    pattern = r"(?<![a-z0-9])" + re.escape(token) + r"s?(?![a-z0-9])"
    return re.search(pattern, hay) is not None


def cluster_skills(
    text: str, tier1: list[str], tier2: list[str], tier3: list[str]
) -> list[str]:
    hay = (text or "").lower()
    skills = [str(s).strip() for s in (*tier1, *tier2, *tier3) if str(s).strip()]
    skills.sort(key=len, reverse=True)
    hits: list[str] = []
    seen: set[str] = set()
    for skill in skills:
        key = skill.lower()
        if key in seen or not skill_in_text(key, hay):
            continue
        seen.add(key)
        hits.append(skill)
    return hits


def _job_haystack(job: dict[str, Any]) -> str:
    raw = job.get("raw_data") if isinstance(job.get("raw_data"), dict) else {}
    parts = [job.get("title"), job.get("description"), raw.get("descriptionPlain")]
    return " ".join(str(part or "") for part in parts).lower()


def _is_strong_match(hits: list[str], tier2: list[str], tier3: list[str]) -> bool:
    lowered = [hit.lower() for hit in hits]
    t2 = {str(skill).lower() for skill in tier2}
    t3 = {str(skill).lower() for skill in tier3}
    if any(hit in t3 for hit in lowered):
        return True
    return len(hits) >= 3 and any(hit in t2 for hit in lowered)


def match_projects(
    job: dict[str, Any],
    tier1: list[str],
    tier2: list[str],
    tier3: list[str],
) -> list[dict[str, Any]]:
    hay = _job_haystack(job)
    matched: list[dict[str, Any]] = []
    for cluster in load_clusters():
        skills = cluster_skills(cluster["text"], tier1, tier2, tier3)
        hits = [skill for skill in skills if skill_in_text(skill, hay)]
        if not _is_strong_match(hits, tier2, tier3):
            continue
        matched.append({"name": cluster["name"], "hits": hits[:12]})
    return matched
