"""lookup stats tables

Revision ID: d0dc7670508f
Revises: eb96f6c46723
Create Date: 2026-12-01 12:00:00.000000

The lookup statistics, in the stats database, moved there from the app
database. No foreign keys, since application and account are not in that
database, and no id columns: every primary key starts with the date, so the
tables can be partitioned by it. stats_user_agents is renamed to
stats_ua_lookups.

Plain PostgreSQL. How production partitions, compresses and expires these
tables is set up outside of this repository.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "d0dc7670508f"
down_revision = "eb96f6c46723"
branch_labels = None
depends_on = None


def upgrade(engine_name):
    globals()["upgrade_%s" % engine_name]()


def downgrade(engine_name):
    globals()["downgrade_%s" % engine_name]()


def upgrade_stats():
    op.execute(
        """
        CREATE TABLE stats_lookups (
            date date NOT NULL,
            hour integer NOT NULL,
            application_id integer NOT NULL,
            count_nohits integer DEFAULT 0 NOT NULL,
            count_hits integer DEFAULT 0 NOT NULL,
            CONSTRAINT stats_lookups_pkey PRIMARY KEY (date, hour, application_id)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX stats_lookups_idx_application_id_date
            ON stats_lookups (application_id, date)
        """
    )
    op.execute(
        """
        CREATE TABLE stats_user_lookups (
            date date NOT NULL,
            account_id integer NOT NULL,
            application_id integer NOT NULL,
            count_hits integer DEFAULT 0 NOT NULL,
            count_nohits integer DEFAULT 0 NOT NULL,
            CONSTRAINT stats_user_lookups_pkey
                PRIMARY KEY (date, account_id, application_id)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE stats_track_lookups (
            date date NOT NULL,
            track_id integer NOT NULL,
            lookups bigint NOT NULL,
            CONSTRAINT stats_track_lookups_pkey PRIMARY KEY (date, track_id)
        ) WITH (fillfactor = 80)
        """
    )
    op.execute(
        """
        CREATE TABLE stats_ua_lookups (
            date date NOT NULL,
            application_id integer NOT NULL,
            user_agent text NOT NULL,
            ip text NOT NULL,
            count integer DEFAULT 0 NOT NULL,
            CONSTRAINT stats_ua_lookups_pkey
                PRIMARY KEY (date, application_id, user_agent, ip)
        )
        """
    )


def downgrade_stats():
    op.execute("DROP TABLE stats_ua_lookups")
    op.execute("DROP TABLE stats_track_lookups")
    op.execute("DROP TABLE stats_user_lookups")
    op.execute("DROP TABLE stats_lookups")
