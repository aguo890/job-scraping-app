import sys
from pathlib import Path

root_dir = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root_dir))

from processor import JobProcessor
from utils.salary import extract_salary

ASHBY_COMP = {
    "compensationTiers": [
        {
            "components": [
                {
                    "compensationType": "Salary",
                    "minValue": 224000,
                    "maxValue": 264000,
                    "interval": "1 YEAR",
                }
            ]
        }
    ]
}

# Exact stored-JD fragments (jobs_agg.json, 2026-09-06 scrape).
VULTR_PLAIN = (
    "$500 stipend for remote office setup in first year + $400 each following year\n"
    " - Internet reimbursement up to $75 per month\n"
    " - Gym membership reimbursement up to $50 per month\n"
    "Compensation\n"
    "$80,000 - $95,000\n"
    "Final compensation will vary depending on years of experience"
)
BEDROCK_PLAIN = (
    "Our team includes veterans who helped launch Waymo, scaled Segment to a "
    "$3.2B acquisition, and grew Uber Freight to $5B in revenue. In just two "
    "years, we've raised $350M and achieved the first fully autonomous excavator "
    "deployments in construction."
)
CRUSOE_PLAIN = (
    "Company paid commuter benefit; $300 per month\n"
    "Compensation Range\n"
    "Compensation will be paid in the range of up to $136,000 -$160,500 a year "
    "+ Bonus. Restricted Stock Units are included in all offers."
)
ANDURIL_HTML = (
    "US Salary Range&lt;/div&gt;&lt;div class=&quot;pay-range&quot;&gt;"
    "&lt;span&gt;$146,000&lt;/span&gt;&lt;span class=&quot;divider&quot;&gt;"
    "&amp;mdash;&lt;/span&gt;&lt;span&gt;$194,000 USD&lt;/span&gt;&lt;/div&gt;"
)
OPENAI_YEAR_HOURLY_LOOKING = {
    "compensationTiers": [
        {
            "components": [
                {
                    "compensationType": "Salary",
                    "minValue": 62.98,
                    "maxValue": 86.54,
                    "interval": "1 YEAR",
                }
            ]
        }
    ]
}


def test_ashby_compensation_range():
    pay = extract_salary({"raw_data": {"compensation": ASHBY_COMP}})
    assert pay["min"] == 224000
    assert pay["max"] == 264000
    assert pay["mid"] == 244000
    assert pay["display"] == "$244k"


def test_hourly_annualized():
    hourly = {
        "compensationTiers": [
            {
                "components": [
                    {
                        "compensationType": "Salary",
                        "minValue": 50,
                        "maxValue": 50,
                        "interval": "1 HOUR",
                    }
                ]
            }
        ]
    }
    pay = extract_salary({"raw_data": {"compensation": hourly}})
    assert pay["min"] == 104000
    assert pay["max"] == 104000
    assert pay["mid"] == 104000
    assert pay["display"] == "$104k"


def test_year_interval_does_not_guess_hourly():
    """YEAR + $62.98 is labeled annual; do not *2080 just because amount < 500."""
    pay = extract_salary({"raw_data": {"compensation": OPENAI_YEAR_HOURLY_LOOKING}})
    assert pay["min"] is None
    assert pay["max"] is None
    assert pay["display"] == "N/A"


def test_year_interval_falls_back_to_description_salary():
    pay = extract_salary(
        {
            "description": "US Salary Range $146,000 - $194,000 USD",
            "raw_data": {"compensation": OPENAI_YEAR_HOURLY_LOOKING},
        }
    )
    assert pay["min"] == 146000
    assert pay["max"] == 194000
    assert pay["display"] == "$170k"


def test_regex_from_description():
    pay = extract_salary({"description": "Pay range $180k-$220k plus equity"})
    assert pay["min"] == 180000
    assert pay["max"] == 220000
    assert pay["mid"] == 200000
    assert pay["display"] == "$200k"


def test_missing_is_na():
    pay = extract_salary({"description": "Competitive compensation", "raw_data": {}})
    assert pay["min"] is None
    assert pay["max"] is None
    assert pay["mid"] is None
    assert pay["display"] == "N/A"


