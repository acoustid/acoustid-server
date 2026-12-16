# Copyright (C) 2026 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

import datetime
from unittest import mock

from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

from acoustid.api.v2 import LookupHandler
from acoustid.data.stats import (
    count_unique_lookup_fingerprint,
    lookup_fingerprint_hash,
)
from acoustid.script import ScriptContext
from tests import TEST_1_FP, TEST_1_LENGTH, TEST_2_FP, with_script_context

NOW = datetime.datetime(2026, 12, 16, 9, 30, tzinfo=datetime.timezone.utc)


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


def test_adds_to_the_day_and_the_hour_key() -> None:
    pipe = mock.MagicMock()
    count_unique_lookup_fingerprint(pipe, [1, 2, 3], 200, now=NOW)
    value = lookup_fingerprint_hash([1, 2, 3], 200)
    assert pipe.pfadd.call_args_list == [
        mock.call("lookup:fp:{20261216}", value),
        mock.call("lookup:fp:{20261216}:h09", value),
    ]


def test_without_redis_does_nothing() -> None:
    count_unique_lookup_fingerprint(None, [1, 2, 3], 200)


@with_script_context
def test_lookup_counts_each_searched_fingerprint(ctx: ScriptContext) -> None:
    """Including fingerprints that match nothing, and every one in a batch."""
    day = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d")
    key = "lookup:fp:{%s}" % day
    for k in ctx.redis.scan_iter("lookup:fp:*"):
        ctx.redis.delete(k)

    def lookup(**values: str) -> None:
        data = dict(
            {"format": "json", "client": "app1key", "user": "user1key"}, **values
        )
        builder = EnvironBuilder(method="POST", data=data)
        resp = LookupHandler(ctx).handle(Request(builder.get_environ()))
        assert resp.status_code == 200, resp.data

    duration = str(TEST_1_LENGTH)
    lookup(duration=duration, fingerprint=TEST_1_FP)
    lookup(duration=duration, fingerprint=TEST_1_FP)
    assert ctx.redis.pfcount(key) == 1

    lookup(
        **{
            "batch": "1",
            "duration.0": duration,
            "fingerprint.0": TEST_1_FP,
            "duration.1": duration,
            "fingerprint.1": TEST_2_FP,
        }
    )
    assert ctx.redis.pfcount(key) == 2
    hour_keys = list(ctx.redis.scan_iter("lookup:fp:{%s}:h*" % day))
    assert hour_keys and ctx.redis.pfcount(*hour_keys) == 2
