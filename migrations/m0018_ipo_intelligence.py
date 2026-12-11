"""Sourced IPO events and private notification preferences."""
VERSION = "0018_ipo_intelligence"


def upgrade(conn):
    from ipo_intelligence import create_tables, seed_anthropic
    create_tables(conn)
    seed_anthropic(conn)
