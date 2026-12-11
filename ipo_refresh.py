"""Bounded refresh for SEC prospectuses and quote evidence on the existing cron."""
from datetime import datetime, timedelta, timezone
import json
import logging
from time import monotonic

import requests

import ipo_intelligence as ipo
from ipo_filings import extract, filing_url
from intrinsic_value import number, positive, recent

log = logging.getLogger(__name__)
FORMS = ("424B4", "424B5", "S-1", "S-1/A", "F-1", "F-1/A")
AGENT = {"User-Agent": "Tradestaar SEC research research@tradestaar.com"}
MAX_DOCUMENT = 12 * 1024 * 1024


def _request(url, get, *, params=None):
    with get(url, params=params, headers=AGENT, timeout=(3, 8), stream=True, allow_redirects=False) as response:
        response.raise_for_status()
        if response.status_code != 200:
            raise ValueError("Unexpected SEC response")
        body = bytearray()
        for chunk in response.iter_content(65536):
            body.extend(chunk)
            if len(body) > MAX_DOCUMENT:
                raise ValueError("SEC response exceeded size bound")
        return body.decode("utf-8", "replace")


def _checked(conn, key):
    return conn.execute("SELECT checked_at FROM ipo_filing_checks WHERE accession = ?", (key,)).fetchone()


def _mark(conn, key, now):
    conn.execute("""INSERT INTO ipo_filing_checks(accession,checked_at) VALUES(?,?)
                    ON CONFLICT(accession) DO UPDATE SET checked_at=excluded.checked_at""", (key, now.isoformat()))


def _filings(cik, source, identity, today):
    if str(source.get("cik", "")).lstrip("0") != str(cik).lstrip("0"):
        return
    ticker, issuer = identity
    symbols = source.get("tickers") or []
    if ticker and symbols and ticker not in symbols:
        return
    if not ticker and len(symbols) == 1 and ipo.TICKER.fullmatch(symbols[0]):
        ticker = symbols[0]
    recent_filings = source.get("filings", {}).get("recent", {})
    for form, filed, accession, document in zip(*(recent_filings.get(k, ()) for k in
            ("form", "filingDate", "accessionNumber", "primaryDocument"))):
        if form not in FORMS or not recent(filed, today, 400):
            continue
        url = filing_url(cik, accession, document)
        if url:
            yield dict(ticker=ticker, issuer=issuer, cik=str(int(cik)), form=form, filed=filed, accession=accession, url=url)


