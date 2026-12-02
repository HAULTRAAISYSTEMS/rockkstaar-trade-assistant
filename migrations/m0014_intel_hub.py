"""Intelligence Hub: event log and dated, sourced snapshots."""

VERSION = "0014_intel_hub"


def upgrade(conn) -> None:
    import intel_hub
    intel_hub.ensure_tables(conn)
