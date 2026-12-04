# Copyright (C) 2026 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

import datetime
from typing import Iterator
from unittest import mock

import pytest
from flask import Flask
from flask.testing import FlaskClient

from acoustid import tables as schema
from acoustid.data.account import create_user_key_link_request
from acoustid.web.sponsor import SPONSOR_URL, sponsor_banner_season
from tests import make_web_application


@pytest.fixture()
def app(config_file: str) -> Iterator[Flask]:
    app = make_web_application(config_file)
    app.config["TESTING"] = True
    yield app
    with app.acoustid_script.context() as ctx:  # type: ignore
        ctx.db.get_app_db().execute(schema.account_application_key.delete())
        ctx.db.get_app_db().execute(
            schema.application.update()
            .where(schema.application.c.id == 1)
            .values(requires_user_key=True)
        )
        ctx.db.session.commit()


@pytest.fixture()
def client(app: Flask) -> FlaskClient:
    client = app.test_client()
    with client.session_transaction() as flask_session:
        flask_session["id"] = 2
    return client


@pytest.mark.parametrize(
    "date,season",
    [
        ("2026-12-05", None),
        ("2026-12-06", 2026),
        ("2026-12-31", 2026),
        ("2027-01-01", 2026),
        ("2027-01-06", 2026),
        ("2027-01-07", None),
        ("2027-06-15", None),
    ],
)
def test_banner_season(date: str, season: int | None) -> None:
    assert sponsor_banner_season(datetime.date.fromisoformat(date)) == season


def get_home(app: Flask, today: datetime.date) -> str:
    with mock.patch("acoustid.web.app.datetime") as fake:
        fake.date.today.return_value = today
        rv = app.test_client().get("/")
    assert rv.status_code == 200
    return rv.text


def test_banner_runs_around_the_end_of_the_year(app: Flask) -> None:
    text = get_home(app, datetime.date(2027, 1, 2))
    assert 'class="sponsor-banner" data-season="2026"' in text
    assert '"sponsor-banner-closed")==="2026"' in text
    assert "sponsoring the project on GitHub" in text


def test_no_banner_the_rest_of_the_year(app: Flask) -> None:
    text = get_home(app, datetime.date(2027, 3, 1))
    assert "sponsor-banner" not in text
    # The footer link is always there.
    assert f'<a href="{SPONSOR_URL}">Sponsor</a>' in text


def get_account_page(client: FlaskClient, today: datetime.date) -> str:
    with mock.patch("acoustid.web.app.datetime") as fake:
        fake.date.today.return_value = today
        rv = client.get("/api-key")
    assert rv.status_code == 200
    return rv.text


def test_account_page_has_a_sponsor_callout(client: FlaskClient) -> None:
    text = get_account_page(client, datetime.date(2027, 3, 1))
    assert 'class="sponsor-callout"' in text
    assert f'<a class="btn" href="{SPONSOR_URL}">Sponsor on GitHub</a>' in text


def test_account_page_has_no_callout_while_the_banner_is_up(
    client: FlaskClient,
) -> None:
    text = get_account_page(client, datetime.date(2026, 12, 20))
    assert 'class="sponsor-banner"' in text
    assert "sponsor-callout" not in text


def set_requires_user_key(app: Flask, value: bool) -> None:
    with app.acoustid_script.context() as ctx:  # type: ignore
        ctx.db.get_app_db().execute(
            schema.application.update()
            .where(schema.application.c.id == 1)
            .values(requires_user_key=value)
        )
        ctx.db.session.commit()


def link(app: Flask, client: FlaskClient) -> tuple[str, str]:
    with app.acoustid_script.context() as ctx:  # type: ignore
        req = create_user_key_link_request(ctx.db.get_app_db(), 1, "nas", None)
        ctx.db.session.commit()
    consent = client.get("/link?code=" + req.link_code)
    assert consent.status_code == 200
    with client.session_transaction() as flask_session:
        token = flask_session["link_csrf_token"]
    done = client.post(
        "/link/approve", data={"code": req.link_code, "csrf_token": token}
    )
    assert done.status_code == 200
    return consent.text, done.text


def test_link_pages_mention_sponsoring_for_applications_needing_a_key(
    app: Flask, client: FlaskClient
) -> None:
    consent, done = link(app, client)
    assert "support it on GitHub Sponsors" in consent
    assert "support it on GitHub Sponsors" in done


def test_link_pages_do_not_mention_sponsoring_for_exempt_applications(
    app: Flask, client: FlaskClient
) -> None:
    set_requires_user_key(app, False)
    consent, done = link(app, client)
    assert "GitHub Sponsors" not in consent
    assert "GitHub Sponsors" not in done


def test_about_page_mentions_sponsoring(app: Flask) -> None:
    rv = app.test_client().get("/about")
    assert rv.status_code == 200
    assert f'<a href="{SPONSOR_URL}">GitHub Sponsors</a>' in rv.text
