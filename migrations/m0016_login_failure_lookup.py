"""Index the small time window used during sign-in and failure cleanup."""

VERSION = "0016_login_failure_lookup"


def upgrade(conn):
    from login_throttle import _create_tables

    _create_tables(conn)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_login_failures_scope_time "
                 "ON login_failures (scope, failed_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_login_failures_time ON login_failures (failed_at)")
