# Copyright (C) 2026 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

from typing import Iterator

import pytest
from flask import Flask
from flask.testing import FlaskClient

from acoustid import tables as schema
from tests import make_web_application

ACCOUNT_ID = 2


@pytest.fixture()
def app(config_file: str) -> Iterator[Flask]:
    app = make_web_application(config_file)
    app.config["TESTING"] = True
    yield app
    set_message(app, None)


@pytest.fixture()
def client(app: Flask) -> FlaskClient:
    client = app.test_client()
    with client.session_transaction() as flask_session:
        flask_session["id"] = ACCOUNT_ID
    return client


def set_message(app: Flask, message: str | None) -> None:
    with app.acoustid_script.context() as ctx:  # type: ignore
        ctx.db.get_app_db().execute(
            schema.account.update()
            .where(schema.account.c.id == ACCOUNT_ID)
            .values(admin_message=message)
        )
        ctx.db.session.commit()


def test_message_is_shown_escaped_on_the_account_page(
    app: Flask, client: FlaskClient
) -> None:
    set_message(app, "Please get in touch <b>soon</b> & thanks")
    rv = client.get("/api-key")
    assert rv.status_code == 200
    assert 'class="admin-message"' in rv.text
    assert "Please get in touch &lt;b&gt;soon&lt;/b&gt; &amp; thanks" in rv.text
    assert "<b>soon</b>" not in rv.text
    assert rv.headers["Cache-Control"] == "no-store"


def test_no_message_no_notice(app: Flask, client: FlaskClient) -> None:
    set_message(app, None)
    rv = client.get("/api-key")
    assert rv.status_code == 200
    assert "admin-message" not in rv.text


def test_message_is_only_shown_to_its_account(app: Flask) -> None:
    set_message(app, "For account 2 only")
    client = app.test_client()
    with client.session_transaction() as flask_session:
        flask_session["id"] = 1
    rv = client.get("/api-key")
    assert rv.status_code == 200
    assert "For account 2 only" not in rv.text
