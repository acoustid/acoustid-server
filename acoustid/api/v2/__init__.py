# Copyright (C) 2011 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

import contextvars
import datetime
import hmac
import json
import logging
import operator
import random
import re
import time
import uuid
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Dict,
    Iterable,
    List,
    Optional,
    Set,
    Tuple,
    Type,
    Union,
)

import attr
import cachetools
from redis import Redis
from redis.exceptions import RedisError
from werkzeug.datastructures import CombinedMultiDict, MultiDict
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge
from werkzeug.wrappers import Request, Response

from acoustid import const
from acoustid.api import errors, serialize_response
from acoustid.const import MAX_REQUESTS_PER_SECOND
from acoustid.data.account import (
    USER_KEY_APPROVED,
    UserKey,
    cache_user_key,
    lookup_user_api_key,
    mark_user_key_used,
    read_cached_user_key,
    user_key_works_with,
)
from acoustid.data.application import (
    ApplicationPolicy,
    lookup_application_id_by_apikey,
    lookup_application_policy,
)
from acoustid.data.fingerprint import (
    FingerprintMatch,
    FingerprintSearcher,
    decode_fingerprint,
)
from acoustid.data.meta import fix_meta, lookup_meta
from acoustid.data.musicbrainz import lookup_metadata
from acoustid.data.search_cache import SearchCache, search_cache_key
from acoustid.data.search_config import SearchConfig, SearchConfigCache
from acoustid.data.stats import (
    count_unique_lookup_fingerprint,
    flush_stats_counters,
    lookup_caller_id,
    update_lookup_counter,
    update_track_caller_lookup_counter,
    update_ua_lookup_counter,
)
from acoustid.data.submission import insert_submission, lookup_submission_status
from acoustid.data.track import lookup_mbids, lookup_meta_ids, resolve_track_gid
from acoustid.db import DatabaseContext
from acoustid.handler import Handler
from acoustid.ratelimiter import RateLimiter
from acoustid.tasks import enqueue_task
from acoustid.tracing import initialize_trace_id
from acoustid.utils import (
    check_demo_client_api_key,
    is_foreignid,
    is_uuid,
    normalize_format_name,
)

if TYPE_CHECKING:
    from acoustid.config import Config

logger = logging.getLogger(__name__)


DEFAULT_FORMAT = "json"
FORMATS = set(["xml", "json", "jsonp"])

DEMO_APPLICATION_ID = 2

MAX_META_IDS_PER_TRACK = 10

MAX_FINGERPRINT_QUERIES_PER_REQUEST = 20  # temporary, decreate to 10 or less later
MAX_TRACK_QUERIES_PER_REQUEST = 100

MAX_RESULTS_PER_FINGERPRINT_QUERY = 10


def iter_args_suffixes(args: dict, *prefixes: str) -> Iterable[str]:
    results: set[int] = set()
    for name in args:
        for prefix in prefixes:
            if name == prefix:
                results.add(-1)
            elif name.startswith(prefix + "."):
                prefix, suffix = name.split(".", 1)
                if suffix.isdigit():
                    results.add(int(suffix))
    return [f".{i}" if i != -1 else "" for i in sorted(results)]


# One cache per kind of key. The same string can legitimately be both an
# application key and an account key, so a shared cache would let either lookup
# return the other's id. Separate caches also stop the busier application
# lookups from evicting account entries.
app_api_key_cache = cachetools.TTLCache(
    maxsize=1000, ttl=60.0
)  # type: cachetools.Cache
# In front of the redis cache, which every process shares; a miss here costs
# a redis round trip, not a database query. Approved keys only.
user_api_key_cache: cachetools.Cache = cachetools.TTLCache(maxsize=10000, ttl=60.0)
# Briefly, so a burst of requests with a bad key does not each reach redis,
# while a key issued moments ago becomes visible soon after it reaches the
# replica.
unknown_user_api_key_cache: cachetools.Cache = cachetools.TTLCache(
    maxsize=1000, ttl=5.0
)
# Keyed on application id, of which there are few.
application_policy_cache = cachetools.TTLCache(
    maxsize=10000, ttl=60.0
)  # type: cachetools.Cache


def application_policy_cache_key(config, db, application_id):
    # The id alone. `config` and `db` are the same for every call in a
    # process, and `db` is not hashable. Anything that could change the
    # answer for one id must be added here, or the cache hides it.
    return application_id


@cachetools.cached(application_policy_cache, key=application_policy_cache_key)
def application_policy(config, db, application_id):
    # type: (Config, DatabaseContext, int | None) -> ApplicationPolicy
    """What the API enforces for this application: the user-key requirement
    and its rate limits.

    Separate from check_app_api_key, which is keyed on the API key; this is
    keyed on the id, and costs about one query per application per minute.
    """
    if application_id is None:
        return ApplicationPolicy()
    return lookup_application_policy(db.get_app_db(read_only=True), application_id)


# Shared by every handler in the process.
search_config_cache = SearchConfigCache()


def get_search_config(db: DatabaseContext) -> SearchConfig:
    """The search_config row, from a connection of its own: a failed read
    must not leave the request's own transaction aborted."""
    engine = db.engines.get("app:ro") or db.engines["app"]
    return search_config_cache.get(engine.connect)


# No real key contains these. Postgres refuses NUL in a string literal, so
# such a key would otherwise fail the request with a 500 instead of an
# invalid-key error.
_KEY_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


def is_plausible_api_key(apikey: str) -> bool:
    return not _KEY_CONTROL_CHARS.search(apikey)


def check_app_api_key_cache_key(config, db, application_apikey):
    # The API key alone: `db` is the same database every time and is not
    # hashable. It also means every caller shares one entry whatever it passes
    # as `db`, so a caller passing the wrong thing fails only on a miss.
    return application_apikey


@cachetools.cached(app_api_key_cache, key=check_app_api_key_cache_key)
def check_app_api_key(
    config: "Config", db: DatabaseContext, application_apikey: str
) -> int | None:
    if not is_plausible_api_key(application_apikey):
        return None
    app_db = db.get_app_db(read_only=True)
    application_id = lookup_application_id_by_apikey(
        app_db, application_apikey, only_active=True
    )
    if not application_id:
        if check_demo_client_api_key(config.website.secret, application_apikey):
            application_id = DEMO_APPLICATION_ID
    return application_id