def test_ambiguous_dollar_amount_is_na():
    pay = extract_salary({"description": "Join a $400 team offsite", "raw_data": {}})
    assert pay["display"] == "N/A"


def test_vultr_stipend_does_not_beat_base_salary():
    pay = extract_salary(
        {
            "description": "",
            "raw_data": {
                "compensation": {"compensationTiers": []},
                "descriptionPlain": VULTR_PLAIN,
            },
        }
    )
    assert pay["min"] == 80000
    assert pay["max"] == 95000
    assert pay["display"] == "$87k"


def test_bedrock_funding_is_not_salary():
    pay = extract_salary(
        {
            "description": "",
            "raw_data": {
                "compensation": {"compensationTiers": []},
                "descriptionPlain": BEDROCK_PLAIN,
            },
        }
    )
    assert pay["min"] is None
    assert pay["max"] is None
    assert pay["display"] == "N/A"


def test_crusoe_monthly_perk_does_not_beat_base_salary():
    pay = extract_salary(
        {
            "description": "",
            "raw_data": {
                "compensation": {"compensationTiers": []},
                "descriptionPlain": CRUSOE_PLAIN,
            },
        }
    )
    assert pay["min"] == 136000
    assert pay["max"] == 160500
    assert pay["display"] == "$148k"


def test_anduril_html_salary_range():
    pay = extract_salary(
        {
            "description": "",
            "raw_data": {"content": ANDURIL_HTML},
        }
    )
    assert pay["min"] == 146000
    assert pay["max"] == 194000
    assert pay["display"] == "$170k"


def test_anduril_plain_us_salary_range():
    pay = extract_salary(
        {"description": "US Salary Range $146,000 - $194,000 USD"}
    )
    assert pay["min"] == 146000
    assert pay["max"] == 194000
    assert pay["display"] == "$170k"


def test_cad_then_usd_uses_usd_tier():
    blob = {
        "compensationTiers": [
            {
                "components": [
                    {
                        "compensationType": "Salary",
                        "minValue": 175000,
                        "maxValue": 385000,
                        "interval": "1 YEAR",
                        "currencyCode": "CAD",
                    }
                ]
            },
            {
                "components": [
                    {
                        "compensationType": "Salary",
                        "minValue": 140000,
                        "maxValue": 325000,
                        "interval": "1 YEAR",
                        "currencyCode": "USD",
                    }
                ]
            },
        ]
    }
    pay = extract_salary({"raw_data": {"compensation": blob}})
    assert pay["min"] == 140000
    assert pay["max"] == 325000
    assert pay["display"] == "$232k"


def test_cad_structured_is_not_usd():
    cad = {
        "compensationTiers": [
            {
                "components": [
                    {
                        "compensationType": "Salary",
                        "minValue": 215000,
                        "maxValue": 385000,
                        "interval": "1 YEAR",
                        "currencyCode": "CAD",
                    }
                ]
            }
        ]
    }
    pay = extract_salary({"raw_data": {"compensation": cad}})
    assert pay["min"] is None
    assert pay["max"] is None
    assert pay["display"] == "N/A"


def test_cad_summary_is_not_usd():
    pay = extract_salary(
        {
            "raw_data": {
                "compensation": {
                    "compensationTiers": [],
                    "scrapeableCompensationSalarySummary": "CA$215K – CA$385K",
                }
            }
        }
    )
    assert pay["min"] is None
    assert pay["display"] == "N/A"


def test_gbp_text_is_not_usd():
    pay = extract_salary({"description": "Salary £80,000 - £95,000 per year"})
    assert pay["min"] is None
    assert pay["max"] is None
    assert pay["display"] == "N/A"


def test_brl_prefix_is_not_usd():
    pay = extract_salary({"description": "Compensation R$675K – R$750K"})
    assert pay["min"] is None
    assert pay["display"] == "N/A"


def test_hourly_text_annualized_with_period():
    pay = extract_salary({"description": "This role pays $45-$55 per hour"})
    assert pay["min"] == 45 * 2080
    assert pay["max"] == 55 * 2080
    assert pay["display"] == "$104k"
    pay = extract_salary({"description": "Pay: $40.00 / hour"})
    assert pay["min"] == 40 * 2080
    assert pay["max"] == 40 * 2080
    assert pay["display"] == "$83k"


