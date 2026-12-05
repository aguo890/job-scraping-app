from pathlib import Path
from dataclasses import replace
from difflib import SequenceMatcher
import json
from datetime import datetime, timedelta
import pytz
from dateutil import parser
import re
import logging
import os

logger = logging.getLogger(__name__)
# Base directory for absolute path resolution
BASE_DIR = Path(__file__).resolve().parent
from utils.location_filter import is_us_or_remote
from utils.project_match import match_projects, skill_in_text
from utils.salary import extract_salary
from utils.smart_filter import RestrictionEngine
from utils.harvest import coerce_harvest, reconcile_source_active

PROJECT_MATCH_POINTS = 30
PROJECT_MATCH_CAP = 120
GOLD_TICKET_STATUSES = ('Applied', 'Saved', 'Interviewing', 'Offer')
GOLD_USER_FIELDS = ('status', 'is_applied', 'applied_at', 'is_ghost')
TRACKING_PRESERVE_FIELDS = (
    'saved',
    'is_saved',
    'cv_status',
    'cv_yaml_path',
    'cv_pdf_path',
    'cv_path',
    'notes',
)
FRESH_SCRAPE_FIELDS = (
    'score',
    'matched_tiers',
    'matched_projects',
    'salary_min',
    'salary_max',
    'salary_display',
    'description',
    'raw_data',
    'date_posted',
    'date_posted_iso',
    'date_posted_source',
    'restriction_data',
    'fetch_date',
    'title',
    'location',
    'url',
    'company',
    'source',
)
TRUTHFUL_DATE_SOURCES = frozenset({
    'first_published',
    'created_at',
    'publishedAt',
    'publishedDate',
    'createdAt',
    # Workday cxs detail payload (2026-12-05)
    'startDate',
    # Amazon.jobs search.json (2026-12-05)
    'posted_date',
    # SmartRecruiters postings API (2026-12-05)
    'releasedDate',
    # Oracle Recruiting Cloud CX (2026-12-05 detail + list)
    'ExternalPostedStartDate',
    'PostedDate',
    # Microsoft Eightfold PCSX search/detail (2026-12-05)
    'postedTs',
    # Phenom portals: real publication instant (2026-12-05, platforms handoff)
    'postedDate',
})
PROTECTED_STATUSES = frozenset({
    'Applied',
    'Saved',
    'Interviewing',
    'Offer',
    'Rejected',
    'Hidden',
    'Applied (Closed)',
})
APPLIED_STATUSES = frozenset({'Applied', 'Interviewing', 'Offer'})
EASTERN_TZ = pytz.timezone('US/Eastern')
POSTED_DISPLAY_FMT = '%Y-%m-%d %I:%M %p'
DISPLAY_POSTED_RE = re.compile(r'^\d{4}-\d{2}-\d{2} \d{1,2}:\d{2} [AP]M$')
DATE_ONLY_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
FRESHNESS_WINDOW = timedelta(hours=24)
FUTURE_SLACK = timedelta(days=1)
EPOCH_MS_CUTOFF = 1e11
_PARSE_ERRORS = (ValueError, OverflowError, TypeError, OSError)
if hasattr(parser, 'ParserError'):
    _PARSE_ERRORS = _PARSE_ERRORS + (parser.ParserError,)

# --- Repost / sibling detection (state-merge, additive) ---
# A dead posting often returns under a brand-new ATS req id, so id-based merge
# cannot link the rows and dashboards can miss the reviving posting. Match the
# new title against dead (source_active=False) rows of the same company only.
REPOST_SIMILARITY_THRESHOLD = 0.85
MAX_DEAD_ROWS_PER_COMPANY = 200
REPOST_LEVEL_TOKENS = frozenset({
    'i', 'ii', 'iii', 'iv', 'v', 'vi',
    'senior', 'sr', 'junior', 'jr', 'lead',
    'staff', 'principal', 'associate', 'mid', 'entry', 'level',
})
_NON_ALNUM_RE = re.compile(r'[^0-9a-z]+')


def normalize_title_for_repost(title) -> str:
    """Casefold a title and strip punctuation, digits and level tokens."""
    text = _NON_ALNUM_RE.sub(' ', str(title or '').casefold())
    tokens = [
        token
        for token in text.split()
        if token not in REPOST_LEVEL_TOKENS and not token.isdigit()
    ]
    return ' '.join(tokens)


