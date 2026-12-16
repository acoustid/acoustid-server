# Copyright (C) 2011 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

import datetime
import hashlib
import logging
import struct
import urllib.parse
from collections.abc import Iterable
from typing import Any, NamedTuple, Union

from redis import Redis
from redis.client import Pipeline
from sqlalchemy import sql
from sqlalchemy.dialects.postgresql import insert

from acoustid import tables as schema
from acoustid.db import AppDB, StatsDB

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


def ua_lookup_stats_key(partition: int) -> str:
    """The hash a partition's user agent counters go to. See lookup_stats_key."""
    return f"ua:{{{partition:02x}}}"


def stats_draining_key(key: str) -> str:
    """Where a drain renames a stats hash to while it takes it. Has the same
    hash tag, so it is on the same shard."""
    return f"{key}:draining"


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


def find_lookup_stats(conn: StatsDB) -> list[dict[str, Any]]:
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


def lookup_fingerprint_hash(fingerprint: list[int], duration: int) -> str:
    """The decoded fingerprint and the duration, so the same audio counts once
    however the client encoded it."""
    h = hashlib.blake2b(digest_size=16)
    # As text, so any duration the parser accepts stays distinct.
    h.update(b"%d:" % duration)
    h.update(
        struct.pack("<%dI" % len(fingerprint), *(x & 0xFFFFFFFF for x in fingerprint))
    )
    return h.hexdigest()


def count_unique_lookup_fingerprint(
    pipe: Redis | None,
    fingerprint: list[int],
    duration: int,
    now: datetime.datetime | None = None,
) -> None:
    """Temporary: distinct fingerprints looked up per UTC day and hour.

    Measures how many lookups repeat an earlier one exactly, to decide
    whether a search result cache is worth it. Read with PFCOUNT by hand,
    nothing reads it here. The {YYYYMMDD} hash tag keeps a day's keys on
    one shard behind the proxy, so the hourly keys can be counted together.
    """
    if pipe is None:
        return
    if now is None:
        now = datetime.datetime.now(datetime.timezone.utc)
    value = lookup_fingerprint_hash(fingerprint, duration)
    day = now.strftime("%Y%m%d")
    pipe.pfadd("lookup:fp:{%s}" % day, value)
    pipe.pfadd("lookup:fp:{%s}:h%s" % (day, now.strftime("%H")), value)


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


def pack_ua_lookup_stats_key(application_id: int, user_agent: str, ip: str) -> str:
    parts = [
        datetime.datetime.now().strftime("%Y-%m-%d"),
        str(application_id),
        urllib.parse.quote(str(user_agent)),
        urllib.parse.quote(str(ip)),
    ]
    return ":".join(parts)


def unpack_ua_lookup_stats_key(key: Union[str, bytes]) -> tuple[str, int, str, str]:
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
    raise ValueError("invalid user agent lookup stats key")


def update_ua_lookup_counter(
    redis: Any, application_id: int, user_agent: str, ip: str
) -> None:
    if redis is None:
        return
    key = pack_ua_lookup_stats_key(application_id, user_agent, ip)
    root_key = ua_lookup_stats_key(hash(key) % NUM_PARTITIONS)
    try:
        redis.hincrby(root_key, key, 1)
        redis.expire(root_key, STATS_COUNTER_TTL)
    except Exception:
        # As above -- a dropped counter, not a failed request.
        logger.warning(
            "Can't update user agent lookup stats for %s" % key, exc_info=True
        )


