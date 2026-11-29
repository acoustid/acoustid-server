# Copyright (C) 2026 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

"""Taking a stats hash out of redis to write it to the database.

The hash is renamed out of the way, so increments arriving meanwhile go into
a fresh one, read, and deleted before anything is written. A crash after the
delete loses the batch instead of counting it twice: a lost batch shows as a
dip, an inflated total can never be told apart from a real one. A write that
fails with an exception puts the counts back, to be retried.

Two drains of one partition can run at once: tasks are popped from a shared
queue by any number of workers. Each drain therefore claims the hash by
renaming it to a name of its own before reading it. RENAME is atomic, so only
one of them gets it and the other finds nothing.

RENAME takes two keys. Behind Envoy it works only because all the names carry
the same hash tag, the partition in braces.
"""

import logging
import uuid
from collections.abc import Iterable

from redis import Redis
from redis.exceptions import ResponseError
from sqlalchemy.exc import IntegrityError

from acoustid.data.stats import STATS_COUNTER_TTL, stats_draining_key

logger = logging.getLogger(__name__)

# SQLSTATE for foreign_key_violation. A counter keyed on an application that
# does not exist can never be applied, however often it is retried.
FOREIGN_KEY_VIOLATION = "23503"


def is_unknown_application(error: IntegrityError) -> bool:
    return getattr(error.orig, "pgcode", None) == FOREIGN_KEY_VIOLATION


def take_stats_hash(redis: Redis, key: str) -> dict[bytes, int]:
    """Take the counters out of a stats hash, non-zero ones only.

    A :draining hash left by a drain that died between its two renames is
    taken first, and the live hash is left for the next run. A drain that
    dies after claiming loses its batch, and the claimed hash expires.
    """
    draining = stats_draining_key(key)
    try:
        # Refuses while a leftover :draining exists, which is taken instead.
        redis.renamenx(key, draining)
    except ResponseError:
        # No such key: nothing was counted since the last drain.
        pass
    claimed = f"{draining}:{uuid.uuid4().hex}"
    try:
        redis.rename(draining, claimed)
    except ResponseError:
        # Nothing to drain, or another drain claimed it first.
        return {}
    # One write: the expiry is for a drain that dies before its delete, so
    # the claimed hash cannot outlive it even if it was renamed without a TTL.
    pipe = redis.pipeline(transaction=False)
    pipe.expire(claimed, STATS_COUNTER_TTL)
    pipe.hgetall(claimed)
    pipe.delete(claimed)
    fields = pipe.execute()[1]
    counts = {}
    for field, raw_count in fields.items():
        try:
            count = int(raw_count)
        except ValueError:
            logger.warning("Discarding invalid stats count %r in %s", field, key)
            continue
        if count:
            counts[field] = count
    return counts


def restore_stats_counts(
    redis: Redis, key: str, counts: Iterable[tuple[bytes, int]]
) -> None:
    """Put counts that could not be written back into the live hash."""
    pipe = redis.pipeline(transaction=False)
    for field, count in counts:
        pipe.hincrby(key, field, count)
    if not len(pipe):
        return
    pipe.expire(key, STATS_COUNTER_TTL)
    try:
        pipe.execute()
    except Exception:
        logger.exception("Lost stats counts from %s that failed to write", key)