def check_user_api_key(
    config: "Config",
    db: DatabaseContext,
    user_apikey: str,
    redis: Redis | None = None,
) -> UserKey | None:
    if not is_plausible_api_key(user_apikey):
        return None
    try:
        return user_api_key_cache[user_apikey]
    except KeyError:
        pass
    if user_apikey in unknown_user_api_key_cache:
        return None
    key = None
    found = False
    if redis is not None:
        try:
            found, key = read_cached_user_key(redis, user_apikey)
        except RedisError:
            logger.warning("Failed to read user key from redis", exc_info=True)
    if not found:
        key = lookup_user_api_key(db.get_app_db(read_only=True), user_apikey)
        if redis is not None:
            try:
                cache_user_key(redis, user_apikey, key)
            except RedisError:
                logger.warning("Failed to cache user key in redis", exc_info=True)
    # In this process, only approved keys (and unknown ones briefly): a
    # pending key can be approved at any moment.
    if key is None:
        unknown_user_api_key_cache[user_apikey] = True
    elif key.state == USER_KEY_APPROVED:
        user_api_key_cache[user_apikey] = key
    return key


# Credentials may arrive as request headers instead of query parameters. A
# credential in a URL ends up in access logs, proxy logs, browser history and
# the request line that error reports capture; a header does not.
#
# Headers rather than Authorization for these two, deliberately. There are two
# independent credentials, which Authorization can only carry by inventing a
# parameter grammar, and many CDNs refuse to cache a response at all when the
# request carries Authorization -- which would take edge caching off the table
# for the whole API. Namespaced rather than X- prefixed: RFC 6648 deprecated
# the prefix, and an unnamespaced name is one some proxy or framework may
# invent too.
CREDENTIAL_HEADERS = {
    "client": "Acoustid-App-Key",
    "user": "Acoustid-User-Key",
}


def credential_values(req):
    # type: (Request) -> MultiDict | CombinedMultiDict
    """req.values, with any credentials sent as headers taking precedence.

    Returned as a view over the original rather than a copy, because
    req.values holds the submitted fingerprints on a POST and those are large.

    The query parameters still work. A client sending both gets the header,
    on the grounds that it is the one it had to go out of its way to set.
    """
    sent = {
        param: req.headers[header]
        for param, header in CREDENTIAL_HEADERS.items()
        if req.headers.get(header)
    }
    if not sent:
        return req.values
    return CombinedMultiDict([MultiDict(sent), req.values])


def cluster_secret_from_request(req):
    # type: (Request) -> str | None
    """The cluster secret, which arrives as `Authorization: Bearer <secret>`.

    Not a query parameter: a URL carrying a secret ends up in access logs,
    proxy logs and error reports, none of which are places for it. Setting it
    as Authorization also means the redaction that logging and error-reporting
    tools already apply to that header applies here.
    """
    auth = req.authorization
    if auth is None or auth.type != "bearer":
        return None
    return auth.token


class APIHandlerParams(object):
    def __init__(self, config):
        # type: (Config) -> None
        self.config = config

        self.format = DEFAULT_FORMAT
        # Always present, so a handler can ask who the caller is without
        # knowing whether the endpoint requires a user key. None means the
        # request carried none, which lookups still allow until
        # const.LOOKUP_USER_REQUIRED_FROM.
        self.account_id = None  # type: int | None
        # The linked key the request used, if it used one.
        self.user_key_id: int | None = None
        # Set by the handler. Without it user keys are cached in this process
        # only.
        self.redis: Redis | None = None
        # Set by _parse_client. True unless the application is exempt from
        # carrying a user key on lookups.
        self.application_requires_user_key = True
        # Set by _parse_client.
        self.application_submissions_disabled = False

    def _parse_client(self, values, db):
        application_apikey = values.get("client")
        if not application_apikey:
            raise errors.MissingParameterError("client")
        self.application_id = check_app_api_key(self.config, db, application_apikey)
        if not self.application_id:
            logger.warning("Invalid API key %s", application_apikey)
            raise errors.InvalidAPIKeyError()
        policy = application_policy(self.config, db, self.application_id)
        self.application_requires_user_key = policy.requires_user_key
        self.application_submissions_disabled = policy.submissions_disabled
        self.application_version = values.get("clientversion")

    def _parse_user(
        self,
        values: MultiDict,
        db: DatabaseContext,
        required: bool = True,
        missing_error: Callable[[], errors.WebServiceError] | None = None,
    ) -> None:
        """Validate the `user` parameter and resolve it to an account.

        `required` is what differs between callers: submissions have always
        needed a user key, while lookups are in the window before
        const.LOOKUP_USER_REQUIRED_FROM and may still omit it. A key that is
        present is validated either way -- a caller sending one that does not
        work has a bug now, whatever the date.
        """
        account_apikey = values.get("user")
        if not account_apikey:
            if required:
                if missing_error is not None:
                    raise missing_error()
                raise errors.MissingParameterError("user")
            return
        key = check_user_api_key(self.config, db, account_apikey, self.redis)
        if key is None or key.state != USER_KEY_APPROVED:
            raise errors.InvalidUserAPIKeyError()
        # Checked here rather than inside the cached function, which is keyed
        # on the user key alone.
        if not user_key_works_with(key, self.application_id):
            raise errors.InvalidUserAPIKeyError()
        self.account_id = key.account_id
        self.user_key_id = key.key_id

    def _parse_format(self, values):
        self.format = values.get("format", DEFAULT_FORMAT)
        if self.format not in FORMATS:
            self.format = DEFAULT_FORMAT  # used for the error response
            raise errors.UnknownFormatError(self.format)
        if self.format == "jsonp":
            callback = values.get("jsoncallback", "jsonAcoustidApi")
            if not re.match(
                r"^[$A-Za-z_][0-9A-Za-z_]*(\.[$A-Za-z_][0-9A-Za-z_]*)*$", callback
            ):
                callback = "jsonAcoustidApi"
            self.format = "%s:%s" % (self.format, callback)

    def parse(self, values, db):
        self._parse_format(values)


DEFAULT_APPLICATION_RATE_LIMIT = 10


