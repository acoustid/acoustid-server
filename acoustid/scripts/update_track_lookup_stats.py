# Copyright (C) 2026 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

import datetime
import logging

from acoustid.data.stats import (
    TRACK_LOOKUP_STATS_PARTITIONS,
    delete_old_track_lookup_stats,
    track_lookup_stats_key,
    unpack_track_lookup_stats_field,
    update_track_lookup_stats,
)
from acoustid.script import Script, ScriptContext
from acoustid.scripts.stats_drain import restore_stats_counts, take_stats_hash

logger = logging.getLogger(__name__)


def run_update_track_lookup_stats(script: Script) -> None:
    with script.context() as ctx:
        total = 0
        for partition in range(TRACK_LOOKUP_STATS_PARTITIONS):
            total += drain_track_lookup_stats(ctx, partition)
        logger.info("Drained %d track lookup counters", total)


def drain_track_lookup_stats(ctx: ScriptContext, partition: int) -> int:
    """Move one partition's counters from redis to stats_track_lookups. See
    acoustid.scripts.stats_drain for what happens on a failure."""
    redis = ctx.redis
    root_key = track_lookup_stats_key(partition)
    fields = take_stats_hash(redis, root_key)

    counts: dict[tuple[datetime.date, int], int] = {}
    for raw_field, count in fields.items():
        try:
            key = unpack_track_lookup_stats_field(raw_field)
        except ValueError:
            logger.warning("Discarding invalid track lookup stats field %r", raw_field)
            continue
        counts[key] = count

    if counts:
        try:
            update_track_lookup_stats(ctx.db.get_app_db(), counts)
            ctx.db.session.commit()
        except BaseException:
            ctx.db.session.rollback()
            restore_stats_counts(redis, root_key, fields.items())
            raise

    return len(counts)


def run_cleanup_track_lookup_stats(script: Script) -> None:
    with script.context() as ctx:
        deleted = delete_old_track_lookup_stats(ctx.db)
        logger.info("Deleted %d old track lookup stats rows", deleted)
