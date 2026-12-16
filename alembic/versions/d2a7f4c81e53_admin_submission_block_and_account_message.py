"""admin submission block and account message

Revision ID: d2a7f4c81e53
Revises: c5d1e8f3a920
Create Date: 2026-12-16 12:00:00.000000

application.submissions_disabled: set by hand to refuse submissions made with
an application's key. account.admin_message: set by hand, shown to the account
on its account page until cleared.

Both are metadata-only: a NOT NULL column with a constant default and a
nullable column without one, so neither rewrites the table.
"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "d2a7f4c81e53"
down_revision = "c5d1e8f3a920"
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
            "submissions_disabled",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
    )
    op.add_column("account", sa.Column("admin_message", sa.Text(), nullable=True))


def downgrade_app():
    op.drop_column("account", "admin_message")
    op.drop_column("application", "submissions_disabled")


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
