"""Intelligence Hub endpoints and the consumers that need Wealth Architect.

Installed from inside ``create_wealth_blueprint`` because the M.C.F.F.
evaluator (``mcff_for``) and the ledgers live there. No new pages: these feed
panels on pages that already exist (Earnings Center, Holdings, Command
Center, Next Dollar).
"""
from __future__ import annotations

import logging
import os
import re
from datetime import datetime, timedelta, timezone

from flask import jsonify, request

import intel_hub as hub

logger = logging.getLogger(__name__)
_TK = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")


def _clean(t: str) -> str | None:
    t = (t or "").upper().strip()
    return t if _TK.match(t) else None


def _db():
    from database import get_db
    c = get_db()
    hub.ensure_tables(c)
    return c


def budget_left(user_id: int) -> float:
    """What is left of the user's daily AI limit (shared with M.C.F.F. research)."""
    import database as _db
    import wealth_store
    from zoneinfo import ZoneInfo
    et = datetime.now(ZoneInfo("America/New_York"))
    midnight = et.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    try:
        cap = float(_db.get_user_setting(user_id, "mcff_ai_cap", "1.00") or 1.0)
    except (TypeError, ValueError):
        cap = 1.0
    try:
        spent = wealth_store.ai_spend_since(user_id, midnight)
    except Exception:
        spent = 0.0
    return max(0.0, cap - spent)


def _client():
    import anthropic
    return anthropic.Anthropic(api_key=os.environ.get("ANTHROPIC_API_KEY", ""), timeout=40.0, max_retries=0)


def research_users(conn, ticker: str) -> list[int]:
    try:
        rows = conn.execute("SELECT DISTINCT user_id FROM wa_research WHERE ticker = ?", (ticker.upper(),)).fetchall()
        return [int(dict(r)["user_id"]) for r in rows]
    except Exception:
        return []


def thesis_for(conn, user_id: int, ticker: str, *, qs: list | None = None, v2: dict | None = None,
               status: str | None = None) -> dict:
    """Thesis status from what the app already holds for this user and company."""
    import wealth_store
    hist = wealth_store.mcff_history(user_id, ticker)
    research = wealth_store.get_research(user_id, ticker) or {}
    if qs is None:
        q = hub.quarters(ticker, conn=conn, background=True)
        qs = (q or {}).get("quarters") or []
    result = hub.latest_result(conn, ticker)
    checks = (v2 or {}).get("checks")
    if checks is None:
        stored = hub.get_snapshot(conn, ticker, "thesis", "latest", user_id=user_id)
        checks = ((stored or {}).get("data") or {}).get("checks")
    st = status or (hist[-1].get("status") if hist else None)
    out = hub.thesis_status(qs=qs, mcff_hist=hist, mcff_status=st, checks=checks, result=result,
                            has_thesis=bool(research.get("thesis_checks") or research.get("thesis")))
    out["checks"] = checks or []
    return out


def evidence(user_id: int, tickers: list[str]) -> dict:
    """Per-ticker thesis, latest verified earnings and red flags, from cached
    hub data only (never a fresh SEC download inside a ranking request)."""
    out = {}
    try:
        conn = _db()
    except Exception:
        return out
    try:
        for t in tickers:
            try:
                q = hub.quarters(t, conn=conn, background=True)
                qs = (q or {}).get("quarters") or []
                res = hub.latest_result(conn, t)
                out[t] = {"thesis": thesis_for(conn, user_id, t, qs=qs), "red_flags": hub.red_flags(qs)[:3],
                          "earnings": {"label": res.get("fiscal_label"), "eps": res["compare"].get("eps_verdict"),
                                       "rev": res["compare"].get("rev_verdict")} if res else None}
            except Exception as exc:
                logger.debug("intel evidence %s: %s", t, exc)
    finally:
        conn.close()
    return out


