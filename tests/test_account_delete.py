# Copyright (C) 2026 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

from typing import Iterator

import pytest
from click.testing import CliRunner
from flask import Flask
from sqlalchemy import sql

import tests
from acoustid import tables as schema
from acoustid.api.v2 import (
    app_api_key_cache,
    check_app_api_key,
    unknown_user_api_key_cache,
    user_api_key_cache,
)
from acoustid.cli import cli
from acoustid.data.account import (
    DELETED_ACCOUNT_NAME,
    USER_KEY_CACHE_PREFIX,
    USER_KEY_REVOKED,
    delete_account,
    lookup_user_api_key,
)
from acoustid.data.application import update_application_status
from acoustid.script import ScriptContext
from tests import (
    make_web_application,
    prepare_database,
    prepare_databases,
    with_script_context,
)

ACCOUNT_ID = 1


@pytest.fixture(autouse=True)
def restore_databases() -> Iterator[None]:
    """Put account 1 and its application back for the tests that follow,
    which do not all reset the databases themselves."""
    yield
    assert tests.script is not None
    with tests.script.context() as ctx:
        prepare_databases(ctx.db)
        ctx.db.session.commit()
        ctx.redis.delete(USER_KEY_CACHE_PREFIX + "user1key")
    for cache in (app_api_key_cache, user_api_key_cache, unknown_user_api_key_cache):
        cache.clear()


APP_ID = 1

PERSONAL_DATA_SQL = """
UPDATE account SET mbuser = 'someone', email = 'someone@example.com',
    email_verified = now(), created_from = '192.0.2.1', admin_message = 'hi'
    WHERE id = 1;
UPDATE application SET email = 'someone@example.com' WHERE id = 1;
INSERT INTO account_openid (openid, account_id) VALUES ('https://openid.example/x', 1);
INSERT INTO account_google (google_user_id, account_id) VALUES ('g123', 1);
INSERT INTO account_email_confirmation (token_hash, account_id, email, expires)
    VALUES ('t1', 1, 'someone@example.com', now() + interval '1 day');
INSERT INTO account_email_signin (token_hash, code_hash, email, expires)
    VALUES ('t2', 'c2', 'Someone@Example.com', now() + interval '1 day');
INSERT INTO account_application_key (apikey, application_id, account_id,
    link_expires, approved) VALUES ('linkedkey', 2, 1, now(), now());
INSERT INTO stats_top_accounts (account_id, count) VALUES (1, 10), (2, 5);
"""


def add_personal_data(ctx: ScriptContext) -> None:
    prepare_database(ctx.db.get_app_db(), PERSONAL_DATA_SQL)
    ctx.db.get_stats_db().execute(
        sql.text(
            "INSERT INTO stats_user_lookups (date, account_id, application_id,"
            " count_hits, count_nohits) VALUES (current_date, 1, 1, 3, 1),"
            " (current_date, 2, 1, 3, 1)"
        )
    )
    ctx.db.session.commit()


def count(ctx: ScriptContext, table: str, where: str = "account_id = 1") -> int:
    conn = (
        ctx.db.get_stats_db() if table.startswith("stats_user") else ctx.db.get_app_db()
    )
    return conn.execute(
        sql.text(f"SELECT count(*) FROM {table} WHERE {where}")
    ).scalar_one()


def is_deleted(ctx: ScriptContext, account_id: int) -> bool:
    return count(ctx, "account", f"id = {account_id} AND deleted IS NOT NULL") == 1


@with_script_context
def test_delete_removes_personal_data_and_sign_in(ctx: ScriptContext) -> None:
    add_personal_data(ctx)
    deletion = delete_account(ctx.db.get_app_db(), ctx.db.get_stats_db(), ACCOUNT_ID)
    ctx.db.session.commit()

    assert deletion is not None
    assert deletion.revoked_user_keys == ["user1key", "linkedkey"]
    assert deletion.deactivated_application_ids == [APP_ID]

    acc = (
        ctx.db.get_app_db()
        .execute(sql.select(schema.account).where(schema.account.c.id == ACCOUNT_ID))
        .one()
    )
    assert acc.name == DELETED_ACCOUNT_NAME
    assert acc.apikey != "user1key"
    assert acc.mbuser is None
    assert acc.email is None
    assert acc.email_verified is None
    assert acc.created_from is None
    assert acc.lastlogin is None
    assert acc.admin_message is None
    assert acc.deleted is not None

    for table in (
        "account_openid",
        "account_google",
        "account_email_confirmation",
        "stats_top_accounts",
        "stats_user_lookups",
    ):
        assert count(ctx, table) == 0, table
    assert count(ctx, "account_email_signin", "true") == 0
    assert count(ctx, "account_application_key", "revoked IS NULL") == 0

    app = (
        ctx.db.get_app_db()
        .execute(
            sql.select(schema.application).where(schema.application.c.id == APP_ID)
        )
        .one()
    )
    assert not app.active
    assert app.email is None

    # Other accounts and the submitted data are left alone.
    assert count(ctx, "stats_top_accounts", "account_id = 2") == 1
    assert count(ctx, "stats_user_lookups", "account_id = 2") == 1
    assert count(ctx, "source") == 1
    assert count(ctx, "application", "id = 2 AND active") == 1


