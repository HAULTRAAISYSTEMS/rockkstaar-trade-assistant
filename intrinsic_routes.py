"""Attach the sourced valuation model to the existing Wealth and earnings routes."""
from datetime import datetime, timezone
import logging
import os
import re

from flask import abort, current_app, jsonify, request
from itsdangerous import BadData, URLSafeTimedSerializer

from database import get_db
import intel_hub as hub
import business_overview
import dollar_value
import intrinsic_research as research
import intrinsic_value as iv

logger = logging.getLogger(__name__)
SYMBOL = re.compile(r"[A-Z][A-Z0-9.\-]{0,9}")


def _ticker(raw):
    ticker = str(raw or "").strip().upper()
    if not SYMBOL.fullmatch(ticker):
        abort(404)
    return ticker


def _today():
    return datetime.now(timezone.utc).date()


def _signer():
    return URLSafeTimedSerializer(current_app.secret_key, salt="intrinsic-model-v1")


def _risk_free():
    from market_engine import get_market_context
    try:
        ctx = get_market_context(raw=True)
        stamp = ctx.get("fetched_at")
        rate = iv.positive(ctx.get("yield_10y"))
        if rate and iv.recent(stamp, _today(), 3):
            rate /= 1000 if rate > 20 else 100
            if .001 <= rate <= .15:
                return {"rate": rate, "as_of": stamp, "source": "10-year US Treasury yield · Yahoo market context"}
    except Exception:
        logger.info("Intrinsic valuation reference yield unavailable")
    try:
        import treasury_yield
        point = treasury_yield.ten_year(today=_today())
        # Daily curve: allow a long weekend or holiday since the last print.
        if point and iv.recent(point["as_of"], _today(), 5):
            return point
    except Exception:
        logger.info("Treasury reference yield unavailable")
    return None


def _fundamentals(ticker, lookup):
    try:
        fund, fetched = lookup(ticker)
        return dict(fund, valuation_fetched_at=fetched) if fund else {}
    except Exception:
        logger.info("Intrinsic valuation fundamentals unavailable for %s", ticker)
        return {}


def _quotes(tickers, lookup):
    try:
        return lookup(tickers) or {}
    except Exception:
        logger.info("Intrinsic valuation quote unavailable")
        return {}


def qualification(evaluation):
    gates = [evaluation.get("gates", {}).get(key, {}).get("passed") for key in ("moat", "ceo", "financials", "future")]
    return research.qualification(dict(zip(("moat", "ceo", "financials", "future"), gates)))


def _release(releases, data):
    if not releases:
        return None
    release = releases[-1]
    period = iv.day(release.get("period_end"))
    end = iv.day(data.get("period_end"))
    issues = release.get("validation_issues") or {}
    evidence = {k: release.get(k) for k in ("revenue", "revenue_basis", "net_income", "eps_gaap", "eps_adj")
                if release.get(k) is not None and k not in issues}
    return {"event_id": release.get("result_id") or release.get("accn") or release.get("period_end"),
            "evidence": hub.digest(evidence) if evidence else None,
            "filed": release.get("filed"), "period_end": release.get("period_end"),
            "pending": bool(period and (not end or end < period or data["missing"]))}


def _chart(bars, points, releases, shares):
    prices = []
    if (bars or {}).get("currency") == "USD":
        timestamps = bars.get("timestamps") or []
        closes = bars.get("closes") or []
        for ts, price in list(zip(timestamps, closes))[-1260:]:
            if iv.positive(price) and iv.number(ts) and 0 < ts < 4_000_000_000:
                prices.append({"date": datetime.fromtimestamp(ts, timezone.utc).date().isoformat(), "value": price})
    from valuation_history import split_since_filing
    vals = []
    for row in points:
        days = row["created_at"][:10]
        split = split_since_filing(row["inputs"].get("shares"), shares)
        # Unverified inferred split factors can represent real issuance. Show
        # original assumptions and suppress mixed-basis comparison points.
        values = row["values"] if split == 1 else dict.fromkeys(iv.SCENARIOS)
        vals.append({"date": days, **values, "mos": row["margin_of_safety"], "split_basis_changed": split != 1})
    markers = [{"date": str(r.get("filed") or "")[:10], "label": r.get("fiscal_label") or "Verified earnings"}
               for r in releases if iv.day(r.get("filed"))]
    return {"prices": prices, "valuations": vals, "earnings": markers,
            "price_source": (bars or {}).get("intrinsic_source") if prices else None}


