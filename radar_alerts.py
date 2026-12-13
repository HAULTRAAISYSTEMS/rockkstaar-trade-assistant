"""Radar alert log and performance: every alert, what happened after it.

Each alert Radar delivers is written here with the state at detection (price,
relative volume, spread, catalyst, five-pillar score, session, the price when
the news was published when known). While the alert is under an hour old its
symbol stays on the scanner's fast re-quote list, and the prices Radar sees
afterwards fill the checkpoints at 1, 5, 15, 30 and 60 minutes plus the
highest and lowest price reached.

Honesty rules for the numbers:
  * No look-ahead: a checkpoint is filled only from a price observed at or
    after that minute, never interpolated back.
  * No survivorship: alerts are never dropped; a checkpoint Radar could not
    price (halted, delisted, feed down) stays empty and is counted as missing.
  * Costs: simulated results subtract the spread at detection (a round trip
    pays about one full spread) and a slippage allowance (RADAR_SLIPPAGE_PCT,
    default 0.25% per round trip). Losing alerts count the same as winners.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

CHECKPOINTS = (1, 5, 15, 30, 60)          # minutes
TRACK_SECONDS = 61 * 60
FALSE_BREAKOUT_PEAK = 2.0                 # % : never got this far above the alert price …
SLIPPAGE_PCT = float(os.environ.get("RADAR_SLIPPAGE_PCT", "0.25") or 0.25)


def _create_tables(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS radar_alert_log (
            id TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            kind TEXT NOT NULL,
            mode TEXT,
            symbol TEXT NOT NULL,
            title TEXT,
            at_epoch REAL NOT NULL,
            session TEXT,
            detected_at REAL,
            price REAL,
            news_price REAL,
            news_published TEXT,
            news_id TEXT,
            latency_s REAL,
            rvol REAL,
            spread_pct REAL,
            catalyst TEXT,
            catalyst_score INTEGER,
            pillar_score INTEGER,
            outcomes TEXT,
            max_price REAL,
            min_price REAL,
            done INTEGER DEFAULT 0
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS radar_alert_log_user ON radar_alert_log (user_id, at_epoch)")


def ensure_tables(conn) -> None:
    from database import ensure_schema
    ensure_schema(conn, "radar_alert_log", ["radar_alert_log", "radar_alert_log_user"], _create_tables)


def _db(conn=None):
    if conn is not None:
        return conn, False
    from database import get_db
    return get_db(), True


_COLS = ("id, user_id, kind, mode, symbol, title, at_epoch, session, detected_at, price, news_price, news_published, "
         "news_id, latency_s, rvol, spread_pct, catalyst, catalyst_score, pillar_score, outcomes, max_price, "
         "min_price, done")


def _row(r) -> dict:
    d = dict(zip([c.strip() for c in _COLS.split(",")], r))
    try:
        d["outcomes"] = json.loads(d["outcomes"] or "{}")
    except ValueError:
        d["outcomes"] = {}
    d["done"] = bool(d["done"])
    return d


def record(*, user_id: int, kind: str, symbol: str, price, at: float, mode: str | None = None, title: str = "",
           session: str | None = None, detected_at: float | None = None, news: dict | None = None,
           rvol=None, spread_pct=None, catalyst: str | None = None, catalyst_score=None, pillar_score=None,
           key: str = "", conn=None) -> bool:
    """One delivered alert. Idempotent on (user, key)."""
    if not price:
        return False
    news = news or {}
    aid = hashlib.sha1(f"{user_id}|{key or kind + symbol + str(int(at))}".encode()).hexdigest()[:24]
    conn, owns = _db(conn)
    try:
        ensure_tables(conn)
        conn.execute(f"INSERT INTO radar_alert_log ({_COLS}) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                     "ON CONFLICT (id) DO NOTHING",
                     (aid, int(user_id), kind, mode, symbol, title[:200], float(at), session,
                      detected_at or at, float(price), news.get("price"), news.get("published_at"), news.get("id"),
                      news.get("latency_s"), rvol, spread_pct, catalyst, catalyst_score, pillar_score, "{}",
                      float(price), float(price), 0))
        conn.commit()
        return True
    except Exception as exc:
        logger.debug("radar alert log: %s", exc)
        return False
    finally:
        if owns:
            conn.close()


def open_alerts(now: float, conn=None) -> list[dict]:
    conn, owns = _db(conn)
    try:
        ensure_tables(conn)
        rows = conn.execute(f"SELECT {_COLS} FROM radar_alert_log WHERE done=0 AND at_epoch >= ?",
                            (now - TRACK_SECONDS - 600,)).fetchall()
        return [_row(r) for r in rows]
    finally:
        if owns:
            conn.close()


def tracked_symbols(now: float, conn=None) -> set[str]:
    return {a["symbol"] for a in open_alerts(now, conn)}


def update(prices: dict[str, float], now: float, conn=None) -> int:
    """Fill checkpoints and the high/low from prices observed now. Returns rows changed."""
    conn, owns = _db(conn)
    changed = 0
    try:
        ensure_tables(conn)
        for a in open_alerts(now, conn):
            age = now - a["at_epoch"]
            p = prices.get(a["symbol"])
            out = dict(a["outcomes"])
            hi, lo = a["max_price"], a["min_price"]
            if p:
                hi, lo = max(hi or p, p), min(lo or p, p)
                for m in CHECKPOINTS:
                    k = str(m)
                    # First observed price at or after the checkpoint, within 2 minutes of it.
                    if k not in out and m * 60 <= age <= m * 60 + 120:
                        out[k] = round((p / a["price"] - 1) * 100, 2)
            done = age >= TRACK_SECONDS
            if done:
                for m in CHECKPOINTS:
                    out.setdefault(str(m), None)          # never priced: missing, not dropped
            if out != a["outcomes"] or hi != a["max_price"] or lo != a["min_price"] or done:
                conn.execute("UPDATE radar_alert_log SET outcomes=?, max_price=?, min_price=?, done=? WHERE id=?",
                             (json.dumps(out), hi, lo, int(done), a["id"]))
                changed += 1
        conn.commit()
        return changed
    finally:
        if owns:
            conn.close()


def history(user_id: int, limit: int = 100, conn=None) -> list[dict]:
    conn, owns = _db(conn)
    try:
        ensure_tables(conn)
        rows = conn.execute(f"SELECT {_COLS} FROM radar_alert_log WHERE user_id=? ORDER BY at_epoch DESC LIMIT ?",
                            (int(user_id), int(limit))).fetchall()
        out = []
        for r in rows:
            a = _row(r)
            a["max_gain_pct"] = round((a["max_price"] / a["price"] - 1) * 100, 2) if a["price"] else None
            a["max_loss_pct"] = round((a["min_price"] / a["price"] - 1) * 100, 2) if a["price"] else None
            out.append(a)
        return out
    finally:
        if owns:
            conn.close()


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return round(sum(xs) / len(xs), 2) if xs else None


def stats(user_id: int, conn=None, *, slippage_pct: float | None = None) -> dict:
    """Finished alerts grouped by catalyst, scanner and session."""
    slip = SLIPPAGE_PCT if slippage_pct is None else slippage_pct
    done = [a for a in history(user_id, 2000, conn) if a["done"]]

    def summarize(group: list[dict]) -> dict:
        n = len(group)
        r15 = [a["outcomes"].get("15") for a in group]
        r60 = [a["outcomes"].get("60") for a in group]
        priced = [x for x in r15 if x is not None]
        costs = [(a["spread_pct"] or 0) + slip for a in group]
        net15 = [x - c for x, c in zip(r15, costs) if x is not None]
        false = [a for a in group if (a["max_gain_pct"] or 0) < FALSE_BREAKOUT_PEAK
                 and a["outcomes"].get("15") is not None and a["outcomes"]["15"] < 0]
        lat = [a["latency_s"] for a in group if a.get("latency_s") is not None]
        return {"alerts": n, "priced_15m": len(priced), "missing_15m": n - len(priced),
                "avg": {m: _mean([a["outcomes"].get(str(m)) for a in group]) for m in CHECKPOINTS},
                "avg_net_15m": _mean(net15),
                "win_rate_15m": round(sum(1 for x in priced if x > 0) / len(priced), 2) if priced else None,
                "avg_max_gain": _mean([a["max_gain_pct"] for a in group]),
                "avg_max_loss": _mean([a["max_loss_pct"] for a in group]),
                "false_breakout_rate": round(len(false) / n, 2) if n else None,
                "avg_news_latency_s": _mean(lat), "avg_60m": _mean(r60)}

    def by(key):
        groups: dict[str, list] = {}
        for a in done:
            groups.setdefault(a.get(key) or "unknown", []).append(a)
        return {k: summarize(v) for k, v in sorted(groups.items(), key=lambda kv: -len(kv[1]))}
    return {"overall": summarize(done), "by_catalyst": by("catalyst"), "by_mode": by("mode"),
            "by_session": by("session"), "by_kind": by("kind"),
            "costs": {"slippage_pct": slip, "spread": "spread at detection, one full spread per round trip"},
            "method": "Checkpoints use the first price Radar observed at or after each minute (no look-ahead). "
                      "Alerts are never removed; unpriced checkpoints are counted as missing. "
                      "Past alert results are evidence, not a forecast."}
