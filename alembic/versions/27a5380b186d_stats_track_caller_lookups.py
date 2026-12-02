"""stats_track_caller_lookups

Revision ID: 27a5380b186d
Revises: ced04302a0f4
Create Date: 2026-12-02 12:00:00.000000

Lookups per track and caller per day, in the stats database. The caller is
an account id, or a negative anonymous id for a lookup without a user key.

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
        """
        CREATE TABLE stats_track_caller_lookups (
            date date NOT NULL,
            track_id integer NOT NULL,
            caller_id bigint NOT NULL,
            lookups integer NOT NULL,
            CONSTRAINT stats_track_caller_lookups_pkey
                PRIMARY KEY (date, track_id, caller_id)
        )
        """
    )


def downgrade_stats():
    op.execute("DROP TABLE stats_track_caller_lookups")
