# Copyright (C) 2026 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

from typing import Any, Iterator
from unittest import mock

import pytest
from sqlalchemy.exc import IntegrityError

import tests
from acoustid.data.stats import lookup_stats_key, stats_draining_key
from acoustid.script import Script
from acoustid.scripts import update_lookup_stats as script_module
from acoustid.scripts.update_lookup_stats import run_update_lookup_stats

from . import with_script

ROOT_KEY = lookup_stats_key(0)

KNOWN_APPLICATION_ID = 1
UNKNOWN_APPLICATION_ID = 215940


class UnknownApplication(Exception):
    """Stands in for psycopg2.errors.ForeignKeyViolation."""

    pgcode = "23503"


def foreign_key_violation() -> IntegrityError:
    return IntegrityError("INSERT INTO stats_lookups ...", {}, UnknownApplication())


def clear_keys() -> None:
    assert tests.script is not None
    tests.script.get_redis().delete(ROOT_KEY, stats_draining_key(ROOT_KEY))


@pytest.fixture(autouse=True)
def clean() -> Iterator[None]:
    # Before as well as after: other test modules leave counters behind.
    clear_keys()
    yield
    clear_keys()


@with_script
def test_discards_counter_for_unknown_application(script: Script) -> None:
    """A counter naming a missing application must not wedge the partition.

    The insert violates the foreign key however often it is retried, so it is
    dropped, and the other applications' counters are still applied.
    """
    applied: list[int] = []

    def fake_update(db: Any, application_id: int, *args: Any, **kwargs: Any) -> None:
        if application_id == UNKNOWN_APPLICATION_ID:
            raise foreign_key_violation()
        applied.append(application_id)

    redis = script.get_redis()
    poisoned = f"2026-07-28:10:{UNKNOWN_APPLICATION_ID}:hit"
    good = f"2026-07-28:10:{KNOWN_APPLICATION_ID}:hit"
    redis.hset(ROOT_KEY, poisoned, 5)
    redis.hset(ROOT_KEY, good, 7)

    with mock.patch.object(script_module, "update_lookup_stats", fake_update):
        run_update_lookup_stats(script, 0)

    assert applied == [KNOWN_APPLICATION_ID]
    # Nothing left for the next run to trip over, and nothing put back.
    assert not redis.exists(ROOT_KEY, stats_draining_key(ROOT_KEY))


@with_script
def test_other_errors_put_back_what_was_not_committed(script: Script) -> None:
    """Only a missing application is discarded. Anything else surfaces, and
    the applications after the failing one go back for the next run, while
    the ones committed before it are not put back to be counted again."""

    class SomethingElse(Exception):
        pgcode = "23505"  # unique_violation

    def fake_update(db: Any, application_id: int, *args: Any, **kwargs: Any) -> None:
        if application_id == 2:
            raise IntegrityError("INSERT INTO stats_lookups ...", {}, SomethingElse())

    redis = script.get_redis()
    for application_id in (1, 2, 3):
        redis.hset(ROOT_KEY, f"2026-07-28:10:{application_id}:hit", application_id)

    with mock.patch.object(script_module, "update_lookup_stats", fake_update):
        with pytest.raises(IntegrityError):
            run_update_lookup_stats(script, 0)

    assert redis.hgetall(ROOT_KEY) == {
        b"2026-07-28:10:2:hit": b"2",
        b"2026-07-28:10:3:hit": b"3",
    }
    assert not redis.exists(stats_draining_key(ROOT_KEY))
