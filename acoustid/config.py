# Copyright (C) 2011 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

import datetime
import logging
import math
import os.path
from configparser import RawConfigParser
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.engine.url import URL
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from acoustid.const import (
    DEFAULT_GLOBAL_RATE_LIMIT,
    DEFAULT_LOOKUP_USER_REQUIRED_FROM,
    EXPORT_MAX_DAYS,
)

logger = logging.getLogger(__name__)


def str_to_bool(x):
    # type: (str) -> bool
    return x.lower() in ("1", "on", "true")


def read_config_secret_str_option(parser, section, obj, key, name):
    value = None
    if parser.has_option(section, name):
        value = parser.get(section, name)
    elif parser.has_option(section, name + "_file"):
        value_file_path = parser.get(section, name + "_file")
        value = open(value_file_path, "rt").read().strip()
    if value is not None:
        setattr(obj, key, value)


def read_config_str_option(parser, section, obj, key, name):
    value = None
    if parser.has_option(section, name):
        value = parser.get(section, name)
    if value is not None:
        setattr(obj, key, value)


def read_env_item(obj, key, name, convert=None):
    # type: (Any, str, str, Callable[[str], Any] | None) -> None
    value = None
    if name in os.environ:
        value = os.environ[name]
        logger.info("Reading config value from environment variable %s", name)
    if name + "_FILE" in os.environ:
        value = open(os.environ[name + "_FILE"]).read().strip()
        logger.info("Reading config value from environment variable %s", name + "_FILE")
    if value is not None:
        if convert is not None:
            value = convert(value)
        setattr(obj, key, value)


class BaseConfig(object):
    def read(self, parser, section):
        # type: (RawConfigParser, str) -> None
        if parser.has_section(section):
            self.read_section(parser, section)

    def read_section(self, parser, section):
        # type: (RawConfigParser, str) -> None
        pass

    def read_env(self, prefix):
        # type: (str) -> None
        pass


class DatabasesConfig(BaseConfig):
    def __init__(self):
        # type: () -> None
        self.database_names = ["app", "fingerprint", "ingest", "musicbrainz", "stats"]
        self.databases = {}  # type: Dict[str, DatabaseConfig]
        for name in self.database_names:
            self.databases[name] = DatabaseConfig()
            self.databases[name + ":ro"] = DatabaseConfig()
        self.use_two_phase_commit = False
        self.use_auto_commit = False

    def create_engines(self, **kwargs):
        # type: (**Any) -> Dict[str, Engine]
        engines = {}  # type: Dict[str, Engine]
        for name, db_config in self.databases.items():
            for other_name, other_db_config in self.databases.items():
                if other_name in engines and other_db_config == db_config:
                    engines[name] = engines[other_name]
                    break
            else:
                engines[name] = db_config.create_engine(**kwargs)
        return engines

    def create_async_engines(self, **kwargs) -> dict[str, AsyncEngine]:
        engines: dict[str, AsyncEngine] = {}
        for name, db_config in self.databases.items():
            for other_name, other_db_config in self.databases.items():
                if other_name in engines and other_db_config == db_config:
                    engines[name] = engines[other_name]
                    break
            else:
                engines[name] = db_config.create_async_engine(**kwargs)
        return engines

    def read_only_bind_key(self, name: str) -> str:
        """The bind key to read from: the replica if there is one, else the primary.

        A missing ``[database:x:ro]`` section falls back to ``[database:x]``,
        but the environment variables have no such fallback. With an env-only
        deployment that does not set ACOUSTID_DATABASE_X_RO_*, the read-only
        config is still at its defaults and points at a database that does not
        exist, so it is only worth using once someone has configured it.
        """
        if self.databases[name + ":ro"] == DatabaseConfig():
            return name
        return name + ":ro"

    def read_section(self, parser, section):
        # type: (RawConfigParser, str) -> None
        if parser.has_option(section, "two_phase_commit"):
            self.use_two_phase_commit = parser.getboolean(section, "two_phase_commit")
        if parser.has_option(section, "auto_commit"):
            self.use_auto_commit = parser.getboolean(section, "auto_commit")
        for name, sub_config in self.databases.items():
            sub_section = "{}:{}".format(section, name)
            if parser.has_section(sub_section):
                sub_config.read(parser, sub_section)
            elif sub_section.endswith(":ro") and parser.has_section(
                sub_section.replace(":ro", "")
            ):
                sub_config.read(parser, sub_section.replace(":ro", ""))

    def read_env(self, prefix):
        # type: (str) -> None
        read_env_item(
            self,
            "use_auto_commit",
            prefix + "DATABASE_AUTO_COMMIT",
            convert=str_to_bool,
        )
        read_env_item(
            self,
            "use_two_phase_commit",
            prefix + "DATABASE_TWO_PHASE_COMMIT",
            convert=str_to_bool,
        )
        for name, sub_config in self.databases.items():
            sub_prefix = prefix + "DATABASE_" + name.replace(":", "_").upper() + "_"
            sub_config.read_env(sub_prefix)


