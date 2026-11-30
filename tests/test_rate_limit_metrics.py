# Copyright (C) 2026 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

import logging
from typing import Any, List, Tuple, cast
from unittest import mock

import pytest

from acoustid.api import errors, v2
from acoustid.api.v2 import APIHandler
from acoustid.data.application import ApplicationPolicy
from acoustid.data.search_config import SearchConfig


class FakeStatsd:
    def __init__(self) -> None:
        self.counters: List[str] = []

    def incr(self, name: str, count: int = 1) -> None:
        self.counters.append(name)


class FakeRateLimiter:
    """Rejects whichever bucket it is told to."""

    def __init__(self, reject: str) -> None:
        self.reject = reject

    def limit(self, bucket: str, key: str, rate: float) -> bool:
        return bucket == self.reject


@pytest.fixture(autouse=True)
def default_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(v2, "get_search_config", lambda db: SearchConfig())
    monkeypatch.setattr(
        v2, "application_policy", lambda config, db, id: ApplicationPolicy()
    )


def make_handler(reject: str) -> Tuple[APIHandler, FakeStatsd]:
    handler = cast(APIHandler, APIHandler.__new__(APIHandler))
    statsd = FakeStatsd()
    handler.ctx = mock.MagicMock()
    handler.ctx.statsd = statsd
    handler.ctx.config.rate_limiter.global_rate_limit = 100.0
    handler.rate_limiter = cast(Any, FakeRateLimiter(reject))
    return handler, statsd


def test_application_rejection_is_counted() -> None:
    handler, statsd = make_handler("app")

    with pytest.raises(errors.TooManyRequests):
        handler._rate_limit("1.2.3.4", 9201)

    assert statsd.counters == ["api.rate_limit_exceeded_total,bucket=app,app=9201"]


def test_ip_rejection_is_not_tagged_with_the_address() -> None:
    """The IP bucket is reached for every application not exempt from it, so
    the application id is normally set here."""
    handler, statsd = make_handler("ip")

    with pytest.raises(errors.TooManyRequests):
        handler._rate_limit("1.2.3.4", 9201)

    assert statsd.counters == ["api.rate_limit_exceeded_total,bucket=ip,app=9201"]
    assert not any("1.2.3.4" in c for c in statsd.counters)


def test_global_rejection_is_counted() -> None:
    handler, statsd = make_handler("global")

    with pytest.raises(errors.TooManyRequests):
        handler._rate_limit("1.2.3.4", 9201)

    assert statsd.counters == ["api.rate_limit_exceeded_total,bucket=global,app=9201"]


@pytest.mark.parametrize("bucket", ["global", "ip"])
def test_rejection_without_an_application_is_still_tagged(bucket: str) -> None:
    """api.requests_total emits the literal app=None, so this one does too."""
    handler, statsd = make_handler(bucket)

    with pytest.raises(errors.TooManyRequests):
        handler._rate_limit("1.2.3.4", None)

    assert statsd.counters == [
        f"api.rate_limit_exceeded_total,bucket={bucket},app=None"
    ]


def test_nothing_is_counted_when_the_request_is_allowed() -> None:
    handler, statsd = make_handler("nothing")

    handler._rate_limit("1.2.3.4", 9201)

    assert statsd.counters == []


def test_rejection_is_not_logged_above_debug(caplog: pytest.LogCaptureFixture) -> None:
    from acoustid.ratelimiter import RateLimiter

    redis = mock.MagicMock()
    redis.incr.return_value = 10_000
    redis.get.return_value = b"0"

    limiter = RateLimiter(redis, "rl")
    with caplog.at_level(logging.INFO, logger="acoustid.ratelimiter"):
        assert limiter.limit("app", "9201", 1.0) is True

    assert caplog.records == []
