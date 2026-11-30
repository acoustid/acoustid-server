# Copyright (C) 2012 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

import datetime
import logging
import math

from acoustid.api import errors
from acoustid.api.v2 import APIHandler, APIHandlerParams, check_app_api_key
from acoustid.data.account import insert_account
from acoustid.data.application import (
    find_applications_by_apikeys,
    insert_application,
    lookup_application_id,
    update_application_status,
)
from acoustid.data.stats import (
    find_application_lookup_stats_multi,
    update_lookup_stats,
    update_user_agent_stats,
)

logger = logging.getLogger(__name__)


class UpdateLookupStatsHandlerParams(APIHandlerParams):
    def parse(self, values, db):
        super(UpdateLookupStatsHandlerParams, self).parse(values, db)
        self.application_id = values.get("application_id", type=int)
        self.date = values.get("date")
        self.hour = values.get("hour", type=int)
        self.type = values.get("type")
        self.count = values.get("count", type=int)


class UpdateLookupStatsHandler(APIHandler):
    requires_cluster_secret = True
    params_class = UpdateLookupStatsHandlerParams

    def _handle_internal(self, params):
        if self.ctx.config.cluster.role != "master":
            logger.warning(
                "Trying to call update_lookup_stats on %s server",
                self.ctx.config.cluster.role,
            )
            raise errors.NotAllowedError()
        app_db = self.ctx.db.get_app_db()
        update_lookup_stats(
            app_db,
            params.application_id,
            params.date,
            params.hour,
            params.type,
            params.count,
        )
        self.ctx.db.session.commit()
        return {}


class UpdateUserAgentStatsHandlerParams(APIHandlerParams):
    def parse(self, values, db):
        super(UpdateUserAgentStatsHandlerParams, self).parse(values, db)
        self.application_id = values.get("application_id", type=int)
        self.date = values.get("date")
        self.user_agent = values.get("user_agent")
        self.ip = values.get("ip")
        self.count = values.get("count", type=int)


class UpdateUserAgentStatsHandler(APIHandler):
    requires_cluster_secret = True
    params_class = UpdateUserAgentStatsHandlerParams

    def _handle_internal(self, params):
        if self.ctx.config.cluster.role != "master":
            logger.warning(
                "Trying to call update_user_agent_stats on %s server",
                self.ctx.config.cluster.role,
            )
            raise errors.NotAllowedError()
        app_db = self.ctx.db.get_app_db()
        update_user_agent_stats(
            app_db,
            params.application_id,
            params.date,
            params.user_agent,
            params.ip,
            params.count,
        )
        self.ctx.db.session.commit()
        return {}


class LookupStatsHandlerParams(APIHandlerParams):
    def parse(self, values, db):
        super(LookupStatsHandlerParams, self).parse(values, db)
        apikeys = values.getlist("client")
        if not apikeys:
            raise errors.InvalidAPIKeyError()
        self.applications = find_applications_by_apikeys(db.get_app_db(), apikeys)
        if not self.applications:
            raise errors.InvalidAPIKeyError()
        self.from_date = values.get("from")
        if self.from_date is not None:
            self.from_date = datetime.datetime.strptime(
                self.from_date, "%Y-%m-%d"
            ).date()
        self.to_date = values.get("to")
        if self.to_date is not None:
            self.to_date = datetime.datetime.strptime(self.to_date, "%Y-%m-%d").date()
        self.days = values.get("days", type=int)


class LookupStatsHandler(APIHandler):
    requires_cluster_secret = True
    params_class = LookupStatsHandlerParams

    def _handle_internal(self, params):
        application_ids = dict(
            (app["id"], app["apikey"]) for app in params.applications
        )
        kwargs = {}
        if params.from_date is not None:
            kwargs["from_date"] = params.from_date
        if params.to_date is not None:
            kwargs["to_date"] = params.to_date
        if params.days is not None:
            kwargs["days"] = params.days
        stats = find_application_lookup_stats_multi(
            self.ctx.db.get_app_db(), application_ids.keys(), **kwargs
        )
        for entry in stats:
            entry["date"] = entry["date"].strftime("%Y-%m-%d")
        return {"stats": stats}


class CreateAccountHandlerParams(APIHandlerParams):
    def parse(self, values, db):
        super(CreateAccountHandlerParams, self).parse(values, db)


class CreateAccountHandler(APIHandler):
    requires_cluster_secret = True
    params_class = CreateAccountHandlerParams

    def _handle_internal(self, params):
        account_id, account_api_key = insert_account(
            self.ctx.db.get_app_db(),
            {
                "name": "External User",
                "anonymous": True,
            },
        )
        self.ctx.db.session.commit()
        return {"id": account_id, "api_key": account_api_key}


