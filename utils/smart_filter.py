from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

import yaml
from dateutil import parser

from utils.location_filter import location_is_allowed, token_in_text

# Centralized Constants for Restriction Filtering (Hardened 2026 Registry)
RESTRICTION_PRESETS = {
    "no_sponsorship": [
        "no sponsorship", "will not sponsor", "cannot sponsor",
        "does not sponsor", "do not sponsor",
        "no visa", "no visa sponsorship",
        "h1-b sponsorship not available", "h1-b sponsorship is not available",
        "visa sponsorship is not available", "visa sponsorship not available",
        "work authorization required",
        "legal right to work in the u.s. without sponsorship",
        "sponsorship is not available",
    ],
    "no_clearance": [
        # Citizens & Persons (Core Triggers)
        "u.s. citizen", "us citizen", "u.s. person", "us person",
        "dual citizen", "lawful permanent resident", "lpr", "u.s. national",
        # Standard Clearances (Reinforced)
        "clearance", "security clearance", "ts/sci", "secret clearance",
        "polygraph", "top secret", "clearance required", "public trust",
        "adjudication", "personnel vetting", "ts clearance", "secret level",
        # Federal Forms & Legal Codes (The 'Anduril' Fix)
        "sf-86", "sf-85", "sf-85p", "e-qip", "eqip", "eapp", "of-306",
        "8 u.s.c. 1324b", "1324b(a)(3)", "protected individual", "export control", "ear/itar",
        # Vetting Tiers
        "tier 1", "tier 2", "tier 3", "tier 4", "tier 5", "t1-t5", "t5 investigation",
        # Defense & Export Controls (ITAR/EAR)
        "itar", "ear", "export control", "22 cfr", "15 cfr", "ddtc",
        # Government Agencies (Global Exclude)
        "cia", "fbi", "nsa", "homeland security", "department of defense", "dod"
    ],
    "mobility_friendly": [
        "sponsorship available", "h1-b sponsorship", "h1b welcome",
        "visa sponsorship", "will sponsor", "sponsorship provided",
        "global mobility", "relocation assistance", "transfers welcome"
    ]
}

# False Positive Guardrails: Ignore matches if near these terms
CONTEXT_EXCLUSIONS = ["sale", "event", "inventory", "warehouse", "retail", "store"]

_POLAR_RESTRICTED = ("clearance", "polygraph", "ts/sci", "top secret", "public trust")
_PREFIX_NEGATION = re.compile(
    r"\b(?:no|not|never|without|cannot|can't|won't|doesn't|does not|"
    r"do not|will not|unable)\b(?:\s+\w+){0,4}\s*$",
    re.IGNORECASE,
)
_SUFFIX_NEGATION = re.compile(
    r"^\s*(?:is|are|will be)?\s*not\s+"
    r"(?:available|offered|provided|required|needed|possible)",
    re.IGNORECASE,
)

DEFAULT_TECH_INDICATORS = (
    "engineer",
    "developer",
    "data",
    "scientist",
    "analyst",
    "intern",
    "researcher",
    "technical",
    "software",
    "machine learning",
)

_JOB_LOCATION_KEYS = (
    "country",
    "countries",
    "country_code",
    "countryCode",
    "offices",
    "office",
    "locations",
    "raw_data",
)


def build_flexible_us_pattern(keywords: list[str]) -> list[str]:
    """Normalize U.S. / H1-B spelling variants into a flexible regex fragment."""
    normalized = []
    for keyword in keywords:
        flexed = re.sub(r"u\.?\s?s\.?", r"u\\.?\\s?s\\.?", keyword, flags=re.IGNORECASE)
        flexed = re.sub(r"h1-?b", r"h1-?b", flexed, flags=re.IGNORECASE)
        normalized.append(flexed.replace(" ", r"\s+"))
    return normalized


def _compile_union(keywords: list[str]) -> re.Pattern[str] | None:
    cleaned = sorted({str(keyword).lower() for keyword in keywords if keyword})
    if not cleaned:
        return None
    flexed = build_flexible_us_pattern(cleaned)
    return re.compile(r"\b(?:" + "|".join(flexed) + r")\b", re.IGNORECASE)


