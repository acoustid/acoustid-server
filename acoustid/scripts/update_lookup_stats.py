# Copyright (C) 2012 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

import datetime
import logging
import time
from collections import Counter, defaultdict

from redis import Redis
from sqlalchemy.exc import IntegrityError

from acoustid.data.account import mark_user_key_used
from acoustid.data.stats import (
    NUM_PARTITIONS,
    LookupStatsKey,
    lookup_stats_key,
    unpack_lookup_stats_key,
    update_lookup_stats,
    update_user_lookup_stats,
)
from acoustid.script import Script, ScriptContext
from acoustid.scripts.stats_drain import (
    is_unknown_application,
    restore_stats_counts,
    take_stats_hash,
)
from acoustid.tasks import enqueue_task

logger = logging.getLogger(__name__)


def run_update_all_lookup_stats(script: Script) -> None:
    delay = 60.0 / NUM_PARTITIONS
    with script.context() as ctx:
        for partition in range(NUM_PARTITIONS):
            enqueue_task(ctx, "update_lookup_stats", {"partition": partition})
            time.sleep(delay)


def run_update_lookup_stats(script: Script, partition: int) -> None:
    with script.context() as ctx:
        drain_lookup_stats(ctx, partition)


def drain_lookup_stats(ctx: ScriptContext, partition: int) -> None:
    """Move one partition's counters from redis to the database. See
    acoustid.scripts.stats_drain for what happens on a failure."""
    root_key = lookup_stats_key(partition)
    logger.debug("Updating lookup stats (key %s)", root_key)
    redis = ctx.redis
    groups: dict[int, list[tuple[bytes, int, LookupStatsKey]]] = defaultdict(list)
    for raw_key, count in take_stats_hash(redis, root_key).items():
        try:
            key = unpack_lookup_stats_key(raw_key)
        except ValueError:
            logger.warning("Discarding invalid lookup stats key %r", raw_key)
            continue
        groups[key.application_id].append((raw_key, count, key))

    # One application at a time, each in its own transaction, so a counter
    # that can never be written only takes its own application's counters
    # with it. On any other error, the applications not yet committed are put
    # back, and the error goes on.
    pending = sorted(groups.items())
    while pending:
        application_id, group = pending[0]
        try:
            write_lookup_stats(ctx, application_id, group)
            ctx.db.session.commit()
        except IntegrityError as error:
            ctx.db.session.rollback()
            if not is_unknown_application(error):
                restore_pending(redis, root_key, pending)
                raise
            # Left in place it would fail the same way on every run.
            logger.warning(
                "Discarding lookup stats for unknown application %s",
                application_id,
            )
        except BaseException:
            ctx.db.session.rollback()
            restore_pending(redis, root_key, pending)
            raise
        pending.pop(0)


def restore_pending(
    redis: Redis,
    root_key: str,
    pending: list[tuple[int, list[tuple[bytes, int, LookupStatsKey]]]],
) -> None:
    restore_stats_counts(
        redis,
        root_key,
        [(raw_key, count) for _, group in pending for raw_key, count, _ in group],
    )


def write_lookup_stats(
    ctx: ScriptContext,
    application_id: int,
    group: list[tuple[bytes, int, LookupStatsKey]],
) -> None:
    """Sum one application's counters and write them: per hour to
    stats_lookups, per account and day to stats_user_lookups, and the day a
    linked key was used to its last_used.

    Summed first because the counters are per user: written one by one, a
    popular application's stats_lookups row would be updated thousands of
    times a minute.
    """
    db = ctx.db.get_app_db()
    app_counts: Counter[tuple[str, str, str]] = Counter()
    user_counts: Counter[tuple[str, int, str]] = Counter()
    key_dates: dict[int, str] = {}
    for _, count, key in group:
        app_counts[key.date, key.hour, key.type] += count
        if key.account_id is not None:
            user_counts[key.date, key.account_id, key.type] += count
        if key.key_id is not None:
            key_dates[key.key_id] = max(key.date, key_dates.get(key.key_id, ""))

    # Sorted, so flushes of different partitions running at the same time
    # lock rows in the same order and cannot deadlock.
    for (date, hour, type), count in sorted(app_counts.items()):
        update_lookup_stats(db, application_id, date, hour, type, count)
    for date, account_id in sorted({(d, a) for d, a, _ in user_counts}):
        update_user_lookup_stats(
            db,
            date,
            account_id,
            application_id,
            hits=user_counts[date, account_id, "hit"],
            nohits=user_counts[date, account_id, "miss"],
        )
    for key_id, date in sorted(key_dates.items()):
        mark_user_key_used(db, key_id, datetime.date.fromisoformat(date))
