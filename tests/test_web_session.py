# Copyright (C) 2026 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

import datetime
import json
import pickle
import time
from typing import Any
from unittest import mock

import pytest
from flask import Flask
from flask.sessions import SecureCookieSessionInterface
from flask.testing import FlaskClient
from itsdangerous import base64_decode, base64_encode

from acoustid.web import session as web_session
from acoustid.web.session import LEGACY_SESSION_LIFETIME, SESSION_LIFETIME
from tests import make_web_application


@pytest.fixture()
def app(config_file: str) -> Flask:
    app = make_web_application(config_file)
    app.config["TESTING"] = True
    return app


@pytest.fixture()
def client(app: Flask) -> FlaskClient:
    return app.test_client()


def pickled_cookie(app: Flask, data: dict[str, Any], secret: str | None = None) -> str:
    """A cookie as the website issued them before JSON."""
    interface = SecureCookieSessionInterface()
    interface.serializer = pickle  # type: ignore[assignment]
    if secret is not None:
        app = Flask("other")
        app.secret_key = secret
    signer = interface.get_signing_serializer(app)
    assert signer is not None
    value = signer.dumps(data)
    return value.decode() if isinstance(value, bytes) else value


def cookie_payload(client: FlaskClient) -> bytes:
    cookie = client.get_cookie("session")
    assert cookie is not None
    payload = cookie.value.split(".")[0]
    return base64_decode(payload)


def session_of(client: FlaskClient) -> dict[str, Any]:
    with client.session_transaction() as flask_session:
        return dict(flask_session)


def test_json_round_trip(client: FlaskClient) -> None:
    with client.session_transaction() as flask_session:
        flask_session["id"] = 1
        flask_session["notice"] = ("linked", {"mbuser": "x"})

    assert json.loads(cookie_payload(client))["id"] == 1
    assert client.get("/").status_code == 200
    assert session_of(client) == {"id": 1, "notice": ("linked", {"mbuser": "x"})}


def test_pickled_cookie_is_read_and_reissued_as_json(
    app: Flask, client: FlaskClient
) -> None:
    client.set_cookie("session", pickled_cookie(app, {"id": 1, "notice": ("a", "b")}))

    rv = client.get("/")

    assert rv.status_code == 200
    assert "session=" in rv.headers["Set-Cookie"]
    payload = json.loads(cookie_payload(client))
    assert payload["id"] == 1
    # Signed in before sessions were permanent: now it renews with use.
    assert payload["_permanent"] is True
    assert session_of(client)["notice"] == ("a", "b")


def test_pickled_cookie_without_sign_in_stays_a_browser_session(
    app: Flask, client: FlaskClient
) -> None:
    client.set_cookie("session", pickled_cookie(app, {"csrf": "t"}))

    client.get("/")

    assert json.loads(cookie_payload(client)) == {"csrf": "t"}
    cookie = client.get_cookie("session")
    assert cookie is not None and cookie.expires is None


def test_pickle_signed_with_another_secret_is_not_unpickled(
    app: Flask, client: FlaskClient
) -> None:
    client.set_cookie("session", pickled_cookie(app, {"id": 1}, secret="other"))

    with mock.patch.object(web_session.pickle, "loads") as loads:
        client.get("/")

    loads.assert_not_called()
    assert "id" not in session_of(client)


def test_tampered_pickle_is_not_unpickled(app: Flask, client: FlaskClient) -> None:
    value = pickled_cookie(app, {"id": 1})
    _, rest = value.split(".", 1)
    forged = pickle.dumps({"id": 2})
    client.set_cookie("session", base64_encode(forged).decode() + "." + rest)

    with mock.patch.object(web_session.pickle, "loads") as loads:
        client.get("/")

    loads.assert_not_called()
    assert "id" not in session_of(client)


def test_pickled_cookie_keeps_its_old_lifetime(app: Flask, client: FlaskClient) -> None:
    issued = time.time() - LEGACY_SESSION_LIFETIME.total_seconds() - 60
    with mock.patch("itsdangerous.timed.time.time", return_value=issued):
        value = pickled_cookie(app, {"id": 1})
    client.set_cookie("session", value)

    client.get("/")

    assert "id" not in session_of(client)


def test_json_cookie_lasts_the_new_lifetime(app: Flask, client: FlaskClient) -> None:
    with client.session_transaction() as flask_session:
        flask_session["id"] = 1
        flask_session.permanent = True
    value = client.get_cookie("session").value  # type: ignore[union-attr]
    later = time.time() + LEGACY_SESSION_LIFETIME.total_seconds() + 60
    client.set_cookie("session", value)

    with mock.patch("itsdangerous.timed.time.time", return_value=later):
        with client.session_transaction() as flask_session:
            assert flask_session.get("id") == 1


def assert_expires_in_session_lifetime(client: FlaskClient) -> None:
    cookie = client.get_cookie("session")
    assert cookie is not None and cookie.expires is not None
    expected = datetime.datetime.now(datetime.timezone.utc) + SESSION_LIFETIME
    assert abs(cookie.expires - expected) < datetime.timedelta(minutes=5)


def test_permanent_session_is_renewed_on_each_request(client: FlaskClient) -> None:
    with client.session_transaction() as flask_session:
        flask_session["id"] = 1
        flask_session.permanent = True

    rv = client.get("/")

    assert "session=" in rv.headers["Set-Cookie"]
    assert_expires_in_session_lifetime(client)
