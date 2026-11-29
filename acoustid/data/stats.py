# Copyright (C) 2011 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

import datetime
import logging
import urllib.parse
from collections.abc import Iterable
from typing import Any, NamedTuple, Union

from redis import Redis
from redis.client import Pipeline
from sqlalchemy import Date, sql
from sqlalchemy.dialects.postgresql import insert

from acoustid import const
from acoustid import tables as schema
from acoustid.db import AppDB, DatabaseContext

logger = logging.getLogger(__name__)

NUM_PARTITIONS = 256

# Every increment refreshes its hash's TTL, so a hash that is being written
# to never expires, and while the drains are stopped redis keeps buffering the
# counts. What does expire is what nothing writes to any more: a hash written
# to another shard while its own was out of Envoy's ring, or a :draining hash
# a dead drain left behind. Long enough to outlast any drain outage we would
# leave unfixed, short enough that those are gone before they fill memory.
STATS_COUNTER_TTL = datetime.timedelta(days=7)


def lookup_stats_key(partition: int) -> str:
    """The hash a partition's per-application lookup counters go to.

    The partition is a hash tag ({xx}), so names derived from it stay on the
    same shard behind Envoy, which is what a RENAME-based drain needs.
    """
    return f"lookups:{{{partition:02x}}}"


def user_agent_stats_key(partition: int) -> str:
    """The hash a partition's user agent counters go to. See lookup_stats_key."""
    return f"ua:{{{partition:02x}}}"


def legacy_lookup_stats_key(partition: int) -> str:
    """Where counters went before lookup_stats_key. Still drained until a
    release has run long enough for them all to be empty."""
    if partition == -1:
        return "lookups"
    return f"lookups:{partition:02x}"


def legacy_user_agent_stats_key(partition: int) -> str:
    """Where counters went before user_agent_stats_key. See
    legacy_lookup_stats_key."""
    if partition == -1:
        return "ua"
    return f"ua:{partition:02x}"


def find_current_stats(conn: AppDB) -> dict[str, int]:
    subquery = sql.select(sql.func.max(schema.stats.c.date)).scalar_subquery()
    query = sql.select(schema.stats).where(schema.stats.c.date == subquery)
    stats = {}
    for row in conn.execute(query):
        stats[row.name] = row.value
    return stats


def find_daily_stats(conn: AppDB, names: Iterable[str]) -> list[dict[str, Any]]:
    query = (
        sql.select(
            schema.stats.c.date,
            schema.stats.c.name,
            (
                schema.stats.c.value
                - sql.func.lag(schema.stats.c.value, 1, 0).over(
                    partition_by=schema.stats.c.name,
                    order_by=schema.stats.c.date,
                )
            ).label("value"),
        )
        .where(
            sql.and_(
                schema.stats.c.date > sql.func.now() - datetime.timedelta(days=31),
                schema.stats.c.name.in_(names),
            )
        )
        .order_by(schema.stats.c.date, schema.stats.c.name)
    )
    stats: list[dict[str, Any]] = []
    for date, name, value in conn.execute(query).fetchall():
        if not stats or stats[-1]["date"] != date:
            stats.append({"date": date})
        stats[-1][name] = value
    return stats[1:]


def find_lookup_stats(conn: AppDB) -> list[dict[str, Any]]:
    query = (
        sql.select(
            schema.stats_lookups.c.date,
            sql.func.sum(schema.stats_lookups.c.count_hits).label("count_hits"),
            sql.func.sum(schema.stats_lookups.c.count_nohits).label("count_nohits"),
            (
                sql.func.sum(schema.stats_lookups.c.count_hits)
                + sql.func.sum(schema.stats_lookups.c.count_nohits)
            ).label("count"),
        )
        .where(
            sql.and_(
                schema.stats_lookups.c.date
                > sql.func.now() - datetime.timedelta(days=30),
                schema.stats_lookups.c.date < sql.func.date(sql.func.now()),
            )
        )
        .group_by(schema.stats_lookups.c.date)
        .order_by(schema.stats_lookups.c.date)
    )
    stats = []
    for row in conn.execute(query):
        stats.append(dict(row._mapping))
    return stats


class LookupStatsKey(NamedTuple):
    date: str
    hour: str
    application_id: int
    type: str
    # Who looked up, when the request carried a user key. key_id is the
    # account_application_key row for a linked key, None for account.apikey.
    account_id: int | None = None
    key_id: int | None = None


