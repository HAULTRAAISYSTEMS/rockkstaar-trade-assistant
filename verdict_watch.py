"""Alert when a company's 5-year buy verdict changes because of new filings.

The last verdict per user and company is kept in user_settings. A change is
reported only when the financial evidence behind it changed (a new filing or
model revision). Price-only moves are left to the buy-price alert, so a stock
drifting across a line does not send a message every day. Never raises.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

KEY = "buy_verdict:"


def _evidence(point):
    from dollar_value import target_revision
    return target_revision(point or {})


def evaluate(conn, user, ticker, d, point, *, notify=True):
    """Compare with the stored verdict, notify on an evidence-driven change, store."""
    try:
        from database import get_user_setting, set_user_setting
        evidence = _evidence(point)
        if not evidence or not d or d.get("verdict") in (None, "nodata"):
            return None
        prev_raw = get_user_setting(user, KEY + ticker, None)
        try:
            prev = json.loads(prev_raw) if prev_raw else None
        except (TypeError, ValueError):
            prev = None
        import valuation_alerts as va
        st = va.state(d)
        verdict = st["zone"]
        now = {"verdict": verdict, "label": d.get("verdict_label") if verdict == d["verdict"] else "Research only", "buy_below": d.get("buy_below"),
               "evidence": evidence, "at": datetime.now(timezone.utc).isoformat()}
        changed = bool(prev and prev.get("evidence") != evidence and prev.get("verdict") != verdict)
        if changed and notify:
            _notify(conn, user, ticker, prev, now, point)
        sent = dict((prev or {}).get("sent") or {})
        fired = []
        if prev and notify and (d.get("confidence") or {}).get("level") != "low":
            before = {"zone": prev.get("verdict"), "entry_hit": prev.get("entry_hit"),
                      "compromised": prev.get("compromised"), "fair": prev.get("fair")}
            for ev in va.events(before, st, evidence_changed=prev.get("evidence") != evidence):
                if va.due(ev["kind"], sent):
                    _notify_event(conn, user, ticker, ev, now)
                    sent[ev["kind"]] = now["at"]
                    fired.append(ev)
        now.update({"entry_hit": st["entry_hit"], "compromised": st["compromised"], "fair": st["fair"], "sent": sent})
        if (not prev or prev.get("evidence") != evidence or prev.get("verdict") != verdict
                or prev.get("entry_hit") != st["entry_hit"] or prev.get("compromised") != st["compromised"]):
            set_user_setting(user, KEY + ticker, json.dumps(now))
        return {"changed": changed, "previous": prev, "current": now, "events": fired}
    except Exception as exc:
        logger.info("verdict watch %s: %s", ticker, exc)
        return None


def message(ticker, prev, now, as_of=None):
    title = f"{ticker}: {prev.get('label') or prev['verdict']} → {now['label'] or now['verdict']}"
    body = f"New filed results{f' ({as_of})' if as_of else ''} changed the 5-year buy verdict for {ticker} " \
           f"from {prev.get('label') or prev['verdict']} to {now['label'] or now['verdict']}."
    a, b = prev.get("buy_below"), now.get("buy_below")
    if a and b and abs(a - b) >= .01:
        body += f" The price that clears your hurdle moved from ${a:,.2f} to ${b:,.2f}."
    elif b:
        body += f" It clears your hurdle below ${b:,.2f}."
    return title, body + " Open the Thesis page to see why."


def _notify(conn, user, ticker, prev, now, point):
    title, body = message(ticker, prev, now, (point or {}).get("as_of"))
    url = f"/thesis?ticker={ticker}"
    try:
        import browser_push
        browser_push.send_to_user(int(user), {"title": title, "body": body, "url": url,
                                              "tag": f"verdict-{ticker}"}, conn=conn)
    except Exception as exc:
        # No push setup must not lose the change: keep the inbox entry (same as price alerts).
        logger.debug("verdict push %s: %s", ticker, exc)
        import notify_inbox
        notify_inbox.add("research", title, body, url=url, ticker=ticker, user_id=int(user),
                         key=f"verdict:{ticker}:{now['evidence']}", conn=conn)


def _notify_event(conn, user, ticker, ev, now):
    title = f"{ticker}: {ev['title']}"
    url = f"/thesis?ticker={ticker}"
    day = now["at"][:10]
    try:
        import browser_push
        browser_push.send_to_user(int(user), {"title": title, "body": ev["body"], "url": url,
                                              "tag": f"valuation-{ev['kind']}-{ticker}"}, conn=conn)
    except Exception as exc:
        logger.debug("valuation push %s: %s", ticker, exc)
        import notify_inbox
        notify_inbox.add("research", title, ev["body"] + " Open the Thesis page to see why.", url=url, ticker=ticker,
                         user_id=int(user), key=f"valuation:{ticker}:{ev['kind']}:{day}", conn=conn)


def watchers(conn, ticker):
    rows = conn.execute("SELECT DISTINCT w.user_id AS user_id FROM watchlists w JOIN watchlist_stocks s "
                        "ON s.watchlist_id = w.id WHERE UPPER(s.ticker) = ?", (ticker.upper(),)).fetchall()
    return [int(r["user_id"]) for r in rows]


def sweep(conn, ticker):
    """After new filings: re-decide for everyone watching this company."""
    import buy_decision
    import intrinsic_research as research
    from database import get_user_setting
    full = research.latest(conn, ticker)
    if not full:
        return 0
    sent = 0
    for user in watchers(conn, ticker):
        try:
            points = research.apply_quality(conn, user, research.cached(conn, [ticker]))
            point = points.get(ticker)
            if not point:
                continue
            try:
                h = buy_decision.hurdle(get_user_setting(user, buy_decision.HURDLE_SETTING, None))
            except ValueError:
                h = buy_decision.HURDLE_DEFAULT
            d = buy_decision.decide(point=point,
                                    full=full, hurdle_rate=h)
            if (d.get("confidence") or {}).get("level") == "low":
                continue    # Low-confidence directions are shown on the page, not sent as alerts
            out = evaluate(conn, user, ticker, d, point)
            sent += bool(out and out["changed"])
        except Exception as exc:
            logger.info("verdict sweep %s user %s: %s", ticker, user, exc)
    return sent
