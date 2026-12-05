"""US/remote location gate.

Matching is token/country-aware (not substring). Generic remote/include is
not a closed allowlist and does not override an explicit excluded country.
Blank/unknown location is kept and is not rewritten to Remote.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Mapping

import yaml

_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "filtering.yaml"

# Exclude-country tokens that also appear inside US place names.
_EXCLUDE_SPAN_OVERRIDES = {
    "mexico": (re.compile(r"\bnew\s+mexico\b", re.IGNORECASE),),
    "china": (re.compile(r"\bchina\s+lake\b", re.IGNORECASE),),
}

_US_COUNTRY_ALIASES = ("united states", "usa", "u.s.a.", "u.s.", "us")
_GENERIC_INCLUDE = frozenset({"remote", "global", "worldwide", "international", "anywhere"})
_STATE_AFTER_COMMA = re.compile(r",\s*([A-Za-z]{2})\b")
_USPS = frozenset({
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "DC", "FL", "GA", "HI",
    "ID", "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN",
    "MS", "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH",
    "OK", "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA",
    "WV", "WI", "WY",
})

_SCALAR_LOCATION_KEYS = (
    "name",
    "location",
    "city",
    "state",
    "region",
    "country",
    "country_name",
    "countryName",
    "country_code",
    "countryCode",
    "placeName",
    "locationName",
)
_COLLECTION_LOCATION_KEYS = (
    "offices",
    "office",
    "locations",
    "jobLocation",
    "job_location",
)


def token_in_text(haystack: str, term: str) -> bool:
    """True when `term` appears as a whole token, not as a substring."""
    token = (term or "").strip().lower()
    hay = (haystack or "").lower()
    if not token or not hay:
        return False
    pattern = r"(?<![a-z0-9])" + re.escape(token) + r"(?![a-z0-9])"
    return re.search(pattern, hay) is not None


def _is_blank(value: Any) -> bool:
    return value is None or value is False or value == ""


def flatten_location(location: Any) -> str:
    """Join structured location fields into a comparable corpus. Never invents Remote."""
    if _is_blank(location):
        return ""
    if isinstance(location, (list, tuple, set)):
        parts = [flatten_location(item) for item in location]
        return " ".join(part for part in parts if part)
    if isinstance(location, Mapping):
        parts = [flatten_location(location.get(key)) for key in _SCALAR_LOCATION_KEYS]
        nested = [flatten_location(location.get(key)) for key in _COLLECTION_LOCATION_KEYS]
        return " ".join(part for part in (*parts, *nested) if part)
    return str(location).strip()


def _fields_from_mapping(data: Mapping[str, Any]) -> str:
    parts = [flatten_location(data.get(key)) for key in _SCALAR_LOCATION_KEYS]
    collections = [flatten_location(data.get(key)) for key in _COLLECTION_LOCATION_KEYS]
    return " ".join(part for part in (*parts, *collections) if part)


def _flatten_extras(extras: Mapping[str, Any] | None) -> str:
    if not extras:
        return ""
    parts = [_fields_from_mapping(extras)]
    raw = extras.get("raw_data")
    if isinstance(raw, Mapping):
        parts.append(_fields_from_mapping(raw))
    return " ".join(part for part in parts if part)


def location_corpus(location: Any, extras: Mapping[str, Any] | None = None) -> str:
    return " ".join(part for part in (flatten_location(location), _flatten_extras(extras)) if part)


def _has_us_country(corpus: str) -> bool:
    return any(token_in_text(corpus, alias) for alias in _US_COUNTRY_ALIASES)


def _has_us_state_abbrev(corpus: str) -> bool:
    return any(match.group(1).upper() in _USPS for match in _STATE_AFTER_COMMA.finditer(corpus))


def _has_explicit_us(corpus: str, include_terms: list[str]) -> bool:
    """US country, USPS code after a comma, or a non-generic include hub."""
    if _has_us_country(corpus) or _has_us_state_abbrev(corpus):
        return True
    for term in include_terms:
        token = str(term).strip()
        if not token or token.lower() in _GENERIC_INCLUDE:
            continue
        if token_in_text(corpus, token):
            return True
    return False


def _exclude_term_matches(corpus: str, term: str) -> bool:
    token = (term or "").strip().lower()
    if not token or not token_in_text(corpus, token):
        return False
    masked = corpus
    for override in _EXCLUDE_SPAN_OVERRIDES.get(token, ()):
        masked = override.sub(" ", masked)
    return token_in_text(masked, token)


def _exclude_hit(corpus: str, exclude_terms: list[str]) -> bool:
    return any(_exclude_term_matches(corpus, term) for term in exclude_terms)


def location_is_allowed(
    location: Any,
    loc_rules: Mapping[str, Any] | None = None,
    extras: Mapping[str, Any] | None = None,
) -> bool:
    """Keep US-eligible or unknown. Generic remote does not beat an excluded country."""
    corpus = location_corpus(location, extras)
    if not corpus:
        return True
    rules = loc_rules or {}
    include_terms = [str(term) for term in (rules.get("include") or [])]
    exclude_terms = [str(term) for term in (rules.get("exclude") or [])]
    if _has_explicit_us(corpus, include_terms):
        return True
    if _exclude_hit(corpus, exclude_terms):
        return False
    return True


class LocationConfig:
    _config: dict[str, Any] | None = None

    @classmethod
    def get(cls) -> dict[str, Any]:
        if cls._config is None:
            cls._config = cls._load()
        return cls._config

    @classmethod
    def reset(cls) -> None:
        cls._config = None

    @classmethod
    def _load(cls) -> dict[str, Any]:
        try:
            with open(_CONFIG_PATH, "r", encoding="utf-8") as handle:
                data = yaml.safe_load(handle) or {}
            return data.get("locations") or {"exclude": [], "include": []}
        except Exception as exc:
            logging.error("Failed to load location config: %s", exc)
            return {"exclude": [], "include": []}


def is_us_or_remote(location: Any, extras: Mapping[str, Any] | None = None) -> bool:
    """True for US-eligible or unknown locations. Does not invent Remote."""
    return location_is_allowed(location, LocationConfig.get(), extras)
