"""Read-only IPO evidence and private alert settings for existing workspaces."""
from datetime import datetime
import os

from flask import Blueprint, jsonify, request

import ipo_intelligence as ipo
from intrinsic_value import day


def create_blueprint(current_user):
    bp = Blueprint("ipo_intelligence", __name__)

    def uid():
        return (current_user() or {}).get("id")

    @bp.before_request
    def require_user():
        if not uid():
            return jsonify(ok=False, error="Sign in to use IPO intelligence."), 401

    @bp.get("/api/ipo-intelligence")
    def events():
        from database import get_db
        ticker = (request.args.get("ticker") or "").strip().upper()
        if ticker and not ipo.TICKER.fullmatch(ticker):
            return jsonify(ok=False, error="Enter a valid symbol."), 400
        company = (request.args.get("company") or "").strip()[:80]
        scope = request.args.get("scope", "all")
        kind = request.args.get("kind")
        level = request.args.get("risk")
        start, end = (day(request.args.get(x)) for x in ("start", "end"))
        if (scope not in ("all", "watchlist", "portfolio") or kind and kind not in ipo.KINDS
                or level and level not in ("Low", "Moderate", "High", "Extreme", "Unrated")
                or any(request.args.get(name) and not value for name, value in (("start", start), ("end", end)))
                or start and end and start > end):
            return jsonify(ok=False, error="Check the calendar filters."), 400
        conn = get_db()
        try:
            user = uid()
            rows = ipo.calendar(conn, user, ticker=ticker or None, scope=scope, kind=kind, level=level,
                                start=start, end=end, company=company)
            scan = conn.execute("SELECT checked_at FROM ipo_filing_checks WHERE accession = ?", ("ipo:discover",)).fetchone()
            return jsonify(ok=True, events=rows, preferences=ipo.prefs(user), kinds=ipo.KINDS,
                           last_scan=scan["checked_at"] if scan else None,
                           ai_available=bool(os.environ.get("ANTHROPIC_API_KEY")),
                           as_of=datetime.now(ipo.ET).date().isoformat())
        finally:
            conn.close()

    @bp.post("/api/ipo-intelligence/preferences")
    def preferences():
        import json
        from database import set_user_setting
        try:
            settings = ipo.normalize_prefs(request.get_json(silent=True))
        except ValueError as exc:
            return jsonify(ok=False, error=str(exc)), 400
        set_user_setting(uid(), "ipo_alerts", json.dumps(settings))
        return jsonify(ok=True, preferences=settings)

    @bp.post("/api/ipo-intelligence/brief")
    def brief():
        from database import get_db
        import intel_hub
        import intel_routes
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify(ok=False, error="Select a sourced event."), 400
        ticker, event_id = body.get("ticker"), body.get("id")
        if not isinstance(ticker, str) or not ipo.TICKER.fullmatch(ticker) or not isinstance(event_id, str):
            return jsonify(ok=False, error="Select a sourced event."), 400
        user = uid()
        conn = get_db()
        try:
            selected = next((e for e in ipo.calendar(conn, user, ticker=ticker) if e["id"] == event_id), None)
            if not selected:
                return jsonify(ok=False, error="The event is outside the available coverage."), 404
            if not os.environ.get("ANTHROPIC_API_KEY"):
                return jsonify(ok=True, by="rules", text=selected["brief"])
            evidence = {"ticker": ticker, "ipo_event": {key: selected.get(key) for key in
                        ("kind", "status", "evidence", "share_basis", "groups", "date_label")},
                        "material": selected["brief"]}
            result = intel_hub.brief(conn, ticker, evidence, user_id=user, allow_ai=True,
                                     budget_left=intel_routes.budget_left(user), client_factory=intel_routes._client)
            extra = [result["headline"], *result.get("material", []), *result.get("risks", [])] if result["by"] == "ai" else []
            return jsonify(ok=True, by=result["by"], text=extra or selected["brief"])
        finally:
            conn.close()

    return bp
