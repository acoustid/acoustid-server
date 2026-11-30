# Copyright (C) 2026 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

from typing import Any, Callable, cast
from unittest import mock

import pytest
from sqlalchemy import sql
from sqlalchemy.engine import Connection
from werkzeug.datastructures import MultiDict

from acoustid import tables as schema
from acoustid.api import errors, v2
from acoustid.api.v2 import (
    DEFAULT_APPLICATION_RATE_LIMIT,
    MAX_REQUESTS_PER_SECOND,
    APIHandler,
)
from acoustid.api.v2.internal import (
    UpdateApplicationStatusHandler,
    UpdateApplicationStatusHandlerParams,
)
from acoustid.config import Config
from acoustid.data.application import ApplicationPolicy, lookup_application_policy
from acoustid.data.search_config import (
    SearchConfig,
    SearchConfigCache,
    load_search_config,
)
from acoustid.script import ScriptContext
from tests import with_database, with_script_context

# Made up for the tests.
BUDGET_APP = 9101
EXEMPT_APP = 9102
DEFAULT_APP = 9103
IP = "198.51.100.7"
CONFIG_GLOBAL = 100.0

POLICIES = {
    BUDGET_APP: ApplicationPolicy(rate_limit=20.0),
    EXEMPT_APP: ApplicationPolicy(rate_limit=50.0, ip_rate_limit_exempt=True),
}


class RecordingRateLimiter:
    """Records every bucket checked, and rejects the one it is told to."""

    def __init__(self, reject: str | None = None) -> None:
        self.reject = reject
        self.checked: list[tuple[str, str, float]] = []

    def limit(self, bucket: str, key: str, rate: float) -> bool:
        self.checked.append((bucket, key, rate))
        return bucket == self.reject


def make_handler(
    monkeypatch: pytest.MonkeyPatch,
    reject: str | None = None,
    tunables: SearchConfig = SearchConfig(),
) -> tuple[APIHandler, RecordingRateLimiter]:
    monkeypatch.setattr(v2, "get_search_config", lambda db: tunables)
    monkeypatch.setattr(
        v2,
        "application_policy",
        lambda config, db, id: POLICIES.get(id, ApplicationPolicy()),
    )
    handler = cast(APIHandler, APIHandler.__new__(APIHandler))
    handler.ctx = mock.MagicMock()
    handler.ctx.statsd = None
    handler.ctx.config = Config()
    handler.ctx.config.rate_limiter.global_rate_limit = CONFIG_GLOBAL
    limiter = RecordingRateLimiter(reject)
    handler.rate_limiter = cast(Any, limiter)
    return handler, limiter


