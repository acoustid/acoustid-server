# Copyright (C) 2012 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

import datetime
import logging
import time
from collections import Counter, defaultdict

from acoustid.data.account import mark_user_key_used
from acoustid.data.stats import (
    NUM_PARTITIONS,
    LookupStatsKey,
    lookup_stats_key,
    unpack_lookup_stats_key,
    update_lookup_stats,
    update_user_lookup_stats,
)
from acoustid.db import StatsDB
from acoustid.script import Script, ScriptContext
from acoustid.scripts.stats_drain import restore_stats_counts, take_stats_hash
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
    """Move one partition's counters from redis to the stats database. See
    acoustid.scripts.stats_drain for what happens on a failure.

    The counts go to the stats database in one transaction. The days the
    linked keys were used go to the app database after that, in a separate
    transaction: the two databases cannot commit together, and the counts
    are what must not be lost or doubled. A failure to mark the keys only
    leaves a key's last_used a day behind until its next lookup.
    """
    root_key = lookup_stats_key(partition)
    logger.debug("Updating lookup stats (key %s)", root_key)
    redis = ctx.redis
    fields = take_stats_hash(redis, root_key)
    groups: dict[int, list[tuple[LookupStatsKey, int]]] = defaultdict(list)
    for raw_key, count in fields.items():
        try:
            key = unpack_lookup_stats_key(raw_key)
        except ValueError:
            logger.warning("Discarding invalid lookup stats key %r", raw_key)
            continue
        groups[key.application_id].append((key, count))
    if not groups:
        return

    key_dates: dict[int, str] = {}
    try:
        db = ctx.db.get_stats_db()
        for application_id, group in sorted(groups.items()):
            write_lookup_stats(db, application_id, group)
            for key, _ in group:
                if key.key_id is not None:
                    key_dates[key.key_id] = max(key.date, key_dates.get(key.key_id, ""))
        ctx.db.session.commit()
    except BaseException:
        ctx.db.session.rollback()
        restore_stats_counts(redis, root_key, fields.items())
        raise

    if key_dates:
        try:
            app_db = ctx.db.get_app_db()
            for key_id, date in sorted(key_dates.items()):
                mark_user_key_used(app_db, key_id, datetime.date.fromisoformat(date))
            ctx.db.session.commit()
        except Exception:
            ctx.db.session.rollback()
            logger.warning(
                "Can't mark %d user keys as used", len(key_dates), exc_info=True
            )


def write_lookup_stats(
    db: StatsDB,
    application_id: int,
    group: list[tuple[LookupStatsKey, int]],
) -> None:
    """Sum one application's counters and write them: per hour to
    stats_lookups and per account and day to stats_user_lookups.

    Summed first because the counters are per user: written one by one, a
    popular application's stats_lookups row would be updated thousands of
    times a minute.
    """
    app_counts: Counter[tuple[str, str, str]] = Counter()
    user_counts: Counter[tuple[str, int, str]] = Counter()
    for key, count in group:
        app_counts[key.date, key.hour, key.type] += count
        if key.account_id is not None:
            user_counts[key.date, key.account_id, key.type] += count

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
