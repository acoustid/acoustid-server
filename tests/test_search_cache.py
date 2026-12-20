# Copyright (C) 2026 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

import json
from typing import Any, Dict, List, Optional, Tuple, cast
from unittest import mock

from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

from acoustid.api.v2 import LookupHandler
from acoustid.data.fingerprint import FingerprintMatch, FingerprintSearcher
from acoustid.data.search_cache import (
    KEY_PREFIX,
    SearchCache,
    decode_matches,
    encode_matches,
    lookup_fingerprint_hash,
    search_cache_key,
)
from acoustid.script import ScriptContext
from tests import (
    TEST_1_FP,
    TEST_1_FP_RAW,
    TEST_1_LENGTH,
    prepare_database,
    with_script_context,
)

MATCH = FingerprintMatch(
    fingerprint_id=7,
    track_id=3,
    track_gid="eb31d1c3-950e-468b-9e36-e46fa75b1291",
    score=0.93,
)


class FakeStatsd:
    def __init__(self) -> None:
        self.counters: List[str] = []

    def incr(self, name: str, count: int = 1) -> None:
        self.counters.append(name)


class FakeRedis:
    def __init__(self, exc: Optional[BaseException] = None) -> None:
        self.exc = exc
        self.data: Dict[str, bytes] = {}
        self.sets: List[Tuple[str, Optional[int]]] = []
        self.gets = 0

    def get(self, key: str) -> Optional[bytes]:
        self.gets += 1
        if self.exc is not None:
            raise self.exc
        return self.data.get(key)

    def set(self, key: str, value: bytes, ex: Optional[int] = None) -> None:
        if self.exc is not None:
            raise self.exc
        self.data[key] = value
        self.sets.append((key, ex))


def make_cache(redis: FakeRedis, statsd: Any = None) -> SearchCache:
    return SearchCache(cast(Any, redis), ttl=3600, negative_ttl=600, statsd=statsd)


def test_matches_survive_encoding() -> None:
    assert decode_matches(encode_matches([MATCH, MATCH._replace(score=1.0)])) == [
        MATCH,
        MATCH._replace(score=1.0),
    ]
    assert decode_matches(encode_matches([])) == []


def test_hash_depends_on_the_decoded_values_and_the_duration() -> None:
    fp = [1, -2, 3]
    # The same 32-bit values, signed or unsigned, are the same fingerprint.
    assert lookup_fingerprint_hash(fp, 200) == lookup_fingerprint_hash(
        [1, 2**32 - 2, 3], 200
    )
    assert lookup_fingerprint_hash(fp, 200) != lookup_fingerprint_hash(fp, 201)
    assert lookup_fingerprint_hash(fp, 200) != lookup_fingerprint_hash(fp, 2**32 + 200)
    assert lookup_fingerprint_hash(fp, -1) != lookup_fingerprint_hash(fp, 2**32 - 1)
    assert lookup_fingerprint_hash(fp, 200) != lookup_fingerprint_hash([1, -2], 200)
    assert len(lookup_fingerprint_hash(fp, 200)) == 32


def test_key_covers_what_changes_the_result() -> None:
    fp = [1, 2, 3]
    key = search_cache_key(fp, 120, 7)
    assert key.startswith(KEY_PREFIX)
    assert key == search_cache_key(fp, 120, 7)
    assert key != search_cache_key(fp, 121, 7)
    assert key != search_cache_key(fp, 120, 8)
    assert key != search_cache_key([1, 2, 4], 120, 7)


def test_hit_and_miss_are_counted() -> None:
    redis, statsd = FakeRedis(), FakeStatsd()
    cache = make_cache(redis, statsd)
    assert cache.get("k") is None
    cache.put("k", [MATCH])
    assert cache.get("k") == [MATCH]
    assert statsd.counters == [
        "api.lookup_search_cache_total,result=miss",
        "api.lookup_search_cache_total,result=hit",
    ]


