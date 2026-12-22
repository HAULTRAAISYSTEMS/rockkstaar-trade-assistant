"""Offline company lookup from the SEC's public ticker list (about 10,000 listed companies).

The outside symbol service (Finnhub) can miss a company, rank a short ticker like DE below unrelated matches, or be rate limited or
unconfigured. This directory answers from the SEC's own list with no key and no cost, so a typed ticker or company name always
finds its company. It loads once in the background and never blocks a search; until it is ready the search simply returns nothing
from here and the other source answers as before.
"""
from __future__ import annotations

import logging
import re
import threading
import time

logger = logging.getLogger(__name__)
_URL = "https://www.sec.gov/files/company_tickers.json"
_SYMBOL = re.compile(r"[A-Z][A-Z0-9]{0,5}(\.[A-Z])?")
_ROWS: list | None = None            # [(symbol, name, lower name)] in the SEC's own order (largest companies first)
_lock = threading.Lock()
_state = {"loading": False, "failed_at": 0.0}
_RETRY_AFTER = 300


def build(data) -> list:
    """Index the SEC file ({"0": {"ticker", "title"}, ...}); share classes use a dot (BRK-B -> BRK.B)."""
    rows, seen = [], set()
    values = data.values() if isinstance(data, dict) else data
    for entry in values:
        sym = str((entry or {}).get("ticker") or "").upper().strip().replace("-", ".")
        title = str((entry or {}).get("title") or "").strip()
        if not _SYMBOL.fullmatch(sym) or sym in seen:
            continue
        seen.add(sym)
        name = title.title()[:60]
        rows.append((sym, name, name.lower()))
    return rows


def set_rows(data) -> None:
    global _ROWS
    _ROWS = build(data)


def ready() -> bool:
    return _ROWS is not None


def _fetch():
    try:
        import requests
        resp = requests.get(_URL, timeout=15, headers={"User-Agent": "HAULTRA-AI/1.0 contact@haultra.ai"})
        if resp.status_code == 200:
            set_rows(resp.json())
            return
        raise RuntimeError(f"SEC tickers {resp.status_code}")
    except Exception as exc:
        logger.warning("company directory unavailable: %s", exc)
        _state["failed_at"] = time.time()
    finally:
        _state["loading"] = False


def ensure_loaded() -> None:
    """Start the one background download when needed. Never waits."""
    if _ROWS is not None:
        return
    with _lock:
        if _state["loading"] or time.time() - _state["failed_at"] < _RETRY_AFTER:
            return
        try:                                     # reuse the list the fundamentals engine already downloaded
            import fundamentals_engine as fe
            if fe._edgar_tickers_cache:
                set_rows(fe._edgar_tickers_cache)
                return
        except Exception:
            pass
        _state["loading"] = True
    threading.Thread(target=_fetch, name="company-directory", daemon=True).start()


def search(q: str, limit: int = 12) -> list:
    """Exact ticker first, then tickers starting with the text, then companies with a name word starting with it."""
    q = (q or "").strip()
    ensure_loaded()
    if not q or _ROWS is None:
        return []
    up = q.upper().replace(" ", "")
    ql = q.lower()
    exact, prefix, named = [], [], []
    word = re.compile(r"(^|[^a-z0-9])" + re.escape(ql)) if len(ql) >= 2 else None
    for sym, name, low in _ROWS:
        if sym == up:
            exact.append((sym, name))
        elif " " not in q and sym.startswith(up):
            prefix.append((sym, name))
        elif word and word.search(low):
            named.append((sym, name))
    prefix.sort(key=lambda r: len(r[0]))           # stable: the SEC's size order breaks ties
    out = []
    for sym, name in exact + prefix + named:
        out.append({"symbol": sym, "name": name, "type": "Stock"})
        if len(out) >= limit:
            break
    return out
