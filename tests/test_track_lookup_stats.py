# Copyright (C) 2026 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

import datetime
from unittest import mock

import pytest
from redis.client import Pipeline
from sqlalchemy import sql
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

import tests
from acoustid import tables as schema
from acoustid.api.v2 import LookupHandler
from acoustid.cron import create_schedule
from acoustid.data.stats import (
    STATS_COUNTER_TTL,
    TRACK_LOOKUP_STATS_PARTITIONS,
    UNKNOWN_CALLER_ID,
    lookup_caller_id,
    stats_draining_key,
    track_caller_lookup_stats_key,
    track_lookup_stats_key,
    update_track_caller_lookup_counter,
)
from acoustid.script import ScriptContext
from acoustid.scripts import update_track_lookup_stats as script_module
from acoustid.scripts.update_track_lookup_stats import (
    drain_track_lookup_stats,
    run_update_track_lookup_stats,
)
from acoustid.worker import TASKS
from tests import (
    TEST_1_FP,
    TEST_1_FP_RAW,
    TEST_1_LENGTH,
    prepare_database,
    with_script_context,
)

TODAY = datetime.datetime.now(datetime.timezone.utc).date()
DAY = datetime.timedelta(days=1)


def clear_redis(ctx: ScriptContext) -> None:
    keys = []
    for partition in range(TRACK_LOOKUP_STATS_PARTITIONS):
        for key in (
            track_lookup_stats_key(partition),
            track_caller_lookup_stats_key(partition),
        ):
            keys += [key, stats_draining_key(key)]
    ctx.redis.delete(*keys)


def stored_counts(ctx: ScriptContext) -> dict[tuple[datetime.date, int], int]:
    table = schema.stats_track_lookups
    rows = ctx.db.get_stats_db().execute(sql.select(table))
    return {(r.date, r.track_id): r.lookups for r in rows}


@pytest.fixture(autouse=True)
def clean():
    assert tests.script is not None
    stats = tests.script.config.stats
    saved = (stats.track_lookups, stats.user_agents, stats.caller_secret)
    yield
    stats.track_lookups, stats.user_agents, stats.caller_secret = saved
    with tests.script.context() as ctx:
        clear_redis(ctx)
        ctx.db.get_stats_db().execute(schema.stats_track_lookups.delete())
        ctx.db.session.commit()


@with_script_context
def test_counter_is_partitioned_by_track_id(ctx: ScriptContext) -> None:
    clear_redis(ctx)
    update_track_caller_lookup_counter(ctx.redis, 1234, 7)
    update_track_caller_lookup_counter(ctx.redis, 1234, 7)
    update_track_caller_lookup_counter(ctx.redis, 1234, -5)
    update_track_caller_lookup_counter(
        ctx.redis, 1234 + TRACK_LOOKUP_STATS_PARTITIONS, 7
    )

    key = track_caller_lookup_stats_key(1234 % TRACK_LOOKUP_STATS_PARTITIONS)
    assert key == "track_caller_lookups:{d2}"
    assert 0 < ctx.redis.ttl(key) <= STATS_COUNTER_TTL.total_seconds()
    assert ctx.redis.hgetall(key) == {
        f"{TODAY.isoformat()}:1234:7".encode(): b"2",
        f"{TODAY.isoformat()}:1234:-5".encode(): b"1",
        f"{TODAY.isoformat()}:{1234 + TRACK_LOOKUP_STATS_PARTITIONS}:7".encode(): b"1",
    }


def test_counter_without_redis_is_a_no_op() -> None:
    update_track_caller_lookup_counter(None, 1, 1)


MONTH_DAY = datetime.date(2026, 12, 2)


def test_caller_of_a_lookup_with_a_user_key_is_its_account() -> None:
    assert lookup_caller_id("s", 9201, "ua", "192.0.2.1", MONTH_DAY) == 9201
    assert lookup_caller_id(None, 9201, "ua", "192.0.2.1", MONTH_DAY) == 9201