class APIHandler(Handler):
    params_class = None  # type: Type[APIHandlerParams]

    def _error(self, code, message, format=DEFAULT_FORMAT, status=400):
        # type: (int, str, str, int) -> Response
        response_data = {"status": "error", "error": {"code": code, "message": message}}
        return serialize_response(response_data, format, status=status)

    def _ok(self, data, format=DEFAULT_FORMAT):
        # type: (Dict[str, Any], str) -> Response
        response_data = {"status": "ok"}
        response_data.update(data)
        return serialize_response(response_data, format)

    def _count_rate_limited(self, bucket, application_id=None):
        # type: (str, Optional[int]) -> None
        if self.ctx.statsd is None:
            return
        # Never tag by IP: unbounded cardinality. app is always emitted, None
        # included, so this can be joined with api.requests_total.
        self.ctx.statsd.incr(
            f"api.rate_limit_exceeded_total,bucket={bucket},app={application_id}"
        )

    # Set on the handlers under /v2/internal. The check itself lives in
    # _handle_inside_context, so a new internal handler gets it by declaring
    # this rather than by remembering to write the comparison.
    requires_cluster_secret = False

    def _is_cluster_request(self, req: Request) -> bool:
        """Whether the caller authenticated itself with the cluster secret.

        Such a caller is our own infrastructure, not a client. What prompted
        this was the per-IP bucket: acoustid.biz syncs every API key from a
        single address, so at the 4/s default about half of every hourly run
        was refused, invisibly, until the client started checking responses.

        The caller skips ALL THREE buckets, not just the per-IP one, and that
        is deliberate rather than an oversight:

        - The `app` bucket is keyed by params.application_id, which on a public
          handler is the CALLER's application and on an internal one is the
          application being administered. Charging an admin request to the
          target's own bucket means a request to disable a busy application is
          refused because that application is busy -- backwards.
        - The `global` bucket is what protects the service from public load. A
          control-plane operation that fails because customers are busy is the
          failure mode you least want, and RateLimiter.limit() increments
          before it checks, so merely evaluating it would spend a paying
          application's budget on our own bookkeeping.

        Anyone holding this secret can already call every /v2/internal handler,
        so nothing is granted here that was not granted already.
        """
        secret = self.ctx.config.cluster.secret
        given = cluster_secret_from_request(req)
        if not secret or not given:
            return False
        # Compared as bytes: compare_digest rejects a str containing anything
        # outside ASCII, and the secret arrives from a request header where a
        # caller can put whatever it likes.
        return hmac.compare_digest(
            given.encode("utf-8", "replace"), secret.encode("utf-8", "replace")
        )

    def _rate_limit(self, user_ip: str, application_id: int | None) -> None:
        tunables = get_search_config(self.ctx.db)
        policy = application_policy(self.ctx.config, self.ctx.db, application_id)

        if application_id is not None:
            application_rate_limit = (
                policy.rate_limit
                or tunables.default_app_rate_limit
                or DEFAULT_APPLICATION_RATE_LIMIT
            )
            if self.rate_limiter.limit(
                "app", str(application_id), application_rate_limit
            ):
                self._count_rate_limited("app", application_id)
                raise errors.TooManyRequests(application_rate_limit)

        global_rate_limit = (
            tunables.global_rate_limit or self.ctx.config.rate_limiter.global_rate_limit
        )
        if self.rate_limiter.limit("global", "", global_rate_limit):
            self._count_rate_limited("global", application_id)
            raise errors.TooManyRequests(global_rate_limit)

        # A budget of its own does not exempt an application from this: a key
        # shared by many installs would let one of them spend it all from a
        # single address. Only applications that relay their users' traffic
        # through their own servers are exempt.
        if not policy.ip_rate_limit_exempt:
            ip_rate_limit = tunables.default_ip_rate_limit or MAX_REQUESTS_PER_SECOND
            if self.rate_limiter.limit("ip", user_ip, ip_rate_limit):
                self._count_rate_limited("ip", application_id)
                raise errors.TooManyRequests(ip_rate_limit)

    def handle(self, req: Request) -> Response:
        ctx = contextvars.copy_context()
        return ctx.run(self._handle_inside_context, req)

    def _handle_inside_context(self, req: Request) -> Response:
        initialize_trace_id()
        params = self.params_class(self.ctx.config)
        params.redis = self.ctx.redis
        # Not access_route[0]: that is the leftmost X-Forwarded-For entry,
        # which the client chooses. apply_proxy_fix has already put the
        # address the trusted proxies saw into REMOTE_ADDR.
        self.user_ip = req.remote_addr or "0.0.0.0"
        self.is_secure = req.is_secure
        self.user_agent = req.user_agent
        self.rate_limiter = RateLimiter(self.ctx.redis, "rl")
        request_type = self.__class__.__name__
        try:
            t0 = time.time()
            try:
                try:
                    # Before parse, deliberately. Parsing an internal
                    # request touches the database -- the application-status
                    # handler looks up the application and raises if it is
                    # unknown -- so checking afterwards let an unauthenticated
                    # caller tell an existing application from a missing one by
                    # which error came back.
                    if self.requires_cluster_secret and not self._is_cluster_request(
                        req
                    ):
                        logger.warning("Invalid cluster secret")
                        raise errors.NotAllowedError()
                    params.parse(credential_values(req), self.ctx.db)
                    self.ctx.db.session.close()
                    application_id = getattr(params, "application_id", None)
                    if self.ctx.statsd is not None:
                        # The format without a jsonp callback name, so one
                        # of json, jsonp and xml.
                        format_name = params.format.partition(":")[0]
                        self.ctx.statsd.incr(
                            "api.requests_total,app={},request={},format={}".format(
                                application_id, request_type, format_name
                            )
                        )
                    if not self._is_cluster_request(req):
                        self._rate_limit(self.user_ip, application_id)
                    return self._ok(self._handle_internal(params), params.format)
                except errors.WebServiceError:
                    raise
                except RequestEntityTooLarge:
                    raise errors.RequestTooLargeError()
                except HTTPException:
                    raise
                except Exception as exc:
                    if self.ctx.statsd is not None:
                        exc_str = str(exc)
                        cause = "unknown"
                        if "redis" in exc_str:
                            cause = "redis"
                        elif "sqlalchemy" in exc_str or "psycopg2" in exc_str:
                            cause = "postgres"
                        self.ctx.statsd.incr(
                            f"api.unhandled_errors_total,request={request_type},cause={cause}"
                        )
                    logger.exception("Error while handling API request")
                    raise errors.InternalError()
            finally:
                t1 = time.time()
                if self.ctx.statsd is not None:
                    self.ctx.statsd.timing(
                        "api.request_duration_seconds,request={}".format(request_type),
                        1000 * (t1 - t0),
                    )
        except errors.WebServiceError as e:
            if self.ctx.statsd is not None:
                self.ctx.statsd.incr(
                    "api.handled_errors_total,code={},request={}".format(
                        e.code_name, request_type
                    )
                )
            return self._error(
                e.code, e.message, getattr(params, "format", "unknown"), status=e.status
            )

    def _handle_internal(self, params):
        # type: (APIHandlerParams) -> Dict[str, Any]
        raise NotImplementedError(self._handle_internal)


@attr.s
class TrackLookupQuery(object):
    index = attr.ib()  # type: Optional[int]
    track_gid = attr.ib()  # type: str


