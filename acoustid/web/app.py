import datetime
import os

from flask import Flask, render_template, request, session
from werkzeug.exceptions import HTTPException, NotFound

from acoustid.data.account import BOT_ACCOUNT_ID
from acoustid.script import Script
from acoustid.web import db
from acoustid.web.filters import register_filters
from acoustid.web.session import SESSION_LIFETIME, SessionInterface
from acoustid.web.sponsor import SPONSOR_URL, sponsor_banner_season
from acoustid.web.views.admin import admin_page
from acoustid.web.views.apps import apps_page
from acoustid.web.views.email import email_page
from acoustid.web.views.general import general_page
from acoustid.web.views.link import link_page
from acoustid.web.views.metadata import metadata_page
from acoustid.web.views.signin import signin_page
from acoustid.web.views.stats import stats_page
from acoustid.web.views.user import user_page
from acoustid.wsgi_utils import apply_proxy_fix


def make_application(config_filename=None, tests=False):
    if config_filename is None:
        config_filename = os.environ.get("ACOUSTID_CONFIG")

    script = Script(config_filename, tests=tests)
    script.setup_logging()
    script.setup_sentry(component="web")

    config = script.config

    app = Flask("acoustid.web")
    app.config.update(
        DEBUG=config.website.debug,
        SECRET_KEY=config.website.secret,
        MB_OAUTH_CLIENT_ID=config.website.mb_oauth_client_id,
        MB_OAUTH_CLIENT_SECRET=config.website.mb_oauth_client_secret,
        GOOGLE_OAUTH_CLIENT_ID=config.website.google_oauth_client_id,
        GOOGLE_OAUTH_CLIENT_SECRET=config.website.google_oauth_client_secret,
        # Sessions are made permanent on sign-in, and each request re-issues
        # the cookie, so this is how long one lasts unused.
        PERMANENT_SESSION_LIFETIME=SESSION_LIFETIME,
    )

    app.acoustid_script = script  # type: ignore
    app.acoustid_config = config  # type: ignore
    app.acoustid_config_filename = config_filename  # type: ignore

    app.wsgi_app = apply_proxy_fix(app.wsgi_app, config)  # type: ignore

    app.session_interface = SessionInterface()

    @app.context_processor
    def inject_common_values():
        return dict(
            account_id=session.get("id"),
            show_maintenace_banner=config.website.maintenance,
            sponsor_banner_season=sponsor_banner_season(datetime.date.today()),
        )

    register_filters(app)
    # A global rather than a context value: macros imported from another
    # template see globals, but not the context.
    app.jinja_env.globals["BOT_ACCOUNT_ID"] = BOT_ACCOUNT_ID
    app.jinja_env.globals["SPONSOR_URL"] = SPONSOR_URL

    @app.errorhandler(404)
    def page_not_found(error: HTTPException):
        # A view can explain what is missing with abort(404, description=...).
        message = error.description
        if message == NotFound.description:
            message = "There is no page at this address."
        return (
            render_template("error.html", title="Not found", code=404, message=message),
            404,
        )

    def get_flask_request_scope():
        try:
            req = request._get_current_object()  # type: ignore
            return id(req)
        except RuntimeError:
            return 0

    @app.teardown_request
    def close_db_session(*args, **kwargs):
        db.session.remove()

    @app.route("/_health")
    def health():
        from acoustid.api import get_health_response

        with script.context() as ctx:
            return get_health_response(ctx, request, require_master=True)

    @app.route("/_health_docker")
    def health_docker():
        from acoustid.api import get_health_response

        with script.context() as ctx:
            return get_health_response(ctx, request)

    db.configure(script, get_flask_request_scope)

    app.register_blueprint(general_page)
    app.register_blueprint(user_page)
    app.register_blueprint(link_page)
    app.register_blueprint(email_page)
    app.register_blueprint(signin_page)
    app.register_blueprint(apps_page)
    app.register_blueprint(metadata_page)
    app.register_blueprint(stats_page)
    app.register_blueprint(admin_page)

    return app


if __name__ == "__main__":
    import argparse

    from werkzeug.serving import run_simple

    from acoustid.server import make_application as make_api_application

    parser = argparse.ArgumentParser()
    parser.add_argument("--ssl", action="store_true")
    parser.add_argument("--ssl-crt")
    parser.add_argument("--ssl-key")
    parser.add_argument("--host", "-H", default="127.0.0.1")
    parser.add_argument("--port", "-p", default=5000, type=int)
    args = parser.parse_args()

    app = make_application()
    app.debug = True

    app.acoustid_script.setup_console_logging()

    run_args = {
        "use_debugger": True,
        "use_reloader": True,
        "extra_files": [app.acoustid_config_filename],
    }

    if args.ssl:
        if args.ssl_crt and args.ssl_key:
            run_args["ssl_context"] = args.ssl_crt, args.ssl_key
        else:
            run_args["ssl_context"] = "adhoc"

    run_simple(args.host, args.port, app, **run_args)  # type: ignore