@with_script_context
def test_delete_twice_keeps_the_first_date(ctx: ScriptContext) -> None:
    def deleted() -> object:
        return (
            ctx.db.get_app_db()
            .execute(sql.text("SELECT deleted FROM account WHERE id = 1"))
            .scalar()
        )

    delete_account(ctx.db.get_app_db(), ctx.db.get_stats_db(), ACCOUNT_ID)
    ctx.db.session.commit()
    first = deleted()
    assert delete_account(ctx.db.get_app_db(), ctx.db.get_stats_db(), ACCOUNT_ID)
    ctx.db.session.commit()
    assert deleted() == first
    assert is_deleted(ctx, ACCOUNT_ID)
    assert not is_deleted(ctx, 2)


@with_script_context
def test_delete_unknown_account(ctx: ScriptContext) -> None:
    assert delete_account(ctx.db.get_app_db(), ctx.db.get_stats_db(), 999) is None


@with_script_context
def test_deleted_accounts_application_key_is_refused(ctx: ScriptContext) -> None:
    app_api_key_cache.clear()
    assert check_app_api_key(ctx.config, ctx.db, "app1key") == APP_ID
    delete_account(ctx.db.get_app_db(), ctx.db.get_stats_db(), ACCOUNT_ID)
    ctx.db.session.commit()
    app_api_key_cache.clear()
    assert check_app_api_key(ctx.config, ctx.db, "app1key") is None
    app_api_key_cache.clear()


@with_script_context
def test_key_sync_cannot_reactivate_a_deleted_accounts_application(
    ctx: ScriptContext,
) -> None:
    app_db = ctx.db.get_app_db()
    delete_account(app_db, ctx.db.get_stats_db(), ACCOUNT_ID)
    update_application_status(app_db, APP_ID, True)
    update_application_status(app_db, 2, False)
    update_application_status(app_db, 2, True)
    ctx.db.session.commit()
    assert count(ctx, "application", "id = 1 AND active") == 0
    assert count(ctx, "application", "id = 2 AND active") == 1


@with_script_context
def test_cli_deletes_after_confirmation(ctx: ScriptContext) -> None:
    runner = CliRunner()
    args = ["account", "delete", str(ACCOUNT_ID)]
    with pytest.MonkeyPatch.context() as mp:
        # The test database, not whatever acoustid.conf says.
        mp.setattr("acoustid.cli.Script", lambda config: tests.script)
        result = runner.invoke(cli, args, input="n\n")
        assert result.exit_code == 1
        assert "application 1: App 1 (active)" in result.output
        assert not is_deleted(ctx, ACCOUNT_ID)

        result = runner.invoke(cli, args + ["--yes"])
        assert result.exit_code == 0, result.output
        assert "Deactivated applications: [1]" in result.output
    ctx.db.session.rollback()
    assert is_deleted(ctx, ACCOUNT_ID)


@pytest.fixture()
def web_app(config_file: str) -> Iterator[Flask]:
    app = make_web_application(config_file)
    app.config["TESTING"] = True
    with app.acoustid_script.context() as ctx:  # type: ignore
        new_id = (
            ctx.db.get_app_db()
            .execute(
                sql.text(
                    "INSERT INTO account (name, apikey) VALUES ('Leaving', 'leavingkey')"
                    " RETURNING id"
                )
            )
            .scalar()
        )
        ctx.db.session.commit()
    app.config["LEAVING_ID"] = new_id
    yield app
    with app.acoustid_script.context() as ctx:  # type: ignore
        ctx.db.get_app_db().execute(
            sql.text("DELETE FROM account WHERE id = :id"), {"id": new_id}
        )
        ctx.db.session.commit()


def test_deleted_account_is_signed_out(web_app: Flask) -> None:
    account_id = web_app.config["LEAVING_ID"]
    client = web_app.test_client()
    with client.session_transaction() as flask_session:
        flask_session["id"] = account_id
    assert client.get("/api-key").status_code == 200

    with web_app.acoustid_script.context() as ctx:  # type: ignore
        delete_account(ctx.db.get_app_db(), ctx.db.get_stats_db(), account_id)
        ctx.db.session.commit()

    rv = client.get("/api-key")
    assert rv.status_code == 302
    assert "/login" in rv.headers["Location"]
    with client.session_transaction() as flask_session:
        assert "id" not in flask_session


@with_script_context
def test_keys_bound_during_the_deletion_are_refused(ctx: ScriptContext) -> None:
    """A link approved, or an application made, while the account was being
    deleted escapes the cleanup, so the API checks the owner as well."""
    app_db = ctx.db.get_app_db()
    delete_account(app_db, ctx.db.get_stats_db(), ACCOUNT_ID)
    # As if each committed just after the deletion did.
    prepare_database(
        app_db,
        "INSERT INTO account_application_key (apikey, application_id, account_id,"
        " link_expires, approved) VALUES ('latekey', 2, 1, now(), now());"
        "INSERT INTO application (name, apikey, version, account_id)"
        " VALUES ('Late', 'lateappkey', '0.1', 1);",
    )
    ctx.db.session.commit()

    key = lookup_user_api_key(ctx.db.get_app_db(), "latekey")
    assert key is not None and key.state == USER_KEY_REVOKED
    app_api_key_cache.clear()
    assert check_app_api_key(ctx.config, ctx.db, "lateappkey") is None
    # Another account's keys are unaffected.
    assert check_app_api_key(ctx.config, ctx.db, "app2key") == 2