def find_repost_of(title, dead_jobs) -> dict | None:
    """Return the dead row whose title best matches `title`, else None.

    Normalized exact match wins; otherwise the closest title needs a
    difflib ratio at or above REPOST_SIMILARITY_THRESHOLD.
    """
    target = normalize_title_for_repost(title)
    if not target:
        return None
    best_job = None
    best_ratio = 0.0
    for job in dead_jobs or []:
        candidate = normalize_title_for_repost(job.get('title'))
        if not candidate:
            continue
        if candidate == target:
            return job
        ratio = SequenceMatcher(None, target, candidate).ratio()
        if ratio > best_ratio:
            best_job, best_ratio = job, ratio
    if best_ratio >= REPOST_SIMILARITY_THRESHOLD:
        return best_job
    return None


def _company_key(job: dict) -> str:
    return str(job.get('company') or '').strip().casefold()


def _harvests_with_checked_at(harvest_results) -> list:
    now = _utcnow().isoformat()
    harvests = []
    for row in harvest_results or []:
        harvest = coerce_harvest(row)
        if harvest is None:
            continue
        if harvest.ok and not harvest.checked_at:
            harvest = replace(harvest, checked_at=now)
        harvests.append(harvest)
    return harvests


def _is_gold(job: dict) -> bool:
    return job.get('status') in GOLD_TICKET_STATUSES


def _tracking_is_applied(meta: dict) -> bool:
    if not meta:
        return False
    if meta.get('is_applied') is True:
        return True
    return meta.get('status') in APPLIED_STATUSES


def _tracking_is_protected(meta: dict) -> bool:
    if not meta:
        return False
    if meta.get('saved') or meta.get('is_saved'):
        return True
    if _tracking_is_applied(meta):
        return True
    if meta.get('status') in PROTECTED_STATUSES:
        return True
    if meta.get('cv_pdf_path') or meta.get('cv_yaml_path') or meta.get('cv_path'):
        return True
    cv_status = meta.get('cv_status')
    return bool(cv_status and cv_status not in ('Generic', None, ''))


def _job_is_protected(job: dict, tracking: dict | None = None) -> bool:
    if _is_gold(job):
        return True
    if job.get('saved') or job.get('is_saved'):
        return True
    if job.get('cv_pdf_path') or job.get('cv_yaml_path') or job.get('cv_path'):
        return True
    meta = (tracking or {}).get(job.get('id'), {})
    return _tracking_is_protected(meta if isinstance(meta, dict) else {})


def _merge_gold(existing: dict, fresh: dict) -> dict:
    merged = dict(existing)
    for key in FRESH_SCRAPE_FIELDS:
        if key not in fresh:
            continue
        merged[key] = fresh[key]
    for key in GOLD_USER_FIELDS:
        if key in existing:
            merged[key] = existing[key]
    return merged


def _utcnow() -> datetime:
    return datetime.now(pytz.utc)


def _to_iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.astimezone(pytz.utc).isoformat()


