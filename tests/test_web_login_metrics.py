# Copyright (C) 2026 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

import logging
import uuid
from typing import Any, Iterator
from unittest import mock

import pytest
import requests
from flask import Flask
from rauth import OAuth2Service

from acoustid import tables as schema
from tests import make_web_application
from tests.test_web import attempt_musicbrainz_login, stub_musicbrainz_oauth
from tests.test_web_google_email import google_login
from tests.test_web_signin import enter_code, read_mail, request_signin, use_link


@pytest.fixture()
def app(config_file: str) -> Iterator[Flask]:
    app = make_web_application(config_file)
    app.config["TESTING"] = True
    yield app
    with app.acoustid_script.context() as ctx:  # type: ignore
        conn = ctx.db.get_app_db()
        conn.execute(schema.account_email_signin.delete())
        conn.execute(schema.account_google.delete())
        conn.execute(schema.account.delete().where(schema.account.c.id > 2))
        conn.execute(
            schema.account.update().values(email=None, email_verified=None, mbuser=None)
        )
        ctx.db.session.commit()


@pytest.fixture()
def counters(app: Flask) -> Iterator[list[str]]:
    names: list[str] = []
    statsd = mock.Mock()
    statsd.incr.side_effect = lambda name, *args, **kwargs: names.append(name)
    with mock.patch.object(app.acoustid_script, "statsd", statsd):  # type: ignore
        yield names


def logins(names: list[str]) -> list[str]:
    return [n for n in names if n.startswith("web.login")]


def test_musicbrainz_sign_up_then_sign_in(
    app: Flask, monkeypatch: pytest.MonkeyPatch, counters: list[str]
) -> None:
    sub = "mb-%s" % uuid.uuid4().hex[:8]
    stub_musicbrainz_oauth(
        monkeypatch, b'{"access_token": "t"}', ('{"sub": "%s"}' % sub).encode()
    )
    assert attempt_musicbrainz_login(app).status_code == 302
    assert attempt_musicbrainz_login(app).status_code == 302
    assert logins(counters) == [
        "web.logins_total,method=musicbrainz,new_account=true",
        "web.logins_total,method=musicbrainz,new_account=false",
    ]


def test_google_sign_up_then_sign_in(
    app: Flask, monkeypatch: pytest.MonkeyPatch, counters: list[str]
) -> None:
    claims = {"sub": uuid.uuid4().hex}
    first = google_login(app, monkeypatch, claims)
    second = google_login(app, monkeypatch, claims)
    assert first == second
    assert logins(counters) == [
        "web.logins_total,method=google,new_account=true",
        "web.logins_total,method=google,new_account=false",
    ]


def test_email_sign_up_then_sign_in(app: Flask, counters: list[str]) -> None:
    email = "test-%s@example.com" % uuid.uuid4().hex
    client = app.test_client()
    request_signin(client, email)
    _, code = read_mail(email)
    enter_code(client, code)

    other = app.test_client()
    request_signin(other, email)
    link, _ = read_mail(email, latest=True)
    use_link(other, link)

    assert logins(counters) == [
        "web.logins_total,method=email,new_account=true",
        "web.logins_total,method=email,new_account=false",
    ]


def test_email_failures(app: Flask, counters: list[str]) -> None:
    email = "test-%s@example.com" % uuid.uuid4().hex
    client = app.test_client()
    request_signin(client, email)
    _, code = read_mail(email)
    wrong = "%06d" % ((int(code) + 1) % 1_000_000)
    assert enter_code(client, wrong).status_code == 400
    assert use_link(client, "/login/email/link?token=not-a-token").status_code == 400
    assert logins(counters) == [
        "web.login_failures_total,method=email,reason=wrong_code",
        "web.login_failures_total,method=email,reason=expired_link",
    ]


@pytest.mark.parametrize("step", ["token", "userinfo"])
def test_musicbrainz_network_error_is_a_login_failure(
    app: Flask,
    monkeypatch: pytest.MonkeyPatch,
    counters: list[str],
    caplog: pytest.LogCaptureFixture,
    step: str,
) -> None:
    stub_musicbrainz_oauth(monkeypatch, b'{"access_token": "a-secret-token"}')

    def fail(*args: Any, **kwargs: Any) -> Any:
        raise requests.exceptions.SSLError("EOF occurred in violation of protocol")

    if step == "token":
        monkeypatch.setattr(OAuth2Service, "get_raw_access_token", fail)
    else:

        class Failing:
            get = staticmethod(fail)

        monkeypatch.setattr(OAuth2Service, "get_session", lambda self, token: Failing())

    with caplog.at_level(logging.WARNING):
        rv = attempt_musicbrainz_login(app)

    # The "try again" redirect, not an error page.
    assert rv.status_code == 302
    assert "/login?error=" in rv.headers["Location"]
    assert logins(counters) == [
        "web.login_failures_total,method=musicbrainz,reason=provider_error"
    ]
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert "a-secret-token" not in caplog.text
    assert "SSLError" in caplog.text