def pack_lookup_stats_key(
    application_id: int,
    type: str,
    account_id: int | None = None,
    key_id: int | None = None,
) -> str:
    parts = [
        datetime.datetime.now().strftime("%Y-%m-%d:%H"),
        str(application_id),
        str(type),
    ]
    if account_id is not None:
        parts += [str(account_id), str(key_id or 0)]
    return ":".join(parts)


def unpack_lookup_stats_key(key: Union[str, bytes]) -> LookupStatsKey:
    if isinstance(key, bytes):
        key = key.decode("utf8")
    parts = key.split(":")
    if len(parts) == 4:
        date, hour, application_id, type = parts
        return LookupStatsKey(date, hour, int(application_id), type)
    if len(parts) == 6:
        date, hour, application_id, type, account_id, key_id = parts
        return LookupStatsKey(
            date, hour, int(application_id), type, int(account_id), int(key_id) or None
        )
    raise ValueError("invalid lookup stats key")


def flush_stats_counters(pipe: Pipeline) -> None:
    """Send the counter increments collected in a pipeline.

    Like a single increment, losing them does not affect the request that
    counted them, so a failure is logged and not raised.
    """
    if not len(pipe):
        return
    try:
        pipe.execute()
    except Exception:
        logger.warning("Can't update stats counters", exc_info=True)


def update_lookup_counter(
    redis: Redis | None,
    application_id: int,
    hit: bool,
    account_id: int | None = None,
    key_id: int | None = None,
) -> None:
    if redis is None:
        return
    type = "hit" if hit else "miss"
    key = pack_lookup_stats_key(application_id, type, account_id, key_id)
    root_key = lookup_stats_key(hash(key) % NUM_PARTITIONS)
    try:
        redis.hincrby(root_key, key, 1)
        redis.expire(root_key, STATS_COUNTER_TTL)
    except Exception:
        # Losing a counter increment does not affect the request that triggered
        # it, so this is not worth reporting per occurrence.
        logger.warning("Can't update lookup stats for %s" % key, exc_info=True)


def pack_user_agent_stats_key(application_id: int, user_agent: str, ip: str) -> str:
    parts = [
        datetime.datetime.now().strftime("%Y-%m-%d"),
        str(application_id),
        urllib.parse.quote(str(user_agent)),
        urllib.parse.quote(str(ip)),
    ]
    return ":".join(parts)


def unpack_user_agent_stats_key(key: Union[str, bytes]) -> tuple[str, int, str, str]:
    if isinstance(key, bytes):
        key = key.decode("utf8")
    parts = key.split(":")
    if len(parts) >= 4:
        date, application_id, user_agent, ip = parts[:5]
        return (
            date,
            int(application_id),
            urllib.parse.unquote(user_agent),
            urllib.parse.unquote(ip),
        )
    raise ValueError("invalid lookup user agent stats key")


def update_user_agent_counter(
    redis: Any, application_id: int, user_agent: str, ip: str
) -> None:
    if redis is None:
        return
    key = pack_user_agent_stats_key(application_id, user_agent, ip)
    root_key = user_agent_stats_key(hash(key) % NUM_PARTITIONS)
    try:
        redis.hincrby(root_key, key, 1)
        redis.expire(root_key, STATS_COUNTER_TTL)
    except Exception:
        # As above -- a dropped counter, not a failed request.
        logger.warning("Can't update user agent stats for %s" % key, exc_info=True)


def update_lookup_stats(
    db: AppDB, application_id: int, date: str, hour: str, type: str, count: int
) -> None:
    if type == "hit":
        column = schema.stats_lookups.c.count_hits
    else:
        column = schema.stats_lookups.c.count_nohits

    insert_stmt = insert(schema.stats_lookups).values(
        {
            schema.stats_lookups.c.application_id: application_id,
            schema.stats_lookups.c.date: date,
            schema.stats_lookups.c.hour: hour,
            column: count,
        }
    )

    upsert_stmt = insert_stmt.on_conflict_do_update(
        index_elements=[
            schema.stats_lookups.c.application_id,
            schema.stats_lookups.c.date,
            schema.stats_lookups.c.hour,
        ],
        set_={
            column.name: column + count,
        },
    )

    db.execute(upsert_stmt)