@attr.s
class FingerprintLookupQuery(object):
    index = attr.ib()  # type: Optional[int]
    duration = attr.ib()  # type: int
    fingerprint = attr.ib()  # type: List[int]


class LookupHandlerParams(APIHandlerParams):
    duration_name = "duration"

    def _parse_query(self, values, suffix):
        # type: (MultiDict, str) -> Union[TrackLookupQuery, FingerprintLookupQuery]
        index = int(suffix[1:]) if suffix else None
        track_gid = values.get("trackid" + suffix)
        if track_gid:
            if not is_uuid(track_gid):
                raise errors.InvalidUUIDError("trackid" + suffix)
            return TrackLookupQuery(index=index, track_gid=track_gid)
        else:
            duration = values.get(self.duration_name + suffix, type=int, default=0)
            if not duration:
                raise errors.MissingParameterError(self.duration_name + suffix)
            fingerprint_string = values.get("fingerprint" + suffix)
            if not fingerprint_string:
                raise errors.MissingParameterError("fingerprint" + suffix)
            fingerprint = decode_fingerprint(fingerprint_string)
            if not fingerprint:
                logger.info("Got invalid fingerprint %r", fingerprint_string)
                raise errors.InvalidFingerprintError()
            return FingerprintLookupQuery(
                index=index, duration=duration, fingerprint=fingerprint
            )

    def parse(self, values, db):
        # type: (MultiDict, DatabaseContext) -> None
        super(LookupHandlerParams, self).parse(values, db)
        self._parse_client(values, db)
        # Required from const.LOOKUP_USER_REQUIRED_FROM onwards. Read from the
        # clock rather than from config so the cutover needs no deploy, and
        # compared as a date in the server's timezone -- an hour either side of
        # midnight does not matter for a change announced months ahead.
        # Required once the cutover has passed, unless this application is
        # exempt. An exempt key's lookups are accounted to the application, so
        # there is nobody for a user key to identify.
        self._parse_user(
            values,
            db,
            required=(
                self.application_requires_user_key
                and datetime.date.today() >= const.LOOKUP_USER_REQUIRED_FROM
            ),
            # Submissions keep code 2 for a missing key, as they always had.
            missing_error=errors.UserKeyRequiredError,
        )
        self.meta = values.get("meta")
        if self.meta == "0" or not self.meta:
            self.meta = []
        elif self.meta == "1":
            self.meta = ["recordingids"]
        elif self.meta == "2":
            self.meta = ["m2"]
        else:
            self.meta = self.meta.split()
        self.max_duration_diff = values.get("maxdurationdiff", type=int)
        if self.max_duration_diff is None:
            self.max_duration_diff = const.FINGERPRINT_MAX_LENGTH_DIFF
        elif (
            self.max_duration_diff > const.FINGERPRINT_MAX_ALLOWED_LENGTH_DIFF
            or self.max_duration_diff < 1
        ):
            raise errors.InvalidMaxDurationDiffError("maxdurationdiff")
        self.batch = values.get("batch", type=int)
        self.fingerprints = (
            []
        )  # type: List[Union[TrackLookupQuery, FingerprintLookupQuery]]
        suffixes = list(iter_args_suffixes(values, "fingerprint", "trackid"))
        if not suffixes:
            raise errors.MissingParameterError("fingerprint")
        for i, suffix in enumerate(suffixes):
            try:
                self.fingerprints.append(self._parse_query(values, suffix))
            except errors.WebServiceError:
                if not self.fingerprints and i + 1 == len(suffixes):
                    raise