def install(bp, *, uid, mcff_for, ledgers_for):
    """Routes + the M.C.F.F./thesis consumer, bound to Wealth Architect."""

    # ── consumer: a verified release reassesses every investor who follows it ──
    def reassess_on_earnings(conn, ev):
        import mcff_history
        import notify_inbox
        import wealth_store
        t, p = ev["ticker"], ev["payload"]
        users = research_users(conn, t)
        if not users:
            return
        is_filing = ev["kind"] == "filing.verified"
        label = (p.get("label", "SEC disclosure") + " · " + p.get("filed", "")) if is_filing else (p.get("fiscal_label") or "latest quarter")
        q = ((hub.get_snapshot(conn, t, "quarters", "latest") or {}).get("data") or {}) if is_filing else (hub.quarters(t, conn=conn) or {})
        qs = hub.with_release(q.get("quarters") or [], hub.latest_result(conn, t))
        for u in users:
            try:
                before = wealth_store.mcff_history(u, t)
                m = mcff_for(u, t, record=f"{'filing' if is_filing else 'earnings'} {label} ({p.get('source') or 'filing'})", force=True)
                after = wealth_store.mcff_history(u, t)
                prev = before[-1] if before else None
                cur = after[-1] if after else None
                if cur is None:
                    continue
                why = mcff_history.explain(prev, cur)
                hub.publish(conn, "mcff.reassessed", t, f"{ev['id']}", {
                    "fiscal_label": label, "status": cur.get("status"), "previous": (prev or {}).get("status"),
                    "changed": why["changed"], "summary": f"{t} M.C.F.F. after {label}: {why['summary']}",
                    "why": why["why"], "review_required": bool((m.get("v2") or {}).get("review", {}).get("due")),
                    "source_url": p.get("url") if is_filing else None}, user_id=u)
                th = thesis_for(conn, u, t, qs=qs, v2=m.get("v2"), status=cur.get("status"))
                old = hub.get_snapshot(conn, t, "thesis", "latest", user_id=u)
                hub.put_snapshot(conn, t, "thesis", "latest", th, sources=[{"name": "M.C.F.F. record"},
                                 *(q.get("sources") or [])], as_of=label, confidence=th["confidence"], user_id=u)
                was = ((old or {}).get("data") or {}).get("status")
                if was != th["status"]:
                    hub.publish(conn, "thesis.changed", t, f"{ev['id']}", {"from": was, "to": th["status"],
                                "reasons": th["reasons"]}, user_id=u)
                if why["changed"] or th["status"] in ("Broken", "Weakening") or (m.get("v2") or {}).get("review", {}).get("due"):
                    notify_inbox.add("research", f"{t}: thesis {th['status'].lower()} after {label}",
                                     why["summary"] + (" " + th["reasons"][0] if th["reasons"] else ""),
                                     url=f"/fundamentals?ticker={t}&tab=mcff", ticker=t,
                                     severity="danger" if th["status"] == "Broken" else ("watch" if th["status"] == "Weakening" else "info"),
                                     user_id=u, key=f"intel|{ev['id']}|{u}", conn=conn)
            except Exception as exc:
                logger.warning("intel reassess %s user %s: %s", t, u, exc)

    hub.register("earnings.verified", reassess_on_earnings, name="mcff_reassess")
    hub.register("filing.verified", reassess_on_earnings, name="mcff_reassess")

    # ── Earnings Center: report dossier ──
    @bp.get("/api/intel/dossier/<ticker>")
    def intel_dossier(ticker):
        t = _clean(ticker)
        if not t:
            return jsonify({"ok": False, "error": "Unknown ticker."}), 404
        u = uid()
        conn = _db()
        try:
            d = hub.dossier(t, conn=conn, user_id=u)
            b = hub.brief(conn, t, d.pop("inputs"), user_id=u, allow_ai=False, budget_left=0)
            import intrinsic_research
            impact = intrinsic_research.earnings_update(intrinsic_research.history(conn, t), hub.releases(conn, t),
                                                        [q for q in d["quarters"] if not q.get("release_only")])
        finally:
            conn.close()
        d["brief"] = b
        d["valuation_impact"] = {"change": impact["change"], "financials_pending": impact["financials_pending"]}
        d["ai"] = {"configured": bool(os.environ.get("ANTHROPIC_API_KEY")), "left": round(budget_left(u), 2),
                   "estimate": hub.BRIEF_ESTIMATE}
        return jsonify(d)

    @bp.post("/api/intel/brief/<ticker>")
    def intel_brief(ticker):
        t = _clean(ticker)
        if not t:
            return jsonify({"ok": False, "error": "Unknown ticker."}), 404
        u = uid()
        conn = _db()
        try:
            d = hub.dossier(t, conn=conn, user_id=u)
            left = budget_left(u)
            ok = bool(os.environ.get("ANTHROPIC_API_KEY"))
            b = hub.brief(conn, t, d["inputs"], user_id=u, allow_ai=ok, budget_left=left,
                          client_factory=_client if ok else None)
        finally:
            conn.close()
        return jsonify({"ok": True, "brief": b, "left": round(budget_left(u), 2)})

    # ── Holdings: fundamental intelligence per position ──
    @bp.get("/api/intel/holdings")
    def intel_holdings():
        import wealth_store
        u = uid()
        tickers = [t for t in (_clean(x) for x in (request.args.get("t") or "").split(",")) if t][:40]
        import valuation_view
        answers = valuation_view.resolve(u, tickers)
        conn = _db()
        out = {}
        try:
            for t in tickers:
                q = hub.quarters(t, conn=conn, background=True)
                qs = (q or {}).get("quarters") or []
                hist = [h for h in wealth_store.mcff_history(u, t) if h.get("status")]
                th = thesis_for(conn, u, t, qs=qs)
                val = answers.get(t)
                res = hub.latest_result(conn, t)
                g = [round(x) for x in hub.growth_trend(qs)[-4:] if x is not None]
                out[t] = {
                    "mcff": {"now": hist[-1].get("status") if hist else None, "now_on": hist[-1].get("date") if hist else None,
                             "before": hist[-2].get("status") if len(hist) > 1 else None,
                             "before_on": hist[-2].get("date") if len(hist) > 1 else None},
                    "thesis": th, "growth": g, "red_flags": hub.red_flags(qs)[:3],
                    "valuation": {"class": val["class"], "value": val["value"], "on": val["as_of"],
                                  "source": val["source"], "actionable": val.get("actionable", False),
                                  "confidence": val.get("confidence"), "quote_as_of": val.get("price_as_of")} if val else None,
                    "earnings": {"label": res.get("fiscal_label"), "eps": res["compare"].get("eps_verdict"),
                                 "rev": res["compare"].get("rev_verdict")} if res else None,
                    "quarters_ready": q is not None, "as_of": (q or {}).get("as_of"),
                    "source": ((q or {}).get("sources") or [{}])[0].get("name"),
                }
        finally:
            conn.close()
        return jsonify({"ok": True, "holdings": out})

    # ── Command Center: the investor's own morning brief ──
    @bp.get("/api/intel/morning")
    def intel_morning():
        import sys
        u = uid()
        ledgers, _txs = ledgers_for(u, None)
        held = sorted({t for lg in ledgers.values() for t, lots in lg.positions.items() if lots})
        legacy = sys.modules.get("app")
        try:
            watch = list(legacy._all_watch_tickers()) if legacy else []
        except Exception:
            watch = []
        conn = _db()
        try:
            upcoming = _upcoming(conn, set(held) | set(watch))
            m = hub.morning(conn, u, held, watch, upcoming=upcoming)
        finally:
            conn.close()
        m["speech"] = hub.morning_text(m)
        return jsonify({"ok": True, **m})

    return reassess_on_earnings