def update_user_agent_stats(
    db: AppDB, application_id: int, date: str, user_agent: str, ip: str, count: int
) -> None:
    insert_stmt = insert(schema.stats_user_agents).values(
        {
            schema.stats_user_agents.c.application_id: application_id,
            schema.stats_user_agents.c.date: date,
            schema.stats_user_agents.c.user_agent: user_agent,
            schema.stats_user_agents.c.ip: ip,
            schema.stats_user_agents.c.count: count,
        }
    )

    upsert_stmt = insert_stmt.on_conflict_do_update(
        index_elements=[
            schema.stats_user_agents.c.application_id,
            schema.stats_user_agents.c.date,
            schema.stats_user_agents.c.user_agent,
            schema.stats_user_agents.c.ip,
        ],
        set_={
            schema.stats_user_agents.c.count.name: schema.stats_user_agents.c.count
            + count,
        },
    )

    db.execute(upsert_stmt)


def find_application_lookup_stats_multi(
    conn: AppDB,
    application_ids: Iterable[int],
    from_date: datetime.date | None = None,
    to_date: datetime.date | None = None,
    days: int = 30,
) -> list[dict[str, Any]]:
    query = sql.select(
        schema.stats_lookups.c.date,
        sql.func.sum(schema.stats_lookups.c.count_hits).label("count_hits"),
        sql.func.sum(schema.stats_lookups.c.count_nohits).label("count_nohits"),
        sql.func.sum(
            schema.stats_lookups.c.count_hits + schema.stats_lookups.c.count_nohits
        ).label("count"),
    ).group_by(schema.stats_lookups.c.date)

    if to_date is not None:
        query = query.where(schema.stats_lookups.c.date <= to_date)
    else:
        query = query.where(schema.stats_lookups.c.date < sql.func.date(sql.func.now()))

    if from_date is not None:
        query = query.where(schema.stats_lookups.c.date >= from_date)
    else:
        query = query.where(
            schema.stats_lookups.c.date
            > (sql.func.date(sql.func.now()) - datetime.timedelta(days=days))
        )

    if application_ids:
        query = query.where(schema.stats_lookups.c.application_id.in_(application_ids))

    query = query.order_by(schema.stats_lookups.c.date)
    return [dict(row._mapping) for row in conn.execute(query)]


def find_application_lookup_stats(
    conn: AppDB, application_id: int
) -> list[dict[str, Any]]:
    return find_application_lookup_stats_multi(conn, (application_id,))


def update_user_lookup_stats(
    db: AppDB,
    date: str,
    account_id: int,
    application_id: int,
    hits: int,
    nohits: int,
) -> None:
    """Add to an account's lookup counts for the day. A count for an account
    deleted since is dropped rather than failing the whole flush."""
    table = schema.stats_user_lookups
    values = sql.select(
        sql.literal(date).cast(Date),
        sql.literal(account_id),
        sql.literal(application_id),
        sql.literal(hits),
        sql.literal(nohits),
    ).where(sql.exists().where(schema.account.c.id == account_id))
    stmt = (
        insert(table)
        .from_select(
            ["date", "account_id", "application_id", "count_hits", "count_nohits"],
            values,
        )
        .on_conflict_do_update(
            index_elements=[table.c.date, table.c.account_id, table.c.application_id],
            set_={
                "count_hits": table.c.count_hits + hits,
                "count_nohits": table.c.count_nohits + nohits,
            },
        )
    )
    db.execute(stmt)


def delete_old_user_agent_stats(db: DatabaseContext) -> int:
    """Delete user agent stats older than the retention period, one day at
    a time, committing after each day so no single delete gets large."""
    table = schema.stats_user_agents
    cutoff = datetime.date.today() - const.USER_AGENT_STATS_RETENTION
    total = 0
    while True:
        # A commit releases the connection, so get it again for every day.
        conn = db.get_app_db()
        oldest = conn.execute(sql.select(sql.func.min(table.c.date))).scalar()
        if oldest is None or oldest >= cutoff:
            return total
        deleted = conn.execute(table.delete().where(table.c.date == oldest))
        total += deleted.rowcount
        db.session.commit()


def delete_old_user_lookup_stats(db: AppDB) -> int:
    table = schema.stats_user_lookups
    cutoff = datetime.date.today() - const.USER_LOOKUP_STATS_RETENTION
    return db.execute(table.delete().where(table.c.date < cutoff)).rowcount