def test_monthly_structured_annualized():
    monthly = {
        "compensationTiers": [
            {
                "components": [
                    {
                        "compensationType": "Salary",
                        "minValue": 10000,
                        "maxValue": 10000,
                        "interval": "1 MONTH",
                        "currencyCode": "USD",
                    }
                ]
            }
        ]
    }
    pay = extract_salary({"raw_data": {"compensation": monthly}})
    assert pay["min"] == 120000
    assert pay["max"] == 120000
    assert pay["display"] == "$120k"
    pay = extract_salary({"description": "Compensation: $6000–$7500 USD/Month"})
    assert pay["min"] == 72000
    assert pay["max"] == 90000
    assert pay["display"] == "$81k"


def test_k_suffix_range_and_upper_bound_wording():
    pay = extract_salary({"description": "Base salary $80.5k-$95k"})
    assert pay["min"] == 80500
    assert pay["max"] == 95000
    pay = extract_salary({"description": "Compensation up to $150,000"})
    assert pay["min"] is None
    assert pay["max"] == 150000
    assert pay["display"] == "$150k"


def test_skips_bonus_component_for_salary():
    blob = {
        "compensationTiers": [
            {
                "components": [
                    {
                        "compensationType": "Bonus",
                        "minValue": 20000,
                        "maxValue": 20000,
                        "interval": "1 YEAR",
                        "currencyCode": "USD",
                    },
                    {
                        "compensationType": "Salary",
                        "minValue": 180000,
                        "maxValue": 220000,
                        "interval": "1 YEAR",
                        "currencyCode": "USD",
                    },
                ]
            }
        ]
    }
    pay = extract_salary({"raw_data": {"compensation": blob}})
    assert pay["min"] == 180000
    assert pay["max"] == 220000


def test_unknown_interval_does_not_annualize_small_amounts():
    blob = {
        "compensationTiers": [
            {
                "components": [
                    {
                        "compensationType": "Salary",
                        "minValue": 400,
                        "maxValue": 400,
                        "interval": "NONE",
                    }
                ]
            }
        ]
    }
    pay = extract_salary({"raw_data": {"compensation": blob}})
    assert pay["display"] == "N/A"


def test_unknown_structured_interval_does_not_assume_annual():
    for interval in ("NONE", "UNKNOWN", "FOOBAR", "", None):
        pay = extract_salary(
            {"raw_data": {"compensation": _interval_comp(interval, 180000, 180000)}}
        )
        assert pay["min"] is None
        assert pay["display"] == "N/A"
    pay = extract_salary(
        {
            "raw_data": {
                "salaryRange": {
                    "min": 180000,
                    "max": 180000,
                    "currency": "USD",
                    "interval": "UNKNOWN",
                }
            }
        }
    )
    assert pay["display"] == "N/A"


def test_unknown_interval_falls_back_to_summary_or_jd():
    blob = _interval_comp("NONE", 180000, 180000)
    blob["scrapeableCompensationSalarySummary"] = "Pay range $180k-$220k"
    pay = extract_salary({"raw_data": {"compensation": blob}})
    assert pay["min"] == 180000
    assert pay["max"] == 220000
    pay = extract_salary(
        {
            "description": "Pay range $180k-$220k plus equity",
            "raw_data": {"compensation": _interval_comp("FOOBAR", 180000, 180000)},
        }
    )
    assert pay["min"] == 180000
    assert pay["max"] == 220000


def test_mixed_currency_ranges_are_not_usd():
    for text in (
        "Compensation $100000-C$150000",
        "Compensation $100000-£80000",
        "Compensation USD$140000-CAD$200000",
    ):
        pay = extract_salary({"description": text})
        assert pay["min"] is None
        assert pay["max"] is None
        assert pay["display"] == "N/A"


def _score_processor(tmp_path) -> JobProcessor:
    mock_file = tmp_path / "applied_jobs.json"
    mock_file.write_text("[]")
    return JobProcessor(
        config_input={"applied_jobs_path": str(mock_file)},
        config_override={
            "filtering": {"max_years_experience": 5, "strict_mode": False},
            "titles": {"high_priority": [], "neutral": [], "exclude": []},
            "tiered_skills": {"tier1": [], "tier2": [], "tier3": []},
            "restrictions": {"enabled": False},
        },
    )


