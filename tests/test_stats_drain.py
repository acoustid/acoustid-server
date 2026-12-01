# Copyright (C) 2026 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

import datetime
from typing import Any, Iterator, cast
from unittest import mock
from urllib.parse import quote

import pytest
from redis import Redis
from sqlalchemy import sql

import tests
from acoustid import tables as schema
from acoustid.data.stats import (
    STATS_COUNTER_TTL,
    UA_LOOKUP_STATS_MAX_USER_AGENT,
    lookup_stats_key,
    stats_draining_key,
    ua_lookup_stats_key,
)
from acoustid.script import Script
from acoustid.scripts import update_ua_lookup_stats as ua_script
from acoustid.scripts.stats_drain import restore_stats_counts, take_stats_hash
from acoustid.scripts.update_lookup_stats import run_update_all_lookup_stats
from acoustid.scripts.update_ua_lookup_stats import run_update_ua_lookup_stats
from tests import with_script

TODAY = datetime.date.today().isoformat()
KEY = lookup_stats_key(7)


def clear_keys() -> None:
    assert tests.script is not None
    redis = tests.script.get_redis()
    for key in (KEY, ua_lookup_stats_key(5)):
        redis.delete(key, stats_draining_key(key))


@pytest.fixture(autouse=True)
def clean() -> Iterator[None]:
    # Before as well as after: other test modules leave counters behind.
    clear_keys()
    yield
    clear_keys()


def test_keys() -> None:
    assert lookup_stats_key(0xA) == "lookups:{0a}"
    assert ua_lookup_stats_key(0xA) == "ua:{0a}"
    assert stats_draining_key("lookups:{0a}") == "lookups:{0a}:draining"


@with_script
def test_take_renames_reads_and_deletes(script: Script) -> None:
    redis = script.get_redis()
    redis.hset(KEY, mapping={"a": 2, "b": 0, "c": "garbage"})

    assert take_stats_hash(redis, KEY) == {b"a": 2}
    assert not redis.exists(KEY, stats_draining_key(KEY))


@with_script
def test_concurrent_takes_get_the_counts_once(script: Script) -> None:
    """A second drain of the partition runs after the first one has claimed
    the hash and before it has read it."""
    redis = script.get_redis()
    redis.hset(KEY, "a", 3)
    other: list[dict[bytes, int]] = []

    class Interleaved:
        def __getattr__(self, name: str) -> Any:
            return getattr(redis, name)

        def pipeline(self, *args: Any, **kwargs: Any) -> Any:
            if not other:
                other.append(take_stats_hash(redis, KEY))
            return redis.pipeline(*args, **kwargs)

    mine = take_stats_hash(cast(Redis, Interleaved()), KEY)

    assert sorted([mine, other[0]], key=len) == [{}, {b"a": 3}]
    assert list(redis.scan_iter(match=f"{KEY}*")) == []


@with_script
def test_take_of_missing_hash(script: Script) -> None:
    assert take_stats_hash(script.get_redis(), KEY) == {}


@with_script
def test_take_prefers_a_leftover_draining_hash(script: Script) -> None:
    redis = script.get_redis()
    redis.hset(stats_draining_key(KEY), "old", 1)
    redis.hset(KEY, "new", 1)

    assert take_stats_hash(redis, KEY) == {b"old": 1}
    assert redis.hgetall(KEY) == {b"new": b"1"}
    assert not redis.exists(stats_draining_key(KEY))


@with_script
def test_restore_adds_to_the_live_hash(script: Script) -> None:
    redis = script.get_redis()
    redis.hset(KEY, "a", 1)

    restore_stats_counts(redis, KEY, [(b"a", 2), (b"b", 3)])

    assert redis.hgetall(KEY) == {b"a": b"3", b"b": b"3"}
    assert 0 < redis.ttl(KEY) <= STATS_COUNTER_TTL.total_seconds()


@with_script
def test_restore_of_nothing(script: Script) -> None:
    redis = script.get_redis()
    restore_stats_counts(redis, KEY, [])
    assert not redis.exists(KEY)


def test_old_partition_is_no_longer_enqueued() -> None:
    assert tests.script is not None
    with mock.patch("acoustid.scripts.update_lookup_stats.enqueue_task") as enqueue:
        with mock.patch("acoustid.scripts.update_lookup_stats.time.sleep"):
            run_update_all_lookup_stats(tests.script)
    partitions = [call.args[2]["partition"] for call in enqueue.call_args_list]
    assert partitions == list(range(256))


@with_script
def test_ua_drain_writes_and_empties_the_hash(script: Script) -> None:
    redis = script.get_redis()
    key = ua_lookup_stats_key(5)
    redis.hset(key, f"{TODAY}:1:test%2F1.0:127.0.0.1", 3)
    redis.hset(key, f"{TODAY}:1:test%2F1.0:127.0.0.2", 4)

    run_update_ua_lookup_stats(script, 5)

    with script.context() as ctx:
        table = schema.stats_ua_lookups
        rows = ctx.db.get_stats_db().execute(
            sql.select(table.c.ip, table.c.count)
            .where(table.c.date == TODAY)
            .order_by(table.c.ip)
        )
        assert [tuple(r) for r in rows] == [("127.0.0.1", 3), ("127.0.0.2", 4)]
    assert not redis.exists(key, stats_draining_key(key))


@with_script
def test_ua_drain_puts_back_on_failure(script: Script) -> None:
    redis = script.get_redis()
    key = ua_lookup_stats_key(5)
    field = f"{TODAY}:1:x:127.0.0.1"
    redis.hset(key, field, 6)

    with mock.patch.object(
        ua_script, "update_ua_lookup_stats", side_effect=RuntimeError("db down")
    ):
        with pytest.raises(RuntimeError):
            run_update_ua_lookup_stats(script, 5)

    assert redis.hget(key, field) == b"6"
    assert not redis.exists(stats_draining_key(key))


@with_script
def test_ua_drain_cuts_an_oversized_user_agent(script: Script) -> None:
    """A User-Agent too long for the primary key index must not fail the
    drain, which would put the whole partition back every run."""
    redis = script.get_redis()
    key = ua_lookup_stats_key(5)
    # Incompressible, so far over the btree entry limit as it is.
    huge = "".join(chr(0x4E00 + (i * 7919) % 20000) for i in range(3000))
    redis.hset(key, f"{TODAY}:1:{quote(huge)}:127.0.0.1", 2)
    redis.hset(key, f"{TODAY}:1:test%2F1.0:127.0.0.1", 3)

    run_update_ua_lookup_stats(script, 5)

    with script.context() as ctx:
        table = schema.stats_ua_lookups
        rows = ctx.db.get_stats_db().execute(
            sql.select(table.c.user_agent, table.c.count)
            .where(table.c.date == TODAY)
            .order_by(table.c.count)
        )
        assert [tuple(r) for r in rows] == [
            (huge[:UA_LOOKUP_STATS_MAX_USER_AGENT], 2),
            ("test/1.0", 3),
        ]
    assert not redis.exists(key, stats_draining_key(key))
