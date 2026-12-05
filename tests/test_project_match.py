import sys
from pathlib import Path

root_dir = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root_dir))

from processor import JobProcessor
from utils import project_match
from utils.project_match import match_projects
from utils.schemas import JobListing

TIER1 = ["Python", "React", "FastAPI"]
TIER2 = ["TimescaleDB", "Backend"]
TIER3 = ["PLC", "SCADA", "OEE", "Ignition", "OPC UA"]

LINESIGHT = {
    "name": "LineSight — AI Factory Analytics Platform",
    "text": "LineSight PLC SCADA OEE factory analytics MES",
}
NEUROPILOT = {
    "name": "NeuroPilot (Brain-Computer Interface Framework)",
    "text": "NeuroPilot Python React FastAPI BCI dashboard",
}
SPACEXAI = {
    "name": "SpaceXAI — Controls Engineering Intern",
    "text": "SpaceXAI Controls Engineering Intern Ignition OPC UA SCADA",
}

SCADA_JD = {
    "id": "scada",
    "title": "SCADA Software Engineer",
    "description": "Build plant SCADA and PLC integrations for OEE.",
    "raw_data": {},
}
FLUIDSTACK_JD = {
    "id": "fluidstack",
    "title": "Datacenter Controls Engineer",
    "description": "Fluidstack GPU cloud. Ignition and OPC UA for site controls.",
    "raw_data": {"descriptionPlain": "Hyperscale datacenter automation."},
}


def _set_clusters(monkeypatch, clusters):
    monkeypatch.setattr(project_match, "_CLUSTERS", clusters)


def test_linesight_matches_scada_jd(monkeypatch):
    _set_clusters(monkeypatch, [LINESIGHT, NEUROPILOT])
    matched = match_projects(SCADA_JD, TIER1, TIER2, TIER3)
    names = [item["name"] for item in matched]
    assert LINESIGHT["name"] in names
    assert any("SCADA" in item["hits"] or "PLC" in item["hits"] for item in matched)


def test_short_tokens_need_word_boundaries():
    from utils.project_match import skill_in_text
    assert not skill_in_text("ot", "both not about python")
    assert not skill_in_text("tia", "spatial statistical potential")
    assert skill_in_text("ot", "OT and SCADA")
    assert skill_in_text("scada", "Build the SCADA stack")
    assert skill_in_text("historian", "Own the historians and event flows")


def test_neuropilot_does_not_match_scada_jd(monkeypatch):
    _set_clusters(monkeypatch, [LINESIGHT, NEUROPILOT])
    matched = match_projects(SCADA_JD, TIER1, TIER2, TIER3)
    names = [item["name"] for item in matched]
    assert NEUROPILOT["name"] not in names


def test_spacexai_matches_fluidstack_jd(monkeypatch):
    _set_clusters(monkeypatch, [SPACEXAI, NEUROPILOT])
    matched = match_projects(FLUIDSTACK_JD, TIER1, TIER2, TIER3)
    assert any(item["name"] == SPACEXAI["name"] for item in matched)
    hits = next(item["hits"] for item in matched if item["name"] == SPACEXAI["name"])
    assert "Ignition" in hits or "OPC UA" in hits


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


def _base_job(job_id: str) -> dict:
    return {
        "id": job_id,
        "title": "Dev",
        "company": "C",
        "location": "R",
        "url": "u",
        "description": "",
    }


def test_processor_project_bump(tmp_path, monkeypatch):
    def fake_match(job, tier1, tier2, tier3):
        if job["id"] == "with_project":
            return [{"name": "LineSight", "hits": ["SCADA"]}]
        return []

    monkeypatch.setattr("processor.match_projects", fake_match)
    processor = _score_processor(tmp_path)
    results = processor._evaluate_and_score(
        [_base_job("with_project"), _base_job("no_project")]
    )
    by_id = {job["id"]: job for job in results}
    # Missing date_posted still gets the +50 freshness boost on both jobs.
    assert by_id["with_project"]["score"] - by_id["no_project"]["score"] == 30
    assert by_id["with_project"]["matched_projects"] == [
        {"name": "LineSight", "hits": ["SCADA"]}
    ]
    assert by_id["no_project"]["matched_projects"] == []


def test_job_listing_from_dict_keeps_matched_projects():
    job = JobListing.from_dict(
        {
            "id": "1",
            "title": "Engineer",
            "company": "Test",
            "url": "http://test.com",
            "matched_projects": [{"name": "LineSight", "hits": ["SCADA"]}],
            "salary_min": 180000,
        }
    )
    assert job.matched_projects == [{"name": "LineSight", "hits": ["SCADA"]}]
    assert job.salary_min == 180000