class DatabaseConfig(BaseConfig):
    def __init__(self):
        # type: () -> None
        self.user = "acoustid"
        self.name = "acoustid"
        self.host = "localhost"
        self.port = 5432
        self.password = ""
        self.pool_size = 20  # type: Optional[int]
        self.pool_recycle = None  # type: Optional[int]
        self.pool_pre_ping = None  # type: Optional[bool]
        self.pool_timeout = 2  # type: Optional[int]

    def __eq__(self, other):
        # type: (object) -> bool
        if not isinstance(other, DatabaseConfig):
            return False
        return (
            self.user == other.user
            and self.name == other.name
            and self.host == other.host
            and self.port == other.port
            and self.password == other.password
            and self.pool_size == other.pool_size
            and self.pool_recycle == other.pool_recycle
            and self.pool_pre_ping == other.pool_pre_ping
            and self.pool_timeout == other.pool_timeout
        )

    def create_url(self, driver: str | None = None) -> URL:
        kwargs: dict[str, Any] = {
            "username": self.user,
            "database": self.name,
        }
        if self.host is not None:
            kwargs["host"] = self.host
        if self.port is not None:
            kwargs["port"] = self.port
        if self.password is not None:
            kwargs["password"] = self.password
        scheme = "postgresql"
        if driver is not None:
            scheme += "+" + driver
        return URL.create(scheme, **kwargs)

    def create_engine_params(self, **kwargs) -> dict[str, Any]:
        if "poolclass" not in kwargs:
            if self.pool_size is not None and "pool_size" not in kwargs:
                kwargs["pool_size"] = self.pool_size
            if self.pool_recycle is not None and "pool_recycle" not in kwargs:
                kwargs["pool_recycle"] = self.pool_recycle
            if self.pool_pre_ping is not None and "pool_pre_ping" not in kwargs:
                kwargs["pool_pre_ping"] = self.pool_pre_ping
            if self.pool_timeout is not None and "pool_timeout" not in kwargs:
                kwargs["pool_timeout"] = self.pool_timeout
        return kwargs

    def create_engine(self, **kwargs) -> Engine:
        return create_engine(self.create_url(), **self.create_engine_params(**kwargs))

    def create_async_engine(self, **kwargs) -> AsyncEngine:
        return create_async_engine(
            self.create_url(driver="asyncpg"), **self.create_engine_params(**kwargs)
        )

    def create_psql_args(self) -> list[str]:
        args = []
        args.append("-U")
        args.append(self.user)
        if self.host is not None:
            args.append("-h")
            args.append(self.host)
        if self.port is not None:
            args.append("-p")
            args.append(str(self.port))
        args.append(self.name)
        return args

    def read_section(self, parser, section):
        # type: (RawConfigParser, str) -> None
        self.name = parser.get(section, "name")
        if parser.has_option(section, "host"):
            self.host = parser.get(section, "host")
        if parser.has_option(section, "port"):
            self.port = parser.getint(section, "port")
        read_config_secret_str_option(parser, section, self, "user", "user")
        read_config_secret_str_option(parser, section, self, "password", "password")
        if parser.has_option(section, "pool_size"):
            self.pool_size = parser.getint(section, "pool_size")
        if parser.has_option(section, "pool_recycle"):
            self.pool_recycle = parser.getint(section, "pool_recycle")
        if parser.has_option(section, "pool_pre_ping"):
            self.pool_pre_ping = parser.getboolean(section, "pool_pre_ping")
        if parser.has_option(section, "pool_timeout"):
            self.pool_timeout = parser.getint(section, "pool_timeout")

    def read_env(self, prefix):
        read_env_item(self, "name", prefix + "NAME")
        read_env_item(self, "host", prefix + "HOST")
        read_env_item(self, "port", prefix + "PORT", convert=int)
        read_env_item(self, "user", prefix + "USER")
        read_env_item(self, "password", prefix + "PASSWORD")
        read_env_item(self, "pool_size", prefix + "POOL_SIZE", convert=int)
        read_env_item(self, "pool_recycle", prefix + "POOL_RECYCLE", convert=int)
        read_env_item(
            self, "pool_pre_ping", prefix + "POOL_PRE_PING", convert=str_to_bool
        )
        read_env_item(self, "pool_timeout", prefix + "POOL_TIMEOUT", convert=int)


