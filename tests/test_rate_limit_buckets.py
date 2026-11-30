# Copyright (C) 2026 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

from typing import Any, cast
from unittest import mock

import pytest

from acoustid.api import errors
from acoustid.api.v2 import (
    DEFAULT_APPLICATION_RATE_LIMIT,
    MAX_REQUESTS_PER_SECOND,
    APIHandler,
)
from acoustid.config import Config

# Made up for the tests.
BUDGET_APP = 9101
EXEMPT_APP = 9102
DEFAULT_APP = 9103
IP = "198.51.100.7"


class RecordingRateLimiter:
    """Records every bucket checked, and rejects the one it is told to."""

    def __init__(self, reject: str | None = None) -> None:
        self.reject = reject
        self.checked: list[tuple[str, str, float]] = []

    def limit(self, bucket: str, key: str, rate: float) -> bool:
        self.checked.append((bucket, key, rate))
        return bucket == self.reject


def make_handler(
    config: Config, reject: str | None = None
) -> tuple[APIHandler, RecordingRateLimiter]:
    handler = cast(APIHandler, APIHandler.__new__(APIHandler))
    handler.ctx = mock.MagicMock()
    handler.ctx.statsd = None
    handler.ctx.config = config
    limiter = RecordingRateLimiter(reject)
    handler.rate_limiter = cast(Any, limiter)
    return handler, limiter


@pytest.fixture()
def config(tmp_path: Any) -> Config:
    path = tmp_path / "acoustid.conf"
    path.write_text(
        "[rate_limiter]\n"
        "global=100\n"
        f"application.{BUDGET_APP}=20\n"
        f"application.{EXEMPT_APP}=50\n"
        f"ip_exempt.application.{EXEMPT_APP}=true\n"
        "ip.203.0.113.9=10\n"
    )
    config = Config()
    config.read(str(path))
    return config


def test_reads_the_exemption(config: Config) -> None:
    assert config.rate_limiter.applications == {BUDGET_APP: 20.0, EXEMPT_APP: 50.0}
    assert config.rate_limiter.ip_exempt_applications == {EXEMPT_APP}


def test_exemption_set_to_false_is_not_an_exemption(tmp_path: Any) -> None:
    path = tmp_path / "acoustid.conf"
    path.write_text(f"[rate_limiter]\nip_exempt.application.{EXEMPT_APP}=false\n")
    config = Config()
    config.read(str(path))
    assert config.rate_limiter.ip_exempt_applications == set()


def test_unknown_keys_are_ignored(tmp_path: Any) -> None:
    path = tmp_path / "acoustid.conf"
    path.write_text("[rate_limiter]\nsomething.new.123=true\n")
    config = Config()
    config.read(str(path))
    assert config.rate_limiter.applications == {}
    assert config.rate_limiter.ips == {}
    assert config.rate_limiter.ip_exempt_applications == set()


def test_application_with_a_budget_is_still_ip_limited(config: Config) -> None:
    handler, limiter = make_handler(config)

    handler._rate_limit(IP, BUDGET_APP)

    assert limiter.checked == [
        ("app", str(BUDGET_APP), 20.0),
        ("global", "", 100.0),
        ("ip", IP, MAX_REQUESTS_PER_SECOND),
    ]


def test_application_with_a_budget_is_refused_by_the_ip_limit(
    config: Config,
) -> None:
    handler, _ = make_handler(config, reject="ip")

    with pytest.raises(errors.TooManyRequests):
        handler._rate_limit(IP, BUDGET_APP)


def test_ip_override_applies_to_an_application_with_a_budget(
    config: Config,
) -> None:
    handler, limiter = make_handler(config)

    handler._rate_limit("203.0.113.9", BUDGET_APP)

    assert limiter.checked[-1] == ("ip", "203.0.113.9", 10.0)


def test_exempt_application_is_not_ip_limited(config: Config) -> None:
    handler, limiter = make_handler(config, reject="ip")

    handler._rate_limit(IP, EXEMPT_APP)

    assert limiter.checked == [
        ("app", str(EXEMPT_APP), 50.0),
        ("global", "", 100.0),
    ]


@pytest.mark.parametrize("bucket", ["app", "global"])
def test_exempt_application_is_still_app_and_globally_limited(
    config: Config, bucket: str
) -> None:
    handler, _ = make_handler(config, reject=bucket)

    with pytest.raises(errors.TooManyRequests):
        handler._rate_limit(IP, EXEMPT_APP)


def test_default_application_is_unchanged(config: Config) -> None:
    handler, limiter = make_handler(config)

    handler._rate_limit(IP, DEFAULT_APP)

    assert limiter.checked == [
        ("app", str(DEFAULT_APP), DEFAULT_APPLICATION_RATE_LIMIT),
        ("global", "", 100.0),
        ("ip", IP, MAX_REQUESTS_PER_SECOND),
    ]


def test_request_without_an_application_is_unchanged(config: Config) -> None:
    handler, limiter = make_handler(config)

    handler._rate_limit(IP, None)

    assert limiter.checked == [
        ("global", "", 100.0),
        ("ip", IP, MAX_REQUESTS_PER_SECOND),
    ]