def _brief_inputs(ticker, model, update):
    data = model["inputs"]
    results = model["scenarios"]
    quality = {"method": data["method_label"], "fcf": data["fcf"], "cfo": data["cfo"], "capex": data["capex"],
               "financial_verdict": data["financial_verdict"], "financial_risks": data["financial_risks"],
               "fcf_margin": data["fcf_margin"], "fcf_growth": data["fcf_growth"], "debt": data["debt"],
               "fundamentals_period": data["period_end"], "assumptions": model["defaults"],
               "reverse_growth": model["reverse_growth"], "market_price": model["quote"]["price"] if model["quote"]["current"] else None,
               "base_value": results["base"]["value"], "bear": results["bear"]["value"], "bull": results["bull"]["value"],
               "valuation_confidence": model["confidence"],
               "sensitivity": model["sensitivity"], "limitations": data["missing"] + model["notes"],
               "earnings_change": update["change"], "earnings_pending": update["financials_pending"]}
    brief = hub.brief_inputs(ticker, [], update["comparison"], [], None, [])
    release = update["release"]
    brief["result"] = {**(release.get("compare") or {}), "label": release.get("fiscal_label"),
                       "guidance": release.get("guidance") or []}
    return {**brief, "valuation": quality}


def _dollar_model(model, *, hypothetical=False, pending=False):
    quote, data = model["quote"], model["inputs"]
    ready = (quote["current"] and iv.recent(quote["as_of"], _today(), research.ACTION_QUOTE_MAX_AGE)
             and iv.recent(data["period_end"], _today(), research.ACTION_FILING_MAX_AGE)
             and not data["missing"] and not pending)
    return dollar_value.describe({
        "value": model["scenarios"]["base"]["value"], "bear": model["scenarios"]["bear"]["value"],
        "bull": model["scenarios"]["bull"]["value"], "price": quote["price"], "price_as_of": quote["as_of"],
        "as_of": data["period_end"], "quote_current": quote["current"],
        "current": quote["current"] and not pending, "decision_current": ready,
        "confidence": model["confidence"],
    }, hypothetical=hypothetical)


