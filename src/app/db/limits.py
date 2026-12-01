"""Time limits for one-off database commands (migrations, the simulator's writer).

One place, so every command that changes the schema or bulk-writes data fails the same way
instead of hanging. (The /ready probe has its own, much shorter limit in Settings.)
"""

# Give up connecting after this long instead of hanging on an unreachable host.
CONNECT_TIMEOUT_SECONDS = 10

# A schema change or bulk load needs a strong lock. If a long query holds the table, waiting
# forever would also block every query queued behind us; failing after 5 s and retrying
# later is safer. SET LOCAL: applies only to the current transaction (and appears in
# `alembic upgrade --sql` output too).
LOCK_TIMEOUT_SQL = "SET LOCAL lock_timeout = '5s'"
