"""IPO intelligence, source provenance, private calendar scopes and notifications."""
from datetime import date, datetime, time, timedelta, timezone
import json
from pathlib import Path
import re
from zoneinfo import ZoneInfo

import dollar_value
import intrinsic_value as iv

ET = ZoneInfo("America/New_York")
LEADS = (30, 14, 7, 1)
DISCOUNTS = (10, 20, 30, 40)
KINDS = {"ipo": "IPO", "unlock": "Share unlock", "offering": "Equity offering", "insider": "Insider sale"}
TICKER = re.compile(r"[A-Z][A-Z0-9.-]{0,9}")


def create_tables(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS ipo_events (
        id TEXT PRIMARY KEY, ticker TEXT NOT NULL, kind TEXT NOT NULL, filed TEXT NOT NULL,
        accession TEXT NOT NULL, payload TEXT NOT NULL)""")
    conn.execute("CREATE INDEX IF NOT EXISTS ipo_events_ticker ON ipo_events(ticker, filed)")
    conn.execute("""CREATE TABLE IF NOT EXISTS ipo_filing_checks (
        accession TEXT PRIMARY KEY, checked_at TEXT NOT NULL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS ipo_market_evidence (
        ticker TEXT PRIMARY KEY, payload TEXT NOT NULL, observed_at TEXT NOT NULL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS ipo_discount_state (
        user_id INTEGER NOT NULL, ticker TEXT NOT NULL, discount INTEGER NOT NULL,
        inside INTEGER NOT NULL, sequence INTEGER NOT NULL,
        PRIMARY KEY(user_id,ticker,discount))""")


def save_events(conn, events):
    for event in events:
        event_id = f"{event['cik']}:{event['kind']}:{event['key']}"
        conn.execute(
            """INSERT INTO ipo_events(id,ticker,kind,filed,accession,payload) VALUES(?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET filed=excluded.filed,accession=excluded.accession,payload=excluded.payload
               WHERE excluded.filed >= ipo_events.filed""",
            (event_id, event["ticker"], event["kind"], event["filed"], event["accession"],
             json.dumps({**event, "id": event_id})),
        )


def seed_anthropic(conn):
    path = Path(__file__).with_name("data") / "ant_prospectus_events.json"
    save_events(conn, json.loads(path.read_text(encoding="utf-8")))


def prefs(user):
    from database import get_user_setting
    try:
        data = json.loads(get_user_setting(user, "ipo_alerts", "{}") or "{}")
        return normalize_prefs(data)
    except (TypeError, ValueError):
        return {"leads": [], "discount": None}


def normalize_prefs(data):
    if not isinstance(data, dict) or set(data) - {"leads", "discount"}:
        raise ValueError("Choose unlock reminders and a valuation discount.")
    leads, discount = data.get("leads", []), data.get("discount")
    if not isinstance(leads, list) or any(type(x) is not int or x not in LEADS for x in leads):
        raise ValueError("Reminder options are 30, 14, 7 and 1 days.")
    if discount is not None and (type(discount) is not int or discount not in DISCOUNTS):
        raise ValueError("Discount options are 10%, 20%, 30% and 40%.")
    return {"leads": [x for x in LEADS if x in leads], "discount": discount}


def scope_tickers(user):
    from database import get_user_tracked_tickers
    import schwab_account_preferences as schwab_prefs
    import wealth_ledger
    import wealth_store

    manual = set()
    books = {}
    for tx in wealth_store.list_transactions(user):
        books.setdefault(tx["portfolio_id"], []).append(tx)
    for book in books.values():
        manual.update(wealth_ledger.build(book).positions)
    preferences = schwab_prefs.get_preferences(user)
    for row in wealth_store.list_broker_snapshots(user):
        if preferences.get(row["account_key"], {}).get("include_wealth", True):
            manual.update(
                str(h.get("ticker") or h.get("symbol") or "").upper()
                for h in row["snapshot"].get("holdings", []) if iv.positive(h.get("shares") or h.get("quantity"))
            )
    return set(get_user_tracked_tickers(user)), {t for t in manual if TICKER.fullmatch(t)}


def _session(day, step):
    from exchange_schedule import is_trading_day
    while day:
        trading = is_trading_day(day)
        if trading is None:
            return None
        if trading:
            return day
        day += timedelta(days=step)


def resolve_date(event, releases, today):
    rule = event.get("rule")
    if not rule:
        return event
    fallback = _session(iv.day(rule["backstop"]), -1) if rule.get("backstop") else None
    anchor = iv.day(releases.get(rule["period"]))
    candidate = None
    if anchor and anchor <= today:
        if rule["basis"] == "trading":
            candidate = anchor
            for _ in range(rule["days"]):
                candidate = _session(candidate + timedelta(days=1), 1) if candidate else None
        else:
            candidate = _session(anchor + timedelta(days=rule["days"]), 1)
    use_fallback = bool(fallback and candidate and fallback < candidate)
    if use_fallback:
        from exchange_schedule import EARLY_CLOSES
        close = "13:00" if fallback.strftime("%m-%d") in EARLY_CLOSES.get(fallback.year, ()) else "16:00"
        return {**event, "day": fallback.isoformat(), "timing": close, "status": "confirmed",
                "date_note": "Immediately after the contractual backstop session closes"}
    if candidate:
        return {**event, "day": candidate.isoformat(), "status": "confirmed",
                "date_note": "Calculated from a verified earnings release and the exchange calendar"}
    return {**event, "day": None, "timing": None, "deadline": fallback.isoformat() if fallback else None}


def risk(event, market, valuation):
    """Transparent weighted model. Core evidence is mandatory."""
    shares = iv.positive(event.get("shares"))
    public_float = iv.positive(market.get("float"))
    volume = iv.positive(market.get("adv"))
    exposure = shares / public_float if shares and public_float else None
    days_volume = shares / volume if shares and volume else None
    factors = []

    def add(name, weight, value, detail):
        factors.append({"name": name, "weight": weight, "points": round(weight * min(1, max(0, value)), 1)
                        if value is not None else None, "detail": detail})

    add("Shares vs. public float", 35, exposure / .50 if exposure is not None else None,
        f"{exposure:.1%} of latest reported float" if exposure is not None else "Eligible share count or public float unavailable")
    add("Average daily volume", 25, days_volume / 15 if days_volume is not None else None,
        f"{days_volume:.1f} average trading days of volume" if days_volume is not None else "Comparable trading volume unavailable")
    measures = valuation.get("measures") or {}
    margin = iv.number(measures.get("margin_of_safety"))
    add("Intrinsic valuation", 15, -margin / .50 if margin is not None else None,
        f"{margin:+.1%} modeled margin of safety" if margin is not None else "Supported intrinsic price comparison unavailable")
    insider = iv.number(market.get("insider"))
    add("Insider ownership", 10, insider / .45 if insider is not None else None,
        f"{insider:.1%} reported insider ownership" if insider is not None else "Insider ownership unavailable")
    performance = iv.number(market.get("return"))
    add("Recent price performance", 8, abs(performance) / .35 if performance is not None else None,
        f"{performance:+.1%} across available recent completed sessions" if performance is not None else "Comparable recent prices unavailable")
    quality = market.get("quality")
    add("Filed fundamentals", 7, 1 - quality / 100 if quality is not None else None,
        f"{quality:.0f}/100 filing score" if quality is not None else "Filing score unavailable")
    covered = sum(row["weight"] for row in factors if row["points"] is not None)
    score = (round(100 * sum(row["points"] or 0 for row in factors) / covered)
             if event["kind"] == "unlock" and exposure is not None and days_volume is not None else None)
    level = None if score is None else "Low" if score < 25 else "Moderate" if score < 50 else "High" if score < 75 else "Extreme"
    return {"score": score, "level": level, "coverage": covered, "factors": factors, "float_pct": exposure,
            "volume_days": days_volume, "provisional": covered < 100 or event.get("share_basis") == "up to"}


def brief(event, risk_view, valuation):
    impact = {
        "unlock": "Existing holders become eligible to sell. Review equity-award settlement and conversions separately for any impact on share count.",
        "ipo": "A listing creates public trading. Review primary proceeds, selling shareholders, and the post-offering share count.",
        "offering": ("The filing describes issuer shares. Check the final issuance and use of proceeds."
                     if event.get("new_shares") else "The filing describes a sale by existing holders. Review the final terms for any concurrent issuance."),
        "insider": "Form 4 reports a past transaction. Compare it with the holder’s remaining stake and any disclosed trading plan.",
    }[event["kind"]]
    pressure = (f"{risk_view['level']} modeled selling-pressure risk." if risk_view["level"]
                else "Selling-pressure risk cannot be quantified from the available float, volume, and eligibility data.")
    margin = (valuation.get("measures") or {}).get("margin_of_safety")
    value = (f"The supported intrinsic comparison shows a {margin:+.1%} margin of safety."
             if margin is not None else "Wait for a supported intrinsic comparison before evaluating an entry.")
    return [event["evidence"], impact, pressure + " Eligibility gives holders a choice about when and whether to sell.",
            value, "Monitor amendments, actual Form 4 sales, spreads and volume around the event, and the next filed share count."]


def _market(conn, tickers, today):
    if not tickers:
        return {}
    marks = ",".join("?" for _ in tickers)
    return {row["ticker"]: {**json.loads(row["payload"]), "observed_at": row["observed_at"]} for row in conn.execute(
        f"SELECT * FROM ipo_market_evidence WHERE ticker IN ({marks})", tuple(tickers))
        if iv.recent(row["observed_at"], today, 7)}


def calendar(conn, user, *, ticker=None, scope="all", start=None, end=None, level=None,
             kind=None, company="", today=None, quotes=None, scope_resolver=scope_tickers):
    from ipo_filings import sec_url
    import intrinsic_research
    today = today or datetime.now(ET).date()
    watch, portfolio = scope_resolver(user)
    strict_dates = bool(start or end)
    start, end = start or today - timedelta(days=30), end or today + timedelta(days=366)
    rows = conn.execute("SELECT payload FROM ipo_events WHERE ticker = ? ORDER BY filed DESC LIMIT 120", (ticker,)) if ticker else conn.execute(
        "SELECT payload FROM ipo_events ORDER BY filed DESC LIMIT 600")
    items = [json.loads(row["payload"]) for row in rows]
    if kind in (None, "insider"):
        sql = """SELECT * FROM insider_trades WHERE side='S' AND filed_at >= ? AND filed_at <= ?"""
        args = [start.isoformat(), end.isoformat()]
        if ticker:
            sql += " AND ticker = ?"
            args.append(ticker)
        for row in conn.execute(sql + " ORDER BY filed_at DESC LIMIT 500", args):
            if sec_url(row["source_url"]):
                items.append(dict(id="insider:" + row["id"], kind="insider", ticker=row["ticker"],
                                  issuer=row["issuer"], day=row["filed_at"], status="disclosed",
                                  filed=row["filed_at"], shares=iv.positive(row["shares"]), share_basis="sold",
                                  groups=[row["role"]] if row["role"] else [], url=row["source_url"],
                                  evidence=f"{row['owner'] or 'Reporting holder'} reported an open-market sale dated {row['trade_date']}."))
    query = company.casefold()
    exact_symbol = query and any(e["ticker"].casefold() == query for e in items)
    wanted = watch if scope == "watchlist" else portfolio if scope == "portfolio" else None
    items = [event for event in items if (wanted is None or event["ticker"] in wanted)
             and (not kind or event["kind"] == kind) and (not ticker or event["ticker"] == ticker)
             and (not query or query == event["ticker"].casefold()
                  or not exact_symbol and query in (event.get("issuer") or "").casefold())]
    symbols = sorted({event["ticker"] for event in items})
    evidence = _market(conn, symbols, today)
    close_quotes = {symbol: {"price": market["price"], "as_of": market["price_as_of"],
                             "source": market.get("price_source") or "Daily market history"}
                    for symbol, market in evidence.items() if iv.positive(market.get("price"))}
    close_quotes.update(quotes or {})
    points = intrinsic_research.apply_quality(conn, user, intrinsic_research.cached(conn, symbols, close_quotes, today=today))
    confirmed_results = {}
    for symbol in {event["ticker"] for event in items if event.get("rule")}:
        # Verified SEC ingest can still attach a calendar estimate to a
        # result. Only a dateline or the company's own RSS publication date
        # can start a legal eligibility clock.
        results = {}
        for row in conn.execute("""SELECT period_end,data FROM earnings_results
              WHERE ticker = ? AND verified = 1""", (symbol,)):
            data = json.loads(row["data"] or "{}")
            released = data.get("public_release_date")
            if released and not data.get("preliminary_results"):
                results.setdefault(row["period_end"], set()).add(released)
        confirmed_results[symbol] = {period: next(iter(dates)) for period, dates in results.items() if len(dates) == 1}
    out = []
    for event in items:
        event = resolve_date(event, confirmed_results.get(event["ticker"], {}), today)
        day = iv.day(event.get("day"))
        if day and not start <= day <= end:
            continue
        if not day and (strict_dates or event["kind"] not in ("ipo", "unlock") or iv.day(event.get("filed")) < today - timedelta(days=400)):
            continue
        market = evidence.get(event["ticker"], {})
        point = points.get(event["ticker"], {})
        valuation = point.get("dollar_value") or dollar_value.describe(point)
        if valuation["price"] is None:
            valuation["price"] = market.get("price")
            valuation["quote_as_of"] = market.get("price_as_of")
        risk_view = risk(event, market, valuation)
        if level and (risk_view["level"] or "Unrated") != level:
            continue
        event["countdown"] = (day - today).days if day and event["status"] == "confirmed" and day >= today else None
        when = datetime.combine(day, time.fromisoformat(event["timing"]), ET) if day and event.get("timing") else None
        event["at"] = when.isoformat() if when and event["status"] == "confirmed" else None
        event["date_label"] = f"{event['day']} · {event['timing']} ET" if when else event.get("day")
        event["risk"], event["valuation"] = risk_view, valuation
        event["market"] = market
        event["date_note"] = event.get("date_note") or None
        event["watchlist"], event["portfolio"] = event["ticker"] in watch, event["ticker"] in portfolio
        event["brief"] = brief(event, risk_view, valuation)
        out.append(event)
    return sorted(out, key=lambda event: (not event.get("day"), event.get("day") or "", event["ticker"], event["id"]))[:160]
