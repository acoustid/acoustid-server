# Copyright (C) 2026 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

import datetime
import logging

from redis.exceptions import ResponseError

from acoustid.data.stats import (
    TRACK_LOOKUP_STATS_PARTITIONS,
    delete_old_track_lookup_stats,
    track_lookup_stats_draining_key,
    track_lookup_stats_key,
    unpack_track_lookup_stats_field,
    update_track_lookup_stats,
)
from acoustid.script import Script, ScriptContext

logger = logging.getLogger(__name__)


def run_update_track_lookup_stats(script: Script) -> None:
    with script.context() as ctx:
        total = 0
        for partition in range(TRACK_LOOKUP_STATS_PARTITIONS):
            total += drain_track_lookup_stats(ctx, partition)
        logger.info("Drained %d track lookup counters", total)


def drain_track_lookup_stats(ctx: ScriptContext, partition: int) -> int:
    """Move one partition's counters from redis to stats_track_lookups.

    The hash is renamed out of the way first, so lookups arriving during the
    drain go into a fresh one, and it is deleted only after the commit. A
    crash before the commit leaves the renamed hash for the next run, which
    drains it before renaming anything else. A crash between the commit and
    the delete counts that batch twice, which is acceptable for popularity
    stats.

    RENAME takes two keys. Behind Envoy it works only because both names
    carry the same hash tag; see track_lookup_stats_key.
    """
    redis = ctx.redis
    root_key = track_lookup_stats_key(partition)
    draining_key = track_lookup_stats_draining_key(partition)

    if not redis.exists(draining_key):
        try:
            redis.rename(root_key, draining_key)
        except ResponseError:
            # No such key: nothing was looked up in this partition.
            return 0

    counts: dict[tuple[datetime.date, int], int] = {}
    for raw_field, raw_count in redis.hgetall(draining_key).items():
        try:
            key = unpack_track_lookup_stats_field(raw_field)
            count = int(raw_count)
        except ValueError:
            logger.warning("Discarding invalid track lookup stats field %r", raw_field)
            continue
        if count:
            counts[key] = count

    if counts:
        try:
            update_track_lookup_stats(ctx.db.get_app_db(), counts)
            ctx.db.session.commit()
        except BaseException:
            ctx.db.session.rollback()
            raise

    redis.delete(draining_key)
    return len(counts)


def run_cleanup_track_lookup_stats(script: Script) -> None:
    with script.context() as ctx:
        deleted = delete_old_track_lookup_stats(ctx.db)
        logger.info("Deleted %d old track lookup stats rows", deleted)
