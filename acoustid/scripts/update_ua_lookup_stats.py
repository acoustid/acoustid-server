# Copyright (C) 2012 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

import logging
import time

from acoustid.data.stats import (
    NUM_PARTITIONS,
    ua_lookup_stats_key,
    unpack_ua_lookup_stats_key,
    update_ua_lookup_stats,
)
from acoustid.script import Script, ScriptContext
from acoustid.scripts.stats_drain import restore_stats_counts, take_stats_hash
from acoustid.tasks import enqueue_task

logger = logging.getLogger(__name__)


def run_update_all_ua_lookup_stats(script: Script) -> None:
    delay = 60.0 / NUM_PARTITIONS
    with script.context() as ctx:
        for partition in range(NUM_PARTITIONS):
            enqueue_task(ctx, "update_ua_lookup_stats", {"partition": partition})
            time.sleep(delay)


def run_update_ua_lookup_stats(script: Script, partition: int) -> None:
    with script.context() as ctx:
        drain_ua_lookup_stats(ctx, partition)


def drain_ua_lookup_stats(ctx: ScriptContext, partition: int) -> None:
    """Move one partition's counters from redis to stats_ua_lookups, in one
    transaction. See acoustid.scripts.stats_drain for what happens on a
    failure."""
    root_key = ua_lookup_stats_key(partition)
    logger.debug("Updating user agent lookup stats (key %s)", root_key)
    redis = ctx.redis
    fields = take_stats_hash(redis, root_key)
    rows: list[tuple[tuple[str, int, str, str], int]] = []
    for raw_key, count in fields.items():
        try:
            key = unpack_ua_lookup_stats_key(raw_key)
        except ValueError:
            logger.warning("Discarding invalid user agent stats key %r", raw_key)
            continue
        rows.append((key, count))
    if not rows:
        return

    try:
        db = ctx.db.get_stats_db()
        # Sorted, so drains of different partitions running at the same time
        # lock rows in the same order and cannot deadlock.
        for (date, application_id, user_agent, ip), count in sorted(rows):
            update_ua_lookup_stats(db, application_id, date, user_agent, ip, count)
        ctx.db.session.commit()
    except BaseException:
        ctx.db.session.rollback()
        restore_stats_counts(redis, root_key, fields.items())
        raise