def _restricted_keywords(config_or_keywords: Any) -> list[str]:
    if isinstance(config_or_keywords, list):
        return list(config_or_keywords)
    if not isinstance(config_or_keywords, dict):
        return []
    keywords = list(config_or_keywords.get("keywords") or [])
    if config_or_keywords.get("needs_sponsorship"):
        keywords.extend(RESTRICTION_PRESETS["no_sponsorship"])
    if config_or_keywords.get("no_clearance"):
        keywords.extend(RESTRICTION_PRESETS["no_clearance"])
    return keywords


def _friendly_keywords(config_or_keywords: Any) -> list[str]:
    keywords = list(RESTRICTION_PRESETS["mobility_friendly"])
    if isinstance(config_or_keywords, dict):
        keywords.extend(config_or_keywords.get("mobility_friendly") or [])
    return keywords


def match_is_negated(text: str, match: re.Match) -> bool:
    prefix = text[max(0, match.start() - 40):match.start()]
    suffix = text[match.end():match.end() + 36]
    return bool(_PREFIX_NEGATION.search(prefix) or _SUFFIX_NEGATION.search(suffix))


def _should_waive_restriction(text: str, match: re.Match) -> bool:
    matched = match.group(0).lower()
    if not any(term in matched for term in _POLAR_RESTRICTED):
        return False
    return match_is_negated(text, match)


def _job_location_extras(job_data: Mapping[str, Any]) -> dict[str, Any]:
    return {key: job_data[key] for key in _JOB_LOCATION_KEYS if key in job_data}


def title_is_excluded(title: str, banned_keywords: list[str]) -> bool:
    return any(token_in_text(title, word) for word in banned_keywords if str(word).strip())


def title_is_relevant(title: str, high_priority: list[str]) -> bool:
    """High-priority titles satisfy relevance; they do not bypass exclude/geo."""
    if any(token_in_text(title, word) for word in high_priority if str(word).strip()):
        return True
    title_lower = (title or "").lower()
    return any(tech in title_lower for tech in DEFAULT_TECH_INDICATORS)


def is_known_live(job_data: Mapping[str, Any]) -> bool:
    """Fetcher-only seam: bool True means the ATS still lists the job."""
    return job_data.get("is_active") is True


class RestrictionEngine:
    def __init__(self, config_or_keywords: Any) -> None:
        self.pattern = _compile_union(_restricted_keywords(config_or_keywords))
        self.friendly_pattern = _compile_union(_friendly_keywords(config_or_keywords))

    def analyze(self, text: str | None) -> dict[str, Any]:
        """RESTRICTED > FRIENDLY > NEUTRAL. Generic visa sponsorship is FRIENDLY unless negated."""
        if not text:
            return {
                "restricted": False,
                "friendly": False,
                "reason": None,
                "mobility_status": "NEUTRAL",
            }
        return (
            self._restricted_result(text)
            or self._friendly_result(text)
            or {
                "restricted": False,
                "friendly": False,
                "reason": "🟡 Neutral: No mobility keywords detected",
                "mobility_status": "NEUTRAL",
            }
        )

    def _restricted_result(self, text: str) -> dict[str, Any] | None:
        if not self.pattern:
            return None
        match = self.pattern.search(text)
        if not match:
            return None
        snippet = _match_snippet(text, match)
        if any(word in snippet for word in CONTEXT_EXCLUSIONS):
            return None
        if _should_waive_restriction(text, match):
            return None
        return {
            "restricted": True,
            "friendly": False,
            "reason": f"🔴 Red Flag: '{match.group(0)}'",
            "mobility_status": "RESTRICTED",
        }

    def _friendly_result(self, text: str) -> dict[str, Any] | None:
        if not self.friendly_pattern:
            return None
        match = self.friendly_pattern.search(text)
        if not match:
            return None
        if match_is_negated(text, match):
            return {
                "restricted": True,
                "friendly": False,
                "reason": f"🔴 Red Flag: '{match.group(0)}'",
                "mobility_status": "RESTRICTED",
            }
        return {
            "restricted": False,
            "friendly": True,
            "reason": f"🟢 Green Flag: '{match.group(0)}'",
            "mobility_status": "FRIENDLY",
        }


def _match_snippet(text: str, match: re.Match) -> str:
    start = max(0, match.start() - 30)
    end = min(len(text), match.end() + 30)
    return text[start:end].lower()