class LookupHandler(APIHandler):
    params_class = LookupHandlerParams
    recordings_name = "recordings"

    def _count_lookup(
        self, params: "LookupHandlerParams", hit: bool, counters: Redis | None
    ) -> None:
        update_lookup_counter(
            counters,
            params.application_id,
            hit,
            params.account_id,
            params.user_key_id,
        )

    def _count_track_lookup(
        self, params: "LookupHandlerParams", track_id: int, counters: Redis | None
    ) -> None:
        # One date for both, so a lookup at midnight at the end of a month
        # does not store one month's caller id under the next month's date.
        today = datetime.datetime.now(datetime.timezone.utc).date()
        caller_id = lookup_caller_id(
            params.account_id, str(self.user_agent), self.user_ip, today
        )
        update_track_caller_lookup_counter(counters, today, track_id, caller_id)

    def check_for_missing_recordings(
        self, expected_mbids: Iterable[str], meta: List[Dict[str, Any]]
    ) -> None:
        missing_mbids = set(expected_mbids) - set(m["recording_id"] for m in meta)
        if missing_mbids:
            for mbid in missing_mbids:
                logger.debug("Missing metadata for MBID %s", mbid)
                enqueue_task(self.ctx, "merge_missing_mbid", {"mbid": str(mbid)})

    def _inject_recording_ids_internal(self, add=True, add_sources=False):
        # type: (bool, bool) -> Tuple[Dict[str, List[Dict[str, Any]]], Dict[int, List[str]]]
        el_recording = {}  # type: Dict[str, List[Dict[str, Any]]]
        res_map = {}  # type: Dict[int, List[str]]
        track_mbid_map = lookup_mbids(
            self.ctx.db.get_fingerprint_db(read_only=True), self.el_result.keys()
        )
        for track_id, mbids in track_mbid_map.items():
            res_map[track_id] = []
            for mbid, sources in mbids:
                res_map[track_id].append(mbid)
                if add:
                    for result_el in self.el_result[track_id]:
                        recording = {"id": str(mbid)}  # type: Dict[str, Any]
                        if add_sources:
                            recording["sources"] = sources
                        result_el.setdefault(self.recordings_name, []).append(recording)
                        el_recording.setdefault(mbid, []).append(recording)
                else:
                    el_recording.setdefault(mbid, []).extend(self.el_result[track_id])
        return el_recording, res_map

    def _inject_user_meta_ids_internal(self, add=True):
        # type: (bool) -> Tuple[Dict[int, List[Dict[str, Any]]], Dict[int, List[int]]]
        el_recording = {}  # type: Dict[int, List[Dict[str, Any]]]
        track_meta_map = lookup_meta_ids(
            self.ctx.db.get_fingerprint_db(read_only=True),
            self.el_result.keys(),
            max_ids_per_track=MAX_META_IDS_PER_TRACK,
        )
        for track_id, meta_ids in track_meta_map.items():
            for meta_id in meta_ids:
                if add:
                    for result_el in self.el_result[track_id]:
                        recording = {}  # type: Dict[str, Any]
                        result_el.setdefault(self.recordings_name, []).append(recording)
                        el_recording.setdefault(meta_id, []).append(recording)
                else:
                    el_recording.setdefault(meta_id, []).extend(
                        self.el_result[track_id]
                    )
        return el_recording, track_meta_map

    def extract_recording(self, m, only_id=False):
        # type: (Dict[str, Any], bool) -> Dict[str, Any]
        recording_id = m["recording_id"]
        if isinstance(recording_id, uuid.UUID):
            recording_id = str(recording_id)
        recording: dict[str, Any] = {"id": recording_id}
        if only_id:
            return recording
        recording["title"] = m["recording_title"] or ""
        if m["recording_duration"]:
            recording["duration"] = float(m["recording_duration"])
        if m["recording_artists"]:
            recording["artists"] = m["recording_artists"]
        # Only present when asked for, and omitted when the recording has none,
        # which is common: ISRC coverage in MusicBrainz is patchy.
        if m.get("recording_isrcs"):
            recording["isrcs"] = m["recording_isrcs"]

        return recording

    def extract_release(self, m, only_id=False):
        # type: (Dict[str, Any], bool) -> Dict[str, Any]
        release: dict[str, Any] = {"id": str(m["release_id"])}
        if only_id:
            return release
        release["title"] = m["release_title"] or ""
        if m["release_medium_count"]:
            release["medium_count"] = m["release_medium_count"]
        if m["release_track_count"]:
            release["track_count"] = m["release_track_count"]
        if m["release_artists"]:
            release["artists"] = m["release_artists"]
        if m["release_events"]:
            release["releaseevents"] = []
            for rem in m["release_events"]:
                release_event = {}
                if rem["release_country"]:
                    release_event["country"] = rem["release_country"]
                date = {}
                if rem["release_date_year"]:
                    date["year"] = rem["release_date_year"]
                if rem["release_date_month"]:
                    date["month"] = rem["release_date_month"]
                if rem["release_date_day"]:
                    date["day"] = rem["release_date_day"]
                if date:
                    release_event["date"] = date
                release["releaseevents"].append(release_event)
            release.update(release["releaseevents"][0])
        return release

    def extract_release_group(self, m, only_id=False):
        # type: (Dict[str, Any], bool) -> Dict[str, Any]
        release_group: dict[str, Any] = {"id": str(m["release_group_id"])}
        if only_id:
            return release_group
        release_group["title"] = m["release_group_title"] or ""
        if m["release_group_primary_type"]:
            release_group["type"] = m["release_group_primary_type"]
        if m["release_group_secondary_types"]:
            release_group["secondarytypes"] = m["release_group_secondary_types"]
        if m["release_group_artists"]:
            release_group["artists"] = m["release_group_artists"]
        return release_group

    def _inject_release_groups_internal(self, meta, parent, metadata):
        # type: (List[str], Dict[str, Any], List[Dict[str, Any]]) -> None
        release_groups = self._group_release_groups(metadata, "releasegroupids" in meta)
        parent["releasegroups"] = []
        for release_group, release_group_metadata in release_groups:
            parent["releasegroups"].append(release_group)
            if "releases" in meta or "releaseids" in meta:
                self._inject_releases_internal(
                    meta, release_group, release_group_metadata
                )
                if "compress" in meta:
                    for release in release_group["releases"]:
                        if "artists" in release and release[
                            "artists"
                        ] == release_group.get("artists"):
                            del release["artists"]
                        if "title" in release and release["title"] == release_group.get(
                            "title"
                        ):
                            del release["title"]

    def _inject_releases_internal(self, meta, parent, metadata):
        # type: (List[str], Dict[str, Any], List[Dict[str, Any]]) -> None
        releases = self._group_releases(metadata, "releaseids" in meta)
        parent["releases"] = []
        for release, release_metadata in releases:
            parent["releases"].append(release)
            if "tracks" in meta:
                release["mediums"] = list(self._group_tracks(release_metadata))
                if "compress" in meta:
                    for medium in release["mediums"]:
                        for track in medium["tracks"]:
                            if "artists" in track and track["artists"] == release.get(
                                "artists"
                            ):
                                del track["artists"]

    def inject_recordings(self, meta):
        # type: (List[str]) -> None
        recording_els = self._inject_recording_ids_internal(True, "sources" in meta)[0]
        load_releases = False
        load_release_groups = False
        if "releaseids" in meta or "releases" in meta:
            load_releases = True
        if "releasegroupids" in meta or "releasegroups" in meta:
            load_releases = True
            load_release_groups = True
        metadata = lookup_metadata(
            self.ctx.db.get_musicbrainz_db(read_only=True),
            recording_els.keys(),
            load_releases=load_releases,
            load_release_groups=load_release_groups,
            load_isrcs="isrcs" in meta,
        )
        self.check_for_missing_recordings(recording_els.keys(), metadata)
        if "usermeta" in meta and not metadata:
            user_meta_els = self._inject_user_meta_ids_internal(True)[0]
            recording_els.update(user_meta_els)  # type: ignore
            user_meta = lookup_meta(
                self.ctx.db.get_fingerprint_db(read_only=True), user_meta_els.keys()
            )
            metadata.extend(user_meta)
        for recording, recording_metadata in self._group_recordings(
            metadata, "recordingids" in meta
        ):
            if "releasegroups" in meta or "releasegroupids" in meta:
                self._inject_release_groups_internal(
                    meta, recording, recording_metadata
                )
                if "compress" in meta:
                    for release_group in recording.get("releasegroups", []):
                        for release in release_group.get("releases", []):
                            for medium in release.get("mediums", []):
                                for track in medium["tracks"]:
                                    if "title" in track and track[
                                        "title"
                                    ] == recording.get("title"):
                                        del track["title"]
                    if "artists" in release_group and release_group[
                        "artists"
                    ] == recording.get("artists"):
                        del release_group["artists"]
            elif "releases" in meta or "releaseids" in meta:
                self._inject_releases_internal(meta, recording, recording_metadata)
                if "compress" in meta:
                    for release in recording.get("releases", []):
                        for medium in release.get("mediums", []):
                            for track in medium["tracks"]:
                                if "title" in track and track["title"] == recording.get(
                                    "title"
                                ):
                                    del track["title"]
                        if "artists" in release and release["artists"] == recording.get(
                            "artists"
                        ):
                            del release["artists"]
            for recording_el in recording_els[recording["id"]]:
                if "usermeta" in meta:
                    if isinstance(recording.get("id"), int):
                        del recording["id"]
                        if "title" in recording and not recording["title"]:
                            del recording["title"]
                        if "releasegroups" in recording:
                            releasegroups = []
                            for releasegroup in recording["releasegroups"]:
                                del releasegroup["id"]
                                if (
                                    "title" in releasegroup
                                    and not releasegroup["title"]
                                ):
                                    del releasegroup["title"]
                                if "releases" in releasegroup:
                                    releases = []
                                    for release in releasegroup["releases"]:
                                        del release["id"]
                                        if "title" in release and not release["title"]:
                                            del release["title"]
                                        if release:
                                            releases.append(release)
                                    if releases:
                                        releasegroup["releases"] = releases
                                    else:
                                        del releasegroup["releases"]
                                if releasegroup:
                                    releasegroups.append(releasegroup)
                            if releasegroups:
                                recording["releasegroups"] = releasegroups
                            else:
                                del recording["releasegroups"]
                        if "releases" in recording:
                            releases = []
                            for release in recording["releases"]:
                                del release["id"]
                                if "title" in release and not release["title"]:
                                    del release["title"]
                                if release:
                                    releases.append(release)
                            if releases:
                                recording["releases"] = releases
                            else:
                                del recording["releases"]
                recording_el.update(recording)

    def inject_releases(self, meta):
        # type: (List[str]) -> None
        recording_els, track_mbid_map = self._inject_recording_ids_internal(False)
        metadata = lookup_metadata(
            self.ctx.db.get_musicbrainz_db(read_only=True),
            recording_els.keys(),
            load_releases=True,
            load_release_groups=True,
        )
        self.check_for_missing_recordings(recording_els.keys(), metadata)
        for track_id, track_metadata in self._group_metadata(metadata, track_mbid_map):
            result = {}  # type: Dict[str, Any]
            self._inject_releases_internal(meta, result, track_metadata)
            for result_el in self.el_result[track_id]:
                result_el.update(result)

    def inject_release_groups(self, meta):
        # type: (List[str]) -> None
        recording_els, track_mbid_map = self._inject_recording_ids_internal(False)
        metadata = lookup_metadata(
            self.ctx.db.get_musicbrainz_db(read_only=True),
            recording_els.keys(),
            load_releases=True,
            load_release_groups=True,
        )
        self.check_for_missing_recordings(recording_els.keys(), metadata)
        for track_id, track_metadata in self._group_metadata(metadata, track_mbid_map):
            result = {}  # type: Dict[str, Any]
            self._inject_release_groups_internal(meta, result, track_metadata)
            for result_el in self.el_result[track_id]:
                result_el.update(result)

    def _group_metadata(self, metadata, track_mbid_map):
        # type: (List[Dict[str, Any]], Dict[int, List[str]]) -> Iterable[Tuple[int, List[Dict[str, Any]]]]
        results = {}  # type: Dict[int, List[Dict[str, Any]]]
        for track_id, mbids in track_mbid_map.items():
            mbids_set = set(mbids)
            results[track_id] = []
            for item in metadata:
                if item["recording_id"] in mbids_set:
                    results[track_id].append(item)
        return results.items()

    def _group_release_groups(self, metadata, only_ids=False):
        results: dict[int, tuple[dict[str, Any], list[dict[str, Any]]]] = {}
        for item in metadata:
            id = item["release_group_id"]
            if id not in results:
                results[id] = (self.extract_release_group(item, only_id=only_ids), [])
            results[id][1].append(item)
        return results.values()

    def _group_recordings(self, metadata, only_ids=False):
        results: dict[int, tuple[dict[str, Any], list[dict[str, Any]]]] = {}
        for item in metadata:
            id = item["recording_id"]
            if id not in results:
                results[id] = (self.extract_recording(item, only_id=only_ids), [])
            results[id][1].append(item)
        return results.values()

    def _group_releases(self, metadata, only_ids=False):
        results: dict[int, tuple[dict[str, Any], list[dict[str, Any]]]] = {}
        for item in metadata:
            id = item["release_id"]
            if id not in results:
                results[id] = (self.extract_release(item, only_id=only_ids), [])
            results[id][1].append(item)
        return results.values()

    def _group_tracks(self, metadata):
        results: dict[int, dict[str, Any]] = {}
        for item in metadata:
            medium_pos = item["medium_position"]
            medium = results.get(medium_pos)
            if medium is None:
                medium = {"position": medium_pos, "tracks": []}
                medium["track_count"] = item["medium_track_count"]
                if item["medium_format"]:
                    medium["format"] = item["medium_format"]
                if item["medium_title"]:
                    medium["title"] = item["medium_title"]
                results[medium_pos] = medium
            track = {
                "id": item["track_id"],
                "position": item["track_position"],
                "title": item["track_title"],
                "artists": item["track_artists"],
            }
            medium["tracks"].append(track)
        return results.values()

    def inject_m2(self, meta):
        el_recording = self._inject_recording_ids_internal(True)[0]
        metadata = lookup_metadata(
            self.ctx.db.get_musicbrainz_db(read_only=True),
            el_recording.keys(),
            load_releases=True,
        )
        self.check_for_missing_recordings(el_recording.keys(), metadata)
        last_recording_id = None
        for item in metadata:
            if last_recording_id != item["recording_id"]:
                recording = self.extract_recording(item, True)
                last_recording_id = item["recording_id"]
                for el in el_recording[last_recording_id]:
                    if item["recording_duration"]:
                        recording["duration"] = float(item["recording_duration"])
                    recording["tracks"] = []
                    el.update(recording)
        metadata = sorted(
            metadata,
            key=operator.itemgetter(
                "recording_id", "release_id", "medium_position", "track_position"
            ),
        )
        for item in metadata:
            for el in el_recording[item["recording_id"]]:
                medium = {
                    "track_count": item["medium_track_count"],
                    "position": item["medium_position"],
                    "release": {
                        "id": item["release_id"],
                        "title": item["release_title"],
                    },
                }
                if item["medium_format"]:
                    medium["format"] = item["medium_format"]
                el["tracks"].append(
                    {
                        "title": item["track_title"],
                        "duration": float(item["track_duration"]),
                        "artists": item["track_artists"],
                        "position": item["track_position"],
                        "medium": medium,
                    }
                )

    def inject_metadata(self, meta, result_map):
        self.el_result = result_map
        if "m2" in meta:
            self.inject_m2(meta)
        elif "recordings" in meta or "recordingids" in meta or "isrcs" in meta:
            # isrcs is a modifier on recordings, the way sources is, so the
            # normal form is meta=recordings+isrcs. It is listed here as well so
            # that meta=isrcs on its own returns recordings carrying their
            # ISRCs, rather than the empty result a bare modifier would
            # otherwise produce. Getting nothing back for a value the docs
            # advertise is a support mail waiting to happen.
            self.inject_recordings(meta)
        elif "releasegroups" in meta or "releasegroupids" in meta:
            self.inject_release_groups(meta)
        elif "releases" in meta or "releaseids" in meta:
            self.inject_releases(meta)

    def _inject_results(self, results, result_map, matches):
        seen = set()
        for fingerprint_id, track_id, track_gid, score in matches:
            if track_id in seen:
                continue
            seen.add(track_id)
            result = {"id": str(track_gid), "score": score}
            result_map.setdefault(track_id, []).append(result)
            results.append(result)
        return seen

    def _handle_internal(self, params):
        # type: (APIHandlerParams) -> Dict[str, Any]
        assert isinstance(params, LookupHandlerParams)

        # The stats counters are collected in a pipeline and sent together
        # at the end, one round trip per request instead of one per counter.
        # In finally, so the ones counted before a failed search still go.
        if self.ctx.redis is None:
            return self._lookup(params, None)
        counters = self.ctx.redis.pipeline(transaction=False)
        try:
            return self._lookup(params, counters)
        finally:
            flush_stats_counters(counters)

    def _search_cache(self, statsd: Any) -> SearchCache | None:
        cfg = self.ctx.config.search_cache
        redis = getattr(self.ctx, "search_cache_redis", None)
        if not cfg.enabled or redis is None:
            return None
        # Per request, so a ramp-up share applies to lookups, not fingerprints.
        if cfg.sample_percent < 100 and random.random() * 100 >= cfg.sample_percent:
            return None
        return SearchCache(redis, cfg.ttl, cfg.negative_ttl, statsd)

    def _lookup(
        self, params: "LookupHandlerParams", counters: Redis | None
    ) -> Dict[str, Any]:
        if self.ctx.statsd is not None:
            statsd = self.ctx.statsd.pipeline()
        else:
            statsd = None

        if self.ctx.config.stats.user_agents:
            update_ua_lookup_counter(
                counters,
                params.application_id,
                str(self.user_agent),
                self.user_ip,
            )

        assert params.max_duration_diff is not None

        if params.batch:
            fingerprints = params.fingerprints
        else:
            fingerprints = params.fingerprints[:1]

        num_fingerprint_queries = 0
        num_track_queries = 0

        for p in fingerprints:
            if isinstance(p, TrackLookupQuery):
                num_track_queries += 1
            elif isinstance(p, FingerprintLookupQuery):
                num_fingerprint_queries += 1

        if num_fingerprint_queries > MAX_FINGERPRINT_QUERIES_PER_REQUEST:
            raise errors.RequestTooLargeError()

        if num_track_queries > MAX_TRACK_QUERIES_PER_REQUEST:
            raise errors.RequestTooLargeError()

        search_cache = self._search_cache(statsd)

        all_matches = []
        for p in fingerprints:
            if isinstance(p, TrackLookupQuery):
                track_id = resolve_track_gid(
                    self.ctx.db.get_fingerprint_db(read_only=True), p.track_gid
                )
                if track_id:
                    matches = [
                        FingerprintMatch(
                            fingerprint_id=0,
                            track_id=track_id,
                            track_gid=p.track_gid,
                            score=1.0,
                        )
                    ]
                else:
                    matches = []
            elif isinstance(p, FingerprintLookupQuery):
                count_unique_lookup_fingerprint(counters, p.fingerprint, p.duration)
                cache_key = None
                cached = None
                if search_cache is not None:
                    cache_key = search_cache_key(
                        p.fingerprint, p.duration, params.max_duration_diff
                    )
                    cached = search_cache.get(cache_key)
                if cached is not None:
                    matches = cached
                else:
                    searcher = FingerprintSearcher(
                        db=self.ctx.db.get_fingerprint_db(read_only=True),
                        index_pool=self.ctx.index,
                        fpstore=self.ctx.fpstore,
                        timeout=self.ctx.config.website.search_timeout,
                        statsd=self.ctx.statsd,
                    )
                    searcher.max_length_diff = params.max_duration_diff
                    matches = searcher.search(
                        p.fingerprint,
                        p.duration,
                        max_results=MAX_RESULTS_PER_FINGERPRINT_QUERY,
                    )
                    self.ctx.db.session.close()
                    # A timed out search answers "no match" without being one.
                    if search_cache is not None and cache_key is not None:
                        if not searcher.degraded:
                            search_cache.put(cache_key, matches)
                # The top result only, and only from a fingerprint search: a
                # trackid query names its track rather than finding it. The
                # searcher returns matches above the score threshold, best
                # first, so any first match is one the response includes.
                if matches and self.ctx.config.stats.track_lookups:
                    self._count_track_lookup(params, matches[0].track_id, counters)
                if statsd is not None:
                    statsd.incr("api.lookup.searches.total")
                    statsd.incr("api.lookup.matches.total", len(matches))
                    # Alongside the two above rather than instead of them:
                    # matches.total counts matches, so matches.total over
                    # searches.total is matches per lookup and not the share
                    # of lookups that matched. A match rate needs one tagged
                    # counter, which carries its own denominator.
                    statsd.incr(
                        "api.lookup_results_total,matched={}".format(
                            "true" if matches else "false"
                        )
                    )
            all_matches.append(matches)

        self.ctx.db.session.close()

        response = {}  # type: Dict[str, Any]
        if params.batch:
            response["fingerprints"] = fps = []
            result_map = {}  # type: ignore
            for p, matches in zip(fingerprints, all_matches):
                results = []  # type: ignore
                fps.append({"index": p.index, "results": results})
                track_ids = self._inject_results(results, result_map, matches)
                self._count_lookup(params, bool(track_ids), counters)
                logger.debug(
                    "Lookup from %s: %s", params.application_id, list(track_ids)
                )
        else:
            response["results"] = results = []
            result_map = {}
            self._inject_results(results, result_map, all_matches[0])
            self._count_lookup(params, bool(result_map), counters)
            logger.debug("Lookup from %s: %s", params.application_id, result_map.keys())

        if self.ctx.config.website.search_return_metadata:
            if params.meta and result_map:
                self.inject_metadata(params.meta, result_map)

        if statsd is not None:
            statsd.send()

        return response


