# Copyright (C) 2027 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

import datetime
import os
from unittest import mock

import pytest
from werkzeug.datastructures import MultiDict

from acoustid.api import errors
from acoustid.api.v2 import LookupHandlerParams
from acoustid.config import Config
from acoustid.const import DEFAULT_LOOKUP_USER_REQUIRED_FROM
from acoustid.script import ScriptContext
from tests import TEST_1_FP, TEST_1_LENGTH, with_script_context


def test_default_is_the_announced_date() -> None:
    assert DEFAULT_LOOKUP_USER_REQUIRED_FROM == datetime.date(2027, 1, 1)
    assert Config().lookup.user_required_from == DEFAULT_LOOKUP_USER_REQUIRED_FROM


def read_file(tmp_path, text: str) -> Config:
    path = tmp_path / "acoustid.conf"
    path.write_text(text)
    config = Config()
    config.read(str(path))
    return config


def test_read_from_file(tmp_path) -> None:
    config = read_file(tmp_path, "[lookup]\nuser_required_from=2027-03-01\n")
    assert config.lookup.user_required_from == datetime.date(2027, 3, 1)


def test_read_from_env() -> None:
    env = {"ACOUSTID_LOOKUP_USER_REQUIRED_FROM": "2027-03-01"}
    with mock.patch.dict(os.environ, env):
        config = Config()
        config.read_env()
    assert config.lookup.user_required_from == datetime.date(2027, 3, 1)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "[lookup]\n",
        "[lookup]\nuser_required_from=\n",
        "[lookup]\nuser_required_from=someday\n",
        "[lookup]\nuser_required_from=2027-02-30\n",
        "[lookup]\nuser_required_from=03/01/2027\n",
    ],
)
def test_missing_or_invalid_value_means_the_default(
    tmp_path, caplog, text: str
) -> None:
    config = read_file(tmp_path, text)
    assert config.lookup.user_required_from == DEFAULT_LOOKUP_USER_REQUIRED_FROM
    # A value that was set but not used is worth an error; no value is not.
    logged = "Invalid lookup user_required_from" in caplog.text
    assert logged == ("user_required_from=" in text)


def test_invalid_env_value_means_the_default(tmp_path) -> None:
    config = read_file(tmp_path, "[lookup]\nuser_required_from=2027-03-01\n")
    with mock.patch.dict(os.environ, {"ACOUSTID_LOOKUP_USER_REQUIRED_FROM": "x"}):
        config.read_env()
    assert config.lookup.user_required_from == DEFAULT_LOOKUP_USER_REQUIRED_FROM


def test_empty_env_value_is_logged(tmp_path, caplog) -> None:
    config = read_file(tmp_path, "[lookup]\nuser_required_from=2027-03-01\n")
    with mock.patch.dict(os.environ, {"ACOUSTID_LOOKUP_USER_REQUIRED_FROM": " "}):
        config.read_env()
    assert config.lookup.user_required_from == DEFAULT_LOOKUP_USER_REQUIRED_FROM
    assert "Invalid lookup user_required_from" in caplog.text


def lookup_without_a_user_key(ctx: ScriptContext) -> None:
    params = LookupHandlerParams(ctx.config)
    values = MultiDict(
        {
            "format": "json",
            "client": "app1key",
            "duration": str(TEST_1_LENGTH),
            "fingerprint": TEST_1_FP,
        }
    )
    params.parse(values, ctx.db)


def lookup_with_required_from(ctx: ScriptContext, days_from_today: int) -> None:
    date = datetime.date.today() + datetime.timedelta(days=days_from_today)
    with mock.patch.object(ctx.config.lookup, "user_required_from", date):
        lookup_without_a_user_key(ctx)


@with_script_context
def test_no_user_key_is_accepted_before_the_configured_date(
    ctx: ScriptContext,
) -> None:
    lookup_with_required_from(ctx, 1)


@with_script_context
def test_no_user_key_is_rejected_on_the_configured_date(ctx: ScriptContext) -> None:
    with pytest.raises(errors.MissingParameterError) as caught:
        lookup_with_required_from(ctx, 0)
    assert caught.value.code == errors.ERROR_USER_KEY_REQUIRED


@with_script_context
def test_no_user_key_is_rejected_after_the_configured_date(
    ctx: ScriptContext,
) -> None:
    with pytest.raises(errors.MissingParameterError) as caught:
        lookup_with_required_from(ctx, -1)
    assert caught.value.code == errors.ERROR_USER_KEY_REQUIRED