def _base_job(job_id: str, raw_data=None, description: str = "") -> dict:
    job = {
        "id": job_id,
        "title": "Dev",
        "company": "C",
        "location": "R",
        "url": "u",
        "description": description,
    }
    if raw_data is not None:
        job["raw_data"] = raw_data
    return job


def test_processor_salary_bump(tmp_path):
    processor = _score_processor(tmp_path)
    paid = {
        "compensationTiers": [
            {
                "components": [
                    {
                        "compensationType": "Salary",
                        "minValue": 200000,
                        "maxValue": 200000,
                        "interval": "1 YEAR",
                    }
                ]
            }
        ]
    }
    results = processor._evaluate_and_score(
        [
            _base_job("with_pay", {"compensation": paid}),
            _base_job("no_pay"),
        ]
    )
    by_id = {job["id"]: job for job in results}
    # Missing date_posted still gets the +50 freshness boost on both jobs.
    assert by_id["with_pay"]["score"] - by_id["no_pay"]["score"] == 200
    assert by_id["with_pay"]["salary_min"] == 200000
    assert by_id["with_pay"]["salary_max"] == 200000
    assert by_id["with_pay"]["salary_display"] == "$200k"
    assert by_id["no_pay"]["salary_min"] is None
    assert by_id["no_pay"]["salary_max"] is None
    assert by_id["no_pay"]["salary_display"] == "N/A"


def test_processor_does_not_bump_funding_or_stipend(tmp_path):
    processor = _score_processor(tmp_path)
    results = processor._evaluate_and_score(
        [
            _base_job("funding", description=BEDROCK_PLAIN),
            _base_job("stipend", description=VULTR_PLAIN),
            _base_job("no_pay"),
        ]
    )
    by_id = {job["id"]: job for job in results}
    assert by_id["funding"]["salary_display"] == "N/A"
    assert by_id["funding"]["score"] == by_id["no_pay"]["score"]
    assert by_id["stipend"]["salary_min"] == 80000
    assert by_id["stipend"]["salary_max"] == 95000
    assert by_id["stipend"]["salary_display"] == "$87k"
    assert by_id["stipend"]["score"] - by_id["no_pay"]["score"] == 87


def test_processor_keeps_unknown_and_foreign_currency_leads(tmp_path):
    processor = _score_processor(tmp_path)
    cad = {
        "compensationTiers": [
            {
                "components": [
                    {
                        "compensationType": "Salary",
                        "minValue": 215000,
                        "maxValue": 385000,
                        "interval": "1 YEAR",
                        "currencyCode": "CAD",
                    }
                ]
            }
        ]
    }
    results = processor._evaluate_and_score(
        [
            _base_job("unknown"),
            _base_job("cad", {"compensation": cad}),
            _base_job("gbp", description="Salary £80,000 - £95,000 per year"),
            _base_job("usd", {"compensation": ASHBY_COMP}),
        ]
    )
    by_id = {job["id"]: job for job in results}
    assert set(by_id) == {"unknown", "cad", "gbp", "usd"}
    assert by_id["unknown"]["salary_display"] == "N/A"
    assert by_id["cad"]["salary_min"] is None
    assert by_id["cad"]["salary_display"] == "N/A"
    assert by_id["gbp"]["salary_min"] is None
    assert by_id["gbp"]["salary_display"] == "N/A"
    assert by_id["usd"]["salary_min"] == 224000
    assert by_id["usd"]["salary_max"] == 264000
    assert by_id["usd"]["salary_display"] == "$244k"
    assert by_id["unknown"]["score"] == by_id["cad"]["score"] == by_id["gbp"]["score"]


def test_lever_salary_range():
    pay = extract_salary(
        {
            "raw_data": {
                "salaryRange": {
                    "min": 179000,
                    "max": 216000,
                    "currency": "USD",
                    "interval": "per-year-salary",
                }
            }
        }
    )
    assert pay["min"] == 179000
    assert pay["max"] == 216000
    assert pay["display"] == "$197k"