class IndexConfig(BaseConfig):
    def __init__(self):
        # type: () -> None
        self.host = "127.0.0.1"
        self.port = 6080

    def read_section(self, parser, section):
        # type: (RawConfigParser, str) -> None
        if parser.has_option(section, "host"):
            self.host = parser.get(section, "host")
        if parser.has_option(section, "port"):
            self.port = parser.getint(section, "port")

    def read_env(self, prefix):
        read_env_item(self, "host", prefix + "INDEX_HOST")
        read_env_item(self, "port", prefix + "INDEX_PORT", convert=int)


class FpstoreConfig(BaseConfig):
    def __init__(self) -> None:
        self.host = ""
        self.port = 4659

    def read_section(self, parser: RawConfigParser, section: str) -> None:
        if parser.has_option(section, "host"):
            self.host = parser.get(section, "host")
        if parser.has_option(section, "port"):
            self.port = parser.getint(section, "port")

    def read_env(self, prefix: str) -> None:
        read_env_item(self, "host", prefix + "FPSTORE_HOST")
        read_env_item(self, "port", prefix + "FPSTORE_PORT", convert=int)

    def is_enabled(self) -> bool:
        return bool(self.host)


class RedisConfig(BaseConfig):
    def __init__(self):
        self.host = "127.0.0.1"
        self.port = 6379
        self.sentinel = False
        self.cluster = "acoustid"
        self.password = None

    def read_section(self, parser, section):
        # type: (RawConfigParser, str) -> None
        if parser.has_option(section, "host"):
            self.host = parser.get(section, "host")
        if parser.has_option(section, "port"):
            self.port = parser.getint(section, "port")
        if parser.has_option(section, "sentinel"):
            self.sentinel = parser.getboolean(section, "sentinel")
        if parser.has_option(section, "cluster"):
            self.cluster = parser.get(section, "cluster")
        read_config_secret_str_option(parser, section, self, "password", "password")

    def read_env(self, prefix):
        read_env_item(self, "host", prefix + "REDIS_HOST")
        read_env_item(self, "port", prefix + "REDIS_PORT", convert=int)
        read_env_item(self, "sentinel", prefix + "SENTINEL", convert=str_to_bool)
        read_env_item(self, "cluster", prefix + "REDIS_CLUSTER")
        read_env_item(self, "password", prefix + "REDIS_PASSWORD")


def get_logging_level_names():
    level_names = {}
    for value, name in logging._levelToName.items():
        level_names[name] = value
    return level_names


class LoggingConfig(BaseConfig):
    def __init__(self):
        self.levels = {}

    def read_section(self, parser, section):
        # type: (RawConfigParser, str) -> None
        level_names = get_logging_level_names()
        for name in parser.options(section):
            if name == "level":
                self.levels[""] = level_names[parser.get(section, name)]
            elif name.startswith("level."):
                self.levels[name.split(".", 1)[1]] = level_names[
                    parser.get(section, name)
                ]

    def read_env(self, prefix):
        # type: (str) -> None
        level_names = get_logging_level_names()
        level_field_prefix = prefix + "LOGGING_LEVEL"
        for name, value in os.environ.items():
            if name.startswith(level_field_prefix):
                if name == level_field_prefix:
                    logger_name = ""
                elif name.startswith(level_field_prefix + "_"):
                    logger_name = (
                        name.replace(level_field_prefix + "_", "")
                        .lower()
                        .replace("__", ".")
                    )
                self.levels[logger_name] = level_names[value]


