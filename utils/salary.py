"""Posted-salary extraction: structured USD first, then description regex."""
from __future__ import annotations

import math
import re
from html import unescape
from typing import Any, Match, NamedTuple, Optional

HOURS_PER_YEAR = 2080
MIN_ANNUAL_USD = 20_000
MAX_ANNUAL_USD = 1_000_000
UNKNOWN_SALARY = {"min": None, "max": None, "mid": None, "display": "N/A"}
_WINDOW = 80
_PERIOD_AFTER = 48
_PERIOD_BEFORE = 20
_PERIOD_MULTIPLIER = {
    "hour": HOURS_PER_YEAR,
    "day": 260,
    "week": 52,
    "biweek": 26,
    "semimonth": 24,
    "month": 12,
    "year": 1,
}
_INTERVAL_PERIOD = {
    "HOUR": "hour",
    "HOURLY": "hour",
    "HOURS": "hour",
    "PERHOUR": "hour",
    "PERHOURSALARY": "hour",
    "PERHOURWAGE": "hour",
    "DAY": "day",
    "DAILY": "day",
    "WEEK": "week",
    "WEEKLY": "week",
    "PERWEEK": "week",
    "BIWEEK": "biweek",
    "BIWEEKLY": "biweek",
    "FORTNIGHT": "biweek",
    "FORTNIGHTLY": "biweek",
    "SEMIMONTH": "semimonth",
    "SEMIMONTHLY": "semimonth",
    "MONTH": "month",
    "MONTHLY": "month",
    "PERMONTH": "month",
    "PERMONTHSALARY": "month",
    "YEAR": "year",
    "YEARLY": "year",
    "ANNUAL": "year",
    "ANNUALLY": "year",
    "PERYEAR": "year",
    "PERYEARSALARY": "year",
}
_TEXT_FIELDS = (
    "description",
    "descriptionPlain",
    "descriptionHtml",
    "descriptionBodyPlain",
    "content",
)

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_ENTITY_DASH_RE = re.compile(r"&(?:mdash|ndash|#8212|#8211|#x2014|#x2013);", re.I)
_WS_RE = re.compile(r"\s+")
_NUM = r"(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
_DASH = r"(?:[-–—−]|to|&(?:mdash|ndash);)"
_CUR = r"(?:USD|CAD|AUD|NZD|GBP|EUR|BRL|INR|JPY|CHF|SGD|MXN|HKD|KRW|CNY)"
_SYM = r"(?:US\$|C\$|CA\$|A\$|NZ\$|HK\$|S\$|R\$|£|€|¥|₹)"
_SALARY_RE = re.compile(
    rf"""
    (?P<upto>up\s+to\s+)?
    (?:
        (?P<cur>{_CUR})\s*\$?
        |(?P<sym>{_SYM})
        |(?<![A-Za-z])\$
    )
    \s*
    (?P<min>{_NUM})
    (?P<minsuf>[kKmMbB])?
    (?:
        \s*{_DASH}\s*
        (?:
            (?P<maxcur>{_CUR})\s*\$?
            |(?P<maxsym>{_SYM})
            |\$
        )?
        \s*
        (?P<max>{_NUM})
        (?P<maxsuf>[kKmMbB])?
    )?
    (?:\s*(?P<postcur>{_CUR}))?
    """,
    re.I | re.VERBOSE,
)
_NON_USD_TOKEN = re.compile(
    r"^(?:CAD|CA\$|C\$|AUD|A\$|NZD|NZ\$|GBP|EUR|BRL|R\$|£|€|¥|₹|"
    r"CHF|SGD|S\$|MXN|HKD|HK\$|INR|JPY|KRW|CNY)$",
    re.I,
)
_EXPLICIT_USD = re.compile(r"^(?:USD|US\$)$", re.I)
_NOISE_RE = re.compile(
    r"stipend|reimburs|commuter|gym membership|internet reimbursement|"
    r"raised\b|funding|valuation|\brevenue|acquisition|trading volume|"
    r"signing bonus|bonus of|relocation",
    re.I,
)
_PERK_LEAD_RE = re.compile(
    r"(?:signing\s+bonus(?:es)?|relocation(?:\s+(?:bonus|assistance|package|stipend))?|"
    r"stipend|reimburs(?:ement)?|commuter(?:\s+benefit)?|"
    r"gym(?:\s+membership)?|internet(?:\s+reimbursement)?)"
    r"(?:\s+(?:of|up\s+to))?\s*[:\-–]?\s*$",
    re.I,
)
_SALARY_HINT_RE = re.compile(
    r"salary|compensation|pay\s*range|base\s*pay|\bpays?\b|hourly|\bwage\b|\bote\b",
    re.I,
)
_HOUR_RE = re.compile(r"(?:per\s*hour|\bhourly\b|/\s*hr\b|/\s*hours?\b|\ban hour\b)", re.I)
_WEEK_RE = re.compile(r"(?:per\s*week|\bweekly\b|/\s*wk\b|/\s*weeks?\b|\ba week\b)", re.I)
_MONTH_RE = re.compile(r"(?:per\s*month|\bmonthly\b|/\s*mo\b|/\s*months?\b|\ba month\b)", re.I)
_YEAR_RE = re.compile(
    r"(?:per\s*year|\bannually\b|/\s*yr\b|/\s*years?\b|\ba year\b|\ban year\b|per annum)",
    re.I,
)
_MAGNITUDE_RE = re.compile(r"(?:million|billion|trillion)s?\b", re.I)


