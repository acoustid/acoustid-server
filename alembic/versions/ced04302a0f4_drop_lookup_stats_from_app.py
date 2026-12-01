"""drop the lookup stats tables from the app database

Revision ID: ced04302a0f4
Revises: eb96f6c46723
Create Date: 2026-12-01 12:00:00.000000

The lookup statistics are in the stats database now (alembic/stats). This is
applied separately from the release that switches to it, once the copied
rows are verified. The downgrade recreates the tables empty.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "ced04302a0f4"
down_revision = "eb96f6c46723"
branch_labels = None
depends_on = None


def upgrade(engine_name):
    globals()["upgrade_%s" % engine_name]()


def downgrade(engine_name):
    globals()["downgrade_%s" % engine_name]()


def upgrade_app():
    op.execute("DROP TABLE stats_user_agents")
    op.execute("DROP TABLE stats_track_lookups")
    op.execute("DROP TABLE stats_user_lookups")
    op.execute("DROP TABLE stats_lookups")


def downgrade_app():
    op.execute(
        """
        CREATE TABLE stats_lookups (
            id serial NOT NULL,
            date date NOT NULL,
            hour integer NOT NULL,
            application_id integer NOT NULL,
            count_nohits integer DEFAULT 0 NOT NULL,
            count_hits integer DEFAULT 0 NOT NULL,
            CONSTRAINT stats_lookups_pkey PRIMARY KEY (id),
            CONSTRAINT stats_lookups_fk_application_id
                FOREIGN KEY (application_id) REFERENCES application (id)
        )
        """
    )
    op.execute("CREATE INDEX stats_lookups_idx_date ON stats_lookups (date)")
    op.execute(
        """
        CREATE UNIQUE INDEX stats_lookups_idx_date_hour_application_id
            ON stats_lookups (date, hour, application_id)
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
                PRIMARY KEY (date, account_id, application_id),
            CONSTRAINT stats_user_lookups_fk_account_id
                FOREIGN KEY (account_id) REFERENCES account (id),
            CONSTRAINT stats_user_lookups_fk_application_id
                FOREIGN KEY (application_id) REFERENCES application (id)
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
        CREATE TABLE stats_user_agents (
            id serial NOT NULL,
            date date NOT NULL,
            application_id integer NOT NULL,
            user_agent varchar NOT NULL,
            ip varchar NOT NULL,
            count integer DEFAULT 0 NOT NULL,
            CONSTRAINT stats_user_agents_pkey PRIMARY KEY (id),
            CONSTRAINT stats_user_agents_fk_application_id
                FOREIGN KEY (application_id) REFERENCES application (id)
        )
        """
    )
    op.execute("CREATE INDEX stats_user_agents_idx_date ON stats_user_agents (date)")
    op.execute(
        """
        CREATE UNIQUE INDEX stats_user_agents_idx_date_application_id_user_agent_ip
            ON stats_user_agents (date, application_id, user_agent, ip)
        """
    )


def upgrade_ingest():
    pass


def downgrade_ingest():
    pass


def upgrade_fingerprint():
    pass


def downgrade_fingerprint():
    pass