class WebSiteConfig(BaseConfig):
    def __init__(self):
        self.debug = False
        self.secret = None
        self.mb_oauth_client_id = None
        self.mb_oauth_client_secret = None
        self.google_oauth_client_id = None
        self.google_oauth_client_secret = None
        self.maintenance = False
        self.shutdown_delay = 0
        self.shutdown_file_path = "/tmp/acoustid-server-shutdown.txt"
        self.search_timeout = 1.0
        self.search_return_metadata = True
        # Where the website is, for links the API hands out.
        self.base_url = "https://acoustid.org/"

    def read_section(self, parser, section):
        # type: (RawConfigParser, str) -> None
        read_config_secret_str_option(parser, section, self, "secret", "secret")
        if parser.has_option(section, "base_url"):
            self.base_url = parser.get(section, "base_url")
        read_config_secret_str_option(
            parser, section, self, "mb_oauth_client_id", "mb_oauth_client_id"
        )
        read_config_secret_str_option(
            parser, section, self, "mb_oauth_client_secret", "mb_oauth_client_secret"
        )
        read_config_secret_str_option(
            parser, section, self, "google_oauth_client_id", "google_oauth_client_id"
        )
        read_config_secret_str_option(
            parser,
            section,
            self,
            "google_oauth_client_secret",
            "google_oauth_client_secret",
        )
        if parser.has_option(section, "debug"):
            self.debug = parser.getboolean(section, "debug")
        if parser.has_option(section, "maintenance"):
            self.maintenance = parser.getboolean(section, "maintenance")
        if parser.has_option(section, "shutdown_delay"):
            self.shutdown_delay = parser.getint(section, "shutdown_delay")
        if parser.has_option(section, "shutdown_file"):
            self.shutdown_file_path = parser.get(section, "shutdown_file")
        if parser.has_option(section, "search_timeout"):
            self.search_timeout = parser.getfloat(section, "search_timeout")
        if parser.has_option(section, "search_return_metadata"):
            self.search_return_metadata = parser.getboolean(
                section, "search_return_metadata"
            )

    def read_env(self, prefix):
        read_env_item(self, "debug", prefix + "DEBUG", convert=str_to_bool)
        read_env_item(self, "maintenance", prefix + "MAINTENANCE", convert=str_to_bool)
        read_env_item(self, "secret", prefix + "SECRET")
        read_env_item(self, "mb_oauth_client_id", prefix + "MB_OAUTH_CLIENT_ID")
        read_env_item(self, "mb_oauth_client_secret", prefix + "MB_OAUTH_CLIENT_SECRET")
        read_env_item(self, "google_oauth_client_id", prefix + "GOOGLE_OAUTH_CLIENT_ID")
        read_env_item(
            self, "google_oauth_client_secret", prefix + "GOOGLE_OAUTH_CLIENT_SECRET"
        )
        read_env_item(self, "shutdown_delay", prefix + "SHUTDOWN_DELAY", convert=int)
        read_env_item(self, "shutdown_file_path", prefix + "SHUTDOWN_FILE")
        read_env_item(self, "base_url", prefix + "BASE_URL")


class GunicornConfig(BaseConfig):
    def __init__(self):
        # type: () -> None
        self.timeout = 90
        self.workers = 1
        self.threads = 1
        self.backlog = 1024
        # Must be LONGER than the proxy's upstream idle timeout, not equal to
        # it. Envoy holds an idle upstream connection for 60s; gunicorn closes
        # one after 2.00s, measured on a live pod rather than read off the
        # documented default. So Envoy writes onto sockets the server hung up
        # on ~58s earlier and synthesises a plain-text 503. Matching the two
        # exactly does not fix it -- both ends then expire at the same instant
        # and the race just gets rarer. The invariant is that the upstream
        # closes last, so the proxy always initiates teardown on a connection
        # it has already decided to discard. 60s plus margin.
        self.keepalive = 75

    def read_section(self, parser, section):
        # type: (RawConfigParser, str) -> None
        if parser.has_option(section, "timeout"):
            self.timeout = parser.getint(section, "timeout")
        if parser.has_option(section, "keepalive"):
            self.keepalive = parser.getint(section, "keepalive")
        if parser.has_option(section, "workers"):
            self.workers = parser.getint(section, "workers")
        if parser.has_option(section, "threads"):
            self.threads = parser.getint(section, "threads")
        if parser.has_option(section, "backlog"):
            self.backlog = parser.getint(section, "backlog")

    def read_env(self, prefix):
        # type: (str) -> None
        read_env_item(self, "timeout", prefix + "GUNICORN_TIMEOUT", convert=int)
        read_env_item(self, "keepalive", prefix + "GUNICORN_KEEPALIVE", convert=int)
        read_env_item(self, "workers", prefix + "GUNICORN_WORKERS", convert=int)
        read_env_item(self, "threads", prefix + "GUNICORN_THREADS", convert=int)
        read_env_item(self, "backlog", prefix + "GUNICORN_BACKLOG", convert=int)