class CheckApplicationHandlerParams(APIHandlerParams):
    def parse(self, values, db):
        super().parse(values, db)
        self.api_key = values.get("api_key")


class CheckApplicationHandler(APIHandler):
    requires_cluster_secret = True
    params_class = CheckApplicationHandlerParams

    def _handle_internal(self, params):
        application_id = check_app_api_key(self.ctx.config, self.ctx.db, params.api_key)
        if not application_id:
            raise errors.InvalidAPIKeyError()
        return {"id": application_id}


class CreateApplicationHandlerParams(APIHandlerParams):
    def parse(self, values, db):
        super(CreateApplicationHandlerParams, self).parse(values, db)
        self.account_id = values.get("account_id", type=int)
        self.name = values.get("name")
        self.version = values.get("version")
        # Absent means "use the default", which is to require one.
        #
        # The convention is the one `active` already uses with the client that
        # calls this: "1" is true, "" is false. type=bool over a query string,
        # so absent gives None and empty gives False, and those three states
        # are what let omission mean "unchanged" rather than "false".
        #
        # The sharp edge, worth knowing before writing a caller: bool() of a
        # non-empty string is True, so "false", "0" and "no" ALL MEAN TRUE
        # here. Send "" for false. Getting that wrong on this parameter would
        # silently exempt an application from needing a user key, with no
        # error to notice.
        self.requires_user_key = values.get("requires_user_key", type=bool)


class CreateApplicationHandler(APIHandler):
    requires_cluster_secret = True
    params_class = CreateApplicationHandlerParams

    def _handle_internal(self, params):
        data = {
            "account_id": params.account_id,
            "name": params.name,
            "version": params.version,
        }
        if params.requires_user_key is not None:
            data["requires_user_key"] = params.requires_user_key
        application_id, application_api_key = insert_application(
            self.ctx.db.get_app_db(), data
        )
        self.ctx.db.session.commit()
        return {"id": application_id, "api_key": application_api_key}


def parse_rate_limit(value: str) -> float:
    try:
        rate_limit = float(value)
    except ValueError:
        raise errors.InvalidParameterError("rate_limit", "is not a number")
    if not math.isfinite(rate_limit) or rate_limit <= 0:
        raise errors.InvalidParameterError("rate_limit", "must be greater than 0")
    return rate_limit


class UpdateApplicationStatusHandlerParams(APIHandlerParams):
    def parse(self, values, db):
        super(UpdateApplicationStatusHandlerParams, self).parse(values, db)
        self.account_id = values.get("account_id", type=int)
        self.application_id = values.get("application_id", type=int)
        if not lookup_application_id(
            db.get_app_db(), self.application_id, self.account_id
        ):
            raise errors.UnknownApplicationError()
        self.active = values.get("active", type=bool)
        # Optional, and left alone when absent. The caller here is
        # acoustid.biz's hourly key sync, which has always sent only `active`;
        # if omission meant false, every run would reset this on every
        # application it touches.
        #
        # Same sharp edge as on create: "false", "0" and "no" all evaluate to
        # True. Send "" for false.
        self.requires_user_key = values.get("requires_user_key", type=bool)
        # Exempt from the per-IP rate limit, for an application that relays
        # its users' traffic through its own servers. Absent is unchanged,
        # and the same bool convention: "1" is true, "" is false, and
        # "false" is TRUE.
        self.ip_rate_limit_exempt = values.get("ip_rate_limit_exempt", type=bool)
        # The application's budget in requests per second, a positive
        # number. Absent is unchanged; an empty value resets it to the
        # default. Anything else is refused rather than guessed at.
        self.rate_limit: float | None = None
        self.reset_rate_limit = False
        rate_limit = values.get("rate_limit")
        if rate_limit == "":
            self.reset_rate_limit = True
        elif rate_limit is not None:
            self.rate_limit = parse_rate_limit(rate_limit)


class UpdateApplicationStatusHandler(APIHandler):
    requires_cluster_secret = True
    params_class = UpdateApplicationStatusHandlerParams

    def _handle_internal(self, params):
        update_application_status(
            self.ctx.db.get_app_db(),
            params.application_id,
            params.active,
            requires_user_key=params.requires_user_key,
            rate_limit=params.rate_limit,
            ip_rate_limit_exempt=params.ip_rate_limit_exempt,
            reset_rate_limit=params.reset_rate_limit,
        )
        self.ctx.db.session.commit()
        response = {"id": params.application_id, "active": params.active}
        if params.requires_user_key is not None:
            response["requires_user_key"] = params.requires_user_key
        if params.reset_rate_limit:
            response["rate_limit"] = None
        elif params.rate_limit is not None:
            response["rate_limit"] = params.rate_limit
        if params.ip_rate_limit_exempt is not None:
            response["ip_rate_limit_exempt"] = params.ip_rate_limit_exempt
        return response