class SubmissionStatusHandlerParams(APIHandlerParams):
    def parse(self, values, db):
        # type: (MultiDict, DatabaseContext) -> None
        super(SubmissionStatusHandlerParams, self).parse(values, db)
        self._parse_client(values, db)
        self.ids = values.getlist("id", type=int)


class SubmissionStatusHandler(APIHandler):
    params_class = SubmissionStatusHandlerParams

    def _handle_internal(self, params: APIHandlerParams) -> Dict[str, Any]:
        assert isinstance(params, SubmissionStatusHandlerParams)
        response = {
            "submissions": [
                {"id": submission_id, "status": "pending"}
                for submission_id in params.ids
            ]
        }
        tracks = lookup_submission_status(
            self.ctx.db.get_ingest_db(read_only=True),
            self.ctx.db.get_fingerprint_db(read_only=True),
            params.ids,
        )
        for submission in response["submissions"]:
            submission_id = submission["id"]
            assert isinstance(submission_id, int)
            track_gid = tracks.get(submission_id)
            if track_gid is not None:
                submission["status"] = "imported"
                submission["result"] = {"id": str(track_gid)}
        return response


class SubmitHandlerParams(APIHandlerParams):
    def _parse_duration_and_format(self, p, values, suffix):
        # type: (Dict[str, Any], MultiDict, str) -> None
        p["duration"] = values.get("duration" + suffix, type=int)
        if p["duration"] is None:
            raise errors.MissingParameterError("duration" + suffix)
        if p["duration"] <= 0 or p["duration"] > 0x7FFF:
            raise errors.InvalidDurationError("duration" + suffix)
        p["format"] = values.get("fileformat" + suffix)

    def _parse_submission(self, values, suffix):
        # type: (MultiDict, str) -> None
        p = {}  # type: Dict[str, Any]
        p["index"] = (suffix or "")[1:]
        p["puid"] = values.get("puid" + suffix)
        if p["puid"] and not is_uuid(p["puid"]):
            raise errors.InvalidUUIDError("puid" + suffix)
        p["foreignid"] = values.get("foreignid" + suffix)
        if p["foreignid"] and not is_foreignid(p["foreignid"]):
            raise errors.InvalidForeignIDError("foreignid" + suffix)
        p["mbids"] = values.getlist("mbid" + suffix)
        if p["mbids"] and not all(map(is_uuid, p["mbids"])):
            raise errors.InvalidUUIDError("mbid" + suffix)
        self._parse_duration_and_format(p, values, suffix)
        # Both API versions set p["format"] from whatever the client sent, and
        # it ends up as a row in the format table. Normalised here rather than
        # in either _parse_duration_and_format so v1 and v2 cannot drift.
        p["format"] = normalize_format_name(p["format"])
        fingerprint_string = values.get("fingerprint" + suffix)
        if not fingerprint_string:
            raise errors.MissingParameterError("fingerprint" + suffix)
        p["fingerprint"] = decode_fingerprint(fingerprint_string)
        if not p["fingerprint"]:
            logger.info("Got invalid fingerprint %r", fingerprint_string)
            raise errors.InvalidFingerprintError()
        p["bitrate"] = values.get("bitrate" + suffix, type=int) or None
        if p["bitrate"] is not None and p["bitrate"] <= 0:
            raise errors.InvalidBitrateError("bitrate" + suffix)
        p["track"] = values.get("track" + suffix)
        p["artist"] = values.get("artist" + suffix)
        p["album"] = values.get("album" + suffix)
        p["album_artist"] = values.get("albumartist" + suffix)
        p["track_no"] = values.get("trackno" + suffix, type=int)
        p["disc_no"] = values.get("discno" + suffix, type=int)
        p["year"] = values.get("year" + suffix, type=int)
        self.submissions.append(p)

    def parse(self, values, db):
        # type: (MultiDict, DatabaseContext) -> None
        super(SubmitHandlerParams, self).parse(values, db)
        self._parse_client(values, db)
        # Before anything else is parsed, so nothing about the submission is
        # stored. The policy is cached, so this takes effect within a minute.
        if self.application_submissions_disabled:
            raise errors.SubmissionsNotAcceptedError()
        self._parse_user(values, db)
        self.wait = values.get("wait", type=int, default=0)
        self.submissions = []  # type: List[Dict[str, Any]]
        suffixes = list(iter_args_suffixes(values, "fingerprint"))
        if not suffixes:
            raise errors.MissingParameterError("fingerprint")
        for i, suffix in enumerate(suffixes):
            try:
                self._parse_submission(values, suffix)
            except errors.WebServiceError:
                if not self.submissions and i + 1 == len(suffixes):
                    raise