def _to_display(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.astimezone(EASTERN_TZ).strftime(POSTED_DISPLAY_FMT)


def _from_epoch(value: float) -> datetime | None:
    timestamp = value / 1000.0 if value > EPOCH_MS_CUTOFF else float(value)
    try:
        return datetime.fromtimestamp(timestamp, tz=pytz.utc)
    except (OSError, OverflowError, ValueError):
        return None


def _parse_publication_text(text: str) -> datetime | None:
    try:
        if DISPLAY_POSTED_RE.match(text):
            parsed_display = parser.parse(text)
            if parsed_display.tzinfo is not None:
                return parsed_display.astimezone(pytz.utc)
            return EASTERN_TZ.localize(parsed_display).astimezone(pytz.utc)
        if DATE_ONLY_RE.match(text):
            naive = datetime.strptime(text, '%Y-%m-%d')
            return EASTERN_TZ.localize(naive).astimezone(pytz.utc)
        parsed = parser.parse(text)
    except _PARSE_ERRORS:
        return None
    if parsed.tzinfo is None:
        parsed = pytz.utc.localize(parsed)
    return parsed.astimezone(pytz.utc)


def _parse_publication(value) -> datetime | None:
    if value in (None, ''):
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return pytz.utc.localize(value)
        return value.astimezone(pytz.utc)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return _from_epoch(value)
    text = str(value).strip()
    if not text:
        return None
    if text.isdigit():
        return _from_epoch(int(text))
    return _parse_publication_text(text)


def _publication_dt(job: dict | None) -> datetime | None:
    if not job:
        return None
    return _parse_publication(job.get('date_posted_iso')) or _parse_publication(
        job.get('date_posted')
    )


def _pick_publication(
    existing_dt: datetime | None, fresh_dt: datetime | None
) -> datetime | None:
    if existing_dt is None:
        return fresh_dt
    if fresh_dt is None or fresh_dt >= existing_dt:
        return existing_dt
    return fresh_dt


def _resolve_first_seen(existing: dict | None, fallback_iso: str | None) -> str:
    if existing:
        seen = existing.get('first_seen')
        if _parse_publication(seen) is not None:
            return seen
        fetched = existing.get('fetch_date')
        if _parse_publication(fetched) is not None:
            return fetched
    return fallback_iso or _utcnow().isoformat()


def _has_truthful_source(job: dict | None) -> bool:
    if not job:
        return False
    return job.get('date_posted_source') in TRUTHFUL_DATE_SOURCES


def _is_naive_display(value) -> bool:
    return isinstance(value, str) and bool(DISPLAY_POSTED_RE.match(value.strip()))


def _canonical_posted(job: dict, dt: datetime) -> str:
    raw = job.get('date_posted_iso') or job.get('date_posted')
    parsed = _parse_publication(raw)
    if parsed is not None and not _is_naive_display(raw):
        return _to_iso(parsed)
    return _to_iso(dt)


def _clear_publication(merged: dict) -> None:
    merged['date_posted'] = None
    merged['date_posted_iso'] = None
    merged['date_posted_source'] = None


def _stabilize_dates(merged: dict, existing: dict, fresh: dict) -> dict:
    existing_dt = _publication_dt(existing)
    fresh_dt = _publication_dt(fresh)
    fetch_iso = fresh.get('fetch_date') or merged.get('fetch_date')
    merged['fetch_date'] = fetch_iso
    merged['first_seen'] = _resolve_first_seen(existing, fetch_iso)

    if fresh_dt is None:
        if _has_truthful_source(existing) and existing_dt is not None:
            merged['date_posted'] = _canonical_posted(existing, existing_dt)
            merged['date_posted_iso'] = existing.get('date_posted_iso') or _to_iso(
                existing_dt
            )
            merged['date_posted_source'] = existing.get('date_posted_source')
        else:
            _clear_publication(merged)
        return merged

    picked = _pick_publication(existing_dt, fresh_dt)
    keep_existing = existing_dt is not None and picked == existing_dt
    if keep_existing and (_has_truthful_source(existing) or not _has_truthful_source(fresh)):
        merged['date_posted'] = _canonical_posted(existing, existing_dt)
        merged['date_posted_iso'] = existing.get('date_posted_iso') or _to_iso(
            existing_dt
        )
        merged['date_posted_source'] = (
            existing.get('date_posted_source') or fresh.get('date_posted_source')
        )
        return merged
    merged['date_posted'] = _to_iso(picked)
    merged['date_posted_iso'] = _to_iso(picked)
    merged['date_posted_source'] = fresh.get('date_posted_source')
    return merged


def _overlay_tracking(job: dict, tracking: dict) -> dict:
    meta = tracking.get(job.get('id')) if tracking else None
    if not isinstance(meta, dict) or not meta:
        return job
    out = dict(job)
    if meta.get('saved'):
        out['saved'] = True
    if meta.get('is_saved'):
        out['is_saved'] = True
    for key in ('cv_status', 'cv_pdf_path', 'cv_yaml_path', 'cv_path', 'notes'):
        if meta.get(key):
            out[key] = meta[key]
    if _tracking_is_applied(meta):
        out['is_applied'] = True
        out['status'] = meta.get('status') if meta.get('status') in APPLIED_STATUSES else 'Applied'
        if meta.get('applied_at'):
            out['applied_at'] = meta['applied_at']
        return out
    status = meta.get('status')
    if status in PROTECTED_STATUSES:
        out['status'] = status
    return out


def _merge_seen(existing: dict, fresh: dict) -> dict:
    merged = dict(existing)
    merged.update(fresh)
    for key in TRACKING_PRESERVE_FIELDS:
        if key in existing:
            merged[key] = existing[key]
    return merged


def _sort_jobs(jobs: list) -> list:
    return sorted(jobs, key=lambda job: job.get('score', 0), reverse=True)


class JobProcessor:
    def __init__(self, config_input, config_override=None):
        # RESILIENT INIT: Handle dict (from main.py) or str path
        if isinstance(config_input, dict):
            self.config = config_input
        else:
            with open(config_input, 'r') as f:
                import yaml
                self.config = yaml.safe_load(f)
        
        # [AI CONTEXT]: Inject mock config parameters (for unit testing) 
        # specifically to allow deterministic testing of tiered weights.
        if config_override:
            if not isinstance(self.config, dict):
                self.config = {}
            for k, v in config_override.items():
                if isinstance(v, dict) and k in self.config and isinstance(self.config[k], dict):
                    self.config[k].update(v)
                else:
                    self.config[k] = v
        
        # Inject the applied jobs file path, defaulting to the production path if not provided
        # Support both dict and object configs for backward compatibility
        default_path = BASE_DIR / 'data' / 'applied_jobs.json'
        default_tracking = BASE_DIR / 'data' / 'tracking.json'
        if isinstance(self.config, dict):
            self.applied_jobs_path = self.config.get('applied_jobs_path', default_path)
            self.tracking_path = self.config.get('tracking_path', default_tracking)
        else:
            self.applied_jobs_path = getattr(self.config, 'applied_jobs_path', default_path)
            self.tracking_path = getattr(self.config, 'tracking_path', default_tracking)
        
        # Helper lists for filtering/scoring
        # Unified config uses 'titles' section for keywords
        self.exclude_keywords = self.config.get('titles', {}).get('exclude', [])
        # Merge neutral keywords (e.g., II, III) which carry no weight but prevent exclusion
        self.neutral_keywords = [
            str(keyword).lower()
            for keyword in self.config.get('titles', {}).get('neutral', [])
        ]
        self.high_priority_keywords = self.config.get('titles', {}).get('high_priority', [])
        
        # Initialize Restriction Engine (Visa/Clearance Filter)
        restriction_config = self.config.get('restrictions', {})
        self.restriction_engine = RestrictionEngine(restriction_config)
        
        # --- Tiered Scoring Logic (Backward Compatible) ---
        # [AI CONTEXT]: Weights prioritized by user feedback: Tier 1 (+10), Tier 2 (+20), Tier 3 (+50).
        tiered_cfg = self.config.get('tiered_skills', {})
        if tiered_cfg:
            self.tier1_skills = [k.lower() for k in tiered_cfg.get('tier1', [])]
            self.tier2_skills = [k.lower() for k in tiered_cfg.get('tier2', [])]
            self.tier3_skills = [k.lower() for k in tiered_cfg.get('tier3', [])]
        else:
            # Fallback for old schema: everything in preferred_skills goes to Tier 1
            logger.info("⚠️ Legacy 'preferred_skills' detected. Mapping everything to Tier 1.")
            self.tier1_skills = [k.lower() for k in self.config.get('preferred_skills', [])]
            self.tier2_skills = []
            self.tier3_skills = []
        
        # --- SRE Observability & Unified Config Sync ---
        # Architecture: YAML-first (Source of Truth), Environment Overrides (Testing)
        filter_config = self.config.get('filtering', {})
        
        # 1. Resolve MAX_YOE
        self.max_exp_limit = int(os.getenv("MAX_YOE", filter_config.get('max_years_experience', 2)))
        
        # 2. Resolve Multiplier with Safety Validation
        yaml_multiplier = filter_config.get('yoe_penalty_multiplier', -100)
        env_multiplier = os.getenv("YOE_PENALTY_MULTIPLIER")
        resolved_multiplier = int(env_multiplier) if env_multiplier else yaml_multiplier
        
        if resolved_multiplier > 0:
            logger.warning(f"⚠️ Positive YOE multiplier ({resolved_multiplier}) detected. Defaulting to -100 for safety.")
            resolved_multiplier = -100
        self.yoe_penalty_multiplier = resolved_multiplier

        # [2026-12-05 drift guard] Additive penalties (-35/yr) cannot keep up with
        # keyword-inflated scores: Anthropic's 7+ yr "Data Center Controls Engineer"
        # passed hard filters at 2528 pts despite a -140 penalty. Over-bar roles get
        # clamped below the dashboard's 200+ score floor so they display/sort as reach
        # roles, never as top fits. bypass_keywords/is_applied skip the penalty path
        # entirely (entry-level titles, protected rows stay untouched).
        self.yoe_overbar_ceiling = int(
            filter_config.get('yoe_overbar_ceiling', 150)
        )
        
        # 3. Resolve Strict Mode
        yaml_strict = filter_config.get('strict_mode', False)
        env_strict = os.getenv("STRICT_MODE")
        self.strict_mode = env_strict.lower() == "true" if env_strict else yaml_strict
        
        scoring_cfg = self.config.get("scoring") or {}
        self.salary_points_per_1000 = int(scoring_cfg.get("salary_points_per_1000", 1))
        self.salary_bump_cap = int(scoring_cfg.get("salary_bump_cap", 400))

        logger.info("=" * 50)
        logger.info("🚀 JobProcessor (Unified Config Model) Active")
        logger.info(f"  - MAX_YOE Limit: {self.max_exp_limit} yrs")
        logger.info(f"  - STRICT_MODE: {'ENABLED' if self.strict_mode else 'DISABLED'}")
        logger.info(f"  - YOE Penalty: {self.yoe_penalty_multiplier}/yr")
        logger.info("=" * 50)
        
    def extract_min_years_experience(self, text):
        """
        Extracts the minimum years of experience required from text.
        Returns the MINIMUM found in a range (e.g., '3-5 years' -> 3).
        Capped at 15 to avoid false positives.
        """
        if not text:
            return 0

        normalized = (
            str(text)
            .replace("\u2013", "-")
            .replace("\u2014", "-")
            .replace("\u2212", "-")
        )

        # Pattern 1: "3-5 years", "2-5+ years", "5 to 10 years", or "5+ years of experience"
        pattern1 = (
            r"\b([1-9]|1[0-5])\+?\s*(?:(?:-|to)\s*([1-9]\d*)\+?\s*)?"
            r"(?:years?|yrs?)(?:\s+of\s+)?(?:\w+\s+){0,3}(?:experience|work)\b"
        )

        # Pattern 2: "5 years' experience" (possessive form)
        pattern2 = r"\b([1-9]|1[0-5])\+?\s*(?:years?|yrs?)['']\s*(?:\w+\s+){0,2}(?:experience|work)\b"

        matches1 = re.findall(pattern1, normalized, re.IGNORECASE)
        matches2 = re.findall(pattern2, normalized, re.IGNORECASE)

        valid_years = []
        for match in matches1:
            valid_years.append(int(match[0]))
        for match in matches2:
            valid_years.append(int(match))

        if not valid_years:
            return 0

        return min(valid_years)

    def normalize_location(self, location):
        """Standardize location string"""
        if not location:
            return "Remote"
        return str(location).strip()

    def is_us_location(self, location):
        """
        Check if location is US-based or Remote using centralized config.
        """
        return is_us_or_remote(location) 

    def normalize_date_est(self, date_str):
        """Parse a publication timestamp to US/Eastern, or None if unknown."""
        parsed = _parse_publication(date_str)
        if parsed is None:
            return None
        return parsed.astimezone(EASTERN_TZ)

    def load_applied_jobs(self):
        """Load legacy applied_jobs.json (list). Production web uses tracking.json."""
        try:
            path = Path(self.applied_jobs_path)
            if not path.exists():
                return []
            with open(path, 'r', encoding='utf-8') as f:
                data = json.load(f)
                return data if isinstance(data, list) else []
        except Exception as e:
            logger.error(f"Error loading applied jobs: {e}")
            return []

    def load_tracking(self) -> dict:
        """Load tracking.json {id: {saved, status, cv_*}}."""
        try:
            path = Path(self.tracking_path)
            if not path.exists():
                return {}
            with open(path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception as e:
            logger.error(f"Error loading tracking: {e}")
            return {}

    def _identity_context(self) -> dict:
        applied_jobs = self.load_applied_jobs()
        tracking = self.load_tracking()
        applied_ids = {job['id'] for job in applied_jobs if job.get('id')}
        applied_map = {job['id']: job for job in applied_jobs if job.get('id')}
        protected_ids = set()
        for job_id, meta in tracking.items():
            if not isinstance(meta, dict):
                continue
            if _tracking_is_applied(meta):
                applied_ids.add(job_id)
            if _tracking_is_protected(meta):
                protected_ids.add(job_id)
        return {
            'applied_jobs': applied_jobs,
            'applied_ids': applied_ids,
            'applied_map': applied_map,
            'tracking': tracking,
            'protected_ids': protected_ids,
        }

    def process_jobs(self, jobs, existing_jobs=None, harvest_results=None):
        """Score incoming jobs and merge with existing registry."""
        logger.info(f"Evaluating {len(jobs)} jobs...")
        newly_processed = self._evaluate_and_score(jobs)
        if existing_jobs:
            tracking = self.load_tracking()
            existing = [_overlay_tracking(job, tracking) for job in existing_jobs]
            merged = self.sync_job_state(existing, newly_processed)
        else:
            merged = newly_processed
        if harvest_results is None:
            return merged
        harvests = _harvests_with_checked_at(harvest_results)
        return reconcile_source_active(existing_jobs, merged, harvests)

    def sync_job_state(self, existing_jobs, new_jobs, retention_days=60):
        """Merge scrape fields onto existing rows. Never delete records."""
        if not existing_jobs:
            return new_jobs
        tracking = self.load_tracking()
        existing_jobs = [_overlay_tracking(job, tracking) for job in existing_jobs]
        if not new_jobs:
            logger.info("Empty scrape: retaining existing job registry.")
            return _sort_jobs(list(existing_jobs))

        logger.info(f"Syncing state: {len(existing_jobs)} existing vs {len(new_jobs)} new...")
        registry = {job['id']: job for job in existing_jobs}
        newly_ingested = []

        for job in new_jobs:
            jid = job['id']
            if jid not in registry:
                registry[jid] = _overlay_tracking(job, tracking)
                newly_ingested.append(registry[jid])
                continue
            existing = registry[jid]
            if _is_gold(existing):
                merged = _merge_gold(existing, job)
            else:
                merged = _merge_seen(existing, job)
            registry[jid] = _stabilize_dates(merged, existing, job)

        self._annotate_reposts(newly_ingested, existing_jobs)
        return _sort_jobs(list(registry.values()))

    def _annotate_reposts(self, new_rows, existing_rows):
        """Link newly ingested rows to dead same-company postings.

        Additive only: existing rows and ids are untouched except for the
        `reposted_as` back-link on the dead row. Comparison is scoped to one
        company and capped so large dead company histories stay cheap.
        """
        if not new_rows:
            return
        dead_by_company = self._dead_rows_by_company(existing_rows)
        if not dead_by_company:
            return
        for row in new_rows:
            company = _company_key(row)
            dead = dead_by_company.get(company)
            if not dead:
                continue
            if len(dead) > MAX_DEAD_ROWS_PER_COMPANY:
                logger.info(
                    f"Repost scan capped: {row.get('company')} has {len(dead)} dead rows; "
                    f"sampling first {MAX_DEAD_ROWS_PER_COMPANY}."
                )
                dead = dead[:MAX_DEAD_ROWS_PER_COMPANY]
                dead_by_company[company] = dead
            match = find_repost_of(row.get('title'), dead)
            old_id = match.get('id') if match else None
            if not old_id or old_id == row.get('id'):
                continue
            row['repost_of'] = old_id
            match['reposted_as'] = row['id']
            # One reviving req per dead row keeps the back-link unambiguous.
            dead.remove(match)
            logger.info(
                f"♻️ Repost detected: {row.get('title')} at {row.get('company')} "
                f"revives dead posting {old_id}"
            )

    @staticmethod
    def _dead_rows_by_company(existing_rows):
        dead = {}
        for row in existing_rows or []:
            if row.get('source_active') is not False:
                continue
            dead.setdefault(_company_key(row), []).append(row)
        return dead

    def _evaluate_and_score(self, jobs):
        """
        Internal logic extracted from process_jobs.
        Strictly evaluates and scores a raw list of jobs.
        """
        processed = []
        seen_ids = set()
        identity = self._identity_context()
        applied_jobs = identity['applied_jobs']
        applied_ids = identity['applied_ids']
        applied_map = identity['applied_map']
        tracking = identity['tracking']
        protected_ids = identity['protected_ids']

        # Scoring Weights from Config
        high_priority = [k.lower() for k in self.config.get('titles', {}).get('high_priority', [])]
        penalty_skills = [k.lower() for k in self.config.get('penalty_skills', [])]
        
        # [AI AGENT CONTEXT]: Experience limit and penalty now managed via __init__ 
        # using environment variables for parity across Docker services.
        max_exp_limit = self.max_exp_limit

        for job in jobs:
            job_id = job['id']
            if job_id in seen_ids: continue
            seen_ids.add(job_id)
            
            is_applied = job_id in applied_ids
            is_protected = is_applied or job_id in protected_ids
            title_lower = job['title'].lower()
            description_text = str(job.get('description', ''))
            description_lower = description_text.lower()
            
            # 1. BASE SCORE
            score = 0
            
            # 1b. Title Boosts (High Priority)
            if any(good_word in title_lower for good_word in high_priority):
                score += 50
            
            # 1c. Standard Engineering Boost
            if any(term in title_lower for term in ["software", "engineer", "developer", "data"]):
                score += 10

            # 2. SOFT FILTERS: YOE Penalty
            # Architecture: Penalty = (extracted_min - limit) * -100
            # Skips for Applied, "Entry-level" Titles, or Neutral Titles (II, III)
            overbar_yoe = False
            bypass_keywords = ['intern', 'new grad', 'entry level', 'university grad', 'junior'] + self.neutral_keywords
            if not is_applied and not any(kw in title_lower for kw in bypass_keywords):
                min_yoe = self.extract_min_years_experience(description_text)
                if min_yoe > max_exp_limit:
                    overbar_yoe = True
                    # [AI AGENT CONTEXT]: Aggressive penalty to ensure drift is impossible.
                    penalty = (min_yoe - max_exp_limit) * self.yoe_penalty_multiplier
                    score += penalty
                    logger.debug(f"YOE Penalty for {job['title']}: {penalty} ({min_yoe} yrs > {max_exp_limit})")

            # 3. TIERED KEYWORD MATCHING (The "Precision Filter")
            # [AI AGENT CONTEXT]: Tier 1 (+10), Tier 2 (+20), Tier 3 (+50)
            tech_hits = 0
            domain_hits = 0
            
            # [AI AGENT CONTEXT]: Track specific hits for frontend transparency
            matched_tiers = {"tier1": [], "tier2": [], "tier3": []}

            skill_hay = f"{title_lower} {description_lower}"

            # Tier 3 (Ultra-Niche: SCADA, PLC, etc.) -> +50
            for skill in self.tier3_skills:
                if skill_in_text(skill, skill_hay):
                    score += 50
                    domain_hits += 1
                    matched_tiers["tier3"].append(skill.upper())

            # Tier 2 (Strong Signal) -> +20
            for skill in self.tier2_skills:
                if skill_in_text(skill, skill_hay):
                    score += 20
                    tech_hits += 1
                    matched_tiers["tier2"].append(skill.upper())

            # Tier 1 (Foundational: Python, SQL) -> +10
            for skill in self.tier1_skills:
                if skill_in_text(skill, skill_hay):
                    score += 10
                    tech_hits += 1
                    matched_tiers["tier1"].append(skill.upper())
            
            # Intersection Multiplier (1.5x) - Retained for ultra-fit roles
            if tech_hits > 0 and domain_hits > 0:
                multiplier = 1.5 + (0.1 * min(tech_hits, domain_hits))
                score = int(score * multiplier)
            
            # 3a. Penalty for wrong-stack skills (Soft Negative)
            for penalty_skill in penalty_skills:
                if penalty_skill in description_lower:
                    score -= 5

            posted_dt = _parse_publication(
                job.get('date_posted_iso') or job.get('date_posted')
            )
            is_fresh = False
            if posted_dt is not None:
                age = _utcnow() - posted_dt
                is_fresh = -FUTURE_SLACK < age < FRESHNESS_WINDOW
                if is_fresh:
                    score += 50

            score, pay = self._apply_salary_bump(job, score)

            matched_projects = match_projects(
                job, self.tier1_skills, self.tier2_skills, self.tier3_skills
            )
            score += min(PROJECT_MATCH_POINTS * len(matched_projects), PROJECT_MATCH_CAP)

            # 2a. YOE over-bar clamp [2026-12-05 drift guard]
            # Additive penalties run on the BASE score, so keyword tiers added later
            # can inflate a 7+ yr role back to the top (Anthropic DC Controls scored
            # 2528 despite -140). Clamp AFTER all additions: over-bar roles display
            # and sort as reach roles below the 200+ dashboard floor, never as top
            # fits. Entry-level/neutral-title bypass and protected rows never reach here.
            if overbar_yoe and score > self.yoe_overbar_ceiling:
                logger.debug(
                    f"YOE clamp for {job['title']}: {score} -> {self.yoe_overbar_ceiling}"
                )
                score = self.yoe_overbar_ceiling

            # 5. DISPLAY FORMATTING
            display_title = job['title']
            if is_applied:
                clean_title = str(display_title).replace("🔥 ", "").replace("✅ ", "")
                display_title = "✅ " + clean_title
            elif is_fresh:
                if "🔥" not in display_title:
                    display_title = "🔥 " + display_title
            
            # 5b. Restriction Analysis (Defensive & Performance Optimized)
            restriction_data = {"restricted": False, "reason": None, "mobility_status": "NEUTRAL"}
            drop_enabled = self.config.get('restrictions', {}).get('drop_restricted', False)
            
            if self.config.get('restrictions', {}).get('enabled', False):
                restriction_data = self.restriction_engine.analyze(description_text)
            
            if drop_enabled and restriction_data.get('restricted') and not is_protected:
                logger.info(f"🗑️ Hard Drop (Restriction): Skipping '{job['title']}' at {job['company']}")
                continue

            if self.strict_mode and score < 0 and not is_protected:
                logger.info(f"🗑️ Hard Drop (Strict Mode): Skipping role '{job['title']}' ({score} pts)")
                continue

            fetched_at = _utcnow().isoformat()
            posted_iso = _to_iso(posted_dt)
            processed_job = {
                "id": job['id'],
                "title": display_title,
                "company": job['company'],
                "location": job['location'],
                "url": job['url'],
                "score": score,
                "matched_tiers": matched_tiers,
                "matched_projects": matched_projects,
                "date_posted": posted_iso,
                "date_posted_iso": posted_iso,
                "date_posted_source": job.get('date_posted_source'),
                "first_seen": fetched_at,
                "is_applied": is_applied,
                "status": "Applied" if is_applied else "Active",
                "restriction_data": restriction_data,
                "fetch_date": fetched_at,
                "description": job.get('description', ''),
                "source": job.get('source'),
                "raw_data": job.get('raw_data', {}),
                "salary_min": pay["min"],
                "salary_max": pay["max"],
                "salary_display": pay["display"],
                "source_active": True,
            }
            processed_job = _overlay_tracking(processed_job, tracking)
            if is_applied and job_id in applied_map:
                processed_job['applied_at'] = applied_map[job_id].get('applied_at')
            processed.append(processed_job)

        processed_ids = {j['id'] for j in processed}
        for applied_job in applied_jobs:
            if applied_job.get('id') in processed_ids:
                continue
            restored = dict(applied_job)
            restored['is_applied'] = True
            if restored.get('status') == 'Applied (Closed)':
                restored['status'] = 'Applied'
            else:
                restored['status'] = restored.get('status') if restored.get('status') in PROTECTED_STATUSES else 'Applied'
            processed.append(restored)

        # Re-sort by Score High->Low
        processed.sort(key=lambda x: x['score'], reverse=True)
        
        logger.info(f"Processing complete: {len(processed)} jobs retained.")
        return processed

    def _apply_salary_bump(self, job: dict, score: int) -> tuple[int, dict]:
        pay = extract_salary(job)
        mid = pay.get("mid")
        if not mid:
            return score, pay
        per_k = self.salary_points_per_1000
        cap = self.salary_bump_cap
        return score + min((mid // 1000) * per_k, cap), pay
