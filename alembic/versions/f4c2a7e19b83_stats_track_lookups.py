"""stats_track_lookups

Revision ID: f4c2a7e19b83
Revises: c5d8e1f3a702
Create Date: 2026-11-29 12:00:00.000000

"""

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "f4c2a7e19b83"
down_revision = "c5d8e1f3a702"
branch_labels = None
depends_on = None


def upgrade(engine_name):
    globals()["upgrade_%s" % engine_name]()


def downgrade(engine_name):
    globals()["downgrade_%s" % engine_name]()


def upgrade_app():
    op.create_table(
        "stats_track_lookups",
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("track_id", sa.Integer(), nullable=False),
        sa.Column("lookups", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint(
            "date", "track_id", name=op.f("stats_track_lookups_pkey")
        ),
    )
    op.execute("ALTER TABLE stats_track_lookups SET (fillfactor = 80)")


def downgrade_app():
    op.drop_table("stats_track_lookups")


def upgrade_ingest():
    pass


def downgrade_ingest():
    pass


def upgrade_fingerprint():
    pass


def downgrade_fingerprint():
    pass
