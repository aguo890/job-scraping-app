"""Token/country location matching. Generic remote does not override excluded countries."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from utils.location_filter import (
    LocationConfig,
    flatten_location,
    is_us_or_remote,
    location_is_allowed,
    token_in_text,
)

SAMPLE_RULES = {
    "exclude": [
        "india",
        "mexico",
        "uk",
        "united kingdom",
        "global",
        "london",
        "canada",
        "china",
    ],
    "include": [
        "remote",
        "united states",
        "usa",
        "u.s.",
        "us remote",
        "remote - us",
        "new york",
        "san francisco",
        "california",
    ],
}


@pytest.mark.parametrize(
    "hay,term,expected",
    [
        ("Indianapolis, IN", "india", False),
        ("Indiana", "india", False),
        ("Bengaluru, India", "india", True),
        ("Albuquerque, New Mexico", "mexico", True),
        ("Pukekohe", "uk", False),
        ("Lukasz Campus", "uk", False),
        ("London, UK", "uk", True),
        ("SRE Intern", "sr", False),
        ("Sr Intern", "sr", True),
        ("Sr. Engineer", "sr", True),
        ("Sr. Engineer", "sr.", True),
    ],
)
def test_token_in_text(hay: str, term: str, expected: bool) -> None:
    assert token_in_text(hay, term) is expected


@pytest.mark.parametrize(
    "location,expected",
    [
        ("Indianapolis, IN", True),
        ("Indiana", True),
        ("Indiana, United States", True),
        ("Albuquerque, New Mexico", True),
        ("Santa Fe, New Mexico, US", True),
        ("Bengaluru, India", False),
        ("Hyderabad, India", False),
        ("Mexico City, Mexico", False),
        ("Guadalajara, Mexico", False),
        ("London, UK", False),
        ("Manchester, United Kingdom", False),
        ("Pukekohe", True),
        ("Lukasz Campus", True),
        ("New York, NY; London, UK", True),
        ("San Francisco / Bengaluru, India", True),
        ("Bengaluru, India; London, UK", False),
        ("Remote, India", False),
        ("Remote - India", False),
        ("India Remote", False),
        ("Remote", True),
        ("Global Remote, United States", True),
        ("Global Remote - US", True),
        ("Global Remote, USA", True),
        ("Global", False),
        ("Anywhere (Global)", False),
        ("Durham, NC", True),
        ("Boise, ID", True),
        ("China Lake, CA", True),
        ("China Lake, California", True),
        ("Beijing, China", False),
        ("Remote, China", False),
        ("", True),
        (None, True),
    ],
)
def test_location_is_allowed_injected_rules(location, expected: bool) -> None:
    assert location_is_allowed(location, SAMPLE_RULES) is expected


def test_generic_remote_include_does_not_override_india() -> None:
    assert "remote" in [term.lower() for term in SAMPLE_RULES["include"]]
    assert location_is_allowed("Remote, India", SAMPLE_RULES) is False
    assert location_is_allowed("Remote - India", SAMPLE_RULES) is False


def test_us_and_india_multi_location_is_kept() -> None:
    assert location_is_allowed("New York, NY; Bengaluru, India", SAMPLE_RULES) is True
    assert location_is_allowed("San Francisco / India", SAMPLE_RULES) is True
    assert location_is_allowed("United States; India", SAMPLE_RULES) is True


def test_new_mexico_is_not_mexico() -> None:
    assert location_is_allowed("New Mexico", SAMPLE_RULES) is True
    assert location_is_allowed("Mexico / New Mexico", SAMPLE_RULES) is False


def test_include_is_not_closed_allowlist() -> None:
    """Hubs missing from include still pass (permissive fallback)."""
    assert location_is_allowed("Durham, NC", SAMPLE_RULES) is True
    assert location_is_allowed("Boise, ID", SAMPLE_RULES) is True


def test_blank_location_is_kept_not_rewritten() -> None:
    assert flatten_location("") == ""
    assert flatten_location(None) == ""
    assert location_is_allowed("", SAMPLE_RULES) is True
    assert location_is_allowed(None, SAMPLE_RULES) is True


def test_structured_global_remote_with_us_country() -> None:
    location = {"name": "Global Remote", "country": "United States"}
    assert location_is_allowed(location, SAMPLE_RULES) is True
    assert (
        location_is_allowed(
            "Global Remote",
            SAMPLE_RULES,
            extras={"country": "United States"},
        )
        is True
    )
    assert (
        location_is_allowed(
            "Global Remote",
            SAMPLE_RULES,
            extras={"offices": [{"country": "US", "name": "Remote"}]},
        )
        is True
    )


def test_structured_remote_india_is_rejected() -> None:
    assert location_is_allowed("Remote", SAMPLE_RULES, extras={"country": "India"}) is False
    assert (
        location_is_allowed(
            "Global Remote",
            SAMPLE_RULES,
            extras={"country": "United Kingdom"},
        )
        is False
    )


def test_live_config_actual_include_terms() -> None:
    include = [str(term).lower() for term in (LocationConfig.get().get("include") or [])]
    exclude = [str(term).lower() for term in (LocationConfig.get().get("exclude") or [])]
    assert "united states" in include
    assert "usa" in include
    assert "us remote" in include
    assert "remote - us" in include
    assert "san francisco" in include
    assert "india" in exclude
    assert "china" in exclude
    assert is_us_or_remote("Remote, India") is False
    assert is_us_or_remote("San Francisco / Bengaluru, India") is True
    assert is_us_or_remote("New York, NY; London, UK") is True
    assert is_us_or_remote("Indianapolis, IN") is True
    assert is_us_or_remote("Indiana") is True
    assert is_us_or_remote("Albuquerque, New Mexico") is True
    assert is_us_or_remote("Remote") is True
    assert is_us_or_remote("China Lake, CA") is True
    assert is_us_or_remote("Beijing, China") is False
    assert is_us_or_remote("Bengaluru, India") is False
    assert is_us_or_remote("Mexico City, Mexico") is False
    assert is_us_or_remote("London, UK") is False
    assert is_us_or_remote("Global Remote, United States") is True
    assert is_us_or_remote("Durham, NC") is True
    assert is_us_or_remote("") is True
