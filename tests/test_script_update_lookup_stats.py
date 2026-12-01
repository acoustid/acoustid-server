# Copyright (C) 2026 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

from typing import Any, Iterator
from unittest import mock

import pytest
from sqlalchemy import sql

import tests
from acoustid import tables as schema
from acoustid.data.stats import lookup_stats_key, stats_draining_key
from acoustid.script import Script
from acoustid.scripts import update_lookup_stats as script_module
from acoustid.scripts.update_lookup_stats import run_update_lookup_stats

from . import with_script

ROOT_KEY = lookup_stats_key(0)

# Not in the test app database. The stats database has no foreign keys.
UNKNOWN_APPLICATION_ID = 9101


def clear_keys() -> None:
    assert tests.script is not None
    tests.script.get_redis().delete(ROOT_KEY, stats_draining_key(ROOT_KEY))


@pytest.fixture(autouse=True)
def clean() -> Iterator[None]:
    # Before as well as after: other test modules leave counters behind.
    clear_keys()
    yield
    clear_keys()


def lookup_rows(script: Script) -> list[tuple[int, int, int]]:
    table = schema.stats_lookups
    with script.context() as ctx:
        rows = ctx.db.get_stats_db().execute(
            sql.select(table.c.application_id, table.c.hour, table.c.count_hits)
            .where(table.c.date == "2026-07-28")
            .order_by(table.c.application_id, table.c.hour)
        )
        return [tuple(row) for row in rows]


@with_script
def test_writes_counters_of_any_application(script: Script) -> None:
    """The stats database does not know which applications exist, so a
    counter of one that is not in the app database is written like any
    other."""
    redis = script.get_redis()
    redis.hset(ROOT_KEY, f"2026-07-28:10:{UNKNOWN_APPLICATION_ID}:hit", 5)
    redis.hset(ROOT_KEY, "2026-07-28:10:1:hit", 7)

    run_update_lookup_stats(script, 0)

    assert lookup_rows(script) == [(1, 10, 7), (UNKNOWN_APPLICATION_ID, 10, 5)]
    assert not redis.exists(ROOT_KEY, stats_draining_key(ROOT_KEY))


@with_script
def test_a_failed_write_puts_back_the_whole_partition(script: Script) -> None:
    """The partition is written in one transaction, so on an error nothing
    is committed and every counter goes back for the next run."""

    def fake_update(db: Any, application_id: int, *args: Any, **kwargs: Any) -> None:
        if application_id == 2:
            raise RuntimeError("stats database down")

    redis = script.get_redis()
    for application_id in (1, 2, 3):
        redis.hset(ROOT_KEY, f"2026-07-28:10:{application_id}:hit", application_id)

    with mock.patch.object(script_module, "update_lookup_stats", fake_update):
        with pytest.raises(RuntimeError):
            run_update_lookup_stats(script, 0)

    assert redis.hgetall(ROOT_KEY) == {
        b"2026-07-28:10:1:hit": b"1",
        b"2026-07-28:10:2:hit": b"2",
        b"2026-07-28:10:3:hit": b"3",
    }
    assert not redis.exists(stats_draining_key(ROOT_KEY))


@with_script
def test_failing_to_mark_keys_used_keeps_the_counts(script: Script) -> None:
    """The counts are committed before the keys are marked as used, in the
    other database. If marking fails, the counts are not put back, which
    would count them twice."""
    redis = script.get_redis()
    redis.hset(ROOT_KEY, "2026-07-28:10:1:hit:1:5", 4)

    with mock.patch.object(
        script_module, "mark_user_key_used", side_effect=RuntimeError("app down")
    ):
        run_update_lookup_stats(script, 0)

    assert lookup_rows(script) == [(1, 10, 4)]
    assert not redis.exists(ROOT_KEY, stats_draining_key(ROOT_KEY))
