"""Index valuation history and batched portfolio reads in the shared snapshot store."""

VERSION = "0015_intrinsic_value"


def upgrade(conn):
    import intel_hub

    intel_hub.ensure_tables(conn)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_intel_snapshot_history "
                 "ON intel_snapshots (kind, ticker, created_ts DESC)")