class _Candidate(NamedTuple):
    low: Optional[int]
    high: Optional[int]
    score: int


def extract_salary(job: dict[str, Any]) -> dict[str, Any]:
    """Return annual USD min/max/mid plus a single $Nk display (N/A if unknown)."""
    raw = job.get("raw_data") or {}
    if isinstance(raw, dict):
        parsed = _from_ashby(raw)
        if parsed:
            return parsed
        parsed = _from_lever(raw)
        if parsed:
            return parsed
        parsed = _from_text_sources(job, _proves_non_usd(raw))
        return parsed if parsed else dict(UNKNOWN_SALARY)
    parsed = _from_text_sources(job, False)
    return parsed if parsed else dict(UNKNOWN_SALARY)


def _from_ashby(raw: dict[str, Any]) -> Optional[dict[str, Any]]:
    comp = raw.get("compensation")
    if not isinstance(comp, dict):
        return None
    from_tiers = _from_ashby_tiers(comp)
    if from_tiers:
        return from_tiers
    if _ashby_has_non_usd_salary(comp):
        return None
    return _from_ashby_summary(comp)


def _from_ashby_tiers(comp: dict[str, Any]) -> Optional[dict[str, Any]]:
    for tier in comp.get("compensationTiers") or []:
        if not isinstance(tier, dict):
            continue
        for component in tier.get("components") or []:
            parsed = _from_salary_component(component)
            if parsed:
                return parsed
    return None


def _from_ashby_summary(comp: dict[str, Any]) -> Optional[dict[str, Any]]:
    for key in ("scrapeableCompensationSalarySummary", "compensationTierSummary"):
        summary = comp.get(key)
        if isinstance(summary, str) and summary.strip():
            parsed = _parse_range_text(_normalize_text(summary), False)
            if parsed:
                return parsed
    return None


def _from_lever(raw: dict[str, Any]) -> Optional[dict[str, Any]]:
    rng = raw.get("salaryRange")
    if not isinstance(rng, dict):
        return None
    if not _is_usd_code(rng.get("currency") or rng.get("currencyCode")):
        return None
    period = _period_from_interval(rng.get("interval") or rng.get("period"))
    if period is None:
        return None
    min_val = _to_annual(_as_float(rng.get("min", rng.get("minValue"))), period)
    max_val = _to_annual(_as_float(rng.get("max", rng.get("maxValue"))), period)
    if min_val is None and max_val is None:
        return None
    return _to_salary(min_val, max_val)


