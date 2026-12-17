# Copyright (C) 2011 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

import logging
from typing import Any, NamedTuple

from sqlalchemy import sql

from acoustid import tables as schema
from acoustid.db import AppDB
from acoustid.utils import generate_api_key

logger = logging.getLogger(__name__)


def lookup_application_id_by_apikey(
    conn: AppDB, apikey: str, only_active: bool = False
) -> int | None:
    query = sql.select(schema.application.c.id).where(
        schema.application.c.apikey == apikey
    )
    if only_active:
        query = query.where(schema.application.c.active.is_(True))
        # Also checked here, not only set inactive by delete_account, so an
        # application made or re-enabled during the deletion is refused too.
        owner = schema.account
        query = query.where(
            ~sql.exists().where(
                owner.c.id == schema.application.c.account_id,
                owner.c.deleted.is_not(None),
            )
        )
    return conn.execute(query).scalar()


class ApplicationPolicy(NamedTuple):
    """What the API enforces for an application, read once and cached."""

    # Whether lookups with its key must carry a user key.
    requires_user_key: bool = True
    # Its budget in requests per second. None means the default.
    rate_limit: float | None = None
    # Whether it is exempt from the per-IP limit, for an application that
    # relays its users' traffic through its own servers.
    ip_rate_limit_exempt: bool = False
    # Whether submissions with its key are refused.
    submissions_disabled: bool = False


def lookup_application_policy(conn: AppDB, application_id: int) -> ApplicationPolicy:
    """The policy for this application, keyed on its id.

    Keyed on the id rather than the API key so it can be cached separately
    from check_app_api_key. Applications are few and the result is cached per
    id, so this is about one query per application per minute, not one per
    request.

    An unknown id gets the defaults: an application that cannot be read must
    not thereby become exempt from anything.
    """
    table = schema.application
    query = sql.select(
        table.c.requires_user_key,
        table.c.rate_limit,
        table.c.ip_rate_limit_exempt,
        table.c.submissions_disabled,
    ).where(table.c.id == application_id)
    row = conn.execute(query).one_or_none()
    if row is None:
        return ApplicationPolicy()
    return ApplicationPolicy(
        requires_user_key=(
            True if row.requires_user_key is None else bool(row.requires_user_key)
        ),
        rate_limit=row.rate_limit,
        ip_rate_limit_exempt=bool(row.ip_rate_limit_exempt),
        submissions_disabled=bool(row.submissions_disabled),
    )


def lookup_application_id(
    conn: AppDB, application_id: str, account_id: int | None = None
) -> int | None:
    query = sql.select(schema.application.c.id).where(
        schema.application.c.id == application_id
    )
    if account_id is not None:
        query = query.where(schema.application.c.account_id == account_id)
    return conn.execute(query).scalar()


def find_applications_by_account(conn: AppDB, account_id: int) -> list[dict[str, Any]]:
    query = sql.select(schema.application).where(
        schema.application.c.account_id == account_id
    )
    query = query.order_by(schema.application.c.name)
    return [dict(i._mapping) for i in conn.execute(query).fetchall()]


def find_applications_by_apikeys(
    conn: AppDB, apikeys: list[str]
) -> list[dict[str, Any]]:
    query = sql.select(schema.application).where(
        schema.application.c.apikey.in_(apikeys)
    )
    return [dict(i._mapping) for i in conn.execute(query).fetchall()]


def insert_application(conn: AppDB, data: dict[str, Any]) -> tuple[int, str]:
    """
    Insert a new application into the database
    """
    api_key = generate_api_key()
    insert_stmt = schema.application.insert().values(
        {
            "name": data["name"],
            "version": data["version"],
            "email": data.get("email"),
            "website": data.get("website"),
            "account_id": data["account_id"],
            "apikey": api_key,
        }
    )
    if "requires_user_key" in data:
        insert_stmt = insert_stmt.values(requires_user_key=data["requires_user_key"])
    id = conn.execute(insert_stmt).inserted_primary_key[0]
    logger.debug("Inserted application %r with data %r", id, data)
    return id, api_key


def update_application(conn: AppDB, id: int, data: dict[str, Any]) -> int:
    update_stmt = schema.application.update().where(schema.application.c.id == id)
    update_stmt = update_stmt.values(
        {
            "name": data["name"],
            "version": data["version"] or None,
            "email": data.get("email") or None,
            "website": data.get("website") or None,
        }
    )
    conn.execute(update_stmt)
    logger.debug("Updated application %r with data %r", id, data)
    return id


def update_application_status(
    conn: AppDB,
    id: int,
    active: bool,
    requires_user_key: bool | None = None,
    rate_limit: float | None = None,
    ip_rate_limit_exempt: bool | None = None,
    reset_rate_limit: bool = False,
) -> int:
    data: dict[str, Any] = {"active": active}
    if active:
        # Never back on for a deleted account's application, whatever the
        # hourly key sync thinks.
        owner = schema.account
        data["active"] = ~sql.exists().where(
            owner.c.id == schema.application.c.account_id,
            owner.c.deleted.is_not(None),
        )
    # Each left alone when not given, rather than defaulted. The caller that
    # drives this is acoustid.biz's hourly key sync, which has always sent
    # only `active`; defaulting here would have every one of those runs
    # silently reset these on every application it touches.
    if requires_user_key is not None:
        data["requires_user_key"] = requires_user_key
    # None already means "leave it alone", so going back to the default
    # budget needs saying separately.
    if reset_rate_limit:
        data["rate_limit"] = None
    elif rate_limit is not None:
        data["rate_limit"] = rate_limit
    if ip_rate_limit_exempt is not None:
        data["ip_rate_limit_exempt"] = ip_rate_limit_exempt
    update_stmt = schema.application.update().where(schema.application.c.id == id)
    update_stmt = update_stmt.values(data)
    conn.execute(update_stmt)
    logger.debug("Updated application %r with data %r", id, data)
    return id
