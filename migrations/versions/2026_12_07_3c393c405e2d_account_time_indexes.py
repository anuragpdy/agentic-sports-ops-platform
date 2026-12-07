"""(account_id, created_at) indexes on deposits and alerts (M4, spec D10).

Revision ID: 3c393c405e2d
Revises: 4e6766ec8b09
Create Date: 2026-12-07 14:09:52.799898

Why: the alert-context window queries filter deposits and alerts by account AND created_at
(src/app/mcp_servers/alert_context/queries.py). With only an account_id index, Postgres reads
every row of the account, then drops those outside the 30-day window. EXPLAIN on dev for a
synthetic 2-year customer (M4 S3 slice 2): deposits read 700 rows to keep 29, alerts 30 to
keep 1. A composite index reads only the window.

Each composite replaces the single-column index: its leading column, account_id, also
serves lookups by account_id alone (foreign-key checks, "all alerts of an account"), so the
old index would be pure write cost.

Order matters: create the new index FIRST, then drop the old one, so there is never a moment
without an account_id index (downgrade mirrors this).

Plain CREATE INDEX runs inside the migration's transaction and blocks writes to the table
while it builds. Fine for local/CI data. A live production table would need
CREATE INDEX CONCURRENTLY, which cannot run inside a transaction (Alembic's
autocommit_block), and DROP INDEX CONCURRENTLY likewise. Revisit in M13/M14.
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "3c393c405e2d"
down_revision: str | Sequence[str] | None = "4e6766ec8b09"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_deposits_account_id_created_at", "deposits", ["account_id", "created_at"], unique=False
    )
    op.create_index(
        "ix_alerts_account_id_created_at", "alerts", ["account_id", "created_at"], unique=False
    )
    op.drop_index("ix_deposits_account_id", table_name="deposits")
    op.drop_index("ix_alerts_account_id", table_name="alerts")


def downgrade() -> None:
    op.create_index("ix_deposits_account_id", "deposits", ["account_id"], unique=False)
    op.create_index("ix_alerts_account_id", "alerts", ["account_id"], unique=False)
    op.drop_index("ix_deposits_account_id_created_at", table_name="deposits")
    op.drop_index("ix_alerts_account_id_created_at", table_name="alerts")
