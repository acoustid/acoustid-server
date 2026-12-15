"""index submission_result.fingerprint_id

Revision ID: c5d1e8f3a920
Revises: 27a5380b186d
Create Date: 2026-12-15 05:00:00.000000

Splitting an AcoustID moves fingerprints to a new track, and the
submission_result rows of those fingerprints have to follow them, because a
split leaves no track.new_id redirect. Finding them needs this index; the
*_source tables only reach submissions that carried an MBID or metadata.

submission_result is ~900M rows. In production build it by hand with
CREATE INDEX CONCURRENTLY first; the migration skips an existing index.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "c5d1e8f3a920"
down_revision = "27a5380b186d"
branch_labels = None
depends_on = None


def upgrade(engine_name):
    globals()["upgrade_%s" % engine_name]()


def downgrade(engine_name):
    globals()["downgrade_%s" % engine_name]()


def upgrade_app():
    pass


def downgrade_app():
    pass


def upgrade_ingest():
    op.create_index(
        "submission_result_idx_fingerprint_id",
        "submission_result",
        ["fingerprint_id"],
        if_not_exists=True,
    )


def downgrade_ingest():
    op.drop_index(
        "submission_result_idx_fingerprint_id", table_name="submission_result"
    )


def upgrade_fingerprint():
    pass


def downgrade_fingerprint():
    pass


def upgrade_stats():
    pass


def downgrade_stats():
    pass