def discovery(conn, now, get, *, ticker_limit=8, filing_limit=12):
    from insider_feed import parse_atom
    if (last := _checked(conn, "ipo:discover")) and datetime.fromisoformat(last["checked_at"]) > now - timedelta(hours=2):
        return 0
    start = monotonic()
    today = now.astimezone(ipo.ET).date()
    registry = json.loads(_request("https://www.sec.gov/files/company_tickers_exchange.json", get))
    identities = {}
    for cik, issuer, ticker, exchange in registry["data"]:
        if ipo.TICKER.fullmatch(ticker or "") and exchange:
            identities.setdefault(str(cik), []).append((ticker, issuer))
    tracked = {r["t"] for r in conn.execute("SELECT DISTINCT ticker AS t FROM watchlist_stocks")}
    known = sorted({str(cik) for cik, items in identities.items() if any(t in tracked for t, _ in items)})
    pivot = (int(now.timestamp()) // 7200 * 3) % len(known) if known else 0
    issuers = list(dict.fromkeys(["2130357", *(known[pivot:] + known[:pivot])[:2]]))
    for form in ("424B4", "424B5", "S-1", "F-1"):
        try:
            feed = _request("https://www.sec.gov/cgi-bin/browse-edgar", get,
                            params={"action": "getcurrent", "type": form, "count": 40, "output": "atom"})
            discovered = [str(int(row["cik"])) for row in parse_atom(feed) if not _checked(conn, row["accession"])]
            issuers.extend(list(dict.fromkeys(discovered))[:2])
        except (ValueError, requests.RequestException) as exc:
            log.info("IPO SEC feed %s: %s", form, type(exc).__name__)
    processed = 0
    for cik in list(dict.fromkeys(issuers))[:ticker_limit]:
        if processed >= filing_limit or monotonic() - start >= 50:
            break
        try:
            source = json.loads(_request(f"https://data.sec.gov/submissions/CIK{int(cik):010}.json", get))
            candidates = identities.get(cik, [])
            if len(candidates) > 1:
                continue  # An IPO document must resolve to the right share class.
            identity = candidates[0] if candidates else ("", source.get("name") or f"SEC issuer {cik}")
            for filing in _filings(cik, source, identity, today):
                if processed >= filing_limit or monotonic() - start >= 50:
                    break
                if _checked(conn, filing["accession"]):
                    continue
                try:
                    events = extract(_request(filing["url"], get), filing)
                except (ValueError, requests.RequestException) as exc:
                    log.info("IPO SEC filing %s: %s", filing["accession"], type(exc).__name__)
                    continue
                ipo.save_events(conn, [e for e in events if e["ticker"] or e["kind"] == "ipo"])
                _mark(conn, filing["accession"], now)
                processed += 1
                conn.commit()
        except (ValueError, requests.RequestException, KeyError, TypeError) as exc:
            log.info("IPO submissions %s: %s", cik, type(exc).__name__)
    _mark(conn, "ipo:discover", now)
    conn.commit()
    return processed


def market_snapshot(ticker, now):
    from database import get_fundamentals_cache
    from market_data import fetch_chart_bars
    from opportunity_engine import get_fundamentals_sync
    from data_fetcher import _yahoo_sym

    bars, meta = fetch_chart_bars(ticker, "1d", "3mo")
    rows = []
    for stamp, close, volume in zip((bars or {}).get("timestamps", []), (bars or {}).get("closes", []),
                                    (bars or {}).get("volumes", [])):
        stamp = positive(stamp)
        session = datetime.fromtimestamp(stamp, timezone.utc).date() if stamp and stamp < 4e9 else None
        if session and positive(close) and positive(volume):
            rows.append((session, float(close), float(volume)))
    today = now.astimezone(ipo.ET).date()
    rows = sorted({r[0]: r for r in rows if r[0] < today}.values())[-21:]
    fresh = bool(rows and recent(rows[-1][0], today, 7))
    stats = get_fundamentals_sync(ticker, timeout=4)
    identity = stats.get("quote_identity") in (ticker, _yahoo_sym(ticker))
    owner = number(stats.get("insider_pct")) if identity else None
    fund = get_fundamentals_cache(ticker) or {}
    quality = number(fund.get("score_percent"))
    return {"price": rows[-1][1] if fresh else None, "price_as_of": rows[-1][0].isoformat() if fresh else None,
            "price_source": (meta or {}).get("provider"),
            "adv": sum(r[2] for r in rows[-20:]) / len(rows[-20:]) if fresh and len(rows) >= 5 else None,
            "return": rows[-1][1] / rows[0][1] - 1 if fresh and len(rows) >= 5 else None,
            "float": positive(stats.get("float_shares")) if identity else None, "float_source": "Yahoo Finance" if identity else None,
            "insider": owner if owner is not None and 0 <= owner <= 1 else None,
            "quality": quality if quality is not None and 0 <= quality <= 100 else None}


def refresh_market(conn, now, lookup=market_snapshot):
    due = (now - timedelta(hours=18)).isoformat()
    events = conn.execute("""SELECT e.ticker, MAX(e.filed) AS last_filing FROM ipo_events e
        LEFT JOIN ipo_market_evidence m ON m.ticker = e.ticker
        WHERE e.ticker <> '' AND (m.observed_at IS NULL OR m.observed_at < ?)
        GROUP BY e.ticker ORDER BY last_filing DESC LIMIT 4""", (due,)).fetchall()
    for row in events:
        try:
            stats = lookup(row["ticker"], now)
            conn.execute("""INSERT INTO ipo_market_evidence(ticker,payload,observed_at) VALUES(?,?,?)
            ON CONFLICT(ticker) DO UPDATE SET payload=excluded.payload,observed_at=excluded.observed_at""",
                         (row["ticker"], json.dumps(stats), now.isoformat()))
            conn.commit()
        except Exception:
            log.exception("IPO market evidence for %s", row["ticker"])


def deliver(conn, now, *, preference=ipo.prefs, scopes=ipo.scope_tickers, quote_lookup=None, inbox=None):
    import intrinsic_research
    import notify_inbox
    from wealth_service import default_price_lookup
    inbox, quote_lookup = inbox or notify_inbox.add, quote_lookup or default_price_lookup
    today = now.astimezone(ipo.ET).date()
    users = conn.execute("SELECT DISTINCT user_id FROM user_settings WHERE key = 'ipo_alerts'").fetchall()
    sent = 0
    for row in users:
        user = row["user_id"]
        settings = preference(user)
        if not settings["leads"] and settings["discount"] is None:
            continue
        try:
            watch, held = scopes(user)
            tracked = watch | held
            if not tracked:
                continue
            if settings["leads"]:
                items = ipo.calendar(conn, user, start=today, end=today + timedelta(days=30), kind="unlock",
                                     today=today, scope_resolver=lambda _: (watch, held))
                for event in items:
                    if event["ticker"] not in tracked or event["countdown"] not in settings["leads"]:
                        continue
                    days = event["countdown"]
                    sent += bool(inbox("ipo", f"{event['ticker']} unlock in {days} days",
                                      ("Scheduled for " + event["date_label"] + ". Eligibility may be subject to exceptions."),
                                      url=f"/calendar?ipo={event['ticker']}#ipo-intelligence", ticker=event["ticker"],
                                      user_id=user, key=f"ipo:{event['id']}:{event['day']}:{days}", conn=conn, now=now))
            discount = settings["discount"]
            if discount is not None:
                symbols = sorted(tracked)
                points = intrinsic_research.apply_quality(conn, user, intrinsic_research.cached(
                    conn, symbols, quote_lookup(symbols), today=today))
                for ticker, point in points.items():
                    view = point.get("dollar_value") or {}
                    if not view.get("can_alert"):
                        continue
                    target = ipo.dollar_value.target(view["value"], discount * 100)
                    if not target:
                        continue
                    inside = int(view["price"] <= target)
                    previous = conn.execute("""SELECT inside, sequence FROM ipo_discount_state
                         WHERE user_id=? AND ticker=? AND discount=?""", (user, ticker, discount)).fetchone()
                    seq = (previous["sequence"] if previous else 0) + int(bool(inside and (not previous or not previous["inside"])))
                    if inside and (not previous or not previous["inside"]):
                        sent += bool(inbox("ipo", f"{ticker} reached your {discount}% intrinsic discount",
                                          f"Market price ${view['price']:,.2f} · threshold ${target:,.2f}. Review valuation assumptions.",
                                          url=f"/wealth/valuation?ticker={ticker}#dollar-value", ticker=ticker,
                                          user_id=user, key=f"ipo:discount:{ticker}:{discount}:{seq}", conn=conn, now=now))
                    conn.execute("""INSERT INTO ipo_discount_state(user_id,ticker,discount,inside,sequence) VALUES(?,?,?,?,?)
                        ON CONFLICT(user_id,ticker,discount) DO UPDATE SET inside=excluded.inside,sequence=excluded.sequence""",
                                 (user, ticker, discount, inside, seq))
                    conn.commit()
        except Exception:
            conn.rollback()
            log.exception("IPO notifications for user %s", user)
    return sent


def run():
    from database import get_db
    from migration_runner import run_migrations
    now = datetime.now(timezone.utc)
    conn = get_db()
    try:
        run_migrations(conn)
        try:
            checked = discovery(conn, now, requests.get)
        except (ValueError, requests.RequestException, KeyError):
            log.exception("IPO SEC discovery unavailable")
            checked = 0
        refresh_market(conn, now)
        return {"filings_checked": checked, "notifications": deliver(conn, now)}
    finally:
        conn.close()