def _from_salary_component(component: Any) -> Optional[dict[str, Any]]:
    if not isinstance(component, dict):
        return None
    if component.get("compensationType") != "Salary":
        return None
    if not _is_usd_code(component.get("currencyCode")):
        return None
    period = _period_from_interval(component.get("interval"))
    if period is None:
        return None
    min_val = _to_annual(_as_float(component.get("minValue")), period)
    max_val = _to_annual(_as_float(component.get("maxValue")), period)
    if min_val is None and max_val is None:
        return None
    return _to_salary(min_val, max_val)


def _proves_non_usd(raw: dict[str, Any]) -> bool:
    if _ashby_has_non_usd_salary(raw.get("compensation")):
        return True
    rng = raw.get("salaryRange")
    if not isinstance(rng, dict):
        return False
    code = rng.get("currency") or rng.get("currencyCode")
    return bool(code) and not _is_usd_code(code)


def _ashby_has_non_usd_salary(comp: Any) -> bool:
    if not isinstance(comp, dict):
        return False
    for tier in comp.get("compensationTiers") or []:
        if not isinstance(tier, dict):
            continue
        for component in tier.get("components") or []:
            if _is_non_usd_salary(component):
                return True
    return False


def _is_non_usd_salary(component: Any) -> bool:
    if not isinstance(component, dict):
        return False
    if component.get("compensationType") != "Salary":
        return False
    return not _is_usd_code(component.get("currencyCode"))


def _is_usd_code(code: Any) -> bool:
    token = str(code or "").strip().upper().replace("$", "")
    return token in {"", "USD", "US"}


def _period_from_interval(interval: Any) -> Optional[str]:
    compact = re.sub(r"[^A-Z]", "", str(interval or "").upper())
    if compact in {"", "NONE"}:
        return None
    return _INTERVAL_PERIOD.get(compact)