# Per-track lookup counts, partitioned by track id so a drain's upsert touches
# rows no other partition's does. Not lookups:*, which the per-application
# counters above already use.
TRACK_LOOKUP_STATS_PARTITIONS = 256
TRACK_LOOKUP_STATS_UPSERT_BATCH = 1000
TRACK_LOOKUP_STATS_DELETE_BATCH = 10000


def track_lookup_stats_key(partition: int) -> str:
    """The live hash for a partition.

    The partition is a hash tag, so this key and its :draining name are on
    the same shard behind Envoy (enable_hashtagging) and RENAME between them
    works.
    """
    return f"track_lookups:{{{partition:02x}}}"


def track_lookup_stats_draining_key(partition: int) -> str:
    return f"{track_lookup_stats_key(partition)}:draining"


def pack_track_lookup_stats_field(date: datetime.date, track_id: int) -> str:
    return f"{date.isoformat()}:{track_id}"


def unpack_track_lookup_stats_field(
    field: Union[str, bytes],
) -> tuple[datetime.date, int]:
    if isinstance(field, bytes):
        field = field.decode("utf8")
    date, track_id = field.split(":")
    return datetime.date.fromisoformat(date), int(track_id)


def update_track_lookup_counter(redis: Redis | None, track_id: int) -> None:
    if redis is None:
        return
    today = datetime.datetime.now(datetime.timezone.utc).date()
    root_key = track_lookup_stats_key(track_id % TRACK_LOOKUP_STATS_PARTITIONS)
    field = pack_track_lookup_stats_field(today, track_id)
    try:
        redis.hincrby(root_key, field, 1)
        redis.expire(root_key, STATS_COUNTER_TTL)
    except Exception:
        # Losing a counter increment does not affect the request that triggered
        # it, so this is not worth reporting per occurrence.
        logger.warning("Can't update track lookup stats for %s", field, exc_info=True)


def update_track_lookup_stats(
    db: AppDB, counts: dict[tuple[datetime.date, int], int]
) -> None:
    """Add the counts to stats_track_lookups.

    Sorted, so drains that ever run at the same time lock rows in the same
    order and cannot deadlock.
    """
    table = schema.stats_track_lookups
    rows = [
        {"date": date, "track_id": track_id, "lookups": count}
        for (date, track_id), count in sorted(counts.items())
    ]
    batch = TRACK_LOOKUP_STATS_UPSERT_BATCH
    for start in range(0, len(rows), batch):
        end = start + batch
        stmt = insert(table).values(rows[start:end])
        stmt = stmt.on_conflict_do_update(
            index_elements=[table.c.date, table.c.track_id],
            set_={"lookups": table.c.lookups + stmt.excluded.lookups},
        )
        db.execute(stmt)


def delete_old_track_lookup_stats(
    db: DatabaseContext, batch_size: int = TRACK_LOOKUP_STATS_DELETE_BATCH
) -> int:
    """Delete per-track lookup counts older than the retention period.

    A day holds a row for every track looked up that day, which can be
    millions, so each day is deleted in batches of track ids, one commit per
    batch. Walking the primary key from the last deleted track id means no
    batch has to skip over the ones deleted before it.
    """
    table = schema.stats_track_lookups
    today = datetime.datetime.now(datetime.timezone.utc).date()
    cutoff = today - const.STATS_TRACK_LOOKUPS_RETENTION
    total = 0
    while True:
        # A commit releases the connection, so get it again after each one.
        conn = db.get_app_db()
        oldest = conn.execute(sql.select(sql.func.min(table.c.date))).scalar()
        if oldest is None or oldest >= cutoff:
            return total
        last_track_id = -1
        while True:
            batch = (
                sql.select(table.c.track_id)
                .where(table.c.date == oldest, table.c.track_id > last_track_id)
                .order_by(table.c.track_id)
                .limit(batch_size)
                .scalar_subquery()
            )
            deleted = (
                db.get_app_db()
                .execute(
                    table.delete()
                    .where(table.c.date == oldest, table.c.track_id.in_(batch))
                    .returning(table.c.track_id)
                )
                .scalars()
                .all()
            )
            db.session.commit()
            if not deleted:
                break
            total += len(deleted)
            last_track_id = max(deleted)
