"""Firm-level analyst actions. Imported opinions stay separate from valuation."""
import hashlib
import os
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from globe_intelligence import number

PROVIDER = "Financial Modeling Prep"


def _timestamp(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return (parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
    except ValueError:
        return None


def _link(value):
    value = str(value or "")
    try:
        url = urlsplit(value)
        return value if url.scheme == "https" and url.hostname and not url.username else ""
    except ValueError:
        return ""


def events(ticker, grades, targets):
    result = {}
    for row in grades:
        action = str(row.get("action") or "").lower().strip()
        when = _timestamp(row.get("date"))
        firm = str(row.get("gradingCompany") or "").strip()
        old, new = row.get("previousGrade"), row.get("newGrade")
        if action not in ("upgrade", "downgrade") or not when or not firm or not new or new == old:
            continue
        old = str(old).strip() if old else None
        change = f"{old} → {new}" if old else str(new)
        key = (ticker, firm.casefold(), when.date().isoformat(), action, str(new).casefold())
        result[key] = {"action": action, "firm": firm, "description": change,
                       "when": when, "url": ""}
    for row in targets:
        when = _timestamp(row.get("publishedDate"))
        firm = str(row.get("analystCompany") or "").strip()
        target = number(row.get("priceTarget"))
        prior = number(row.get("priorPriceTarget", row.get("previousPriceTarget")))
        if not when or not firm or target is None or target <= 0:
            continue
        # FMP's news rows often contain only the newly published target.
        # Use an explicit raise/cut from the attributed headline when the prior
        # target is absent. Never infer a revision from the current stock quote.
        headline = str(row.get("newsTitle") or "")
        if prior is None:
            amounts = re.search(r"\bto\s+\$([\d,.]+)\s+from\s+\$([\d,.]+)", headline, re.I)
            if amounts and number(amounts[1].replace(",", "")) == target:
                prior = number(amounts[2].rstrip(".").replace(",", ""))
        if prior is not None and prior > 0:
            direction = "raise" if target > prior else "cut" if target < prior else None
        else:
            prior = None
            direction = _target_direction(headline)
        if not direction:
            continue
        change = f"{prior:,.2f} → {target:,.2f} per share" if prior else f"{target:,.2f} per share (prior target unavailable)"
        key = (ticker, firm.casefold(), when.date().isoformat(), "target", target)
        result[key] = {"action": f"target {direction}", "firm": firm, "description": change,
                       "when": when, "url": _link(row.get("newsURL"))}
    return [{**event, "key": "analyst:" + hashlib.sha256(repr(key).encode()).hexdigest()[:24]}
            for key, event in sorted(result.items(), key=lambda pair: pair[1]["when"])]


def _target_direction(headline):
    for pattern, direction in (
        (r"(?:raises?|raised|boosts?|lifts?|hikes?|increases?)", "raise"),
        (r"(?:cuts?|lowers?|lowered|trims?|reduces?|reduced)", "cut"),
    ):
        if re.search(rf"\b{pattern}\b(?:\s+[\w.'’&-]+){{0,3}}\s+\b(?:price target|target price)\b", headline, re.I):
            return direction
        if re.search(rf"\b(?:price target|target price)\s+(?:(?:was|is)\s+)?{pattern}\b", headline, re.I):
            return direction
    return None


def configured():
    return bool(os.getenv("FMP_API_KEY", "").strip())


def scan(conn, *, now=None, fetch=None, add=None, push=None, get=None, put=None):
    from database import get_setting, set_setting
    from fundamentals_engine import _fmp_get
    from inbox_feeds import watch_by_user, _followers
    from notify_inbox import add as inbox_add

    if fetch is None and not configured():
        return 0
    now = now or datetime.now(timezone.utc)
    fetch, add, push = fetch or _fmp_get, add or inbox_add, push or _push
    get, put = get or get_setting, put or set_setting
    followers = _followers(watch_by_user(conn, personal_only=True))
    symbols = sorted(t for t in followers if re.fullmatch(r"[A-Z][A-Z0-9.-]{0,9}", t))
    status = "No watchlist symbols"
    delivered = 0
    if symbols:
        try:
            cursor = int(get("analyst_actions_cursor") or 0) % len(symbols)
        except (ValueError, TypeError):
            cursor = 0
        try:
            batch_size = max(1, min(int(os.getenv("TRADESTAAR_ANALYST_BATCH_SIZE", "2")), 20))
        except ValueError:
            batch_size = 2
        batch = (symbols[cursor:] + symbols[:cursor])[:batch_size]
        succeeded = set()
        for ticker in batch:
            data = []
            for endpoint in ("grades", "price-target-news"):
                rows = fetch(endpoint, params={"limit": 30}, ticker=ticker)
                if isinstance(rows, list):
                    succeeded.add(endpoint)
                    rows = [r for r in rows[:100] if isinstance(r, dict) and r.get("symbol") == ticker]
                data.append(rows if isinstance(rows, list) else [])
            for event in events(ticker, *data):
                if not now - timedelta(hours=36) <= event["when"] <= now:
                    continue
                title = f"{ticker} · {event['firm']} · {event['action'].capitalize()}"
                body = f"{event['description']} · {PROVIDER} · {event['when'].strftime('%Y-%m-%d %H:%M UTC')}"
                url = event["url"] or f"/research?ticker={ticker}"
                for user in set(followers[ticker]):
                    if add("analyst", title, body, url=url, ticker=ticker, user_id=user,
                           severity="watch", key=event["key"], conn=conn, now=now):
                        delivered += 1
                        push(user, {"title": title, "body": body, "url": "/notifications",
                                    "tag": event["key"]}, conn=conn, record=False)
        put("analyst_actions_cursor", str((cursor + len(batch)) % len(symbols)))
        status = {0: "Provider unavailable or plan access missing", 1: "Partial provider coverage",
                  2: "Receiving rating and target data"}[len(succeeded)]
    put("analyst_actions_status", f"{status} · {now.strftime('%Y-%m-%d %H:%M UTC')}")
    return delivered


def run_once():
    from database import get_db
    if configured():
        conn = get_db()
        try:
            scan(conn)
        finally:
            conn.close()


def _push(user, payload, *, conn, record=False):
    from browser_push import _is_quiet, get_settings, send_to_user

    if os.getenv("BROWSER_PUSH_ENABLED", "1").lower() in {"0", "false", "no", "off"}:
        return
    prefs = get_settings(user, conn=conn)
    if prefs["enabled"] and prefs["devices"] and not _is_quiet(prefs, datetime.now(timezone.utc)):
        send_to_user(user, payload, conn=conn, record=record)
