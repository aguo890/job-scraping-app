from __future__ import annotations

import os
import yaml
import aiohttp
import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Optional

logger = logging.getLogger(__name__)

RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})
MAX_RETRY_AFTER_SECONDS = 30.0
DEFAULT_MAX_RETRIES = 3


@dataclass(frozen=True)
class JsonFetchResult:
    """HTTP-layer result. ok means 200 and JSON parsed (payload may be empty)."""

    ok: bool
    status_code: Optional[int] = None
    payload: Any = None
    error: Optional[str] = None
    retryable: bool = False
    retry_after: Optional[str] = None


def parse_retry_after(
    value: Optional[str], now: Optional[datetime] = None
) -> Optional[float]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text.isdigit():
        return float(int(text))
    return _retry_after_http_date(text, now)


def retry_wait_seconds(
    attempt: int,
    retry_after: Optional[str],
    now: Optional[datetime] = None,
) -> float:
    parsed = parse_retry_after(retry_after, now=now)
    wait = float(2 ** attempt) if parsed is None else parsed
    if wait < 0:
        wait = 0.0
    return min(wait, MAX_RETRY_AFTER_SECONDS)


def _retry_after_http_date(text: str, now: Optional[datetime]) -> Optional[float]:
    try:
        stamp = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    return max((stamp - current).total_seconds(), 0.0)


class SafeSession:
    _config_cache = None

    def __init__(self, session: aiohttp.ClientSession):
        self.session = session
        self.config = self._get_config()

    @classmethod
    def _get_config(cls):
        # Load once and cache
        if cls._config_cache is None:
            try:
                with open("config/filtering.yaml", "r") as f:
                    data = yaml.safe_load(f)
                    cls._config_cache = data.get("system", {})
            except Exception as e:
                logger.error(f"Failed to load system config: {e}")
                cls._config_cache = {}
        return cls._config_cache

    @property
    def headers(self):
        # Priority: ENV > YAML > Fallback
        ua = os.getenv("USER_AGENT") or self.config.get("user_agent", "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko)")
        return {
            "User-Agent": ua,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-US,en;q=0.9",
        }

    async def fetch_json(
        self, url: str, max_retries: int = DEFAULT_MAX_RETRIES
    ) -> Optional[Any]:
        """Fetches JSON with async exponential backoff for 429/5xx errors."""
        result = await self.fetch_json_result(url, max_retries=max_retries)
        return result.payload if result.ok else None

    async def fetch_json_result(
        self, url: str, max_retries: int = DEFAULT_MAX_RETRIES
    ) -> JsonFetchResult:
        timeout_val = self.config.get("request_timeout", 15)
        last = JsonFetchResult(ok=False, error="untried")
        for attempt in range(max_retries):
            last = await self._attempt_json(url, timeout_val)
            if last.ok or not last.retryable or attempt >= max_retries - 1:
                if not last.ok:
                    logger.error(
                        f"Failed to fetch {url} after {attempt + 1} attempts: {last.error}"
                    )
                return last
            wait = retry_wait_seconds(attempt, last.retry_after)
            logger.warning(
                f"{last.error} on {url}. Retrying in {wait}s "
                f"(Attempt {attempt + 1}/{max_retries})"
            )
            await asyncio.sleep(wait)
        return last

    async def _attempt_json(self, url: str, timeout_val: Any) -> JsonFetchResult:
        try:
            async with self.session.get(
                url, headers=self.headers, timeout=timeout_val
            ) as response:
                return await _result_from_response(response)
        except asyncio.TimeoutError:
            logger.error(f"Timeout for {url}")
            return JsonFetchResult(ok=False, error="timeout", retryable=True)
        except Exception as exc:
            logger.error(f"Network error for {url}: {exc}")
            return JsonFetchResult(ok=False, error="network", retryable=True)

    async def fetch_text(self, url: str) -> Optional[str]:
        timeout = self.config.get("request_timeout", 15)
        try:
            async with self.session.get(url, headers=self.headers, timeout=timeout) as response:
                if response.status != 200:
                    return None
                return await response.text()
        except Exception:
            return None

    async def post_json_result(
        self, url: str, body: Any, max_retries: int = DEFAULT_MAX_RETRIES
    ) -> JsonFetchResult:
        """POST JSON (Workday cxs API) with the same retry semantics as GET."""
        timeout_val = self.config.get("request_timeout", 15)
        headers = dict(self.headers)
        headers["Content-Type"] = "application/json;charset=UTF-8"
        last = JsonFetchResult(ok=False, error="untried")
        for attempt in range(max_retries):
            try:
                async with self.session.post(
                    url, json=body, headers=headers, timeout=timeout_val
                ) as response:
                    last = await _result_from_response(response)
            except asyncio.TimeoutError:
                logger.error(f"Timeout for POST {url}")
                last = JsonFetchResult(ok=False, error="timeout", retryable=True)
            except Exception as exc:
                logger.error(f"Network error for POST {url}: {exc}")
                last = JsonFetchResult(ok=False, error="network", retryable=True)
            if last.ok or not last.retryable or attempt >= max_retries - 1:
                if not last.ok:
                    logger.error(
                        f"Failed to POST {url} after {attempt + 1} attempts: {last.error}"
                    )
                return last
            wait = retry_wait_seconds(attempt, last.retry_after)
            logger.warning(
                f"{last.error} on POST {url}. Retrying in {wait}s "
                f"(Attempt {attempt + 1}/{max_retries})"
            )
            await asyncio.sleep(wait)
        return last


async def _result_from_response(response: Any) -> JsonFetchResult:
    status = getattr(response, "status", None)
    retry_after = _header(response, "Retry-After")
    if status == 200:
        return await _parsed_ok(response, status)
    if status in RETRYABLE_STATUSES:
        return JsonFetchResult(
            ok=False,
            status_code=status,
            error=f"http_{status}",
            retryable=True,
            retry_after=retry_after,
        )
    logger.error(f"HTTP {status}. Aborting.")
    return JsonFetchResult(
        ok=False,
        status_code=status,
        error=f"http_{status}",
        retryable=False,
        retry_after=retry_after,
    )


async def _parsed_ok(response: Any, status: int) -> JsonFetchResult:
    try:
        payload = await response.json(content_type=None)
    except Exception as exc:
        logger.error(f"JSON parse failed: {exc}")
        return JsonFetchResult(
            ok=False, status_code=status, error="json", retryable=False
        )
    return JsonFetchResult(ok=True, status_code=status, payload=payload)


def _header(response: Any, name: str) -> Optional[str]:
    headers = getattr(response, "headers", None) or {}
    value = headers.get(name)
    if value is None and hasattr(headers, "get"):
        value = headers.get(name.lower())
    if value is None:
        return None
    text = str(value).strip()
    return text or None