class uWSGIConfig(BaseConfig):
    def __init__(self):
        self.harakiri = 120
        self.http_timeout = 90
        self.http_connect_timeout = 10
        self.workers = 2
        self.post_buffering = 0
        self.buffer_size = 10240
        self.offload_threads = 1

    def read_section(self, parser, section):
        # type: (RawConfigParser, str) -> None
        if parser.has_option(section, "harakiri"):
            self.harakiri = parser.getint(section, "harakiri")
        if parser.has_option(section, "http_timeout"):
            self.http_timeout = parser.getint(section, "http_timeout")
        if parser.has_option(section, "http_connect_timeout"):
            self.http_connect_timeout = parser.getint(section, "http_connect_timeout")
        if parser.has_option(section, "workers"):
            self.workers = parser.getint(section, "workers")
        if parser.has_option(section, "post_buffering"):
            self.post_buffering = parser.getint(section, "post_buffering")
        if parser.has_option(section, "buffer_size"):
            self.buffer_size = parser.getint(section, "buffer_size")
        if parser.has_option(section, "offload_threads"):
            self.offload_threads = parser.getint(section, "offload_threads")

    def read_env(self, prefix):
        read_env_item(self, "harakiri", prefix + "UWSGI_HARAKIRI", convert=int)
        read_env_item(self, "http_timeout", prefix + "UWSGI_HTTP_TIMEOUT", convert=int)
        read_env_item(
            self, "http_connect_timeout", prefix + "UWSGI_CONNECT_TIMEOUT", convert=int
        )
        read_env_item(self, "workers", prefix + "UWSGI_WORKERS", convert=int)
        read_env_item(
            self, "post_buffering", prefix + "UWSGI_POST_BUFFERING", convert=int
        )
        read_env_item(self, "buffer_size", prefix + "UWSGI_BUFFER_SIZE", convert=int)
        read_env_item(
            self, "offload_threads", prefix + "UWSGI_OFFLOAD_THREADS", convert=int
        )


class StatsdConfig(BaseConfig):
    def __init__(self):
        # type: () -> None
        self.host = ""
        self.port = 8125
        self.prefix = ""

    @property
    def enabled(self):
        # type: () -> bool
        return bool(self.host)

    def read_section(self, parser, section):
        # type: (RawConfigParser, str) -> None
        if parser.has_option(section, "host"):
            self.host = parser.get(section, "host")
        if parser.has_option(section, "port"):
            self.port = parser.getint(section, "port")
        if parser.has_option(section, "prefix"):
            self.prefix = parser.get(section, "prefix")

    def read_env(self, prefix):
        # type: (str) -> None
        read_env_item(self, "host", prefix + "STATSD_HOST")
        read_env_item(self, "port", prefix + "STATSD_PORT", convert=int)
        read_env_item(self, "prefix", prefix + "STATSD_PREFIX")


class ReplicationConfig(BaseConfig):
    def __init__(self):
        self.import_acoustid = None
        self.import_acoustid_musicbrainz = None

    def read_section(self, parser, section):
        # type: (RawConfigParser, str) -> None
        if parser.has_option(section, "import_acoustid"):
            self.import_acoustid = parser.get(section, "import_acoustid")
        if parser.has_option(section, "import_acoustid_musicbrainz"):
            self.import_acoustid_musicbrainz = parser.get(
                section, "import_acoustid_musicbrainz"
            )

    def read_env(self, prefix):
        pass  # XXX