def test_empty_results_are_kept_for_less_time() -> None:
    redis = FakeRedis()
    cache = make_cache(redis)
    cache.put("found", [MATCH])
    cache.put("none", [])
    assert redis.sets == [("found", 3600), ("none", 600)]
    # A cached "no match" is a hit, not a reason to search again.
    assert cache.get("none") == []


def test_redis_error_falls_through_once_per_request() -> None:
    """After a failure the rest of a batch does not wait on redis again."""
    redis, statsd = (
        FakeRedis(RedisTimeoutError("Timeout reading from socket")),
        FakeStatsd(),
    )
    cache = make_cache(redis, statsd)
    assert cache.get("a") is None
    assert cache.get("b") is None
    cache.put("a", [MATCH])
    assert redis.gets == 1
    assert redis.sets == []
    assert statsd.counters == ["api.lookup_search_cache_total,result=error"]


def test_write_error_is_counted_and_not_raised() -> None:
    redis, statsd = FakeRedis(), FakeStatsd()
    cache = make_cache(redis, statsd)
    assert cache.get("a") is None
    redis.exc = RedisConnectionError("refused")
    cache.put("a", [MATCH])
    assert statsd.counters == [
        "api.lookup_search_cache_total,result=miss",
        "api.lookup_search_cache_store_errors_total",
    ]


def test_undecodable_entry_is_an_error_not_a_hit() -> None:
    redis, statsd = FakeRedis(), FakeStatsd()
    redis.data["k"] = b"\xc1garbage"
    cache = make_cache(redis, statsd)
    assert cache.get("k") is None
    assert statsd.counters == ["api.lookup_search_cache_total,result=error"]


class FailingFpstore:
    def search(self, *args: Any, **kwargs: Any) -> Any:
        raise TimeoutError("deadline exceeded")


def test_masked_timeout_marks_the_search_degraded() -> None:
    """A fast-mode timeout answers "no match", which must not be cached."""
    searcher = FingerprintSearcher(
        db=cast(Any, mock.MagicMock()),
        index_pool=cast(Any, mock.MagicMock()),
        fpstore=cast(Any, FailingFpstore()),
        fast=True,
    )
    assert searcher._search_via_fpstore([1, 2, 3], 120) == []
    assert searcher.degraded


# Through the lookup handler, against the test redis.


def lookup(ctx: ScriptContext, **extra: str) -> Any:
    values = {
        "format": "json",
        "client": "app1key",
        "duration": str(TEST_1_LENGTH),
        "fingerprint": TEST_1_FP,
    }
    values.update(extra)
    builder = EnvironBuilder(method="POST", data=values)
    resp = LookupHandler(ctx).handle(Request(builder.get_environ()))
    assert resp.status == "200 OK", resp.data
    return json.loads(resp.data)


def clear_cache_keys(ctx: ScriptContext) -> None:
    keys = list(ctx.redis.scan_iter(match=KEY_PREFIX + "*"))
    if keys:
        ctx.redis.delete(*keys)


def insert_test_fingerprint(ctx: ScriptContext) -> None:
    prepare_database(
        ctx.db.get_fingerprint_db(),
        "INSERT INTO fingerprint (length, fingerprint, track_id, submission_count)"
        " VALUES (:length, :fp, 1, 1)",
        {"length": TEST_1_LENGTH, "fp": TEST_1_FP_RAW},
    )
    ctx.db.session.commit()


def delete_test_fingerprints(ctx: ScriptContext) -> None:
    prepare_database(ctx.db.get_fingerprint_db(), "DELETE FROM fingerprint")
    ctx.db.session.commit()


class enabled_cache:
    def __init__(self, ctx: ScriptContext) -> None:
        self.ctx = ctx

    def __enter__(self) -> None:
        cfg = self.ctx.config.search_cache
        self.saved = (cfg.enabled, cfg.sample_percent)
        cfg.enabled = True
        cfg.sample_percent = 100
        clear_cache_keys(self.ctx)

    def __exit__(self, *args: Any) -> None:
        cfg = self.ctx.config.search_cache
        cfg.enabled, cfg.sample_percent = self.saved
        clear_cache_keys(self.ctx)


