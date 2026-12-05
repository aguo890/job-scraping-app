"""YOE extractor: live JD regressions.

Live fetch (2026-09-06) of 18 companies / 232 strict-mode drops found no
company-blurb or work-auth false positives. It did find range parsing taking
the HIGH end of en-dash / 'to' ranges, which hard-dropped early-career JDs.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from processor import JobProcessor


@pytest.fixture
def processor(tmp_path: Path) -> JobProcessor:
    applied = tmp_path / "applied_jobs.json"
    applied.write_text("[]", encoding="utf-8")
    return JobProcessor(
        {
            "applied_jobs_path": str(applied),
            "filtering": {"max_years_experience": 2, "strict_mode": False},
            "restrictions": {"enabled": False},
        }
    )


@pytest.mark.parametrize(
    "text,expected",
    [
        ("3 years of experience", 3),
        ("At least 5 years of work", 5),
        ("Minimum 2+ years of experience required", 2),
        ("3-5 years of work experience", 3),
        ("7+ years experience", 7),
        ("At least 5 year of relevant work experience", 5),
        ("10+ yrs of experience", 10),
    ],
)
def test_true_positive_candidate_yoe(processor: JobProcessor, text: str, expected: int) -> None:
    assert processor.extract_min_years_experience(text) == expected


@pytest.mark.parametrize(
    "text,expected,source",
    [
        (
            "Bachelor's or Master's degree in Electrical Engineering. 2–8 years of experience in manufacturing test",
            2,
            "Etched Manufacturing Test Engineer (Taiwan)",
        ),
        (
            "1–5 years of experience in energy storage, utility-scale solar, grid-connected energy systems",
            1,
            "Redwood Business Development Analyst, Energy Storage",
        ),
        (
            "2–5 years of experience in corporate security",
            2,
            "Flexport Security Engineer, Corporate Security",
        ),
        (
            "2-5+ years of experience in flight test",
            2,
            "Anduril Flight Test Engineer",
        ),
        (
            "5 to 10 years of experience in electromechanical component areas",
            5,
            "Scout Motors IID Switches DRE",
        ),
        (
            "8–15+ years of experience in data center facilities",
            8,
            "Nebius Chief Power Engineer",
        ),
        (
            "3–7 years of experience working with quantum chemistry",
            3,
            "Periodic Labs Forward Deployed Engineer",
        ),
    ],
)
def test_live_range_uses_low_end(
    processor: JobProcessor, text: str, expected: int, source: str
) -> None:
    assert processor.extract_min_years_experience(text) == expected, source


@pytest.mark.parametrize(
    "text",
    [
        "Summer 2026",
        "Windows 10",
        "HTML5",
        "Join our team of 20 engineers",
        "10 years of personal growth",
    ],
)
def test_unrelated_numbers_are_not_yoe(processor: JobProcessor, text: str) -> None:
    assert processor.extract_min_years_experience(text) == 0


def test_roman_numeral_title_bypasses_yoe(tmp_path: Path) -> None:
    applied = tmp_path / "applied_jobs.json"
    applied.write_text("[]", encoding="utf-8")
    processor = JobProcessor(
        {
            "applied_jobs_path": str(applied),
            "titles": {"neutral": ["II", "III"], "high_priority": []},
            "filtering": {
                "max_years_experience": 2,
                "strict_mode": True,
                "yoe_penalty_multiplier": -100,
            },
            "tiered_skills": {"tier1": [], "tier2": [], "tier3": []},
            "restrictions": {"enabled": False},
        }
    )
    jobs = [
        {
            "id": "ii-1",
            "title": "Physical Design Engineer II (Silicon Engineering)",
            "company": "SpaceX",
            "location": "Remote",
            "url": "http://test.invalid/ii-1",
            "date_posted": "2024-01-01",
            "description": "3+ years of professional experience working on RTL2GDSII",
        }
    ]
    processed = processor.process_jobs(jobs)
    assert len(processed) == 1
    assert processed[0]["score"] >= 0


def test_min_prefers_candidate_requirement_over_company_blurb(processor: JobProcessor) -> None:
    text = (
        "Acme has 15 years of experience in the industry. "
        "Requirements: 2 years of experience with Python."
    )
    assert processor.extract_min_years_experience(text) == 2