def update_lookup_stats(
    db: StatsDB, application_id: int, date: str, hour: str, type: str, count: int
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


# user_agent and ip are in the primary key, and a btree index entry has to fit
# in about a third of a page (2704 bytes). In characters, so even at four
# bytes each the two stay well under it. A client can send a User-Agent of
# several kilobytes, and one that does not fit would fail the whole drain.
UA_LOOKUP_STATS_MAX_USER_AGENT = 500
UA_LOOKUP_STATS_MAX_IP = 100


def update_ua_lookup_stats(
    db: StatsDB, application_id: int, date: str, user_agent: str, ip: str, count: int
) -> None:
    user_agent = user_agent[:UA_LOOKUP_STATS_MAX_USER_AGENT]
    ip = ip[:UA_LOOKUP_STATS_MAX_IP]
    insert_stmt = insert(schema.stats_ua_lookups).values(
        {
            schema.stats_ua_lookups.c.application_id: application_id,
            schema.stats_ua_lookups.c.date: date,
            schema.stats_ua_lookups.c.user_agent: user_agent,
            schema.stats_ua_lookups.c.ip: ip,
            schema.stats_ua_lookups.c.count: count,
        }
    )

    upsert_stmt = insert_stmt.on_conflict_do_update(
        index_elements=[
            schema.stats_ua_lookups.c.application_id,
            schema.stats_ua_lookups.c.date,
            schema.stats_ua_lookups.c.user_agent,
            schema.stats_ua_lookups.c.ip,
        ],
        set_={
            schema.stats_ua_lookups.c.count.name: schema.stats_ua_lookups.c.count
            + count,
        },
    )

    db.execute(upsert_stmt)


def find_application_lookup_stats_multi(
    conn: StatsDB,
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
    conn: StatsDB, application_id: int
) -> list[dict[str, Any]]:
    return find_application_lookup_stats_multi(conn, (application_id,))


def update_user_lookup_stats(
    db: StatsDB,
    date: str,
    account_id: int,
    application_id: int,
    hits: int,
    nohits: int,
) -> None:
    """Add to an account's lookup counts for the day."""
    table = schema.stats_user_lookups
    stmt = (
        insert(table)
        .values(
            date=date,
            account_id=account_id,
            application_id=application_id,
            count_hits=hits,
            count_nohits=nohits,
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


# Per-track lookup counts per caller, partitioned by track id so a drain's
# upsert touches rows no other partition's does.
TRACK_LOOKUP_STATS_PARTITIONS = 256
TRACK_LOOKUP_STATS_UPSERT_BATCH = 1000


def track_caller_lookup_stats_key(partition: int) -> str:
    """The live hash for a partition.

    The partition is a hash tag, so this key and its stats_draining_key are
    on the same shard behind Envoy (enable_hashtagging) and RENAME between
    them works. Not track_lookups:*, which held per-track counts before the
    caller was added and is no longer read.
    """
    return f"track_caller_lookups:{{{partition:02x}}}"


def pack_track_caller_lookup_stats_field(
    date: datetime.date, track_id: int, caller_id: int
) -> str:
    return f"{date.isoformat()}:{track_id}:{caller_id}"


def unpack_track_caller_lookup_stats_field(
    field: Union[str, bytes],
) -> tuple[datetime.date, int, int]:
    if isinstance(field, bytes):
        field = field.decode("utf8")
    date, track_id, caller_id = field.split(":")
    return datetime.date.fromisoformat(date), int(track_id), int(caller_id)


def update_track_caller_lookup_counter(
    redis: Redis | None, today: datetime.date, track_id: int, caller_id: int
) -> None:
    """Count a lookup. The caller of `today`'s month, see lookup_caller_id."""
    if redis is None:
        return
    root_key = track_caller_lookup_stats_key(track_id % TRACK_LOOKUP_STATS_PARTITIONS)
    field = pack_track_caller_lookup_stats_field(today, track_id, caller_id)
    try:
        redis.hincrby(root_key, field, 1)
        redis.expire(root_key, STATS_COUNTER_TTL)
    except Exception:
        # Losing a counter increment does not affect the request that triggered
        # it, so this is not worth reporting per occurrence.
        logger.warning("Can't update track lookup stats for %s", field, exc_info=True)


# Set in the caller id of every anonymous lookup.
ANONYMOUS_CALLER_BIT = 1 << 63


def lookup_caller_id(
    account_id: int | None,
    user_agent: str,
    ip: str,
    today: datetime.date,
) -> int:
    """Who made a lookup, for counting a client that repeats one once.

    The account, if the lookup carried a user key. Otherwise an anonymous id:
    an 8-byte BLAKE2b of the month, the user agent and the IP address, with
    the high bit set. As a signed 64-bit integer, which is how PostgreSQL
    stores it, that is negative, so it never equals an account id or 0. The
    same client gets the same id for a month and a different one the next.
    """
    if account_id is not None:
        return account_id
    message = f"{today:%Y-%m}:{user_agent}:{ip}".encode("utf8")
    digest = hashlib.blake2b(message, digest_size=8).digest()
    value = int.from_bytes(digest, "big") | ANONYMOUS_CALLER_BIT
    return value - (1 << 64)


def update_track_lookup_stats(
    db: StatsDB, counts: dict[tuple[datetime.date, int, int], int]
) -> None:
    """Add the per-caller counts to stats_track_lookups.

    Sorted, so drains that ever run at the same time lock rows in the same
    order and cannot deadlock.
    """
    table = schema.stats_track_lookups
    rows = [
        {"date": date, "track_id": track_id, "caller_id": caller_id, "lookups": count}
        for (date, track_id, caller_id), count in sorted(counts.items())
    ]
    batch = TRACK_LOOKUP_STATS_UPSERT_BATCH
    for start in range(0, len(rows), batch):
        end = start + batch
        stmt = insert(table).values(rows[start:end])
        stmt = stmt.on_conflict_do_update(
            index_elements=[table.c.date, table.c.track_id, table.c.caller_id],
            set_={"lookups": table.c.lookups + stmt.excluded.lookups},
        )
        db.execute(stmt)