class ClusterConfig(BaseConfig):
    def __init__(self):
        self.role = "master"
        self.base_master_url = None
        self.secret = None
        # How many proxies in front of the servers append to X-Forwarded-For.
        # Only that many entries, counted from the right, are trusted; anything
        # further left was sent by the client and can be anything.
        self.trusted_proxies = 1

    def read_section(self, parser, section):
        # type: (RawConfigParser, str) -> None
        read_config_str_option(parser, section, self, "role", "role")
        if parser.has_option(section, "trusted_proxies"):
            self.trusted_proxies = parser.getint(section, "trusted_proxies")
        read_config_str_option(
            parser, section, self, "base_master_url", "base_master_url"
        )
        read_config_secret_str_option(parser, section, self, "secret", "secret")

    def read_env(self, prefix):
        read_env_item(self, "role", prefix + "CLUSTER_ROLE")
        read_env_item(self, "base_master_url", prefix + "CLUSTER_BASE_MASTER_URL")
        read_env_item(self, "secret", prefix + "CLUSTER_SECRET")
        read_env_item(
            self, "trusted_proxies", prefix + "CLUSTER_TRUSTED_PROXIES", convert=int
        )


class RateLimiterConfig(BaseConfig):
    def __init__(self) -> None:
        # Used only when search_config.global_rate_limit is NULL.
        # Per-application and per-IP limits live in the database
        # (application.rate_limit, search_config).
        self.global_rate_limit: float = DEFAULT_GLOBAL_RATE_LIMIT

    def read_section(self, parser: RawConfigParser, section: str) -> None:
        # Other names, including the application.* and ip.* overrides this
        # section used to have, are ignored.
        if parser.has_option(section, "global"):
            self.global_rate_limit = parser.getfloat(section, "global")

    def read_env(self, prefix):
        pass  # XXX


class SentryConfig(BaseConfig):
    def __init__(self) -> None:
        self.dsn: str | None = None
        self.traces_sample_rate: float = 0.0

    def read_section(self, parser: RawConfigParser, section: str) -> None:
        read_config_secret_str_option(parser, section, self, "dsn", "dsn")
        if parser.has_option(section, "traces_sample_rate"):
            self.traces_sample_rate = parser.getfloat(section, "traces_sample_rate")

    def read_env(self, prefix: str) -> None:
        read_env_item(self, "dsn", prefix + "SENTRY_DSN")
        read_env_item(
            self,
            "traces_sample_rate",
            prefix + "SENTRY_TRACES_SAMPLE_RATE",
            convert=float,
        )


class ExportConfig(BaseConfig):
    """Where the public data files at data.acoustid.org are written to.

    The destination is a plain local directory; getting the files from there to
    the bucket that serves them is a separate step.
    """

    def __init__(self) -> None:
        self.directory = ""
        self.max_days = EXPORT_MAX_DAYS

    def read_section(self, parser: RawConfigParser, section: str) -> None:
        read_config_str_option(parser, section, self, "directory", "directory")
        if parser.has_option(section, "max_days"):
            self.max_days = parser.getint(section, "max_days")

    def read_env(self, prefix: str) -> None:
        read_env_item(self, "directory", prefix + "EXPORT_DIRECTORY")
        read_env_item(self, "max_days", prefix + "EXPORT_MAX_DAYS", convert=int)


class StatsConfig(BaseConfig):
    """Which per-lookup counters the API keeps in redis.

    Only the counting is switched off. The worker still drains whatever is
    already in redis and still deletes rows past their retention.
    """

    def __init__(self) -> None:
        # Per-IP user agent counts, stats_user_agents.
        self.user_agents = True
        # Per-track daily counts per caller, stats_track_lookups.
        self.track_lookups = False

    def read_section(self, parser: RawConfigParser, section: str) -> None:
        if parser.has_option(section, "user_agents"):
            self.user_agents = parser.getboolean(section, "user_agents")
        if parser.has_option(section, "track_lookups"):
            self.track_lookups = parser.getboolean(section, "track_lookups")

    def read_env(self, prefix: str) -> None:
        read_env_item(
            self, "user_agents", prefix + "STATS_USER_AGENTS", convert=str_to_bool
        )
        read_env_item(
            self, "track_lookups", prefix + "STATS_TRACK_LOOKUPS", convert=str_to_bool
        )


