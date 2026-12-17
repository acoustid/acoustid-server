import importlib
import os
from typing import Optional

import click
from sqlalchemy import sql

from acoustid import tables as schema
from acoustid.cron import run_cron
from acoustid.data.account import (
    USER_KEY_CACHE_TTL,
    delete_account,
    refresh_cached_user_key,
)
from acoustid.export import run_export, run_generate_indexes
from acoustid.future.fpindex.feed import DEFAULT_PORT, run_feed_app
from acoustid.script import Script
from acoustid.scripts.backfill_submission_result import (
    DEFAULT_BATCH_SIZE,
    DEFAULT_RANGE_SIZE,
    PROGRESS_TABLE,
    drop_queue,
    init_queue,
    requeue_stale,
    run_backfill,
    run_validate,
    watershed,
)
from acoustid.scripts.import_submissions import run_import
from acoustid.worker import run_worker
from acoustid.wsgi_utils import run_api_app, run_web_app


@click.group()
def cli():
    # type: () -> None
    pass


@cli.group()
def run():
    # type: () -> None
    pass


@run.command("web")
@click.option("-c", "--config", default="acoustid.conf", envvar="ACOUSTID_CONFIG")
@click.option("-w", "--workers", type=int)
@click.option("-t", "--threads", type=int)
def run_web_cmd(config, workers=None, threads=None):
    # type: (str, Optional[int], Optional[int]) -> None
    """Run production uWSGI with the website."""
    os.environ["ACOUSTID_CONFIG"] = config
    script = Script(config)
    script.setup_console_logging()
    run_web_app(script.config, workers=workers, threads=threads)


@run.command("api")
@click.option("-c", "--config", default="acoustid.conf", envvar="ACOUSTID_CONFIG")
@click.option("-w", "--workers", type=int)
@click.option("-t", "--threads", type=int)
def run_api_cmd(config, workers=None, threads=None):
    # type: (str, Optional[int], Optional[int]) -> None
    """Run production uWSGI with the API."""
    os.environ["ACOUSTID_CONFIG"] = config
    script = Script(config)
    script.setup_console_logging()
    run_api_app(script.config, workers=workers, threads=threads)


@run.command("fpindex-feed")
@click.option("-c", "--config", default="acoustid.conf", envvar="ACOUSTID_CONFIG")
@click.option("-h", "--host", default="0.0.0.0")
@click.option("-p", "--port", type=int, default=DEFAULT_PORT)
@click.option("-w", "--workers", type=int)
def run_fpindex_feed_cmd(
    config: str, host: str, port: int, workers: Optional[int]
) -> None:
    """Run the changelog feed that fpindex nodes replicate from."""
    # Set for the benefit of the uvicorn factory, which is re-imported in each
    # worker process and so cannot be handed the path directly.
    os.environ["ACOUSTID_CONFIG"] = config
    script = Script(config)
    script.setup_console_logging()
    run_feed_app(host=host, port=port, workers=workers)


@run.command("cron")
@click.option("-c", "--config", default="acoustid.conf", envvar="ACOUSTID_CONFIG")
def run_cron_cmd(config: str) -> None:
    """Run cron."""
    script = Script(config)
    script.setup_console_logging()
    run_cron(script)


@run.command("worker")
@click.option("-c", "--config", default="acoustid.conf", envvar="ACOUSTID_CONFIG")
def run_worker_cmd(config: str) -> None:
    """Run worker."""
    script = Script(config)
    script.setup_console_logging()
    run_worker(script)


@run.command("import")
@click.option("-c", "--config", default="acoustid.conf", envvar="ACOUSTID_CONFIG")
def run_import_cmd(config):
    # type: (str) -> None
    """Run import."""
    script = Script(config)
    script.setup_console_logging(verbose=True)
    run_import(script)


@run.command("script")
@click.argument("name")
@click.option("-c", "--config", default="acoustid.conf", envvar="ACOUSTID_CONFIG")
def run_script_cmd(name, config):
    # type: (str, str) -> None
    """Run a built-in script."""
    script = Script(config)
    script.setup_console_logging()
    mod = importlib.import_module("acoustid.scripts.{}".format(name))
    func_name = "run_{}".format(name)
    func = getattr(mod, func_name)
    func(script, None, None)


@cli.group()
def data():
    # type: () -> None
    """Commands for working with the public data files."""


