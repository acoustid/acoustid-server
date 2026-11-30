"""rate limits in the database

Revision ID: eb96f6c46723
Revises: a8d4e2f61c07
Create Date: 2026-11-30 12:00:00.000000

Per-application limits move from the [rate_limiter] config section to
application.rate_limit and application.ip_rate_limit_exempt. search_config
holds tunables, one typed row; a NULL column means the code's default.
"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "eb96f6c46723"
down_revision = "a8d4e2f61c07"
branch_labels = None
depends_on = None


def upgrade(engine_name):
    globals()["upgrade_%s" % engine_name]()


def downgrade(engine_name):
    globals()["downgrade_%s" % engine_name]()


def upgrade_app():
    op.add_column(
        "application",
        sa.Column(
            "rate_limit",
            sa.REAL(),
            sa.CheckConstraint("rate_limit > 0"),
            nullable=True,
        ),
    )
    op.add_column(
        "application",
        sa.Column(
            "ip_rate_limit_exempt",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
    )
    op.create_table(
        "search_config",
        sa.Column(
            "id",
            sa.Integer(),
            sa.CheckConstraint("id = 1"),
            server_default=sa.text("1"),
            nullable=False,
        ),
        sa.Column(
            "global_rate_limit",
            sa.REAL(),
            sa.CheckConstraint("global_rate_limit > 0"),
            nullable=True,
        ),
        sa.Column(
            "default_app_rate_limit",
            sa.REAL(),
            sa.CheckConstraint("default_app_rate_limit > 0"),
            nullable=True,
        ),
        sa.Column(
            "default_ip_rate_limit",
            sa.REAL(),
            sa.CheckConstraint("default_ip_rate_limit > 0"),
            nullable=True,
        ),
        sa.Column(
            "updated",
            sa.DateTime(timezone=True),
            server_default=sa.func.current_timestamp(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("search_config_pkey")),
    )
    op.execute("INSERT INTO search_config (id) VALUES (1)")


def downgrade_app():
    op.drop_table("search_config")
    op.drop_column("application", "ip_rate_limit_exempt")
    op.drop_column("application", "rate_limit")


def upgrade_ingest():
    pass


def downgrade_ingest():
    pass


def upgrade_fingerprint():
    pass


def downgrade_fingerprint():
    pass
