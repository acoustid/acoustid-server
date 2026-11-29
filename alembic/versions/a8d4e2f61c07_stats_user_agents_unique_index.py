"""stats_user_agents unique index on (date, application_id, user_agent, ip)

Revision ID: a8d4e2f61c07
Revises: f4c2a7e19b83
Create Date: 2026-11-29 18:00:00.000000

The upsert in update_user_agent_stats has always depended on this index, but
no migration created it. Production has it, created by hand under this name
and with these columns in this order, so there it is stamped, not run.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "a8d4e2f61c07"
down_revision = "f4c2a7e19b83"
branch_labels = None
depends_on = None


def upgrade(engine_name):
    globals()["upgrade_%s" % engine_name]()


def downgrade(engine_name):
    globals()["downgrade_%s" % engine_name]()


def upgrade_app():
    op.create_index(
        "stats_user_agents_idx_date_application_id_user_agent_ip",
        "stats_user_agents",
        ["date", "application_id", "user_agent", "ip"],
        unique=True,
    )


def downgrade_app():
    op.drop_index(
        "stats_user_agents_idx_date_application_id_user_agent_ip",
        table_name="stats_user_agents",
    )


def upgrade_ingest():
    pass


def downgrade_ingest():
    pass


def upgrade_fingerprint():
    pass


def downgrade_fingerprint():
    pass
