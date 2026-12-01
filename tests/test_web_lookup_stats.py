# Copyright (C) 2026 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

"""The pages that put lookup counts from the stats database together with
applications from the app database."""

import datetime
from typing import Iterator

import pytest
from flask import Flask
from sqlalchemy import sql

import tests
from acoustid import tables as schema
from tests import make_web_application

LAST_MONTH = (
    datetime.date.today().replace(day=1) - datetime.timedelta(days=1)
).replace(day=1)


@pytest.fixture()
def app(config_file: str) -> Iterator[Flask]:
    assert tests.script is not None
    with tests.script.context() as ctx:
        tests.prepare_databases(ctx.db)
        ctx.db.get_stats_db().execute(
            schema.stats_lookups.insert(),
            [
                {
                    "date": LAST_MONTH,
                    "hour": 1,
                    "application_id": 1,
                    "count_hits": 30,
                    "count_nohits": 10,
                },
                {
                    "date": LAST_MONTH,
                    "hour": 2,
                    "application_id": 2,
                    "count_hits": 5,
                    "count_nohits": 0,
                },
                # Not in the app database, which the stats database cannot
                # know about.
                {
                    "date": LAST_MONTH,
                    "hour": 1,
                    "application_id": 9101,
                    "count_hits": 99,
                    "count_nohits": 0,
                },
            ],
        )
        ctx.db.get_app_db().execute(
            schema.account.update()
            .where(schema.account.c.id == 1)
            .values(is_admin=True)
        )
        ctx.db.session.commit()
    app = make_web_application(config_file)
    app.config["TESTING"] = True
    yield app
    with tests.script.context() as ctx:
        ctx.db.get_stats_db().execute(schema.stats_lookups.delete())
        ctx.db.get_app_db().execute(
            schema.account.update().values(is_admin=sql.false())
        )
        ctx.db.session.commit()


def test_application_page_shows_monthly_lookups(app: Flask) -> None:
    client = app.test_client()
    with client.session_transaction() as flask_session:
        flask_session["id"] = 1

    rv = client.get("/application/1")

    assert rv.status_code == 200
    assert LAST_MONTH.strftime("%B %Y") in rv.text
    assert ">40<" in rv.text.replace(" ", "")


def test_admin_stats_lists_known_applications(app: Flask) -> None:
    client = app.test_client()
    with client.session_transaction() as flask_session:
        flask_session["id"] = 1

    rv = client.get("/admin/stats/apps?month=" + LAST_MONTH.strftime("%Y-%m"))

    assert rv.status_code == 200
    text = rv.text
    assert "App 1" in text and "App 2" in text
    # Ordered by lookups, the busiest first.
    assert text.index("App 1") < text.index("App 2")
    assert "75.0%" in text
    assert "9101" not in text
