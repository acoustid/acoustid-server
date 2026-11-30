# Copyright (C) 2026 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

"""Tunables kept in the database, in the single row of search_config.

A NULL column means the code's default. Each process re-reads the row every
REFRESH_INTERVAL seconds, so a change takes effect without a deploy.
"""

import logging
import threading
import time
from typing import Callable, NamedTuple

from sqlalchemy import sql
from sqlalchemy.engine import Connection

from acoustid import tables as schema

logger = logging.getLogger(__name__)

REFRESH_INTERVAL = 15.0


class SearchConfig(NamedTuple):
    global_rate_limit: float | None = None
    default_app_rate_limit: float | None = None
    default_ip_rate_limit: float | None = None


def load_search_config(conn: Connection) -> SearchConfig:
    table = schema.search_config
    query = sql.select(
        table.c.global_rate_limit,
        table.c.default_app_rate_limit,
        table.c.default_ip_rate_limit,
    ).where(table.c.id == 1)
    row = conn.execute(query).one_or_none()
    if row is None:
        return SearchConfig()
    return SearchConfig(
        global_rate_limit=row.global_rate_limit,
        default_app_rate_limit=row.default_app_rate_limit,
        default_ip_rate_limit=row.default_ip_rate_limit,
    )


class SearchConfigCache:
    """The row as last read, re-read when it is older than the interval.

    A failed read keeps the last good value, the code defaults until there
    is one, and is retried after another interval rather than on the next
    request: a request must never fail over this.
    """

    def __init__(self, interval: float = REFRESH_INTERVAL) -> None:
        self.interval = interval
        self.value = SearchConfig()
        self.expires = 0.0
        self.lock = threading.Lock()

    def get(self, connect: Callable[[], Connection]) -> SearchConfig:
        if time.monotonic() < self.expires:
            return self.value
        # One thread refreshes; the others carry on with the current value.
        if not self.lock.acquire(blocking=False):
            return self.value
        try:
            if time.monotonic() < self.expires:
                return self.value
            try:
                with connect() as conn:
                    self.value = load_search_config(conn)
            except Exception:
                logger.exception("Can't read search_config, keeping %r", self.value)
            self.expires = time.monotonic() + self.interval
            return self.value
        finally:
            self.lock.release()

    def clear(self) -> None:
        self.value = SearchConfig()
        self.expires = 0.0
