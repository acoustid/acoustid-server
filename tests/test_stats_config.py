# Copyright (C) 2026 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

import os
from unittest import mock

import pytest
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

import tests
from acoustid.api.v2 import LookupHandler
from acoustid.config import Config
from acoustid.script import ScriptContext
from tests import TEST_1_FP, TEST_1_LENGTH, with_script_context


def test_defaults() -> None:
    config = Config()
    assert config.stats.user_agents is True
    assert config.stats.track_lookups is False
    assert config.stats.caller_secret is None


def test_read_from_file(tmp_path) -> None:
    path = tmp_path / "acoustid.conf"
    path.write_text("[stats]\nuser_agents=false\ntrack_lookups=true\n")
    config = Config()
    config.read(str(path))
    assert config.stats.user_agents is False
    assert config.stats.track_lookups is True


def test_read_from_env() -> None:
    env = {"ACOUSTID_STATS_USER_AGENTS": "0", "ACOUSTID_STATS_TRACK_LOOKUPS": "1"}
    with mock.patch.dict(os.environ, env):
        config = Config()
        config.read_env()
    assert config.stats.user_agents is False
    assert config.stats.track_lookups is True


def test_caller_secret_from_file(tmp_path) -> None:
    secret = tmp_path / "caller_secret"
    secret.write_text("s3cret\n")
    path = tmp_path / "acoustid.conf"
    path.write_text(f"[stats]\ncaller_secret_file={secret}\n")
    config = Config()
    config.read(str(path))
    assert config.stats.caller_secret == "s3cret"


def test_caller_secret_from_env() -> None:
    with mock.patch.dict(os.environ, {"ACOUSTID_STATS_CALLER_SECRET": "s3cret"}):
        config = Config()
        config.read_env()
    assert config.stats.caller_secret == "s3cret"


@pytest.fixture(autouse=True)
def restore_config():
    assert tests.script is not None
    user_agents = tests.script.config.stats.user_agents
    yield
    tests.script.config.stats.user_agents = user_agents


@pytest.mark.parametrize("enabled", [True, False])
def test_lookup_counts_user_agents_only_when_enabled(enabled: bool) -> None:
    @with_script_context
    def check(ctx: ScriptContext) -> None:
        ctx.config.stats.user_agents = enabled
        values = {
            "format": "json",
            "client": "app1key",
            "duration": str(TEST_1_LENGTH),
            "fingerprint": TEST_1_FP,
        }
        builder = EnvironBuilder(method="POST", data=values)
        with mock.patch("acoustid.api.v2.update_ua_lookup_counter") as counter:
            resp = LookupHandler(ctx).handle(Request(builder.get_environ()))
        assert resp.status == "200 OK"
        assert counter.called is enabled

    check()
