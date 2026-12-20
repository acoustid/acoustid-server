# Copyright (C) 2026 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

"""Fingerprint search results cached in redis.

Only what FingerprintSearcher.search() returns is cached. Metadata is still
looked up live after it, so MBID changes show at once. Track merges show
once an entry expires, since a cached match names the track it found.

A cache failure never fails a lookup: every redis error is counted and the
lookup searches as if the cache were not there.
"""

import hashlib
import logging
import struct
from typing import Any, List

import msgspec.msgpack
from redis import Redis
from redis.exceptions import RedisError
from statsd import StatsClient

from acoustid.data.fingerprint import FingerprintMatch

logger = logging.getLogger(__name__)

# Bump when what a search returns changes: its parameters (the result limit,
# the score threshold, the fpstore fast mode), the encoding, or the match
# fields. Old entries are then never read again and expire on their own.
KEY_PREFIX = "search:v1:"


def lookup_fingerprint_hash(fingerprint: list[int], duration: int) -> str:
    """The decoded fingerprint and the duration, so the same audio has one
    key however the client encoded it."""
    h = hashlib.blake2b(digest_size=16)
    # As text, so any duration the parser accepts stays distinct.
    h.update(b"%d:" % duration)
    h.update(
        struct.pack("<%dI" % len(fingerprint), *(x & 0xFFFFFFFF for x in fingerprint))
    )
    return h.hexdigest()


def search_cache_key(
    fingerprint: list[int], duration: int, max_duration_diff: int
) -> str:
    # maxdurationdiff is the one search parameter a client can change.
    return "{}{}:{}".format(
        KEY_PREFIX, lookup_fingerprint_hash(fingerprint, duration), max_duration_diff
    )


def encode_matches(matches: List[FingerprintMatch]) -> bytes:
    return msgspec.msgpack.encode(
        [[m.fingerprint_id, m.track_id, str(m.track_gid), m.score] for m in matches]
    )


def decode_matches(data: bytes) -> List[FingerprintMatch]:
    rows = msgspec.msgpack.decode(data, type=List[tuple[int, int, str, float]])
    return [FingerprintMatch(*row) for row in rows]


class SearchCache:
    def __init__(
        self,
        redis: Redis,
        ttl: int,
        negative_ttl: int,
        statsd: StatsClient | Any | None = None,
    ) -> None:
        self.redis = redis
        self.ttl = ttl
        self.negative_ttl = negative_ttl
        self.statsd = statsd
        # After one redis error the rest of the request leaves the cache
        # alone, so a batch lookup pays for a dead redis once, not per
        # fingerprint. Those skipped reads are not counted.
        self.failed = False

    def _count(self, result: str) -> None:
        if self.statsd is not None:
            self.statsd.incr("api.lookup_search_cache_total,result={}".format(result))

    def get(self, key: str) -> List[FingerprintMatch] | None:
        """The cached matches, or None to search. Counts hit, miss or error."""
        if self.failed:
            return None
        try:
            data = self.redis.get(key)
        except RedisError:
            logger.warning("Failed to read search cache", exc_info=True)
            self.failed = True
            self._count("error")
            return None
        if data is None:
            self._count("miss")
            return None
        try:
            matches = decode_matches(data)
        except (msgspec.DecodeError, TypeError, ValueError):
            logger.warning("Undecodable search cache entry %s", key, exc_info=True)
            self._count("error")
            return None
        self._count("hit")
        return matches

    def put(self, key: str, matches: List[FingerprintMatch]) -> None:
        ttl = self.ttl if matches else self.negative_ttl
        if ttl <= 0 or self.failed:
            return
        try:
            self.redis.set(key, encode_matches(matches), ex=ttl)
        except RedisError:
            logger.warning("Failed to write search cache", exc_info=True)
            self.failed = True
            if self.statsd is not None:
                self.statsd.incr("api.lookup_search_cache_store_errors_total")