class SearchCacheConfig(BaseConfig):
    """Cache of fingerprint search results in redis, in front of the search.

    Only the search result is cached (fingerprint id, track id and gid,
    score), never metadata. Off by default.
    """

    def __init__(self) -> None:
        self.enabled = False
        # Seconds to keep a search that found something.
        self.ttl = 3600
        # Seconds to keep a search that found nothing. Shorter, because a new
        # submission can turn a miss into a match.
        self.negative_ttl = 600
        # Share of lookup requests, 0-100, that use the cache, for ramping up
        # without a deployment.
        self.sample_percent = 100.0

    def read_section(self, parser: RawConfigParser, section: str) -> None:
        if parser.has_option(section, "enabled"):
            self.enabled = parser.getboolean(section, "enabled")
        if parser.has_option(section, "ttl"):
            self.ttl = parser.getint(section, "ttl")
        if parser.has_option(section, "negative_ttl"):
            self.negative_ttl = parser.getint(section, "negative_ttl")
        if parser.has_option(section, "sample_percent"):
            self.sample_percent = parser.getfloat(section, "sample_percent")

    def read_env(self, prefix: str) -> None:
        read_env_item(
            self, "enabled", prefix + "SEARCH_CACHE_ENABLED", convert=str_to_bool
        )
        read_env_item(self, "ttl", prefix + "SEARCH_CACHE_TTL", convert=int)
        read_env_item(
            self, "negative_ttl", prefix + "SEARCH_CACHE_NEGATIVE_TTL", convert=int
        )
        read_env_item(
            self,
            "sample_percent",
            prefix + "SEARCH_CACHE_SAMPLE_PERCENT",
            convert=float,
        )


def parse_lookup_user_required_from(value: str) -> datetime.date:
    """An ISO date, or the default for anything else.

    A bad value is logged and replaced rather than raised, so a typo in the
    configuration neither stops the API from starting nor turns the
    requirement off.
    """
    value = value.strip()
    if value:
        try:
            return datetime.date.fromisoformat(value)
        except ValueError:
            logger.error(
                "Invalid lookup user_required_from %r, using %s",
                value,
                DEFAULT_LOOKUP_USER_REQUIRED_FROM,
            )
    return DEFAULT_LOOKUP_USER_REQUIRED_FROM


class LookupConfig(BaseConfig):
    """Lookup API policy."""

    def __init__(self) -> None:
        # From this date lookups must carry a user key, unless the application
        # is exempt (application.requires_user_key). Read at startup, so a
        # change takes a restart of the API, not a release.
        self.user_required_from = DEFAULT_LOOKUP_USER_REQUIRED_FROM

    def read_section(self, parser: RawConfigParser, section: str) -> None:
        if parser.has_option(section, "user_required_from"):
            self.user_required_from = parse_lookup_user_required_from(
                parser.get(section, "user_required_from")
            )

    def read_env(self, prefix: str) -> None:
        read_env_item(
            self,
            "user_required_from",
            prefix + "LOOKUP_USER_REQUIRED_FROM",
            convert=parse_lookup_user_required_from,
        )


class MailConfig(BaseConfig):
    """SMTP server for outgoing mail. Mail is not sent unless host is set."""

    SECURITY_MODES = ("starttls", "tls", "none")

    def __init__(self) -> None:
        self.host = ""
        self.port = 587
        # "starttls" upgrades a plain connection and refuses to go on if the
        # server does not offer it, "tls" connects over TLS from the start
        # (usually port 465), "none" is for a local test server only.
        self.security = "starttls"
        self.username: str | None = None
        self.password: str | None = None
        self.from_address = ""
        self.timeout = 10.0
        # Site-wide caps on the emails the website sends, 0 for none. They
        # bound what someone with many IP addresses can make us send.
        self.max_per_hour = 0
        self.max_per_day = 0

    def validate(self) -> None:
        if self.security not in self.SECURITY_MODES:
            raise ValueError(
                "mail security must be one of %s, not %r"
                % (", ".join(self.SECURITY_MODES), self.security)
            )
        if not 0 < self.port < 65536:
            raise ValueError("mail port must be between 1 and 65535")
        if not (self.timeout > 0 and math.isfinite(self.timeout)):
            raise ValueError("mail timeout must be positive")
        if self.max_per_hour < 0 or self.max_per_day < 0:
            raise ValueError("mail max_per_hour and max_per_day must not be negative")
        if self.security == "none" and self.username:
            logger.warning(
                "Mail security is none, SMTP credentials will be sent unencrypted"
            )

    def read_section(self, parser: RawConfigParser, section: str) -> None:
        read_config_str_option(parser, section, self, "host", "host")
        if parser.has_option(section, "port"):
            self.port = parser.getint(section, "port")
        read_config_str_option(parser, section, self, "security", "security")
        read_config_secret_str_option(parser, section, self, "username", "username")
        read_config_secret_str_option(parser, section, self, "password", "password")
        read_config_str_option(parser, section, self, "from_address", "from_address")
        if parser.has_option(section, "timeout"):
            self.timeout = parser.getfloat(section, "timeout")
        if parser.has_option(section, "max_per_hour"):
            self.max_per_hour = parser.getint(section, "max_per_hour")
        if parser.has_option(section, "max_per_day"):
            self.max_per_day = parser.getint(section, "max_per_day")

    def read_env(self, prefix: str) -> None:
        read_env_item(self, "host", prefix + "MAIL_HOST")
        read_env_item(self, "port", prefix + "MAIL_PORT", convert=int)
        read_env_item(self, "security", prefix + "MAIL_SECURITY")
        read_env_item(self, "username", prefix + "MAIL_USERNAME")
        read_env_item(self, "password", prefix + "MAIL_PASSWORD")
        read_env_item(self, "from_address", prefix + "MAIL_FROM_ADDRESS")
        read_env_item(self, "timeout", prefix + "MAIL_TIMEOUT", convert=float)
        read_env_item(self, "max_per_hour", prefix + "MAIL_MAX_PER_HOUR", convert=int)
        read_env_item(self, "max_per_day", prefix + "MAIL_MAX_PER_DAY", convert=int)


