# Copyright (C) 2011 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

import logging
import sys
from optparse import OptionParser
from typing import Any, Dict, Optional

import redis.backoff
import redis.retry
import sentry_sdk
from redis import Redis
from redis.sentinel import Sentinel as RedisSentinel
from sentry_sdk.scrubber import DEFAULT_DENYLIST, EventScrubber
from statsd import StatsClient

from acoustid._release import GIT_RELEASE
from acoustid.config import Config
from acoustid.db import DatabaseContext
from acoustid.fpstore import FpstoreClient
from acoustid.indexclient import IndexClientPool
from acoustid.logging import JsonLogFormatter

logger = logging.getLogger(__name__)


def make_event_scrubber() -> EventScrubber:
    """Email addresses are personal data the error reports do not need:
    scrub them from request forms and captured local variables."""
    return EventScrubber(
        denylist=DEFAULT_DENYLIST + ["email", "entered"], recursive=True
    )


class ScriptContext(object):
    def __init__(
        self,
        config: Config,
        db: DatabaseContext,
        redis: Redis,
        index: IndexClientPool,
        statsd: Optional[StatsClient],
        fpstore: Optional[FpstoreClient],
        search_cache_redis: Optional[Redis] = None,
    ) -> None:
        self.config = config
        self.db = db
        self.redis = redis
        self.index = index
        self.statsd = statsd
        self.fpstore = fpstore
        self.search_cache_redis = search_cache_redis

    def __enter__(self):
        # type: () -> ScriptContext
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        # type: (Any, Any, Any) -> None
        self.db.close()


class Script(object):
    def __init__(self, config_path, tests=False):
        # type: (str, bool) -> None
        self.config = Config()
        if config_path:
            self.config.read(config_path)
        self.config.read_env(tests=tests)

        self.db_engines = self.config.databases.create_engines()

        if self.config.statsd.enabled:
            self.statsd = StatsClient(
                host=self.config.statsd.host,
                port=self.config.statsd.port,
                prefix=self.config.statsd.prefix,
            )
        else:
            self.statsd = None

        self.index = IndexClientPool(
            host=self.config.index.host, port=self.config.index.port, recycle=60
        )

        self.redis = None
        self.redis_sentinel = None

        redis_retry = redis.retry.Retry(redis.backoff.ExponentialBackoff(), 2)

        if self.config.redis.sentinel:
            self.redis_sentinel = RedisSentinel(
                [(self.config.redis.host, self.config.redis.port)],
                password=self.config.redis.password,
                retry=redis_retry,
            )
        else:
            self.redis = Redis(
                host=self.config.redis.host,
                port=self.config.redis.port,
                password=self.config.redis.password,
                retry=redis_retry,
            )

        # Same redis, its own connections: a short socket timeout and no
        # retries, so a slow or failing redis costs a lookup little before it
        # searches without the cache. Made on first use.
        self._search_cache_redis: Optional[Redis] = None

        self.fpstore = (
            FpstoreClient(self.config.fpstore)
            if self.config.fpstore.is_enabled()
            else None
        )

        self._console_logging_configured = False
        if not tests:
            self.setup_logging()

    def get_redis(self) -> Redis:
        if self.config.redis.sentinel:
            assert self.redis_sentinel is not None
            return self.redis_sentinel.master_for(self.config.redis.cluster)
        else:
            assert self.redis is not None
            return self.redis

    def get_search_cache_redis(self) -> Optional[Redis]:
        cfg = self.config.search_cache
        if not cfg.enabled:
            return None
        if self._search_cache_redis is None:
            options: Dict[str, Any] = dict(
                socket_timeout=cfg.timeout,
                socket_connect_timeout=cfg.timeout,
                retry=None,
            )
            if self.config.redis.sentinel:
                # Its own sentinel manager too: Sentinel copies the socket_*
                # options to its discovery connections, so finding the master
                # is held to the same timeout as the cache commands.
                sentinel = RedisSentinel(
                    [(self.config.redis.host, self.config.redis.port)],
                    password=self.config.redis.password,
                    **options,
                )
                self._search_cache_redis = sentinel.master_for(
                    self.config.redis.cluster
                )
            else:
                self._search_cache_redis = Redis(
                    host=self.config.redis.host,
                    port=self.config.redis.port,
                    password=self.config.redis.password,
                    **options,
                )
        return self._search_cache_redis

    def setup_logging(self) -> None:
        for logger_name, level in sorted(self.config.logging.levels.items()):
            logging.getLogger(logger_name).setLevel(level)
        self.setup_console_logging()

    def setup_console_logging(self, quiet: bool = False, verbose: bool = False) -> None:
        if self._console_logging_configured:
            return
        handler = logging.StreamHandler()
        handler.setFormatter(JsonLogFormatter())
        if verbose:
            handler.setLevel(logging.DEBUG)
        if quiet:
            handler.setLevel(logging.ERROR)
        logging.getLogger().addHandler(handler)
        self._console_logging_configured = True

    def setup_sentry(self, *, component: str) -> None:
        sentry_sdk.init(
            dsn=self.config.sentry.dsn,
            release=GIT_RELEASE,
            send_default_pii=True,
            # Bugsink, which replaced Sentry on 2026-10-04, has no support for
            # the sessions envelope item: it answers 200 and drops it. That was
            # 12,416 envelopes in fourteen hours, all discarded, and because
            # they were the only traffic in its request log they made it
            # genuinely hard to tell whether a real error had ever arrived.
            #
            # Only release-health data is lost, which nothing reads. Errors are
            # unaffected -- they travel as event envelopes, and this init sets
            # neither sample_rate nor before_send, so they keep the default
            # sample rate of 1.0. Flip this back if the backend ever supports
            # sessions again.
            auto_session_tracking=False,
            event_scrubber=make_event_scrubber(),
        )
        sentry_sdk.set_tag("component", component)

    def context(self, use_two_phase_commit=None):
        # type: (Optional[bool]) -> ScriptContext
        db = DatabaseContext(self, use_two_phase_commit=use_two_phase_commit)
        redis = self.get_redis()
        return ScriptContext(
            config=self.config,
            db=db,
            redis=redis,
            index=self.index,
            statsd=self.statsd,
            fpstore=self.fpstore,
            search_cache_redis=self.get_search_cache_redis(),
        )


def run_script(func, option_cb=None, master_only=False):
    parser = OptionParser()
    parser.add_option(
        "-c", "--config", dest="config", help="configuration file", metavar="FILE"
    )
    parser.add_option(
        "-q",
        "--quiet",
        dest="quiet",
        action="store_true",
        default=False,
        help="don't print info messages to stdout",
    )
    if option_cb is not None:
        option_cb(parser)
    (options, args) = parser.parse_args()
    if not options.config:
        parser.error("no configuration file")
    script = Script(options.config)
    script.setup_console_logging(options.quiet)
    if master_only and script.config.cluster.role != "master":
        logger.debug("Not running script %s on a slave server", sys.argv[0])
    else:
        logger.debug("Running script %s", sys.argv[0])
        try:
            func(script, options, args)
        except Exception:
            logger.exception("Script finished %s with an exception", sys.argv[0])
            raise
        else:
            logger.debug("Script finished %s successfuly", sys.argv[0])

    for engine in script.db_engines.values():
        engine.dispose()

    script.index.dispose()

    if script.fpstore:
        script.fpstore.close()
