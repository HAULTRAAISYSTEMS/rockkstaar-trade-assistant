"""Persist estimate basis alongside the estimate it describes."""

VERSION = "0017_earnings_estimate_basis"


def upgrade(conn):
    conn.execute("ALTER TABLE earnings_events ADD COLUMN eps_est_basis TEXT")
    conn.execute("ALTER TABLE earnings_events ADD COLUMN rev_est_basis TEXT")
