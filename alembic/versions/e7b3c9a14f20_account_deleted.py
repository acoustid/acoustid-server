"""account deleted

Revision ID: e7b3c9a14f20
Revises: d2a7f4c81e53
Create Date: 2026-12-17 12:00:00.000000

account.deleted: when the account was deleted by `account delete`. A nullable
column without a default, so it does not rewrite the table.
"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "e7b3c9a14f20"
down_revision = "d2a7f4c81e53"
branch_labels = None
depends_on = None


def upgrade(engine_name):
    globals()["upgrade_%s" % engine_name]()


def downgrade(engine_name):
    globals()["downgrade_%s" % engine_name]()


def upgrade_app():
    op.add_column(
        "account", sa.Column("deleted", sa.DateTime(timezone=True), nullable=True)
    )


def downgrade_app():
    op.drop_column("account", "deleted")


def upgrade_ingest():
    pass


def downgrade_ingest():
    pass


def upgrade_fingerprint():
    pass


def downgrade_fingerprint():
    pass


def upgrade_stats():
    pass


def downgrade_stats():
    pass
