# Copyright (C) 2026 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

import json
from typing import Any, Dict

import pytest
from sqlalchemy import sql
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

from acoustid import tables as schema
from acoustid.api import errors, v1, v2
from acoustid.api.v2 import application_policy_cache
from acoustid.script import ScriptContext
from tests import TEST_1_FP, TEST_1_LENGTH, with_script_context

SUBMISSION = {
    "client": "app1key",
    "user": "user1key",
    "duration": str(TEST_1_LENGTH),
    "fingerprint": TEST_1_FP,
    "mbid": "b9c05616-1874-4d5d-b30e-6b959c922d28",
}


def disable_submissions(ctx: ScriptContext, application_id: int) -> None:
    ctx.db.get_app_db().execute(
        schema.application.update()
        .where(schema.application.c.id == application_id)
        .values(submissions_disabled=True)
    )
    # The policy is cached per application id.
    application_policy_cache.clear()


def handle(ctx: ScriptContext, handler_class: Any, values: Dict[str, str]) -> Any:
    builder = EnvironBuilder(method="POST", data=values)
    return handler_class(ctx).handle(Request(builder.get_environ()))


def count_submissions(ctx: ScriptContext) -> int:
    return (
        ctx.db.get_ingest_db()
        .execute(sql.select(sql.func.count()).select_from(schema.submission))
        .scalar_one()
    )


@pytest.mark.parametrize("handler_class", [v2.SubmitHandler, v1.SubmitHandler])
def test_submissions_are_refused_and_nothing_is_stored(handler_class: Any) -> None:
    @with_script_context
    def check(ctx: ScriptContext) -> None:
        disable_submissions(ctx, 1)
        try:
            values = dict(SUBMISSION)
            if handler_class is v2.SubmitHandler:
                values["format"] = "json"
            resp = handle(ctx, handler_class, values)
            assert resp.status_code == 403, resp.data
            if handler_class is v2.SubmitHandler:
                error = json.loads(resp.data)["error"]
                assert error["code"] == errors.ERROR_NOT_ALLOWED
                assert "not accepted" in error["message"]
            assert count_submissions(ctx) == 0
        finally:
            application_policy_cache.clear()

    check()


@with_script_context
def test_other_applications_still_submit(ctx: ScriptContext) -> None:
    disable_submissions(ctx, 2)
    try:
        resp = handle(ctx, v2.SubmitHandler, dict(SUBMISSION, format="json"))
        assert resp.status_code == 200, resp.data
        assert count_submissions(ctx) == 1
    finally:
        application_policy_cache.clear()


@with_script_context
def test_lookups_still_work(ctx: ScriptContext) -> None:
    disable_submissions(ctx, 1)
    try:
        values = {
            "format": "json",
            "client": "app1key",
            "user": "user1key",
            "duration": str(TEST_1_LENGTH),
            "fingerprint": TEST_1_FP,
        }
        resp = handle(ctx, v2.LookupHandler, values)
        assert resp.status_code == 200, resp.data
        assert json.loads(resp.data)["status"] == "ok"
    finally:
        application_policy_cache.clear()
