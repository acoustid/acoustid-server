# Copyright (C) 2026 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

from typing import Any, Dict
from unittest import mock

import pytest
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

from acoustid.api import v1, v2
from acoustid.script import ScriptContext
from tests import TEST_1_FP, TEST_1_LENGTH, with_script_context

V2_LOOKUP = {
    "client": "app1key",
    "user": "user1key",
    "duration": str(TEST_1_LENGTH),
    "fingerprint": TEST_1_FP,
}


@pytest.mark.parametrize(
    "handler_class, values, expected_format",
    [
        (v2.LookupHandler, dict(V2_LOOKUP), "json"),
        (v2.LookupHandler, dict(V2_LOOKUP, format="json"), "json"),
        (v2.LookupHandler, dict(V2_LOOKUP, format="xml"), "xml"),
        (v2.LookupHandler, dict(V2_LOOKUP, format="jsonp"), "jsonp"),
        (
            v2.LookupHandler,
            dict(V2_LOOKUP, format="jsonp", jsoncallback="myCallback"),
            "jsonp",
        ),
        (
            v1.LookupHandler,
            {
                "client": "app1key",
                "user": "user1key",
                "length": str(TEST_1_LENGTH),
                "fingerprint": TEST_1_FP,
            },
            "xml",
        ),
    ],
)
def test_requests_total_is_labelled_with_the_format(
    handler_class: Any, values: Dict[str, str], expected_format: str
) -> None:
    @with_script_context
    def check(ctx: ScriptContext) -> None:
        statsd = mock.MagicMock()
        ctx.statsd = statsd
        builder = EnvironBuilder(method="POST", data=values)
        resp = handler_class(ctx).handle(Request(builder.get_environ()))
        assert resp.status_code == 200, resp.data
        counters = [c.args[0] for c in statsd.incr.call_args_list]
        requests = [c for c in counters if c.startswith("api.requests_total,")]
        assert requests == [
            "api.requests_total,app=1,request=LookupHandler,format=%s" % expected_format
        ]

    check()