def _datetime_from_unix(raw: str) -> datetime:
    timestamp = int(raw)
    if timestamp > 10_000_000_000:
        timestamp = timestamp / 1000.0
    return datetime.fromtimestamp(timestamp, tz=timezone.utc)


def _parse_job_date(date_str: Any) -> datetime | None:
    raw = str(date_str).strip()
    try:
        if raw.isdigit():
            return _datetime_from_unix(raw)
        parsed = parser.parse(raw)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed
    except (ValueError, OverflowError, TypeError, parser.ParserError):
        return None


class SmartFilter:
    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super(SmartFilter, cls).__new__(cls)
            cls._instance._load_config()
        return cls._instance

    def _load_config(self) -> None:
        try:
            config_path = Path(__file__).resolve().parent.parent / "config" / "filtering.yaml"
            with open(config_path, "r", encoding="utf-8") as handle:
                self.config = yaml.safe_load(handle) or {}
            self.max_days_old = self.config.get("filtering", {}).get("max_days_old", 14)
        except Exception as exc:
            logging.error("Failed to load filtering config: %s", exc)
            self.config = {}
            self.max_days_old = 14

    def is_recent(self, date_str: Any) -> bool:
        """Keep unknown dates. Does not invent now() as the posted date."""
        if date_str is None or str(date_str).strip() == "":
            return True
        job_date = _parse_job_date(date_str)
        if job_date is None:
            logging.debug(
                "Date Parsing: Format not recognized for '%s'. Defaulting to 'Keep'.",
                date_str,
            )
            return True
        age_days = (datetime.now(timezone.utc) - job_date).days
        return age_days <= self.max_days_old

    def is_valid_location(
        self,
        location: Any,
        extras: Mapping[str, Any] | None = None,
    ) -> bool:
        """US-eligible or unknown locations pass. Does not invent Remote."""
        loc_rules = (self.config or {}).get("locations") or {}
        return location_is_allowed(location, loc_rules, extras)

    def _banned_title_keywords(self) -> list[str]:
        title_rules = (self.config or {}).get("titles") or {}
        blocklist = (self.config or {}).get("title_blocklist") or []
        return list(title_rules.get("exclude") or []) + list(blocklist)

    def _priority_titles(self) -> list[str]:
        title_rules = (self.config or {}).get("titles") or {}
        return list(title_rules.get("high_priority") or [])

    def ingest_decision(self, job_data: Mapping[str, Any]) -> dict[str, Any]:
        """Date age is skipped only when is_active is True. Title/geo always apply."""
        title = str(job_data.get("title") or "")
        live = is_known_live(job_data)
        date_ok = live or self.is_recent(job_data.get("date_posted", ""))
        location_ok = self.is_valid_location(
            job_data.get("location", ""), _job_location_extras(job_data)
        )
        title_ok = bool(title) and self._passes_title(title)
        return {
            "ingest": bool(title) and date_ok and location_ok and title_ok,
            "is_active": live,
            "date_ok": date_ok,
            "location_ok": location_ok,
            "title_ok": title_ok,
        }

    def passes_hard_filters(self, job_data: Mapping[str, Any]) -> bool:
        """
        Gatekeeper. Title and location rules always apply.
        is_active=True (fetcher live listing): skip max_days_old only.
        Callers without that flag still honor configured age.
        """
        return self.ingest_decision(job_data)["ingest"]

    def _passes_date(self, job_data: Mapping[str, Any]) -> bool:
        if is_known_live(job_data):
            return True
        date_str = job_data.get("date_posted", "")
        if self.is_recent(date_str):
            return True
        logging.debug("Dropped (Old): %s", job_data.get("title"))
        return False

    def _passes_location(self, job_data: Mapping[str, Any]) -> bool:
        location = job_data.get("location", "")
        extras = _job_location_extras(job_data)
        if self.is_valid_location(location, extras):
            return True
        logging.debug("Dropped (Location): %s @ %s", job_data.get("title"), location)
        return False

    def _passes_title(self, title: str) -> bool:
        if title_is_excluded(title, self._banned_title_keywords()):
            logging.debug("Dropped (Banned Title): %s", title)
            return False
        if not title_is_relevant(title, self._priority_titles()):
            logging.debug("Dropped (Not Tech): %s", title)
            return False
        return True

# Singleton Export
job_filter = SmartFilter()