def test_lever_per_hour_wage():
    pay = extract_salary(
        {
            "raw_data": {
                "salaryRange": {
                    "min": 66,
                    "max": 84,
                    "currency": "USD",
                    "interval": "per-hour-wage",
                }
            }
        }
    )
    assert pay["min"] == 137280
    assert pay["max"] == 174720
    assert pay["display"] == "$156k"


def test_cad_structured_does_not_fallback_to_ambiguous_dollar_text():
    cad = {
        "compensationTiers": [
            {
                "components": [
                    {
                        "compensationType": "Salary",
                        "minValue": 215000,
                        "maxValue": 385000,
                        "interval": "1 YEAR",
                        "currencyCode": "CAD",
                    }
                ]
            }
        ],
        "scrapeableCompensationSalarySummary": "$215,000 - $385,000",
        "compensationTierSummary": "$215000-$385000",
    }
    pay = extract_salary(
        {
            "description": "Compensation $215,000-$385,000",
            "raw_data": {"compensation": cad},
        }
    )
    assert pay["min"] is None
    assert pay["max"] is None
    assert pay["display"] == "N/A"


def test_cad_structured_allows_explicit_usd_text():
    cad = {
        "compensationTiers": [
            {
                "components": [
                    {
                        "compensationType": "Salary",
                        "minValue": 215000,
                        "maxValue": 385000,
                        "interval": "1 YEAR",
                        "currencyCode": "CAD",
                    }
                ]
            }
        ]
    }
    pay = extract_salary(
        {
            "description": "US Salary Range $146,000 - $194,000 USD",
            "raw_data": {"compensation": cad},
        }
    )
    assert pay["min"] == 146000
    assert pay["max"] == 194000
    assert pay["display"] == "$170k"


def test_signing_bonus_and_relocation_ranges_are_not_salary():
    pay = extract_salary({"description": "signing bonus $25000-$40000"})
    assert pay["display"] == "N/A"
    pay = extract_salary({"description": "relocation $25000-$40000"})
    assert pay["display"] == "N/A"
    pay = extract_salary(
        {"description": "Compensation $136,000-$160,500 a year + Bonus"}
    )
    assert pay["min"] == 136000
    assert pay["max"] == 160500


def _interval_comp(interval: str, low: float, high: float) -> dict:
    return {
        "compensationTiers": [
            {
                "components": [
                    {
                        "compensationType": "Salary",
                        "minValue": low,
                        "maxValue": high,
                        "interval": interval,
                        "currencyCode": "USD",
                    }
                ]
            }
        ]
    }


def test_biweekly_and_semi_monthly_intervals():
    pay = extract_salary(
        {"raw_data": {"compensation": _interval_comp("BIWEEKLY", 3000, 3000)}}
    )
    assert pay["min"] == 78000
    assert pay["max"] == 78000
    pay = extract_salary(
        {"raw_data": {"compensation": _interval_comp("SEMI_MONTHLY", 5000, 5000)}}
    )
    assert pay["min"] == 120000
    assert pay["max"] == 120000
    pay = extract_salary(
        {"raw_data": {"compensation": _interval_comp("1 WEEK", 3000, 3000)}}
    )
    assert pay["min"] == 156000


def test_suffix_does_not_consume_base_or_minimum_letters():
    pay = extract_salary({"description": "Base salary $160,000 base salary"})
    assert pay["min"] == 160000
    assert pay["max"] == 160000
    pay = extract_salary({"description": "Compensation $100,000 minimum salary"})
    assert pay["min"] == 100000
    pay = extract_salary(
        {"description": "Compensation $80,000 - $95,000 Final compensation will vary"}
    )
    assert pay["min"] == 80000
    assert pay["max"] == 95000
    assert pay["display"] == "$87k"


def test_nonfinite_amounts_are_unknown():
    pay = extract_salary(
        {
            "raw_data": {
                "compensation": _interval_comp("1 YEAR", float("nan"), float("inf"))
            }
        }
    )
    assert pay["min"] is None
    assert pay["max"] is None
    assert pay["display"] == "N/A"


def test_adjacent_funding_does_not_hide_salary():
    pay = extract_salary(
        {"description": "Raised $350 million. Salary $150k-$180k"}
    )
    assert pay["min"] == 150000
    assert pay["max"] == 180000
    assert pay["display"] == "$165k"