def test_anonymous_caller_id() -> None:
    caller_id = lookup_caller_id("s", None, "ua", "192.0.2.1", MONTH_DAY)
    assert -(1 << 63) <= caller_id < 0
    # Stable within the month.
    end_of_month = datetime.date(2026, 12, 31)
    assert lookup_caller_id("s", None, "ua", "192.0.2.1", end_of_month) == caller_id
    # A different month, client or secret is a different caller.
    others = {
        lookup_caller_id("s", None, "ua", "192.0.2.1", datetime.date(2027, 1, 1)),
        lookup_caller_id("s", None, "ua2", "192.0.2.1", MONTH_DAY),
        lookup_caller_id("s", None, "ua", "192.0.2.2", MONTH_DAY),
        lookup_caller_id("t", None, "ua", "192.0.2.1", MONTH_DAY),
        # The fields are separated, not run together.
        lookup_caller_id("s", None, "ua1", "92.0.2.1", MONTH_DAY),
    }
    assert caller_id not in others
    assert len(others) == 5


def test_anonymous_caller_without_a_secret_is_unknown() -> None:
    assert UNKNOWN_CALLER_ID == 0
    assert lookup_caller_id(None, None, "ua", "192.0.2.1", MONTH_DAY) == 0
    assert lookup_caller_id("", None, "ua", "192.0.2.1", MONTH_DAY) == 0


@with_script_context
def test_drain_adds_to_existing_rows(ctx: ScriptContext) -> None:
    clear_redis(ctx)
    ctx.db.get_stats_db().execute(
        schema.stats_track_lookups.insert(),
        [{"date": TODAY, "track_id": 1, "lookups": 10}],
    )
    ctx.db.session.commit()

    key = track_lookup_stats_key(1)
    ctx.redis.hset(key, f"{TODAY.isoformat()}:1", 3)
    ctx.redis.hset(key, f"{(TODAY - DAY).isoformat()}:257", 4)

    assert drain_track_lookup_stats(ctx, 1) == 2

    assert stored_counts(ctx) == {(TODAY, 1): 13, (TODAY - DAY, 257): 4}
    assert not ctx.redis.exists(key)
    assert not ctx.redis.exists(f"{key}:draining")


@with_script_context
def test_drain_of_empty_partition(ctx: ScriptContext) -> None:
    clear_redis(ctx)
    assert drain_track_lookup_stats(ctx, 5) == 0
    assert stored_counts(ctx) == {}


@with_script_context
def test_leftover_draining_hash_is_drained_first(ctx: ScriptContext) -> None:
    """A run that died between its RENAME and its DEL left :draining behind.
    The next run drains that and leaves the live hash, which keeps counting,
    for later."""
    clear_redis(ctx)
    key = track_lookup_stats_key(2)
    ctx.redis.hset(f"{key}:draining", f"{TODAY.isoformat()}:2", 5)
    ctx.redis.hset(key, f"{TODAY.isoformat()}:2", 7)

    drain_track_lookup_stats(ctx, 2)
    assert stored_counts(ctx) == {(TODAY, 2): 5}
    assert not ctx.redis.exists(f"{key}:draining")
    assert ctx.redis.hget(key, f"{TODAY.isoformat()}:2") == b"7"

    drain_track_lookup_stats(ctx, 2)
    assert stored_counts(ctx) == {(TODAY, 2): 12}
    assert not ctx.redis.exists(key)


@with_script_context
def test_failed_write_puts_the_counters_back(ctx: ScriptContext) -> None:
    clear_redis(ctx)
    key = track_lookup_stats_key(3)
    ctx.redis.hset(key, f"{TODAY.isoformat()}:3", 5)

    with mock.patch.object(
        script_module, "update_track_lookup_stats", side_effect=RuntimeError
    ):
        with pytest.raises(RuntimeError):
            drain_track_lookup_stats(ctx, 3)

    # Back in the live hash, nothing left in :draining.
    assert ctx.redis.hget(key, f"{TODAY.isoformat()}:3") == b"5"
    assert not ctx.redis.exists(f"{key}:draining")
    drain_track_lookup_stats(ctx, 3)
    assert stored_counts(ctx) == {(TODAY, 3): 5}


