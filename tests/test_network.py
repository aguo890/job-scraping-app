import asyncio
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from utils.network import (
    JsonFetchResult,
    SafeSession,
    parse_retry_after,
    retry_wait_seconds,
    MAX_RETRY_AFTER_SECONDS,
)


NOW = datetime(2026, 9, 6, 12, 0, 0, tzinfo=timezone.utc)


class _Resp:
    def __init__(self, status, payload=None, headers=None, json_error=False):
        self.status = status
        self.headers = headers or {"Content-Type": "application/json"}
        self._payload = payload
        self._json_error = json_error

    async def json(self, content_type=None):
        if self._json_error:
            raise ValueError("not json")
        return self._payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _Session:
    def __init__(self, responses):
        self._responses = list(responses)
        self.urls = []

    def get(self, url, headers=None, timeout=None):
        self.urls.append(url)
        return self._responses.pop(0)


@pytest.fixture
def session_factory():
    SafeSession._config_cache = {"request_timeout": 5, "user_agent": "test-agent"}
    yield
    SafeSession._config_cache = None


def _run(coro):
    return asyncio.run(coro)


def test_parse_retry_after_seconds_and_http_date():
    assert parse_retry_after("2") == 2.0
    assert parse_retry_after("Sat, 06 Sep 2026 12:00:05 GMT", now=NOW) == 5.0
    assert parse_retry_after("nope") is None
    assert parse_retry_after("") is None
    assert parse_retry_after(None) is None


def test_retry_wait_honors_retry_after_and_caps():
    assert retry_wait_seconds(0, "2") == 2.0
    assert retry_wait_seconds(0, None) == 1.0
    assert retry_wait_seconds(1, None) == 2.0
    assert retry_wait_seconds(0, "999") == MAX_RETRY_AFTER_SECONDS


def test_200_empty_json_is_ok(session_factory):
    client = SafeSession(_Session([_Resp(200, payload={"jobs": []})]))
    result = _run(client.fetch_json_result("https://example.test/jobs"))
    assert result == JsonFetchResult(ok=True, status_code=200, payload={"jobs": []})
    compat = SafeSession(_Session([_Resp(200, payload={"jobs": []})]))
    assert _run(compat.fetch_json("https://example.test/jobs")) == {"jobs": []}


def test_200_empty_list_payload_is_ok(session_factory):
    client = SafeSession(_Session([_Resp(200, payload=[])]))
    result = _run(client.fetch_json_result("https://example.test/lever"))
    assert result.ok is True
    assert result.status_code == 200
    assert result.payload == []
    assert _run(SafeSession(_Session([_Resp(200, payload=[])])).fetch_json("https://example.test/lever")) == []


def test_http_500_is_not_ok_and_retries_retry_after(session_factory, monkeypatch):
    sleeps = []

    async def _fake_sleep(wait):
        sleeps.append(wait)

    monkeypatch.setattr("utils.network.asyncio.sleep", _fake_sleep)
    responses = [
        _Resp(500, headers={"Retry-After": "2"}),
        _Resp(500, headers={"Retry-After": "2"}),
        _Resp(500, headers={"Retry-After": "2"}),
    ]
    client = SafeSession(_Session(responses))
    result = _run(client.fetch_json_result("https://example.test/jobs"))
    assert result.ok is False
    assert result.status_code == 500
    assert result.error == "http_500"
    assert result.retryable is True
    assert sleeps == [2.0, 2.0]
    assert result.payload is None


def test_500_then_200_uses_retry_after_not_backoff(session_factory, monkeypatch):
    sleeps = []

    async def _fake_sleep(wait):
        sleeps.append(wait)

    monkeypatch.setattr("utils.network.asyncio.sleep", _fake_sleep)
    client = SafeSession(_Session([
        _Resp(500, headers={"Retry-After": "3"}),
        _Resp(200, payload={"jobs": []}),
    ]))
    result = _run(client.fetch_json_result("https://example.test/jobs"))
    assert result.ok is True
    assert result.payload == {"jobs": []}
    assert sleeps == [3.0]


def test_http_404_does_not_retry(session_factory, monkeypatch):
    sleeps = []

    async def _fake_sleep(wait):
        sleeps.append(wait)

    monkeypatch.setattr("utils.network.asyncio.sleep", _fake_sleep)
    client = SafeSession(_Session([_Resp(404, payload={"error": "no"})]))
    result = _run(client.fetch_json_result("https://example.test/jobs"))
    assert result.ok is False
    assert result.status_code == 404
    assert result.retryable is False
    assert sleeps == []


def test_non_json_200_is_failed_not_empty(session_factory):
    client = SafeSession(_Session([_Resp(200, json_error=True)]))
    result = _run(client.fetch_json_result("https://example.test/jobs"))
    assert result.ok is False
    assert result.status_code == 200
    assert result.error == "json"
    assert result.payload is None