EXPECTED = [{"id": "eb31d1c3-950e-468b-9e36-e46fa75b1291", "score": 1.0}]


@with_script_context
def test_lookup_answers_from_the_cache(ctx: ScriptContext) -> None:
    with enabled_cache(ctx):
        insert_test_fingerprint(ctx)
        assert lookup(ctx)["results"] == EXPECTED
        # Gone from the database, so only the cache can still find it.
        delete_test_fingerprints(ctx)
        assert lookup(ctx)["results"] == EXPECTED
        # A different maxdurationdiff is a different search.
        assert lookup(ctx, maxdurationdiff="3")["results"] == []


@with_script_context
def test_metadata_is_not_cached(ctx: ScriptContext) -> None:
    with enabled_cache(ctx):
        insert_test_fingerprint(ctx)
        first = lookup(ctx, meta="recordingids")["results"]
        assert first == [{**EXPECTED[0], "recordings": [{"id": mock.ANY}]}]
        recording = first[0]["recordings"][0]["id"]
        prepare_database(
            ctx.db.get_fingerprint_db(),
            "UPDATE track_mbid SET disabled = true WHERE mbid = :mbid",
            {"mbid": recording},
        )
        ctx.db.session.commit()
        assert lookup(ctx, meta="recordingids")["results"] == EXPECTED


@with_script_context
def test_no_match_is_cached_for_the_negative_ttl(ctx: ScriptContext) -> None:
    with enabled_cache(ctx):
        assert lookup(ctx)["results"] == []
        keys = list(ctx.redis.scan_iter(match=KEY_PREFIX + "*"))
        assert len(keys) == 1
        ttl = ctx.redis.ttl(keys[0])
        assert 0 < ttl <= ctx.config.search_cache.negative_ttl
        # Still "no match" within the TTL, even after the fingerprint arrives.
        insert_test_fingerprint(ctx)
        assert lookup(ctx)["results"] == []


@with_script_context
def test_broken_redis_does_not_fail_the_lookup(ctx: ScriptContext) -> None:
    broken = FakeRedis(RedisConnectionError("refused"))

    def broken_cache(redis: Any, *args: Any) -> SearchCache:
        return SearchCache(cast(Any, broken), *args)

    with enabled_cache(ctx), mock.patch("acoustid.api.v2.SearchCache", broken_cache):
        insert_test_fingerprint(ctx)
        assert lookup(ctx)["results"] == EXPECTED
        assert broken.gets == 1


@with_script_context
def test_degraded_search_is_not_cached(ctx: ScriptContext) -> None:
    with enabled_cache(ctx):
        with mock.patch.object(
            FingerprintSearcher, "_search_directly", autospec=True
        ) as search:

            def timed_out(self: FingerprintSearcher, *args: Any, **kw: Any) -> Any:
                self.degraded = True
                return []

            search.side_effect = timed_out
            assert lookup(ctx)["results"] == []
        assert list(ctx.redis.scan_iter(match=KEY_PREFIX + "*")) == []


@with_script_context
def test_disabled_by_default(ctx: ScriptContext) -> None:
    assert not ctx.config.search_cache.enabled
    clear_cache_keys(ctx)
    insert_test_fingerprint(ctx)
    assert lookup(ctx)["results"] == EXPECTED
    assert list(ctx.redis.scan_iter(match=KEY_PREFIX + "*")) == []


@with_script_context
def test_sampled_out_requests_skip_the_cache(ctx: ScriptContext) -> None:
    with enabled_cache(ctx):
        ctx.config.search_cache.sample_percent = 0
        insert_test_fingerprint(ctx)
        assert lookup(ctx)["results"] == EXPECTED
        assert list(ctx.redis.scan_iter(match=KEY_PREFIX + "*")) == []