@data.command("export")
@click.option("-c", "--config", default="acoustid.conf", envvar="ACOUSTID_CONFIG")
@click.option(
    "-d",
    "--directory",
    help="Directory to write the export files into.",
)
@click.option(
    "--max-days",
    type=int,
    help="How many past days to export. Only complete days are exported, so "
    "this is a window ending at midnight today.",
)
def data_export_cmd(
    config: str, directory: Optional[str], max_days: Optional[int]
) -> None:
    """Export the daily data files published at data.acoustid.org.

    Runs are idempotent -- a file that is already there is left alone -- so
    this is safe to run on a schedule, and re-running it with a larger
    --max-days is how a gap in the published files gets backfilled.

    The index.html and index.json of every directory the run goes through are
    brought up to date at the end of it. Those are rewritten rather than left
    alone, since a directory's listing is exactly what changes when a file
    lands in it.
    """
    script = Script(config)
    script.setup_console_logging()
    script.setup_sentry(component="export")

    if directory is None:
        directory = script.config.export.directory
    if not directory:
        raise click.UsageError(
            "No export directory configured, use --directory or "
            "ACOUSTID_EXPORT_DIRECTORY."
        )
    if max_days is None:
        max_days = script.config.export.max_days

    bind_key = script.config.databases.read_only_bind_key("fingerprint")
    run_export(script.db_engines[bind_key], directory, max_days=max_days)


@data.command("generate-indexes")
@click.option("-c", "--config", default="acoustid.conf", envvar="ACOUSTID_CONFIG")
@click.option(
    "-d",
    "--directory",
    help="Directory holding the export files.",
)
def data_generate_indexes_cmd(config: str, directory: Optional[str]) -> None:
    """Rebuild the index.html and index.json files of an exported tree.

    The export keeps these up to date for the directories it writes into, so
    this is for a tree exported before the indexes existed: it walks what is
    already on disk, reads the sizes from the files themselves and needs no
    database, so an archive of any size gets its listings without a single day
    being exported again.
    """
    script = Script(config)
    script.setup_console_logging()
    script.setup_sentry(component="export")

    if directory is None:
        directory = script.config.export.directory
    if not directory:
        raise click.UsageError(
            "No export directory configured, use --directory or "
            "ACOUSTID_EXPORT_DIRECTORY."
        )

    run_generate_indexes(directory)


@cli.group("backfill-submission-result")
def backfill_submission_result():
    # type: () -> None
    """Reconstruct submission_result rows for submissions predating the table."""


@backfill_submission_result.command("validate")
@click.option("-c", "--config", default="acoustid.conf", envvar="ACOUSTID_CONFIG")
@click.option(
    "--lo", type=int, default=None, help="First submission id (default: the watershed)."
)
@click.option("--hi", type=int, default=None, help="Last submission id, exclusive.")
@click.option("--batch-size", type=click.IntRange(min=1), default=DEFAULT_BATCH_SIZE)
def backfill_validate_cmd(config, lo, hi, batch_size):
    # type: (str, Optional[int], Optional[int], int) -> None
    """Diff reconstructed rows against the native ones. Writes nothing."""
    script = Script(config)
    script.setup_console_logging()
    with script.context() as ctx:
        ingest_db = ctx.db.get_ingest_db(read_only=True)
        start = lo if lo is not None else watershed(ingest_db)
        if start is None:
            raise click.ClickException("submission_result is empty, nothing to compare")
        end = hi
        if end is None:
            end = ingest_db.execute(
                sql.text("SELECT max(submission_id) + 1 FROM submission_result")
            ).scalar()
        if end is None:
            raise click.ClickException("submission_result is empty, nothing to compare")
    run_validate(script, start, end, batch_size=batch_size)


@backfill_submission_result.command("init")
@click.option("-c", "--config", default="acoustid.conf", envvar="ACOUSTID_CONFIG")
@click.option("--lo", type=int, default=1, help="First submission id.")
@click.option(
    "--hi",
    type=int,
    default=None,
    help=(
        "Last submission id, exclusive. Defaults to the watershed, which keeps"
        " every written row below the range that has native rows, so the whole"
        " backfill stays deletable in one statement."
    ),
)
@click.option("--range-size", type=click.IntRange(min=1), default=DEFAULT_RANGE_SIZE)
def backfill_init_cmd(config, lo, hi, range_size):
    # type: (str, int, Optional[int], int) -> None
    """Create the work queue and fill it with ranges."""
    script = Script(config)
    script.setup_console_logging()
    with script.context() as ctx:
        ingest_db = ctx.db.get_ingest_db()
        end = hi if hi is not None else watershed(ingest_db)
        if end is None:
            raise click.ClickException("submission_result is empty, pass --hi")
        count = init_queue(ingest_db, lo, end, range_size)
        ctx.db.session.commit()
    click.echo("%d ranges queued, %d..%d" % (count, lo, end))


