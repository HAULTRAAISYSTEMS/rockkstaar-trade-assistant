"""Earnings scanner: schedule, detected results, scan log and IR feeds."""

VERSION = "0013_earnings_scanner"


def upgrade(conn) -> None:
    import earnings_scanner
    earnings_scanner.ensure_tables(conn)
