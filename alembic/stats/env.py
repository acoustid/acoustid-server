"""Migrations of the stats database, the "stats" engine.

A chain of its own, run with `alembic -n stats ...`. The main chain in
alembic/ migrates the app, ingest and fingerprint databases, and skips this
one.
"""

import logging
import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool

import acoustid.config
import acoustid.tables

config = context.config
fileConfig(config.config_file_name)
logger = logging.getLogger("alembic.env")

DATABASE = "stats"

acoustid_config_filename = os.environ.get(
    "ACOUSTID_CONFIG", os.path.join(os.path.dirname(__file__), "..", "..", "acoustid.conf")
)
acoustid_config = acoustid.config.Config()
acoustid_config.read(acoustid_config_filename)
acoustid_config.read_env()

db_config = acoustid_config.databases.databases[DATABASE]


def include_object(obj, name, obj_type, reflected, compare_to):
    if obj_type == "table":
        return obj.info.get("bind_key") == DATABASE
    if obj_type == "column":
        return obj.table.info.get("bind_key") == DATABASE
    return True


def run_migrations_offline():
    logger.info("Migrating database %s", DATABASE)
    context.configure(
        url=db_config.create_url(),
        target_metadata=acoustid.tables.metadata,
        literal_binds=True,
        include_object=include_object,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online():
    logger.info("Migrating database %s", DATABASE)
    engine = db_config.create_engine(poolclass=pool.NullPool)
    with engine.connect() as conn:
        context.configure(
            connection=conn,
            target_metadata=acoustid.tables.metadata,
            include_object=include_object,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