@backfill_submission_result.command("run")
@click.option("-c", "--config", default="acoustid.conf", envvar="ACOUSTID_CONFIG")
@click.option("--worker", default=None, help="Worker name recorded on claimed ranges.")
@click.option("--batch-size", type=click.IntRange(min=1), default=DEFAULT_BATCH_SIZE)
@click.option(
    "--max-ranges",
    type=click.IntRange(min=0),
    default=None,
    help="Stop after this many ranges, between ranges. Use 1 for a first pass.",
)
def backfill_run_cmd(config, worker, batch_size, max_ranges):
    # type: (str, Optional[str], int, Optional[int]) -> None
    """Claim ranges from the queue and write them, lowest ids first."""
    script = Script(config)
    script.setup_console_logging()
    name = worker or "%s-%d" % (os.uname().nodename, os.getpid())
    run_backfill(
        script,
        name,
        batch_size=batch_size,
        max_ranges=max_ranges,
    )


@backfill_submission_result.command("requeue")
@click.option("-c", "--config", default="acoustid.conf", envvar="ACOUSTID_CONFIG")
@click.option(
    "--older-than", default="6 hours", help="Claim age to consider abandoned."
)
def backfill_requeue_cmd(config, older_than):
    # type: (str, str) -> None
    """Return ranges claimed by dead workers to the queue."""
    script = Script(config)
    script.setup_console_logging()
    with script.context() as ctx:
        count = requeue_stale(ctx.db.get_ingest_db(), older_than)
        ctx.db.session.commit()
    click.echo("%d ranges requeued" % (count,))


@backfill_submission_result.command("drop")
@click.option("-c", "--config", default="acoustid.conf", envvar="ACOUSTID_CONFIG")
def backfill_drop_cmd(config):
    # type: (str) -> None
    """Remove the work queue once the backfill is finished."""
    script = Script(config)
    script.setup_console_logging()
    with script.context() as ctx:
        drop_queue(ctx.db.get_ingest_db())
        ctx.db.session.commit()
    click.echo("dropped %s" % (PROGRESS_TABLE,))


@cli.group()
def account():
    # type: () -> None
    """Commands for managing accounts."""


@account.command("delete")
@click.option("-c", "--config", default="acoustid.conf", envvar="ACOUSTID_CONFIG")
@click.option("--yes", is_flag=True, help="Delete without asking.")
@click.argument("account_id", type=int)
def account_delete_cmd(config: str, yes: bool, account_id: int) -> None:
    """Delete an account on its owner's request.

    Removes everything personal and every way to sign in, stops its API
    keys and deactivates its applications. Its submissions stay. Running it
    again on a deleted account is harmless.
    """
    script = Script(config)
    script.setup_console_logging()
    with script.context() as ctx:
        app_db = ctx.db.get_app_db()
        acc = schema.account
        app = schema.application
        row = app_db.execute(
            sql.select(acc.c.name, acc.c.deleted).where(acc.c.id == account_id)
        ).fetchone()
        if row is None:
            raise click.ClickException(f"No account {account_id}")
        apps = app_db.execute(
            sql.select(app.c.id, app.c.name, app.c.active)
            .where(app.c.account_id == account_id)
            .order_by(app.c.id)
        ).fetchall()
        click.echo(f"Account {account_id}: {row.name}")
        if row.deleted is not None:
            click.echo(f"Already deleted on {row.deleted}, deleting again.")
        for a in apps:
            state = "active" if a.active else "inactive"
            click.echo(f"  application {a.id}: {a.name} ({state})")
        if not yes:
            click.confirm(
                "Delete the account and deactivate its applications?", abort=True
            )

        deletion = delete_account(app_db, ctx.db.get_stats_db(), account_id)
        assert deletion is not None
        ctx.db.session.commit()
        refreshed = [
            refresh_cached_user_key(ctx.redis, ctx.db.get_app_db(), apikey)
            for apikey in deletion.revoked_user_keys
        ]
        click.echo(
            f"Deleted account {account_id}. Deactivated applications: "
            f"{deletion.deactivated_application_ids or 'none'}."
        )
        if all(refreshed):
            click.echo("The API notices within a minute.")
        else:
            click.echo(
                "Could not update the key cache in redis, so its keys may "
                f"keep working for up to {USER_KEY_CACHE_TTL // 60 + 1} minutes."
            )


@cli.command("shell")
@click.option("-c", "--config", default="acoustid.conf", envvar="ACOUSTID_CONFIG")
def shell_cmd(config):
    # type: (str) -> None
    """Run shell."""
    import IPython

    script = Script(config)
    script.setup_console_logging()
    with script.context() as ctx:
        _ = ctx
        IPython.embed()


def main():
    # type: () -> None
    cli()
