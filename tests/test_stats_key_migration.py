# Copyright (C) 2026 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

"""The per-application lookup and user agent counters moved to hash-tagged
keys. Until the old keys are empty everywhere, both are drained."""

import datetime
from typing import Iterator

import pytest
from sqlalchemy import sql

import tests
from acoustid import tables as schema
from acoustid.data.stats import (
    NUM_PARTITIONS,
    STATS_COUNTER_TTL,
    legacy_lookup_stats_key,
    legacy_user_agent_stats_key,
    lookup_stats_key,
    update_lookup_counter,
    update_user_agent_counter,
    user_agent_stats_key,
)
from acoustid.script import Script
from acoustid.scripts.update_lookup_stats import run_update_lookup_stats
from acoustid.scripts.update_user_agent_stats import run_update_user_agent_stats
from tests import with_script

TODAY = datetime.date.today().isoformat()


def all_keys(partition_key) -> list[str]:
    return [partition_key(p) for p in range(-1, NUM_PARTITIONS)]


def clear_stats_keys() -> None:
    assert tests.script is not None
    redis = tests.script.get_redis()
    for prefix in ("lookups", "ua"):
        redis.delete(prefix)
        for key in redis.scan_iter(f"{prefix}:*"):
            redis.delete(key)


@pytest.fixture(autouse=True)
def clean() -> Iterator[None]:
    # Before as well as after: other test modules leave counters behind.
    clear_stats_keys()
    yield
    clear_stats_keys()


def test_keys() -> None:
    assert lookup_stats_key(0xA) == "lookups:{0a}"
    assert user_agent_stats_key(0xA) == "ua:{0a}"
    assert legacy_lookup_stats_key(0xA) == "lookups:0a"
    assert legacy_user_agent_stats_key(0xA) == "ua:0a"
    assert legacy_lookup_stats_key(-1) == "lookups"
    assert legacy_user_agent_stats_key(-1) == "ua"


@with_script
def test_counters_go_to_the_new_keys(script: Script) -> None:
    redis = script.get_redis()
    update_lookup_counter(redis, 1, True)
    update_user_agent_counter(redis, 1, "test/1.0", "127.0.0.1")

    new = [k for k in all_keys(lookup_stats_key) if redis.exists(k)]
    new += [k for k in all_keys(user_agent_stats_key) if redis.exists(k)]
    old = [k for k in all_keys(legacy_lookup_stats_key) if redis.exists(k)]
    old += [k for k in all_keys(legacy_user_agent_stats_key) if redis.exists(k)]
    assert len(new) == 2
    assert old == []
    for key in new:
        assert 0 < redis.ttl(key) <= STATS_COUNTER_TTL.total_seconds()


@with_script
def test_lookup_drain_empties_old_and_new_keys(script: Script) -> None:
    redis = script.get_redis()
    redis.hset(legacy_lookup_stats_key(-1), f"{TODAY}:10:1:hit", 1)
    redis.hset(legacy_lookup_stats_key(3), f"{TODAY}:10:1:hit", 2)
    redis.hset(lookup_stats_key(3), f"{TODAY}:10:1:hit", 4)

    run_update_lookup_stats(script, -1)
    run_update_lookup_stats(script, 3)

    with script.context() as ctx:
        table = schema.stats_lookups
        hits = ctx.db.get_app_db().execute(
            sql.select(sql.func.sum(table.c.count_hits)).where(
                table.c.date == TODAY, table.c.application_id == 1
            )
        )
        assert hits.scalar() == 7
    for key in [
        legacy_lookup_stats_key(-1),
        legacy_lookup_stats_key(3),
        lookup_stats_key(3),
    ]:
        assert not any(int(v) for v in redis.hvals(key))


@with_script
def test_user_agent_drain_empties_old_and_new_keys(script: Script) -> None:
    redis = script.get_redis()
    field = f"{TODAY}:1:test%2F1.0:127.0.0.1"
    redis.hset(legacy_user_agent_stats_key(-1), field, 1)
    redis.hset(legacy_user_agent_stats_key(5), field, 2)
    redis.hset(user_agent_stats_key(5), field, 4)

    run_update_user_agent_stats(script, -1)
    run_update_user_agent_stats(script, 5)

    with script.context() as ctx:
        table = schema.stats_user_agents
        total = ctx.db.get_app_db().execute(
            sql.select(sql.func.sum(table.c.count)).where(
                table.c.date == TODAY, table.c.application_id == 1
            )
        )
        assert total.scalar() == 7
    for key in [
        legacy_user_agent_stats_key(-1),
        legacy_user_agent_stats_key(5),
        user_agent_stats_key(5),
    ]:
        assert not any(int(v) for v in redis.hvals(key))