def test_google_network_error_is_a_login_failure(
    app: Flask, monkeypatch: pytest.MonkeyPatch, counters: list[str]
) -> None:
    def fail(*args: Any, **kwargs: Any) -> Any:
        raise requests.exceptions.ConnectionError("connection reset")

    monkeypatch.setattr(OAuth2Service, "get_raw_access_token", fail)
    client = app.test_client()
    with client.session_transaction() as flask_session:
        flask_session["google_login_token"] = "state"
    rv = client.get("/login/google", query_string={"code": "c", "state": "state"})
    assert rv.status_code == 302
    assert "/login?error=" in rv.headers["Location"]
    assert logins(counters) == [
        "web.login_failures_total,method=google,reason=provider_error"
    ]


def test_state_mismatch_is_counted(app: Flask, counters: list[str]) -> None:
    client = app.test_client()
    with client.session_transaction() as flask_session:
        flask_session["google_login_token"] = "ours"
    client.get("/login/google", query_string={"code": "c", "state": "theirs"})
    assert logins(counters) == [
        "web.login_failures_total,method=google,reason=state_mismatch"
    ]


def test_invalid_grant_is_an_expired_link(
    app: Flask, monkeypatch: pytest.MonkeyPatch, counters: list[str]
) -> None:
    stub_musicbrainz_oauth(monkeypatch, b'{"error": "invalid_grant"}')
    attempt_musicbrainz_login(app)
    assert logins(counters) == [
        "web.login_failures_total,method=musicbrainz,reason=expired_link"
    ]


@pytest.fixture()
def no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("acoustid.web.views.user.time.sleep", lambda s: None)


def flaky(errors: list[Exception], result: Any) -> Any:
    """Raises each of `errors` in turn, then returns `result`; counts calls."""

    def call(*args: Any, **kwargs: Any) -> Any:
        call.calls += 1  # type: ignore[attr-defined]
        if errors:
            raise errors.pop(0)
        return result

    call.calls = 0  # type: ignore[attr-defined]
    return call


def test_token_request_is_retried_when_the_connection_failed(
    app: Flask, monkeypatch: pytest.MonkeyPatch, counters: list[str], no_sleep: None
) -> None:
    from tests.test_web import FakeResponse

    stub_musicbrainz_oauth(monkeypatch, b"{}")
    token = flaky(
        [requests.exceptions.SSLError("EOF occurred in violation of protocol")],
        FakeResponse(b'{"access_token": "t"}'),
    )
    monkeypatch.setattr(OAuth2Service, "get_raw_access_token", token)
    rv = attempt_musicbrainz_login(app)
    assert rv.status_code == 302 and "/login" not in rv.headers["Location"]
    assert token.calls == 2
    assert logins(counters) == ["web.logins_total,method=musicbrainz,new_account=true"]


def test_token_request_is_not_retried_once_sent(
    app: Flask, monkeypatch: pytest.MonkeyPatch, counters: list[str], no_sleep: None
) -> None:
    """Dropped while waiting for the answer: the code may be spent already."""
    from tests.test_web import FakeResponse

    token = flaky(
        [requests.exceptions.ConnectionError("Connection aborted.")],
        FakeResponse(b'{"access_token": "t"}'),
    )
    monkeypatch.setattr(OAuth2Service, "get_raw_access_token", token)
    attempt_musicbrainz_login(app)
    assert token.calls == 1
    assert logins(counters) == [
        "web.login_failures_total,method=musicbrainz,reason=provider_error"
    ]


def test_userinfo_request_is_retried(
    app: Flask, monkeypatch: pytest.MonkeyPatch, counters: list[str], no_sleep: None
) -> None:
    from tests.test_web import FakeResponse

    stub_musicbrainz_oauth(monkeypatch, b'{"access_token": "t"}')
    get = flaky(
        [
            requests.exceptions.ConnectionError("RemoteDisconnected"),
            requests.exceptions.SSLError("EOF occurred in violation of protocol"),
        ],
        FakeResponse(b'{"sub": "mb-retried"}'),
    )

    class Session:
        pass

    session = Session()
    session.get = get  # type: ignore[attr-defined]
    monkeypatch.setattr(OAuth2Service, "get_session", lambda self, token: session)
    rv = attempt_musicbrainz_login(app)
    assert rv.status_code == 302 and "/login" not in rv.headers["Location"]
    assert get.calls == 3
    assert logins(counters) == ["web.logins_total,method=musicbrainz,new_account=true"]


def test_retries_give_up(
    app: Flask, monkeypatch: pytest.MonkeyPatch, counters: list[str], no_sleep: None
) -> None:
    token = flaky([requests.exceptions.ConnectTimeout("timed out")] * 3, None)
    monkeypatch.setattr(OAuth2Service, "get_raw_access_token", token)
    attempt_musicbrainz_login(app)
    assert token.calls == 3
    assert logins(counters) == [
        "web.login_failures_total,method=musicbrainz,reason=provider_error"
    ]


def test_never_sent() -> None:
    import urllib3

    from acoustid.web.views.user import never_sent

    refused = urllib3.exceptions.MaxRetryError(
        None, "/", urllib3.exceptions.NewConnectionError(None, "refused")  # type: ignore[arg-type]
    )
    assert never_sent(requests.exceptions.ConnectionError(refused))
    assert never_sent(requests.exceptions.ConnectTimeout())
    assert never_sent(requests.exceptions.SSLError())
    assert not never_sent(requests.exceptions.ConnectionError("Connection aborted."))
    assert not never_sent(requests.exceptions.ReadTimeout())
