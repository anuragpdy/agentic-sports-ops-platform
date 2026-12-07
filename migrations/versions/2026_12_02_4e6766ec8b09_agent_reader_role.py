"""agent_reader role: the read-only database login for agent tools (M4, spec D4).

Revision ID: 4e6766ec8b09
Revises: c318440307dc
Create Date: 2026-12-02 12:04:55.937346

Postgres roles belong to the whole server, not to one database, so dev and test share this
role. The migration therefore:
- creates the role only if it is missing, as NOLOGIN with no password. Switching login on and
  setting the password is done once per server by hand (or by a CI step), never here, so no
  password is ever in git;
- refuses to continue if an existing role has powers that would bypass its grants;
- owns only THIS database's grants. Downgrade revokes them and never drops the role, because
  another database on the same server may still use it.
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "4e6766ec8b09"
down_revision: str | Sequence[str] | None = "c318440307dc"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# The four tables an investigator may read. Everything else (cases, alert_labels,
# alembic_version, any future table) is denied by default: nothing is granted.
READABLE_TABLES = "accounts, deposits, bets, alerts"

# Postgres has no CREATE ROLE IF NOT EXISTS. The EXCEPTION branch covers a race: two
# databases on the same server migrating at once, both seeing "missing".
CREATE_ROLE_IF_MISSING = """
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'agent_reader') THEN
        BEGIN
            CREATE ROLE agent_reader NOLOGIN;
        EXCEPTION WHEN duplicate_object THEN
            NULL;
        END;
    END IF;
END
$$
"""

# A pre-existing role with these powers would make every GRANT/REVOKE below meaningless
# (e.g. membership in pg_read_all_data reads alert_labels whatever we revoke). Fail loudly
# and let a human fix the role, rather than silently "fixing" a server-wide role.
REFUSE_UNSAFE_ROLE = """
DO $$
BEGIN
    IF EXISTS (
        SELECT FROM pg_roles
        WHERE rolname = 'agent_reader'
          AND (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls)
    ) THEN
        RAISE EXCEPTION 'agent_reader has powers it must not have '
            '(superuser, createrole, createdb, replication or bypassrls); fix the role by hand';
    END IF;
    IF EXISTS (
        SELECT FROM pg_auth_members m
        JOIN pg_roles r ON r.oid = m.member
        WHERE r.rolname = 'agent_reader'
    ) THEN
        RAISE EXCEPTION 'agent_reader is a member of another role, which could bypass its '
            'grants (e.g. pg_read_all_data); fix the role by hand';
    END IF;
END
$$
"""


def upgrade() -> None:
    op.execute(CREATE_ROLE_IF_MISSING)
    op.execute(REFUSE_UNSAFE_ROLE)
    # Defaults applied when agent_reader LOGS IN (not after SET ROLE). They are defaults a
    # session could change, so they are a safety net; the GRANTs are the real wall.
    op.execute("ALTER ROLE agent_reader SET default_transaction_read_only = on")
    op.execute("ALTER ROLE agent_reader SET statement_timeout = '5s'")
    op.execute("GRANT USAGE ON SCHEMA public TO agent_reader")
    op.execute(f"GRANT SELECT ON {READABLE_TABLES} TO agent_reader")
    # Never granted, but explicit: the answer key is closed to the agent and to everyone
    # by default (PUBLIC), so a later careless GRANT ... TO PUBLIC is the only way in.
    op.execute("REVOKE ALL ON alert_labels FROM agent_reader, PUBLIC")


def downgrade() -> None:
    # This database's grants only. The role and its login settings stay: they are
    # server-wide and another database (dev or test) may still use them.
    op.execute("REVOKE ALL ON ALL TABLES IN SCHEMA public FROM agent_reader")
    op.execute("REVOKE USAGE ON SCHEMA public FROM agent_reader")