class Config(object):
    def __init__(self) -> None:
        self.databases = DatabasesConfig()
        self.logging = LoggingConfig()
        self.website = WebSiteConfig()
        self.index = IndexConfig()
        self.fpstore = FpstoreConfig()
        self.redis = RedisConfig()
        self.replication = ReplicationConfig()
        self.cluster = ClusterConfig()
        self.rate_limiter = RateLimiterConfig()
        self.gunicorn = GunicornConfig()
        self.statsd = StatsdConfig()
        self.sentry = SentryConfig()
        self.export = ExportConfig()
        self.mail = MailConfig()
        self.stats = StatsConfig()
        self.search_cache = SearchCacheConfig()
        self.lookup = LookupConfig()

    @classmethod
    def load(cls, path: str | None = None, tests: bool = False) -> "Config":
        config = cls()
        if path is None:
            path = os.environ.get("ACOUSTID_CONFIG")
        if path is not None:
            config.read(path)
        config.read_env(tests=tests)
        return config

    def read(self, path: str) -> None:
        logger.info("Loading configuration file %s", path)
        parser = RawConfigParser()
        parser.read(path)
        self.databases.read(parser, "database")
        self.logging.read(parser, "logging")
        self.website.read(parser, "website")
        self.index.read(parser, "index")
        self.fpstore.read(parser, "fpstore")
        self.redis.read(parser, "redis")
        self.replication.read(parser, "replication")
        self.cluster.read(parser, "cluster")
        self.rate_limiter.read(parser, "rate_limiter")
        self.gunicorn.read(parser, "gunicorn")
        self.statsd.read(parser, "statsd")
        self.sentry.read(parser, "sentry")
        self.export.read(parser, "export")
        self.mail.read(parser, "mail")
        self.stats.read(parser, "stats")
        self.search_cache.read(parser, "search_cache")
        self.lookup.read(parser, "lookup")

    def read_env(self, tests: bool = False) -> None:
        if tests:
            prefix = "ACOUSTID_TEST_"
        else:
            prefix = "ACOUSTID_"
        self.databases.read_env(prefix)
        self.logging.read_env(prefix)
        self.website.read_env(prefix)
        self.index.read_env(prefix)
        self.fpstore.read_env(prefix)
        self.redis.read_env(prefix)
        self.replication.read_env(prefix)
        self.cluster.read_env(prefix)
        self.rate_limiter.read_env(prefix)
        self.gunicorn.read_env(prefix)
        self.statsd.read_env(prefix)
        self.sentry.read_env(prefix)
        self.export.read_env(prefix)
        self.mail.read_env(prefix)
        self.stats.read_env(prefix)
        self.search_cache.read_env(prefix)
        self.lookup.read_env(prefix)
        # After the environment, so it can override a bad value in the file.
        self.mail.validate()