def _as_float(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        amount = float(value)
    except (TypeError, ValueError):
        return None
    return amount if math.isfinite(amount) else None


def _to_annual(amount: Optional[float], period: Optional[str]) -> Optional[int]:
    if amount is None or not math.isfinite(amount):
        return None
    if period:
        amount *= _PERIOD_MULTIPLIER[period]
    if not math.isfinite(amount):
        return None
    annual = int(round(amount))
    return annual if _is_plausible(annual) else None


def _from_text_sources(job: dict[str, Any], require_explicit: bool) -> Optional[dict[str, Any]]:
    raw = job.get("raw_data") if isinstance(job.get("raw_data"), dict) else {}
    parts = [job.get("description")]
    parts.extend(raw.get(key) for key in _TEXT_FIELDS)
    blob = " ".join(_normalize_text(str(part)) for part in parts if part)
    if not blob.strip():
        return None
    return _parse_range_text(blob, require_explicit)


def _parse_range_text(text: str, require_explicit: bool) -> Optional[dict[str, Any]]:
    best: Optional[_Candidate] = None
    for match in _SALARY_RE.finditer(text):
        candidate = _candidate_from_match(match, text, require_explicit)
        if candidate is None:
            continue
        if best is None or candidate.score > best.score:
            best = candidate
    return _to_salary(best.low, best.high) if best else None


def _candidate_from_match(match: Match[str], text: str, require_explicit: bool) -> Optional[_Candidate]:
    if not _is_usd_match(match, require_explicit):
        return None
    if _magnitude_follows(text, match.end()):
        return None
    window = _context(text, match.start(), match.end())
    before = text[max(0, match.start() - 40) : match.start()]
    if _PERK_LEAD_RE.search(before):
        return None
    low, high = _annual_bounds(match, text)
    if low is None and high is None:
        return None
    if _is_perk(window, low, high):
        return None
    if not _has_signal(window, low, high):
        return None
    return _Candidate(low, high, _score(window, low, high))


def _annual_bounds(match: Match[str], text: str) -> tuple[Optional[int], Optional[int]]:
    low_raw, high_raw = _raw_amounts(match)
    if match.group("upto") and high_raw is None:
        high_raw, low_raw = low_raw, None
    period = _period_near_match(text, match.start(), match.end())
    low = _to_annual(low_raw, period)
    high = _to_annual(high_raw, period)
    if match.group("upto") or (low is not None and high is not None):
        return low, high
    only = low if low is not None else high
    return only, only


def _is_usd_match(match: Match[str], require_explicit: bool) -> bool:
    tokens = [
        tok.strip()
        for tok in (
            match.group("cur"),
            match.group("sym"),
            match.group("maxcur"),
            match.group("maxsym"),
            match.group("postcur"),
        )
        if tok
    ]
    if any(_NON_USD_TOKEN.match(tok) for tok in tokens):
        return False
    if not require_explicit:
        return True
    return any(_EXPLICIT_USD.match(tok) for tok in tokens)


def _raw_amounts(match: Match[str]) -> tuple[Optional[float], Optional[float]]:
    min_suf, max_suf = match.group("minsuf"), match.group("maxsuf")
    low = _read_amount(match.group("min"), min_suf, max_suf)
    high = _read_amount(match.group("max"), max_suf, min_suf)
    return low, high


def _read_amount(raw: Optional[str], suffix: Optional[str], other: Optional[str]) -> Optional[float]:
    if not raw:
        return None
    amount = float(raw.replace(",", ""))
    if not math.isfinite(amount):
        return None
    suf = (suffix or other or "").lower()
    if suf in {"m", "b"}:
        return None
    if suf == "k" and amount < 1000:
        amount *= 1000
    return amount


def _context(text: str, start: int, end: int) -> str:
    return text[max(0, start - _WINDOW) : min(len(text), end + _WINDOW)]


def _period_near_match(text: str, start: int, end: int) -> Optional[str]:
    after = text[end : min(len(text), end + _PERIOD_AFTER)]
    before = text[max(0, start - _PERIOD_BEFORE) : start]
    return _period_from_text(after) or _period_from_text(before)


def _period_from_text(window: str) -> Optional[str]:
    if _HOUR_RE.search(window):
        return "hour"
    if _WEEK_RE.search(window):
        return "week"
    if _MONTH_RE.search(window):
        return "month"
    if _YEAR_RE.search(window):
        return "year"
    return None


def _magnitude_follows(text: str, end: int) -> bool:
    return bool(_MAGNITUDE_RE.match(text[end : end + 24].lstrip()))


def _is_perk(window: str, low: Optional[int], high: Optional[int]) -> bool:
    if not _NOISE_RE.search(window):
        return False
    return not (low is not None and high is not None and low != high)


def _has_signal(window: str, low: Optional[int], high: Optional[int]) -> bool:
    if _SALARY_HINT_RE.search(window) or _period_from_text(window):
        return True
    return low is not None and high is not None and low != high


def _score(window: str, low: Optional[int], high: Optional[int]) -> int:
    score = 20 if low is not None and high is not None and low != high else 0
    if _SALARY_HINT_RE.search(window):
        score += 50
    if _period_from_text(window):
        score += 10
    return score


def _to_salary(min_val: Optional[int], max_val: Optional[int]) -> dict[str, Any]:
    if min_val is not None and max_val is not None:
        low, high = sorted((min_val, max_val))
        return {
            "min": low,
            "max": high,
            "mid": (low + high) // 2,
            "display": _format_display(low, high),
        }
    only = min_val if min_val is not None else max_val
    return {
        "min": min_val,
        "max": max_val,
        "mid": only,
        "display": _format_display(min_val, max_val),
    }


def _format_display(min_val: Optional[int], max_val: Optional[int]) -> str:
    if min_val is not None and max_val is not None:
        return _format_k((min_val + max_val) // 2)
    only = min_val if min_val is not None else max_val
    return "N/A" if only is None else _format_k(only)


def _format_k(amount: int) -> str:
    return f"${amount // 1000}k"


def _normalize_text(text: str) -> str:
    cleaned = unescape(unescape(text)).replace("\xa0", " ")
    cleaned = _HTML_TAG_RE.sub(" ", cleaned)
    cleaned = _ENTITY_DASH_RE.sub("—", cleaned)
    return _WS_RE.sub(" ", cleaned)


def _is_plausible(annual: int) -> bool:
    return MIN_ANNUAL_USD <= annual <= MAX_ANNUAL_USD
