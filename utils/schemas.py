from dataclasses import dataclass, asdict, field
import logging
import re
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

UNKNOWN_LOCATION = "Unknown"
UNKNOWN_SOURCE = "Unknown"
UNKNOWN_SALARY_DISPLAY = "N/A"
_HTML_TAG_RE = re.compile(r"<[^>]*>")


def _clean_html(text: Any) -> str:
    if text is None or text == "":
        return ""
    return _HTML_TAG_RE.sub("", str(text)).replace("\n", " ").strip()


def _blank_to_none(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _optional_int(value: Any) -> Optional[int]:
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(round(value))
    try:
        return int(round(float(str(value).replace(",", "").strip())))
    except (TypeError, ValueError):
        return None


def _optional_bool(value: Any) -> Optional[bool]:
    if isinstance(value, bool):
        return value
    return None


def _default_restriction() -> Dict[str, Any]:
    return {"restricted": False, "reason": None}


@dataclass
class JobListing:
    """Canonical persisted job record.

    from_dict keeps only these fields; untrusted extras are dropped.
    Unknown publication is None (never scrape-now). Unknown location is
    "Unknown" (never fabricated Remote). raw_data is the unmodified ATS object.
    """

    id: str
    title: str
    company: str
    url: str
    location: Optional[str] = UNKNOWN_LOCATION
    description: Optional[str] = ""
    date_posted: Optional[str] = None
    date_posted_iso: Optional[str] = None
    date_posted_source: Optional[str] = None
    first_seen: Optional[str] = None
    source: Optional[str] = UNKNOWN_SOURCE
    score: float = 0.0
    match_reason: Optional[str] = ""
    matched_tiers: Optional[Dict[str, Any]] = field(default_factory=dict)
    matched_projects: Optional[list] = field(default_factory=list)
    salary_min: Optional[int] = None
    salary_max: Optional[int] = None
    salary_display: Optional[str] = UNKNOWN_SALARY_DISPLAY
    restriction_data: Optional[Dict[str, Any]] = field(default_factory=_default_restriction)
    fetch_date: Optional[str] = None
    status: Optional[str] = None
    is_applied: Optional[bool] = None
    applied_at: Optional[str] = None
    is_ghost: Optional[bool] = None
    saved: Optional[bool] = None
    is_saved: Optional[bool] = None
    cv_status: Optional[str] = None
    cv_yaml_path: Optional[str] = None
    cv_pdf_path: Optional[str] = None
    cv_path: Optional[str] = None
    notes: Optional[str] = None
    date_applied: Optional[str] = None
    source_active: Optional[bool] = None
    source_checked_at: Optional[str] = None
    repost_of: Optional[str] = None
    reposted_as: Optional[str] = None
    raw_data: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "JobListing":
        valid_fields = {name for name in cls.__dataclass_fields__}
        filtered = {key: value for key, value in data.items() if key in valid_fields}
        return cls(**filtered).normalize()

    def is_valid(self) -> bool:
        required_fields = ["id", "title", "company", "url"]
        missing = [name for name in required_fields if not getattr(self, name)]
        if missing:
            logger.warning(
                f"Validation Failed - Dropped Job Record. Missing fields: {missing}. "
                f"Data: {self.id} | {self.title}"
            )
            return False
        return True

    def sanitize(self) -> "JobListing":
        self.title = _clean_html(self.title)
        self.company = _clean_html(self.company)
        self.location = _clean_html(self.location) or UNKNOWN_LOCATION
        if self.description:
            self.description = _clean_html(self.description)
        return self.normalize()

    def normalize(self) -> "JobListing":
        self._normalize_publication()
        self._normalize_salary()
        self._normalize_user_fields()
        self._normalize_source()
        self._normalize_repost_links()
        self._normalize_containers()
        return self

    def _normalize_publication(self) -> None:
        self.date_posted = _blank_to_none(self.date_posted)
        self.date_posted_iso = _blank_to_none(self.date_posted_iso)
        self.date_posted_source = _blank_to_none(self.date_posted_source)
        self.first_seen = _blank_to_none(self.first_seen)
        self.fetch_date = _blank_to_none(self.fetch_date)
        self.source = _blank_to_none(self.source) or UNKNOWN_SOURCE

    def _normalize_salary(self) -> None:
        self.salary_min = _optional_int(self.salary_min)
        self.salary_max = _optional_int(self.salary_max)
        display = _blank_to_none(self.salary_display)
        self.salary_display = display or UNKNOWN_SALARY_DISPLAY
        try:
            self.score = float(self.score or 0.0)
        except (TypeError, ValueError):
            self.score = 0.0

    def _normalize_user_fields(self) -> None:
        self.status = _blank_to_none(self.status)
        self.applied_at = _blank_to_none(self.applied_at)
        self.date_applied = _blank_to_none(self.date_applied)
        self.cv_status = _blank_to_none(self.cv_status)
        self.cv_yaml_path = _blank_to_none(self.cv_yaml_path)
        self.cv_pdf_path = _blank_to_none(self.cv_pdf_path)
        self.cv_path = _blank_to_none(self.cv_path)
        self.notes = _blank_to_none(self.notes)
        self.is_applied = _optional_bool(self.is_applied)
        self.is_ghost = _optional_bool(self.is_ghost)
        self.saved = _optional_bool(self.saved)
        self.is_saved = _optional_bool(self.is_saved)

    def _normalize_source(self) -> None:
        self.source_active = _optional_bool(self.source_active)
        self.source_checked_at = _blank_to_none(self.source_checked_at)

    def _normalize_repost_links(self) -> None:
        self.repost_of = _blank_to_none(self.repost_of)
        self.reposted_as = _blank_to_none(self.reposted_as)

    def _normalize_containers(self) -> None:
        if not isinstance(self.raw_data, dict):
            self.raw_data = {}
        if not isinstance(self.matched_tiers, dict):
            self.matched_tiers = {}
        if not isinstance(self.matched_projects, list):
            self.matched_projects = []
        if not isinstance(self.restriction_data, dict):
            self.restriction_data = _default_restriction()

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)