@with_script_context
def test_counters_are_deleted_before_the_commit(ctx: ScriptContext) -> None:
    """A crash between taking the hash and committing loses the batch rather
    than counting it twice: the hash is already gone when the write runs."""
    clear_redis(ctx)
    key = track_lookup_stats_key(6)
    ctx.redis.hset(key, f"{TODAY.isoformat()}:6", 5)
    seen: list[bool] = []

    def fake_update(db, counts) -> None:
        seen.append(bool(ctx.redis.exists(key, f"{key}:draining")))

    with mock.patch.object(script_module, "update_track_lookup_stats", fake_update):
        drain_track_lookup_stats(ctx, 6)
    assert seen == [False]


@with_script_context
def test_invalid_fields_are_discarded(ctx: ScriptContext) -> None:
    clear_redis(ctx)
    key = track_lookup_stats_key(4)
    ctx.redis.hset(key, "garbage", 1)
    ctx.redis.hset(key, f"{TODAY.isoformat()}:4", 2)

    assert drain_track_lookup_stats(ctx, 4) == 1
    assert stored_counts(ctx) == {(TODAY, 4): 2}
    assert not ctx.redis.exists(f"{key}:draining")


@with_script_context
def test_run_drains_every_partition(ctx: ScriptContext) -> None:
    clear_redis(ctx)
    for track_id in (0, 255, 1000):
        key = track_lookup_stats_key(track_id % TRACK_LOOKUP_STATS_PARTITIONS)
        ctx.redis.hset(key, f"{TODAY.isoformat()}:{track_id}", 1)

    assert tests.script is not None
    run_update_track_lookup_stats(tests.script)

    assert stored_counts(ctx) == {(TODAY, 0): 1, (TODAY, 255): 1, (TODAY, 1000): 1}


def add_matching_fingerprint(ctx: ScriptContext) -> None:
    prepare_database(
        ctx.db.get_fingerprint_db(),
        """
INSERT INTO fingerprint (length, fingerprint, track_id, submission_count)
    VALUES (:length, :fp, 1, 1);
""",
        {"length": TEST_1_LENGTH, "fp": TEST_1_FP_RAW},
    )
    ctx.db.session.commit()


def lookup(ctx: ScriptContext, user_agent: str = "test/1.0", **extra: str) -> None:
    values = {
        "format": "json",
        "client": "app1key",
        "duration": str(TEST_1_LENGTH),
        "fingerprint": TEST_1_FP,
        **extra,
    }
    builder = EnvironBuilder(
        method="POST",
        data=values,
        headers=[("User-Agent", user_agent)],
    )
    environ = builder.get_environ()
    environ["REMOTE_ADDR"] = "192.0.2.1"
    resp = LookupHandler(ctx).handle(Request(environ))
    assert resp.status == "200 OK"


def caller_counts(ctx: ScriptContext, track_id: int) -> dict[bytes, bytes]:
    key = track_caller_lookup_stats_key(track_id % TRACK_LOOKUP_STATS_PARTITIONS)
    return ctx.redis.hgetall(key)


@with_script_context
def test_lookup_counts_the_top_result_per_caller(ctx: ScriptContext) -> None:
    clear_redis(ctx)
    ctx.config.stats.track_lookups = True
    ctx.config.stats.caller_secret = "secret"
    add_matching_fingerprint(ctx)

    lookup(ctx)
    lookup(ctx)
    lookup(ctx, user_agent="other/2.0")
    lookup(ctx, user="user1key")
    # A trackid query names its track; it is not counted.
    lookup(ctx, trackid="eb31d1c3-950e-468b-9e36-e46fa75b1291")

    def anonymous(user_agent: str) -> int:
        return lookup_caller_id("secret", None, user_agent, "192.0.2.1", TODAY)

    assert caller_counts(ctx, 1) == {
        f"{TODAY.isoformat()}:1:{anonymous('test/1.0')}".encode(): b"2",
        f"{TODAY.isoformat()}:1:{anonymous('other/2.0')}".encode(): b"1",
        f"{TODAY.isoformat()}:1:1".encode(): b"1",
    }
    # The per-track counters are no longer written.
    assert not ctx.redis.exists(track_lookup_stats_key(1))