def install(bp, *, uid, fundamentals_lookup, price_lookup, bars_lookup, mcff_for, intel_routes, research_quote=None):
    def market_bars(ticker):
        try:
            return bars_lookup(ticker)
        except Exception:
            return None

    def compute(conn, ticker, *, fetch_quarters=True, bars=None):
        fund = _fundamentals(ticker, fundamentals_lookup)
        if fetch_quarters:
            q = hub.quarters(ticker, conn=conn, valuation=True, upgrade_schema=True) or {}
        else:
            snap = hub.get_snapshot(conn, ticker, "quarters", "latest")
            q = hub._shape_q(snap) if snap else {}
        rels = hub.releases(conn, ticker)
        rows = q.get("quarters") or []
        if bars is None and rows and any(rows[-1].get(k) for k in ("cover_shares", "converted_shares", "common_shares", "class_count")):
            bars = market_bars(ticker)
        data = research.inputs(ticker, fund, q, rels[-1] if rels else None, today=_today(), bars=bars)
        data["risk_free"] = _risk_free()
        previous = research.latest(conn, ticker)
        quote = research.latest_quote((previous or {}).get("quote"), _quotes([ticker], price_lookup).get(ticker), _today())
        release = _release(rels, data)
        pending = bool(release and release["pending"])
        model = research.result(data, quote, release_pending=pending)
        snapshot = research.record(conn, ticker, model, release=release)
        if snapshot:
            model = research.result(data, quote, baseline=snapshot["assumptions"], costs=snapshot["capital_cost"],
                                    release_pending=pending)
            model["model_as_of"] = snapshot["created_at"]
            model["model_id"] = snapshot["id"]
        return model, q, rels, fund

    def ensure_model(conn, ticker):
        """Build and save the cash-flow model once for a company that has none.
        SEC quarters load in the background (never inline), so this stays fast;
        when they arrive the 'quarters.updated' handler refreshes the model."""
        try:
            previous = research.latest(conn, ticker)
            # Revisit the filing cache on each research view. A saved failed
            # model, a missed worker event or an expired snapshot can all recover.
            prior = (previous or {}).get("inputs") or {}
            q = hub.quarters(ticker, conn=conn, valuation=True, upgrade_schema=True) or {}
            if q.get("valuation_refresh_pending"):
                return True
            rows = q.get("quarters") or []
            if rows and (not previous or previous.get("version") != iv.VERSION
                         or prior.get("quarter_schema") != q.get("schema")
                         or prior.get("securities_checked") != rows[-1].get("securities_checked")
                         or (rows[-1].get("securities_checked") and
                             prior.get("short_term_investments") != rows[-1].get("short_term_investments"))
                         or prior.get("period_end") != rows[-1].get("period_end")
                         or prior.get("filed") != rows[-1].get("filed")
                         or prior.get("missing")):
                compute(conn, ticker, fetch_quarters=False)
            return False
        except Exception as exc:
            logger.info("intrinsic first build %s: %s", ticker, exc)
            return False

    bp.intrinsic_ensure_model = ensure_model

    def rebuild(conn, ticker):
        """Re-read the SEC filings now and rebuild the saved model (one stock,
        on request): for a card whose model was built on an older read."""
        q = hub.quarters(ticker, conn=conn, refresh=True) or {}
        compute(conn, ticker, fetch_quarters=False)
        rows = q.get("quarters") or []
        last = rows[-1] if rows else {}
        return {"quarters": len(rows), "period_end": last.get("period_end"),
                "debt": last.get("debt"), "debt_basis": last.get("debt_basis"), "cash": last.get("cash")}

    bp.intrinsic_rebuild = rebuild

    def on_earnings(conn, event):
        if not event["payload"].get("result_id"):
            return
        ticker = event["ticker"]
        # The Intelligence Hub refresh consumer has already loaded the facts.
        compute(conn, ticker, fetch_quarters=False)
        try:
            import verdict_watch
            verdict_watch.sweep(conn, ticker)
        except Exception as exc:
            logger.info("verdict sweep %s: %s", ticker, exc)
        try:
            import own_journal
            if own_journal.owners(conn, ticker):
                fund = _fundamentals(ticker, fundamentals_lookup)
                own_journal.sweep(conn, ticker, fund)
        except Exception as exc:
            logger.info("journal sweep %s: %s", ticker, exc)

    hub.register("earnings.verified", on_earnings, name="intrinsic_earnings")

    def on_filing(conn, event):
        ticker = event["ticker"]
        if research.latest(conn, ticker) or hub.releases(conn, ticker):
            compute(conn, ticker, fetch_quarters=False)

    hub.register("quarters.updated", on_filing, name="intrinsic_filing")

    @bp.route("/api/wealth/intrinsic/<ticker>/dollar-value", methods=["GET", "POST"])
    def dollar_value_api(ticker):
        ticker = _ticker(ticker)
        user = uid()
        conn = get_db()
        try:
            quotes = _quotes([ticker], price_lookup) if not research_quote else {ticker: research_quote(ticker)}
            if request.method == "GET" and ticker != "TSM":
                ensure_model(conn, ticker)
            points = research.apply_quality(conn, user, research.cached(conn, [ticker], quotes, today=_today()))
            point = points.get(ticker, {})
            quote = research.market(quotes.get(ticker), _today())
            view = point.get("dollar_value") or dollar_value.describe({
                "price": quote["price"], "price_as_of": quote["as_of"], "quote_current": quote["current"],
            })
            if request.method == "GET":
                if ticker == "TSM" and not view.get("value"):
                    # A USD/ADR illustration is never persisted as an intrinsic
                    # valuation. In particular, POST cannot set alerts from it.
                    import adr_earnings
                    import valuation_blend
                    adr, pending = adr_earnings.lookup(market_bars(ticker))
                    view["pending"] = bool(pending and not adr)
                    if adr:
                        if quote["price"] and (quote["current"] or not view.get("price")):
                            view.update(price=quote["price"], quote_as_of=quote["as_of"],
                                        quote_current=quote["current"] and quotes[ticker].get("live") is not False,
                                        quote_source=quote["source"])
                        view.update(adr_scenario=valuation_blend.adr_examples(adr)["fair"],
                                    financials_as_of=adr["period_end"], confidence="low",
                                    research_only=True, can_alert=False, ladder=[], scenarios=[],
                                    entry_reasons=["The ADR earnings scenario is for research only."])
                return jsonify(ok=True, financial_current=point.get("financial_current") is True, **view)
            body = request.get_json(silent=True)
            if not isinstance(body, dict):
                return jsonify(ok=False, error="Choose a discount level."), 400
            discount = body.get("discount_bps")
            from valuation_policy import alert_target
            target = dollar_value.target(point.get("value"), discount)
            price = alert_target(point.get("entry_policy"), target) if target else None
            revision = dollar_value.target_revision(point)
            if not view["can_alert"] or not revision:
                return jsonify(ok=False, error="Alerts require verified valuation evidence and all four M.C.F.F. gates."), 409
            if not price or price >= 10_000_000:
                return jsonify(ok=False, error="This discount has no valid price threshold."), 400
            if body.get("expected_price") != price:
                return jsonify(ok=False, error="The target changed. Refresh the valuation before setting an alert."), 409
            from price_alert_engine import MAX_PER_USER
            count = conn.execute("SELECT COUNT(*) AS n FROM price_alerts WHERE user_id = ? AND enabled = 1",
                                 (user,)).fetchone()["n"]
            if count >= MAX_PER_USER:
                return jsonify(ok=False, error="Active alert limit reached. Delete or pause an alert to continue."), 400
            note = f"{(10000 - discount) / 100:g}¢ per dollar of intrinsic value"
            cur = conn.execute(
                "INSERT INTO price_alerts (user_id,ticker,direction,target_price,valuation_target,enabled,created_at,"
                "note,source,discount_bps,valuation_evidence) VALUES (?,?,?,?,?,1,?,?, 'intrinsic',?,?) "
                "ON CONFLICT DO NOTHING",
                (user, ticker, f"valuation_below:{discount}", price, price, datetime.now(timezone.utc).isoformat(),
                 note, discount, revision))
            conn.commit()
            if not cur.rowcount:
                return jsonify(ok=False, error="An alert already exists for this discount. Manage it in Watchlists."), 409
            return jsonify(ok=True, price=price), 201
        finally:
            conn.close()

    @bp.route("/api/wealth/intrinsic/<ticker>", methods=["GET", "POST"])
    def intrinsic_api(ticker):
        ticker = _ticker(ticker)
        user = uid()
        conn = get_db()
        try:
            if request.method == "GET" and request.args.get("coverage") == "1":
                snap = hub.get_snapshot(conn, ticker, "quarters", "latest")
                return jsonify(ok=True, refreshed=bool(snap and (snap["data"].get("schema") or 0) >= hub.QUARTERS_SCHEMA
                                                       and (hub._now().timestamp() - snap["created_ts"]) < hub.QUARTERS_TTL))
            if request.method == "POST":
                if request.content_length and request.content_length > 8192:
                    return jsonify(ok=False, error="Valuation settings are too large."), 413
                body = request.get_json(silent=True)
                if not isinstance(body, dict) or set(body) - {"assumptions", "zones", "revision", "save_zones"}:
                    return jsonify(ok=False, error="Invalid valuation settings."), 400
                try:
                    signed = _signer().loads(body.get("revision") or "", max_age=1800)
                except (BadData, TypeError, AttributeError):
                    signed = {}
                row = research.latest(conn, ticker)
                if (not row or row.get("version") != iv.VERSION or signed.get("id") != row["id"]
                        or signed.get("user") != user or signed.get("ticker") != ticker):
                    return jsonify(ok=False, error="Financial inputs changed. Refresh the workbench before editing."), 409
                data = row["inputs"]
                q = research.market(signed["quote"], _today())
                zone_rules = body.get("zones", research.zone_settings(user))
                updated = research.result(data, q, assumptions=body.get("assumptions"), zones=zone_rules,
                                          baseline=row["assumptions"], costs=row["capital_cost"],
                                          release_pending=row["release"].get("pending", False))
                updated["model_as_of"] = row["created_at"]
                updated["dollar_value"] = _dollar_model(updated, hypothetical=True,
                                                        pending=row["release"].get("pending", False))
                if body.get("save_zones") is True:
                    research.save_zones(user, updated["zones"])
                return jsonify(ok=True, model=updated)
            bars = market_bars(ticker)
            model, q, rels, fund = compute(conn, ticker, bars=bars)
            analyst_model = model
            points = research.history(conn, ticker)
            update = research.earnings_update(points, rels, q.get("quarters") or [])
            model = {**model, **research.result(model["inputs"], model["quote"], zones=research.zone_settings(user),
                                                baseline=model["defaults"], costs=model["capital_cost"],
                                                release_pending=update["financials_pending"])}
            quote = model["quote"]
            from opportunity_engine import get_fundamentals
            forward = get_fundamentals(ticker).get("eps_forward_basis")
            relative = research.relative_checks(ticker, model["inputs"], bars, quote, forward, _today())
            check = research.cash_flow_cross_check(ticker, model["inputs"], bars,
                                                   quote["price"] if quote["current"] else None, _today())
            # Use the actual current quote on the default screen. Edits pin the
            # underlying factual snapshot and pass through its associated quote.
            mcff = mcff_for(user, ticker, fair=False)
            qual = mcff["evaluation"]
            thesis = intel_routes.thesis_for(conn, user, ticker, qs=q.get("quarters") or [],
                                            v2=mcff.get("v2"), status=qual.get("status"))
            brief = _brief_inputs(ticker, analyst_model, update)
            analyst = hub.brief(conn, ticker, brief, user_id=user, allow_ai=False, budget_left=0)
            revision = (_signer().dumps({"id": model["model_id"], "user": user, "ticker": ticker, "quote": model["quote"]})
                        if points and points[-1]["id"] == model.get("model_id") and not model["inputs"]["missing"] else None)
            snapshots = [{k: p[k] for k in ("created_at", "period_end", "assumptions", "values", "margin_of_safety", "release")}
                         for p in points]
            from database import get_company_profile
            from intel_engine import _company_description
            profile = get_company_profile(ticker) or {}
            if not profile.get("description"):
                profile["description"] = _company_description(ticker)
            business = {"description": business_overview.profile_summary(profile),
                        "history": business_overview.annual(fund),
                        "notes": business_overview.notes(mcff.get("research"), mcff.get("drafts"))}
            saved = research.apply_quality(conn, user, research.cached(conn, [ticker], {ticker: quote}, today=_today()))
            model["dollar_value"] = (saved.get(ticker) or {}).get("dollar_value") or _dollar_model(model)
            return jsonify(ok=True, model=model, earnings=update, thesis=thesis, mcff=qualification(qual),
                           business=business, cash_flow_cross_check=check, relative_checks=relative,
                           history=snapshots, chart=_chart(bars, points, rels, model["inputs"]["shares"]),
                           refreshing_financials=bool(q.get("valuation_refresh_pending")),
                           revision=revision, analyst=analyst,
                           ai=dict(enabled=bool(os.environ.get("ANTHROPIC_API_KEY")), estimate=hub.BRIEF_ESTIMATE))
        except ValueError as exc:
            return jsonify(ok=False, error=str(exc)), 400
        finally:
            conn.close()

    @bp.get("/api/wealth/intrinsic/<ticker>/journal")
    def intrinsic_journal(ticker):
        """Earnings valuation journal for the Thesis & Valuation page. Reads saved
        models and cached filings only; never starts an SEC download."""
        import earnings_journal
        from flask import render_template
        ticker = _ticker(ticker)
        conn = get_db()
        try:
            points = research.history(conn, ticker)
            snap = hub.get_snapshot(conn, ticker, "quarters", "latest")
            q = hub._shape_q(snap) if snap else {}
            rels = hub.releases(conn, ticker)
            rows = [r for r in q.get("quarters") or [] if not r.get("release_only")]
            comp = hub.comparisons(rows) if rows else None
            journal = earnings_journal.build(points, rows, rels, comparison=comp, guidance=hub.guidance_track(rels))
        finally:
            conn.close()
        return jsonify(ok=True, html=render_template("_earnings_journal.html", j=journal, ticker=ticker))

    @bp.post("/api/wealth/intrinsic/<ticker>/brief")
    def intrinsic_brief(ticker):
        ticker, user = _ticker(ticker), uid()
        conn = get_db()
        try:
            m, q, releases, _ = compute(conn, ticker, fetch_quarters=False)
            update = research.earnings_update(research.history(conn, ticker), releases, q.get("quarters") or [])
            brief = _brief_inputs(ticker, m, update)
            enabled = bool(os.environ.get("ANTHROPIC_API_KEY"))
            analyst = hub.brief(conn, ticker, brief, user_id=user, allow_ai=enabled,
                                budget_left=intel_routes.budget_left(user),
                                client_factory=intel_routes._client if enabled else None)
            return jsonify(ok=True, analyst=analyst)
        finally:
            conn.close()
