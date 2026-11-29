# Copyright (C) 2012 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

import logging
import time
from collections import defaultdict

from redis import Redis
from sqlalchemy.exc import IntegrityError

from acoustid.data.stats import (
    NUM_PARTITIONS,
    delete_old_user_agent_stats,
    unpack_user_agent_stats_key,
    update_user_agent_stats,
    user_agent_stats_key,
)
from acoustid.script import Script, ScriptContext
from acoustid.scripts.stats_drain import (
    is_unknown_application,
    restore_stats_counts,
    take_stats_hash,
)
from acoustid.tasks import enqueue_task

logger = logging.getLogger(__name__)


def run_update_all_user_agent_stats(script: Script) -> None:
    delay = 60.0 / NUM_PARTITIONS
    with script.context() as ctx:
        for partition in range(NUM_PARTITIONS):
            enqueue_task(ctx, "update_user_agent_stats", {"partition": partition})
            time.sleep(delay)


def run_update_user_agent_stats(script: Script, partition: int) -> None:
    with script.context() as ctx:
        drain_user_agent_stats(ctx, partition)


UserAgentStatsKey = tuple[str, int, str, str]


def drain_user_agent_stats(ctx: ScriptContext, partition: int) -> None:
    """Move one partition's counters from redis to stats_user_agents. See
    acoustid.scripts.stats_drain for what happens on a failure.

    One application at a time, each in its own transaction, the same as the
    lookup stats: a counter for an application that no longer exists is
    discarded, any other error puts back what was not committed yet.
    """
    root_key = user_agent_stats_key(partition)
    logger.debug("Updating user agent stats (key %s)", root_key)
    redis = ctx.redis
    groups: dict[int, list[tuple[bytes, int, UserAgentStatsKey]]] = defaultdict(list)
    for raw_key, count in take_stats_hash(redis, root_key).items():
        try:
            key = unpack_user_agent_stats_key(raw_key)
        except ValueError:
            logger.warning("Discarding invalid user agent stats key %r", raw_key)
            continue
        groups[key[1]].append((raw_key, count, key))

    pending = sorted(groups.items())
    while pending:
        application_id, group = pending[0]
        try:
            db = ctx.db.get_app_db()
            # Sorted, so drains of different partitions running at the same
            # time lock rows in the same order and cannot deadlock.
            for _, count, (date, _, user_agent, ip) in sorted(
                group, key=lambda item: item[2]
            ):
                update_user_agent_stats(db, application_id, date, user_agent, ip, count)
            ctx.db.session.commit()
        except IntegrityError as error:
            ctx.db.session.rollback()
            if not is_unknown_application(error):
                restore_pending(redis, root_key, pending)
                raise
            logger.warning(
                "Discarding user agent stats for unknown application %s",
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
    pending: list[tuple[int, list[tuple[bytes, int, UserAgentStatsKey]]]],
) -> None:
    restore_stats_counts(
        redis,
        root_key,
        [(raw_key, count) for _, group in pending for raw_key, count, _ in group],
    )


def run_cleanup_user_agent_stats(script: Script) -> None:
    with script.context() as ctx:
        deleted = delete_old_user_agent_stats(ctx.db)
        logger.info("Deleted %d old user agent stats rows", deleted)