@with_script_context
def test_lookup_without_a_caller_secret(ctx: ScriptContext) -> None:
    clear_redis(ctx)
    ctx.config.stats.track_lookups = True
    ctx.config.stats.caller_secret = None
    add_matching_fingerprint(ctx)

    lookup(ctx)
    lookup(ctx, user="user1key")

    assert caller_counts(ctx, 1) == {
        f"{TODAY.isoformat()}:1:{UNKNOWN_CALLER_ID}".encode(): b"1",
        f"{TODAY.isoformat()}:1:1".encode(): b"1",
    }


@with_script_context
def test_lookup_sends_its_counters_in_one_round_trip(ctx: ScriptContext) -> None:
    """A batch of three matched fingerprints (the unsuffixed one from
    lookup(), .0 and .1) counts the user agent once and each fingerprint
    twice, per application and per track, each increment with an EXPIRE. All
    fourteen go to redis together, none on their own."""
    clear_redis(ctx)
    ctx.config.stats.track_lookups = True
    ctx.config.stats.user_agents = True
    add_matching_fingerprint(ctx)

    # The rate limiter and the key cache still talk to redis directly.
    direct: list[str] = []
    real_execute_command = ctx.redis.execute_command

    def execute_command(*args, **kwargs):
        direct.append(f"{args[0]} {args[1] if len(args) > 1 else ''}")
        return real_execute_command(*args, **kwargs)

    sent: list[list[str]] = []
    real_execute = Pipeline.execute

    def execute(pipe, *args, **kwargs):
        sent.append([cmd[0][0] for cmd in pipe.command_stack])
        return real_execute(pipe, *args, **kwargs)

    with mock.patch.object(ctx.redis, "execute_command", execute_command):
        with mock.patch.object(Pipeline, "execute", execute):
            lookup(
                ctx,
                batch="1",
                **{
                    "fingerprint.0": TEST_1_FP,
                    "duration.0": str(TEST_1_LENGTH),
                    "fingerprint.1": TEST_1_FP,
                    "duration.1": str(TEST_1_LENGTH),
                },
            )

    assert not [c for c in direct if c.startswith("HINCRBY ")]
    stats_prefixes = ("EXPIRE lookups:", "EXPIRE ua:", "EXPIRE track_caller_lookups:")
    assert not [c for c in direct if c.startswith(stats_prefixes)]
    assert len(sent) == 1
    assert sorted(sent[0]) == ["EXPIRE"] * 7 + ["HINCRBY"] * 7
    assert list(caller_counts(ctx, 1).values()) == [b"3"]


@with_script_context
def test_lookup_without_a_match_counts_nothing(ctx: ScriptContext) -> None:
    clear_redis(ctx)
    ctx.config.stats.track_lookups = True
    lookup(ctx)
    assert_no_track_counters(ctx)


@with_script_context
def test_lookup_counts_nothing_when_disabled(ctx: ScriptContext) -> None:
    clear_redis(ctx)
    ctx.config.stats.track_lookups = False
    add_matching_fingerprint(ctx)
    lookup(ctx)
    assert_no_track_counters(ctx)


def assert_no_track_counters(ctx: ScriptContext) -> None:
    for partition in range(TRACK_LOOKUP_STATS_PARTITIONS):
        assert not ctx.redis.exists(track_lookup_stats_key(partition))
        assert not ctx.redis.exists(track_caller_lookup_stats_key(partition))


def test_tasks_are_registered_and_scheduled() -> None:
    assert TASKS["update_track_lookup_stats"] is run_update_track_lookup_stats
    assert tests.script is not None
    jobs = {job.job_func.__name__: job for job in create_schedule(tests.script).jobs}
    assert jobs["update_track_lookup_stats"].interval == 5
    assert jobs["update_track_lookup_stats"].unit == "minutes"
    assert "cleanup_track_lookup_stats" not in jobs