class SubmitHandler(APIHandler):
    params_class = SubmitHandlerParams
    meta_fields = (
        "track",
        "artist",
        "album",
        "album_artist",
        "track_no",
        "disc_no",
        "year",
    )

    def _handle_internal(self, params):
        # type: (APIHandlerParams) -> Dict[str, Any]
        assert isinstance(params, SubmitHandlerParams)

        response = {"submissions": []}  # type: Dict[str, Any]
        ids = set()  # type: Set[int]

        ingest_db = self.ctx.db.get_ingest_db()

        for p in params.submissions:
            mbids = p["mbids"] or [None]
            for mbid in mbids:
                values = {
                    "mbid": mbid or None,
                    "puid": p["puid"] or None,
                    "bitrate": p["bitrate"] or None,
                    "fingerprint": p["fingerprint"],
                    "length": p["duration"],
                    "format": p["format"] or None,
                    "account_id": params.account_id,
                    "application_id": params.application_id,
                    "application_version": params.application_version,
                }
                meta_values = dict((n, p[n]) for n in self.meta_fields if p[n])
                if any(meta_values.values()):
                    values["meta"] = fix_meta(meta_values)
                if p["foreignid"]:
                    values["foreignid"] = p["foreignid"]
                if (
                    values.get("mbid") is None
                    and values.get("puid") is None
                    and values.get("meta") is None
                ):
                    continue
                id = insert_submission(ingest_db, values)
                ids.add(id)
                submission = {"id": id, "status": "pending"}
                if p["index"]:
                    submission["index"] = p["index"]
                response["submissions"].append(submission)

        self.ctx.db.session.flush()
        self.ctx.db.session.commit()

        # Submissions are rare enough to note the use of a linked key directly,
        # for its expiry. account.apikey does not expire.
        if params.user_key_id is not None:
            try:
                mark_user_key_used(
                    self.ctx.db.get_app_db(), params.user_key_id, datetime.date.today()
                )
                self.ctx.db.session.commit()
            except Exception:
                self.ctx.db.session.rollback()
                logger.warning("Failed to mark user key as used", exc_info=True)

        if self.ctx.statsd is not None:
            self.ctx.statsd.incr("new_submissions", len(ids))

        return response