def test_application_with_a_budget_is_still_ip_limited(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler, limiter = make_handler(monkeypatch)

    handler._rate_limit(IP, BUDGET_APP)

    assert limiter.checked == [
        ("app", str(BUDGET_APP), 20.0),
        ("global", "", CONFIG_GLOBAL),
        ("ip", IP, MAX_REQUESTS_PER_SECOND),
    ]


def test_application_with_a_budget_is_refused_by_the_ip_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler, _ = make_handler(monkeypatch, reject="ip")

    with pytest.raises(errors.TooManyRequests):
        handler._rate_limit(IP, BUDGET_APP)


def test_exempt_application_is_not_ip_limited(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler, limiter = make_handler(monkeypatch, reject="ip")

    handler._rate_limit(IP, EXEMPT_APP)

    assert limiter.checked == [
        ("app", str(EXEMPT_APP), 50.0),
        ("global", "", CONFIG_GLOBAL),
    ]


@pytest.mark.parametrize("bucket", ["app", "global"])
def test_exempt_application_is_still_app_and_globally_limited(
    monkeypatch: pytest.MonkeyPatch, bucket: str
) -> None:
    handler, _ = make_handler(monkeypatch, reject=bucket)

    with pytest.raises(errors.TooManyRequests):
        handler._rate_limit(IP, EXEMPT_APP)


def test_null_means_the_code_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    handler, limiter = make_handler(monkeypatch)

    handler._rate_limit(IP, DEFAULT_APP)

    assert limiter.checked == [
        ("app", str(DEFAULT_APP), DEFAULT_APPLICATION_RATE_LIMIT),
        ("global", "", CONFIG_GLOBAL),
        ("ip", IP, MAX_REQUESTS_PER_SECOND),
    ]


def test_request_without_an_application(monkeypatch: pytest.MonkeyPatch) -> None:
    handler, limiter = make_handler(monkeypatch)

    handler._rate_limit(IP, None)

    assert limiter.checked == [
        ("global", "", CONFIG_GLOBAL),
        ("ip", IP, MAX_REQUESTS_PER_SECOND),
    ]


def test_search_config_overrides_the_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tunables = SearchConfig(
        global_rate_limit=300.0, default_app_rate_limit=7.0, default_ip_rate_limit=2.0
    )
    handler, limiter = make_handler(monkeypatch, tunables=tunables)

    handler._rate_limit(IP, DEFAULT_APP)
    handler._rate_limit(IP, BUDGET_APP)

    assert limiter.checked == [
        ("app", str(DEFAULT_APP), 7.0),
        ("global", "", 300.0),
        ("ip", IP, 2.0),
        # The application's own budget wins over the default.
        ("app", str(BUDGET_APP), 20.0),
        ("global", "", 300.0),
        ("ip", IP, 2.0),
    ]


def test_null_search_config_column_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler, limiter = make_handler(
        monkeypatch, tunables=SearchConfig(default_ip_rate_limit=2.0)
    )

    handler._rate_limit(IP, DEFAULT_APP)

    assert limiter.checked == [
        ("app", str(DEFAULT_APP), DEFAULT_APPLICATION_RATE_LIMIT),
        ("global", "", CONFIG_GLOBAL),
        ("ip", IP, 2.0),
    ]


def test_config_reads_only_the_global_limit(tmp_path: Any) -> None:
    path = tmp_path / "acoustid.conf"
    path.write_text("[rate_limiter]\nglobal=250\napplication.123=4\nip.192.0.2.1=10\n")
    config = Config()
    config.read(str(path))
    assert config.rate_limiter.global_rate_limit == 250.0
    assert not hasattr(config.rate_limiter, "applications")
    assert not hasattr(config.rate_limiter, "ips")


@with_database
def test_load_search_config(conn) -> None:
    table = schema.search_config
    conn.execute(table.delete())
    assert load_search_config(conn) == SearchConfig()

    conn.execute(table.insert().values(id=1, default_ip_rate_limit=3.0))
    assert load_search_config(conn) == SearchConfig(default_ip_rate_limit=3.0)


class FakeConnection:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error

    def __enter__(self) -> "FakeConnection":
        if self.error is not None:
            raise self.error
        return self

    def __exit__(self, *args: Any) -> None:
        pass


def fake_connect(error: Exception | None = None) -> Callable[[], Connection]:
    return cast(Callable[[], Connection], lambda: FakeConnection(error))


def test_search_config_cache_refreshes_after_the_interval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    values = iter([SearchConfig(global_rate_limit=1.0), SearchConfig()])
    monkeypatch.setattr(
        "acoustid.data.search_config.load_search_config", lambda conn: next(values)
    )
    now = [1000.0]
    monkeypatch.setattr("acoustid.data.search_config.time.monotonic", lambda: now[0])
    cache = SearchConfigCache(interval=15.0)

    assert cache.get(fake_connect()) == SearchConfig(global_rate_limit=1.0)
    now[0] += 14.0
    assert cache.get(fake_connect()) == SearchConfig(global_rate_limit=1.0)
    now[0] += 2.0
    assert cache.get(fake_connect()) == SearchConfig()


def test_search_config_cache_keeps_the_last_good_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    good = SearchConfig(default_app_rate_limit=5.0)
    monkeypatch.setattr(
        "acoustid.data.search_config.load_search_config", lambda conn: good
    )
    now = [1000.0]
    monkeypatch.setattr("acoustid.data.search_config.time.monotonic", lambda: now[0])
    cache = SearchConfigCache(interval=15.0)
    assert cache.get(fake_connect()) == good

    now[0] += 20.0
    assert cache.get(fake_connect(RuntimeError("database is down"))) == good


def test_search_config_cache_starts_with_the_defaults() -> None:
    failing = fake_connect(RuntimeError("database is down"))
    assert SearchConfigCache().get(failing) == SearchConfig()


def update_status(ctx: ScriptContext, **values: str) -> dict[str, Any]:
    params = UpdateApplicationStatusHandlerParams(ctx.config)
    params.parse(
        MultiDict({"account_id": "1", "application_id": "1", "active": "1", **values}),
        ctx.db,
    )
    return UpdateApplicationStatusHandler(ctx)._handle_internal(params)


def policy_of(ctx: ScriptContext) -> ApplicationPolicy:
    return lookup_application_policy(ctx.db.get_app_db(), 1)


@with_script_context
def test_sync_sets_the_rate_limits(ctx: ScriptContext) -> None:
    response = update_status(ctx, rate_limit="12.5", ip_rate_limit_exempt="1")

    assert response["rate_limit"] == 12.5
    assert response["ip_rate_limit_exempt"] is True
    assert policy_of(ctx) == ApplicationPolicy(
        rate_limit=12.5, ip_rate_limit_exempt=True
    )


@with_script_context
def test_sync_leaves_the_rate_limits_alone_when_omitted(ctx: ScriptContext) -> None:
    update_status(ctx, rate_limit="12.5", ip_rate_limit_exempt="1")

    response = update_status(ctx)

    assert "rate_limit" not in response
    assert "ip_rate_limit_exempt" not in response
    assert policy_of(ctx) == ApplicationPolicy(
        rate_limit=12.5, ip_rate_limit_exempt=True
    )


@with_script_context
def test_sync_clears_the_rate_limits(ctx: ScriptContext) -> None:
    update_status(ctx, rate_limit="12.5", ip_rate_limit_exempt="1")

    response = update_status(ctx, rate_limit="", ip_rate_limit_exempt="")

    assert response["rate_limit"] is None
    assert response["ip_rate_limit_exempt"] is False
    assert policy_of(ctx) == ApplicationPolicy()


@with_script_context
def test_sync_refuses_a_bad_rate_limit(ctx: ScriptContext) -> None:
    for value in ["fast", "0", "-1", "nan", "inf"]:
        with pytest.raises(errors.InvalidParameterError):
            update_status(ctx, rate_limit=value)
    assert policy_of(ctx) == ApplicationPolicy()


@with_script_context
def test_policy_cache_is_keyed_on_the_application_only(ctx: ScriptContext) -> None:
    """The cache key leaves out config and db, which are the same in every
    call; two applications must still get their own entries."""
    v2.application_policy_cache.clear()
    app = schema.application
    ctx.db.get_app_db().execute(
        app.update().where(app.c.id == 1).values(rate_limit=33.0)
    )
    try:
        assert v2.application_policy(ctx.config, ctx.db, 1).rate_limit == 33.0
        assert v2.application_policy(ctx.config, ctx.db, 2).rate_limit is None
        assert v2.application_policy(ctx.config, ctx.db, None) == ApplicationPolicy()
    finally:
        v2.application_policy_cache.clear()
    assert (
        ctx.db.get_app_db()
        .execute(sql.select(app.c.rate_limit).where(app.c.id == 2))
        .scalar()
        is None
    )
