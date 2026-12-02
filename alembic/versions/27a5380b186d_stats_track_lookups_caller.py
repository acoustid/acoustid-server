"""stats_track_lookups per caller

Revision ID: 27a5380b186d
Revises: ced04302a0f4
Create Date: 2026-12-02 12:00:00.000000

Counts track lookups per caller as well: an account id, or a negative
anonymous id for a lookup without a user key. The rows already there get
caller 0. The downgrade adds up each track's callers again.

Plain PostgreSQL. How production partitions, compresses and expires this
table is set up outside of this repository.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "27a5380b186d"
down_revision = "ced04302a0f4"
branch_labels = None
depends_on = None


def upgrade(engine_name):
    globals()["upgrade_%s" % engine_name]()


def downgrade(engine_name):
    globals()["downgrade_%s" % engine_name]()


def upgrade_stats():
    op.execute(
        "ALTER TABLE stats_track_lookups ADD COLUMN caller_id bigint NOT NULL DEFAULT 0"
    )
    op.execute(
        """
        ALTER TABLE stats_track_lookups
            DROP CONSTRAINT stats_track_lookups_pkey,
            ADD CONSTRAINT stats_track_lookups_pkey
                PRIMARY KEY (date, track_id, caller_id)
        """
    )


def downgrade_stats():
    op.execute("ALTER TABLE stats_track_lookups DROP CONSTRAINT stats_track_lookups_pkey")
    op.execute(
        """
        WITH merged AS (
            DELETE FROM stats_track_lookups RETURNING date, track_id, lookups
        )
        INSERT INTO stats_track_lookups (date, track_id, lookups)
            SELECT date, track_id, sum(lookups) FROM merged GROUP BY date, track_id
        """
    )
    op.execute("ALTER TABLE stats_track_lookups DROP COLUMN caller_id")
    op.execute(
        """
        ALTER TABLE stats_track_lookups
            ADD CONSTRAINT stats_track_lookups_pkey PRIMARY KEY (date, track_id)
        """
    )
