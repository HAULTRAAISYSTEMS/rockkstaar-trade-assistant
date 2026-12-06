"""Fill the Live Research feed for one ticker on demand.

The 5-minute runner only sweeps a short list of tickers, so filtering the feed
to anything else (ADSK) showed nothing at all. When a ticker filter comes back
empty, this pulls that company's latest headlines and SEC filings through the
same review-only ingestion the runner uses. Items land as `incoming`: they show
in Breaking Sources as unreviewed, attributed source headlines and wait in
Research Triage for review like everything else. Nothing is published here.
"""
from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait

logger = logging.getLogger(__name__)

TICKER_WINDOW_HOURS = 168      # one ticker: a week, so a quiet weekend isn't "nothing"
FEED_WINDOW_HOURS = 24
TICKER_LONG_WINDOW_HOURS = 720  # fallback: the newest filing is often 2-4 weeks old
REFRESH_EVERY_S = 15 * 60      # per ticker
WAIT_S = 8.0                   # the page answers within this; the rest lands for the next poll

_POOL = ThreadPoolExecutor(max_workers=3, thread_name_prefix="lr-ondemand")
_LOCK = threading.Lock()
_LAST: dict[str, float] = {}
_RUNNING: dict[str, object] = {}
_RESULT: dict[str, dict] = {}   # last refresh per ticker, for the API's diagnostics


def last_result(ticker: str):
    return _RESULT.get(str(ticker or '').upper())


def sec_filings_url(ticker: str) -> str:
    return f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={ticker}&type=&dateb=&owner=include&count=40"


def refresh_ticker(ticker: str, conn=None) -> dict:
    """Ingest the ticker's latest provider headlines and SEC filings as incoming
    (review-only) items. Returns the ingest summary."""
    from database import get_db
    import live_research_search as search
    from live_research_ingestion import ingest
    from live_research_runner import _admin_actor

    ticker = str(ticker or "").strip().upper()
    owns = conn is None
    conn = conn or get_db()
    try:
        _t, company = search.resolve_company(ticker)
        company = company or ticker
        items = []
        for fetch in (search._provider_items, search._sec_items):
            try:
                items.extend(fetch(ticker, company))
            except Exception as exc:
                logger.info("on-demand %s for %s failed: %s", fetch.__name__, ticker, exc)
        summary = ingest(items, _admin_actor(conn), conn)
        conn.commit()
        _RESULT[ticker] = {"at": time.time(), "fetched": len(items), **summary}
        return summary
    except Exception as exc:
        _RESULT[ticker] = {"at": time.time(), "error": f"{type(exc).__name__}: {exc}"[:200]}
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        if owns:
            conn.close()


def ensure_fresh(ticker: str, wait_s: float = WAIT_S, refresh=None) -> bool:
    """Start a refresh for this ticker unless one ran in the last 15 minutes,
    and wait up to wait_s for it. True when a refresh finished in time."""
    ticker = str(ticker or "").strip().upper()
    if not ticker:
        return False
    refresh = refresh or refresh_ticker
    with _LOCK:
        fut = _RUNNING.get(ticker)
        if fut is None or fut.done():
            if time.time() - _LAST.get(ticker, 0) < REFRESH_EVERY_S:
                return False
            _LAST[ticker] = time.time()
            fut = _POOL.submit(refresh, ticker)
            _RUNNING[ticker] = fut
    done, _ = wait([fut], timeout=wait_s)
    if not done:
        return False
    try:
        fut.result()
    except Exception as exc:
        logger.info("on-demand research refresh failed for %s: %s", ticker, exc)
        return False
    return True


def watchlist_sweep_tickers(limit: int = 60, conn=None) -> list[str]:
    """Tickers people actually follow (personal and custom watchlists, not the
    automatic setup buckets), most-followed first."""
    from database import get_db, DEFAULT_WATCHLISTS
    owns = conn is None
    conn = conn or get_db()
    try:
        marks = ",".join("?" for _ in DEFAULT_WATCHLISTS)
        rows = conn.execute(
            "SELECT UPPER(ws.ticker) AS t, COUNT(*) AS n FROM watchlist_stocks ws "
            "JOIN watchlists wl ON wl.id = ws.watchlist_id "
            f"WHERE wl.name NOT IN ({marks}) AND ws.ticker IS NOT NULL AND ws.ticker <> '' "
            "GROUP BY UPPER(ws.ticker) ORDER BY n DESC, t ASC LIMIT ?",
            (*DEFAULT_WATCHLISTS, int(limit))).fetchall()
        return [str(r["t"]) for r in rows]
    except Exception as exc:
        logger.info("watchlist sweep tickers unavailable: %s", exc)
        return []
    finally:
        if owns:
            conn.close()


def rotating_slice(tickers: list[str], size: int = 10, now: float | None = None) -> list[str]:
    """A different `size` tickers each 5-minute run, so every followed ticker is
    covered within a few runs without one run calling the provider 60 times."""
    if len(tickers) <= size:
        return list(tickers)
    chunks = (len(tickers) + size - 1) // size
    i = int((now if now is not None else time.time()) // 300) % chunks
    return tickers[i * size:(i + 1) * size]
