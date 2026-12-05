import logging
from utils.schemas import JobListing

def test_job_listing_sanitization():
    """Test that HTML is stripped and whitespace is trimmed from all fields."""
    job = JobListing(
        id="gh_test_123",
        title="  Software Engineer  ",
        company="<b>Google</b>",
        url="https://jobs.google.com/123",
        location="  Remote (NYC)  ",
        description="<p>Help us build the future.</p>"
    )
    job.sanitize()
    
    assert job.title == "Software Engineer"
    assert job.company == "Google"
    assert job.location == "Remote (NYC)"
    assert job.description == "Help us build the future."

def test_job_listing_validation_success():
    """Test that a complete job record passes validation."""
    valid_data = {
        "id": "lever_456",
        "title": "Product Designer",
        "company": "Figma",
        "url": "https://figma.com/jobs/456"
    }
    job = JobListing(**valid_data)
    assert job.is_valid() is True

def test_job_listing_validation_failure(caplog):
    """Test that missing required fields trigger validation failure and explicit logging."""
    with caplog.at_level(logging.WARNING):
        # Missing company and url
        invalid_job = JobListing(
            id="ashby_789",
            title="Ghost Developer",
            company="",
            url=""
        )
        assert invalid_job.is_valid() is False
        
        # Check for explicit warning in logs
        assert "Validation Failed - Dropped Job Record" in caplog.text
        assert "Missing fields: ['company', 'url']" in caplog.text

def test_job_listing_from_dict_extra_fields():
    """Test that JobListing.from_dict ignores unexpected fields (resilience)."""
    data = {
        "id": "gh_1",
        "title": "Engineer",
        "company": "Test",
        "url": "http://test.com",
        "extra_garbage": "should be ignored",
        "keywords_matched": ["python"]
    }
    job = JobListing.from_dict(data)
    assert job.is_valid() is True
    assert job.title == "Engineer"
    # Check that extra fields are not present on the object
    assert not hasattr(job, "extra_garbage")
    assert not hasattr(job, "keywords_matched")


def test_job_listing_keeps_source_active_and_checked_at():
    job = JobListing.from_dict({
        "id": "gh_1",
        "title": "Engineer",
        "company": "Test",
        "url": "http://test.com",
        "source_active": False,
        "source_checked_at": "2026-09-06T18:00:00+00:00",
        "status": "Applied",
    })
    assert job.source_active is False
    assert job.source_checked_at == "2026-09-06T18:00:00+00:00"
    assert job.status == "Applied"
    dumped = job.to_dict()
    assert dumped["source_active"] is False
    assert dumped["source_checked_at"] == "2026-09-06T18:00:00+00:00"

def test_job_listing_raw_data_memory_isolation():
    """Verify that distinct instances do not share the same raw_data dictionary in memory."""
    job1 = JobListing(id="1", title="A", company="B", url="C")
    job2 = JobListing(id="2", title="X", company="Y", url="Z")
    
    # Mutate job1's raw data
    job1.raw_data["test_key"] = "contaminated"
    
    # Assert job2 remains pristine (proves field(default_factory=dict) works)
    assert "test_key" not in job2.raw_data

def test_job_listing_to_dict():
    """Test correctly converting schema to dict for JSON serialization."""
    job_data = {
        "id": "test_id",
        "title": "Test Title",
        "company": "Test Company",
        "url": "http://test.com"
    }
    job = JobListing(**job_data)
    d = job.to_dict()
    assert d["id"] == "test_id"
    assert d["title"] == "Test Title"
    assert isinstance(d, dict)


def _canonical_job_dict(**overrides):
    job = {
        "id": "gh_test_1",
        "title": "Software Engineer",
        "company": "TestCorp",
        "url": "http://test.com/1",
        "location": "Costa Mesa, CA",
        "description": "<p>Build software.</p>",
        "date_posted": "2026-01-15 03:00 PM",
        "date_posted_iso": "2026-01-15T20:00:00+00:00",
        "date_posted_source": "first_published",
        "first_seen": "2026-08-01T00:00:00+00:00",
        "fetch_date": "2026-09-06T18:00:00+00:00",
        "source": "greenhouse",
        "score": 42,
        "salary_min": "180000",
        "salary_max": 200000,
        "salary_display": "$180k–$200k",
        "status": "Saved",
        "is_applied": False,
        "applied_at": None,
        "is_ghost": False,
        "saved": True,
        "is_saved": True,
        "cv_status": "Tailored",
        "cv_yaml_path": "/tmp/cv.yaml",
        "cv_pdf_path": "/tmp/cv.pdf",
        "cv_path": "/tmp/cv.pdf",
        "notes": "follow up",
        "date_applied": "2026-08-02T00:00:00+00:00",
        "matched_projects": [{"name": "LineSight", "hits": ["SCADA"]}],
        "raw_data": {"id": 1, "content": "<b>ATS HTML</b>"},
        "untrusted_extra": "drop me",
    }
    job.update(overrides)
    return job


def test_from_dict_persists_canonical_fields_and_drops_untrusted():
    raw_data = {"id": 1, "content": "<b>ATS HTML</b>"}
    job = JobListing.from_dict(_canonical_job_dict(raw_data=raw_data))
    job.sanitize()
    dumped = job.to_dict()

    assert dumped["salary_min"] == 180000
    assert dumped["salary_max"] == 200000
    assert dumped["salary_display"] == "$180k–$200k"
    assert dumped["date_posted_iso"] == "2026-01-15T20:00:00+00:00"
    assert dumped["date_posted_source"] == "first_published"
    assert dumped["first_seen"] == "2026-08-01T00:00:00+00:00"
    assert dumped["status"] == "Saved"
    assert dumped["is_applied"] is False
    assert dumped["is_ghost"] is False
    assert dumped["saved"] is True
    assert dumped["notes"] == "follow up"
    assert dumped["cv_pdf_path"] == "/tmp/cv.pdf"
    assert dumped["source"] == "greenhouse"
    assert dumped["raw_data"] == raw_data
    assert dumped["raw_data"]["content"] == "<b>ATS HTML</b>"
    assert "untrusted_extra" not in dumped
    assert job.is_valid() is True


def test_unknown_location_is_not_fabricated_remote():
    job = JobListing.from_dict(
        {
            "id": "loc-1",
            "title": "Engineer",
            "company": "Test",
            "url": "http://test.com/loc-1",
            "location": None,
        }
    )
    job.sanitize()
    assert job.location == "Unknown"
    assert job.location != "Remote"
    assert job.is_valid() is True

    blank = JobListing.from_dict(
        {
            "id": "loc-2",
            "title": "Engineer",
            "company": "Test",
            "url": "http://test.com/loc-2",
            "location": "   ",
        }
    )
    blank.sanitize()
    assert blank.location == "Unknown"
    assert blank.is_valid() is True


def test_unknown_publication_stays_none():
    job = JobListing.from_dict(
        {
            "id": "date-1",
            "title": "Engineer",
            "company": "Test",
            "url": "http://test.com/date-1",
            "date_posted": "",
            "date_posted_iso": None,
            "date_posted_source": "",
        }
    )
    job.sanitize()
    dumped = job.to_dict()
    assert dumped["date_posted"] is None
    assert dumped["date_posted_iso"] is None
    assert dumped["date_posted_source"] is None
