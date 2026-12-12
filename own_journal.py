"""Why-I-own-it journal: your reasons, checked against every earnings report.

Each reason is your own words. A reason can be tied to a filed metric rule
(the same metrics and engine as the M.C.F.F. thesis checks), so it is checked
automatically; reasons without a rule are shown for you to judge. The journal
also records the buy signal when you wrote it, so later reviews show what
changed. Stored per user and company in user_settings. Never raises in sweeps.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

import mcff_history as mh

logger = logging.getLogger(__name__)

KEY = "own_journal:"
MAX_REASONS = 6
MAX_REVIEWS = 24


def load(user, ticker):
    from database import get_user_setting
    try:
        raw = get_user_setting(user, KEY + ticker, None)
        return json.loads(raw) if raw else None
    except (TypeError, ValueError):
        return None


def clean_reasons(raw):
    out = []
    for r in (raw or [])[:MAX_REASONS]:
        if not isinstance(r, dict):
            continue
        text = " ".join(str(r.get("text") or "").split())[:240]
        if not text:
            continue
        item = {"text": text}
        rule = mh.clean_checks([{"metric": r.get("metric"), "op": r.get("op"), "value": r.get("value")}])
        if rule:
            item["rule"] = rule[0]
        out.append(item)
    return out


def save(user, ticker, reasons, decision=None, *, now=None):
    from database import set_user_setting
    clean = clean_reasons(reasons)
    if not clean:
        raise ValueError("Write at least one reason you own it.")
    prev = load(user, ticker) or {}
    d = decision or {}
    entry = prev.get("entry") or {
        "at": (now or datetime.now(timezone.utc)).isoformat(),
        "price": d.get("price"), "verdict": d.get("verdict_label"), "central": d.get("central"),
        "cents": d.get("cents_central"), "expected": d.get("expected"),
    }
    journal = {"reasons": clean, "entry": entry, "reviews": prev.get("reviews") or []}
    set_user_setting(user, KEY + ticker, json.dumps(journal))
    return journal


def review(journal, fund, decision=None):
    """Each reason's status today: holding, broken, or yours to judge."""
    rules = [r["rule"] for r in journal.get("reasons") or [] if r.get("rule")]
    results = iter(mh.run_checks(rules, fund))
    rows, broken = [], 0
    for r in journal.get("reasons") or []:
        row = {"text": r["text"], "status": "judge", "rule": None}
        if r.get("rule"):
            res = next(results)
            row.update(rule=res["rule"], actual=res["actual_fmt"], period_end=res.get("period_end"),
                       status="unknown" if res["ok"] is None else ("holding" if res["ok"] else "broken"))
            broken += row["status"] == "broken"
        rows.append(row)
    d = decision or {}
    entry = journal.get("entry") or {}
    return {"rows": rows, "broken": broken, "period_end": mh.metrics(fund)["period_end"],
            "then": entry, "now": {"price": d.get("price"), "verdict": d.get("verdict_label"),
                                   "central": d.get("central"), "cents": d.get("cents_central"),
                                   "expected": d.get("expected")},
            "reviews": list(reversed(journal.get("reviews") or []))[:6]}


def record_review(user, ticker, journal, result, *, now=None):
    """Append a review when a new fiscal period arrives; returns newly broken reasons."""
    from database import set_user_setting
    period = result.get("period_end")
    reviews = journal.get("reviews") or []
    if not period or (reviews and reviews[-1].get("period_end") == period):
        return []
    before = {r["text"]: r["status"] for r in (reviews[-1]["rows"] if reviews else [])}
    newly = [r["text"] for r in result["rows"] if r["status"] == "broken" and before.get(r["text"]) != "broken"]
    reviews.append({"at": (now or datetime.now(timezone.utc)).isoformat(), "period_end": period,
                    "rows": [{"text": r["text"], "status": r["status"], "actual": r.get("actual")} for r in result["rows"]],
                    "verdict": result["now"].get("verdict")})
    journal["reviews"] = reviews[-MAX_REVIEWS:]
    set_user_setting(user, KEY + ticker, json.dumps(journal))
    return newly


def owners(conn, ticker):
    rows = conn.execute("SELECT user_id FROM user_settings WHERE key = ?", (KEY + ticker,)).fetchall()
    return [int(r["user_id"]) for r in rows]


def notify_broken(conn, user, ticker, broken, period):
    title = f"{ticker}: a reason you own it just broke"
    body = (f"The {period} results broke {len(broken)} of your reasons for owning {ticker}: "
            + "; ".join(f"“{b}”" for b in broken[:3]) + ". Review your thesis before deciding anything.")
    url = f"/thesis?ticker={ticker}#oj-slot"
    try:
        import browser_push
        browser_push.send_to_user(int(user), {"title": title, "body": body, "url": url,
                                              "tag": f"journal-{ticker}"}, conn=conn)
    except Exception:
        import notify_inbox
        notify_inbox.add("research", title, body, url=url, ticker=ticker, user_id=int(user),
                         key=f"journal:{ticker}:{period}", conn=conn)
    return title, body


def sweep(conn, ticker, fund):
    """After new filings: review every journal for this company; alert on newly broken reasons."""
    sent = 0
    for user in owners(conn, ticker):
        try:
            j = load(user, ticker)
            if not j:
                continue
            result = review(j, fund)
            newly = record_review(user, ticker, j, result)
            if newly:
                notify_broken(conn, user, ticker, newly, result["period_end"])
                sent += 1
        except Exception as exc:
            logger.info("journal sweep %s user %s: %s", ticker, user, exc)
    return sent