def _upcoming(conn, tickers: set, days: int = 7) -> list[dict]:
    """Scheduled reports in the next week, from the scanner's calendar table."""
    if not tickers:
        return []
    from zoneinfo import ZoneInfo
    today = datetime.now(ZoneInfo("America/New_York")).date()
    try:
        rows = conn.execute("SELECT ticker, event_date, session, eps_est FROM earnings_events "
                            "WHERE event_date >= ? AND event_date <= ? ORDER BY event_date",
                            (today.isoformat(), (today + timedelta(days=days)).isoformat())).fetchall()
    except Exception:
        return []
    try:          # a report already out is news, not an upcoming catalyst
        done = {(dict(x)["ticker"], dict(x)["event_date"]) for x in conn.execute(
            "SELECT ticker, event_date FROM earnings_results WHERE event_date >= ?", (today.isoformat(),)).fetchall()}
    except Exception:
        done = set()
    out, seen = [], set()
    for r in rows:
        r = dict(r)
        if r["ticker"] not in tickers or r["ticker"] in seen or (r["ticker"], r["event_date"]) in done:
            continue
        seen.add(r["ticker"])
        d = datetime.fromisoformat(r["event_date"]).date()
        when = "today" if d == today else ("tomorrow" if (d - today).days == 1 else d.strftime("%a %b %-d"))
        sess = {"BMO": " before the open", "AMC": " after the close"}.get(r.get("session") or "", "")
        out.append({"ticker": r["ticker"], "event_date": r["event_date"], "when": when + sess, "eps_est": r.get("eps_est")})
    return out
