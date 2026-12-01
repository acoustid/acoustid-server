import datetime
import logging
from typing import NamedTuple

from flask import Blueprint, render_template, request
from sqlalchemy import sql

from acoustid import tables as schema
from acoustid.models import Application
from acoustid.web import db
from acoustid.web.utils import require_admin

logger = logging.getLogger(__name__)

admin_page = Blueprint("admin", __name__)


class LookupCounts(NamedTuple):
    hits: int
    misses: int
    all: int


@admin_page.route("/admin")
def index():
    require_admin()
    return render_template("admin_index.html")


@admin_page.route("/admin/stats/apps")
def stats_apps():
    require_admin()

    table = schema.stats_lookups
    stats_conn = db.get_stats_db()

    last_months = [datetime.date.today().replace(day=1)]
    first_month = stats_conn.execute(sql.select(sql.func.min(table.c.date))).scalar()
    if first_month is not None:
        first_month = first_month.replace(day=1)
        while last_months[-1] > first_month:
            month = last_months[-1] - datetime.timedelta(1)
            last_months.append(month.replace(day=1))

    month_str = request.args.get("month")
    if month_str:
        month = datetime.datetime.strptime(month_str, "%Y-%m").date()
    else:
        month = last_months[0]

    # The counts are in the stats database and the applications in the app
    # database, so they are put together here rather than joined.
    hits = sql.func.sum(table.c.count_hits)
    misses = sql.func.sum(table.c.count_nohits)
    query = (
        sql.select(table.c.application_id, hits, misses)
        .where(
            table.c.date >= sql.func.date_trunc("month", month),
            table.c.date
            < sql.func.date_trunc("month", month) + sql.text("INTERVAL '1 month'"),
        )
        .group_by(table.c.application_id)
        .order_by((hits + misses).desc())
    )
    counts = {
        application_id: LookupCounts(h, m, h + m)
        for application_id, h, m in stats_conn.execute(query)
    }
    applications = {
        app.id: app
        for app in db.session.query(Application).filter(
            Application.id.in_(list(counts))
        )
    }
    stats = [
        (applications[application_id], app_counts)
        for application_id, app_counts in counts.items()
        if application_id in applications
    ]

    return render_template(
        "admin_stats_apps.html", stats=stats, last_months=last_months, month=month
    )
