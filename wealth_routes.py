"""Wealth Architect pages and APIs.

Every route reads the signed-in user's id and every storage call is scoped
to it; a portfolio id from the URL is only used after it is confirmed to
belong to that user.
"""
from __future__ import annotations

import hmac
import json
import os
import sys
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from flask import Blueprint, Response, abort, current_app, jsonify, redirect, render_template, request, url_for
from itsdangerous import BadData, URLSafeTimedSerializer

import wealth_calc
import wealth_broker_sync
import wealth_csv
import wealth_history
import wealth_ledger
import wealth_mcff
import mcff_policy
import wealth_nextdollar
import wealth_performance as performance
import wealth_planner
import wealth_roadmap as roadmap
import wealth_service
import wealth_schwab_history
import wealth_store

logger = logging.getLogger(__name__)
_TICKER = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")
QUICK_START = (("Roth IRA", "roth_ira"), ("Aggressive", "taxable"), ("Diversified", "taxable"))


def _num(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return None if x != x else x


def create_wealth_blueprint(*, current_user, price_lookup=None, bars_lookup=None, broker_summary=None,
                            fundamentals_lookup=None, zone_lookup=None, ai_draft=None, committee_ai=None,
                            live_lookup=None, thesis_ai=None):
    bp = Blueprint("wealth", __name__)
    @bp.get("/api/wealth/financial-intelligence/<ticker>")
    def financial_intelligence_api(ticker):
        """Canonical source-backed SEC view shared by research and capital pages."""
        if not current_user():
            abort(401)
        from wealth_financial_data import financial_snapshot
        result = financial_snapshot(ticker)
        if not result["ok"]:
            return jsonify(result), 404
        return jsonify(result)

    @bp.get("/api/wealth/financial-contract/<ticker>")
    def financial_contract_api(ticker):
        """Shared normalized SEC financial metric contract for all UI surfaces."""
        if not current_user():
            abort(401)
        from wealth_financial_data import financial_snapshot
        from wealth_financial_contract import normalize_financial_contract
        result = normalize_financial_contract(financial_snapshot(ticker))
        return jsonify(result), (200 if result["ok"] else 404)

    @bp.get("/api/wealth/advanced-financials/<ticker>")
    def advanced_financials_api(ticker):
        if not current_user():
            abort(401)
        from wealth_financial_data import financial_snapshot
        from wealth_advanced_financials import advanced_financial_snapshot
        result = advanced_financial_snapshot(financial_snapshot(ticker))
        return jsonify(result), (200 if result["ok"] else 404)

    @bp.get("/api/wealth/intelligence-3/<ticker>")
    def intelligence_3_api(ticker):
        """Shared read-only SEC observations for M.C.F.F., Discover and Verify."""
        if not current_user():
            abort(401)
        from wealth_financial_data import financial_snapshot
        from wealth_advanced_financials import advanced_financial_snapshot
        from wealth_intelligence_3 import assess
        contract = advanced_financial_snapshot(financial_snapshot(ticker))
        return jsonify({"ticker": contract.get("ticker"), "contract": contract,
                        "intelligence": assess(contract)}), (200 if contract.get("ok") else 404)

    @bp.get("/api/wealth/sec-evidence/<ticker>")
    def sec_evidence_api(ticker):
        if not current_user():
            abort(401)
        from wealth_sec_evidence import issuer_cik, fetch_sec_evidence
        symbol = ticker.upper()
        if not issuer_cik(symbol):
            return jsonify({"ok": False, "error": "No verified SEC issuer mapping"}), 404
        return jsonify({"ok": True, **fetch_sec_evidence(symbol)})

    @bp.get("/api/wealth/sec-dashboard/<ticker>")
    def sec_dashboard_api(ticker):
        result = financial_intelligence_api(ticker)
        if isinstance(result, tuple):
            return result
        return jsonify({"ok": True, **result.get_json()["dashboard"]})

    @bp.get("/api/wealth/sec-explanations/<ticker>")
    def sec_explanations_api(ticker):
        result = financial_intelligence_api(ticker)
        if isinstance(result, tuple):
            return result
        data = result.get_json()
        return jsonify({"ok": True, "ticker": data["ticker"], "cik": data["cik"],
                        "status": data["status"], "warnings": data["warnings"],
                        **data["analysis"]})

    price_lookup = price_lookup or wealth_service.default_price_lookup

    def _default_bars(ticker):
        from market_data import fetch_chart_bars
        bars, meta = fetch_chart_bars(ticker, "1d", "max")
        return dict(bars, intrinsic_source=(meta or {}).get("provider")) if bars else None

    def _performance_bars(ticker):
        from data_fetcher import _yahoo_sym
        from market_data import fetch_chart_bars
        bars, meta = fetch_chart_bars(ticker, "1d", "max")
        if (meta or {}).get("provider") != "Yahoo" or not bars or bars.get("data_granularity") != "1d":
            return None
        if bars.get("currency") != "USD" or bars.get("symbol") != _yahoo_sym(ticker):
            return None
        return bars

    def _default_broker(user_id):
        import schwab
        if not schwab.is_connected(user_id):
            return None
        return schwab.get_account_summary(user_id)

    def _default_fundamentals(ticker):
        from fundamentals_engine import get_fundamentals
        return get_fundamentals(ticker), wealth_store.fundamentals_fetched_at(ticker)

    performance_bars = bars_lookup or _performance_bars
    bars_lookup = bars_lookup or _default_bars
    broker_summary = broker_summary or _default_broker
    fundamentals_lookup = fundamentals_lookup or _default_fundamentals
    closes_cache: dict = {}
    closes_lock = threading.Lock()

    def history_for(tickers, *, verified=True):
        """Reuse market history across account/filter requests, including short negative cache."""
        now = time.monotonic()
        out, need = {}, []
        with closes_lock:
            for ticker in sorted(set(tickers)):
                hit = closes_cache.get((verified, ticker))
                if hit and now - hit[0] < (1800 if hit[1][0] else 60):
                    out[ticker] = hit[1]
                else:
                    need.append(ticker)

        def one(ticker):
            try:
                bars = (performance_bars if verified else bars_lookup)(ticker)
                closes = wealth_service._closes(bars)
                raw_splits = bars.get("splits") if isinstance(bars, dict) else None
                splits = None if raw_splits is None else []
                for event in raw_splits or []:
                    day = wealth_service._bar_date(event["date"])
                    ratio = float(event["numerator"]) / float(event["denominator"])
                    if day is None or not 0 < ratio < 10000:
                        return ticker, ([], None)
                    splits.append((ticker, day, ratio))
                return ticker, (closes, splits)
            except Exception as exc:
                logger.debug("history %s: %s", ticker, exc)
                return ticker, ([], None)
        if need:
            with ThreadPoolExecutor(max_workers=4) as pool:
                for ticker, data in pool.map(one, need):
                    out[ticker] = data
                    with closes_lock:
                        closes_cache[verified, ticker] = (now, data)
        return out

    def uid() -> int:
        u = int((current_user() or {}).get("id") or 0)
        if not u:
            abort(401)
        return u

    def owned(user_id, pid):
        if pid in (None, "", "all"):
            return None
        try:
            p = wealth_store.get_portfolio(user_id, int(pid))
        except (TypeError, ValueError):
            p = None
        if not p:
            abort(404)
        return p

    def ledgers_for(user_id, portfolio):
        txs = wealth_store.list_transactions(user_id, portfolio["id"] if portfolio else None)
        groups = {}
        for t in txs:
            groups.setdefault(t["portfolio_id"], []).append(t)
        return {pid: wealth_ledger.build(rows) for pid, rows in groups.items()}, txs

    def summary_for(user_id, portfolio):
        ledgers, txs = ledgers_for(user_id, portfolio)
        tickers = {t for lg in ledgers.values() for t in lg.positions}
        prices = price_lookup(tickers) if tickers else {}
        sectors = wealth_store.sectors_for(tickers)
        s = wealth_service.summarize(ledgers, prices, sectors,
                                     max_position_pct=(portfolio or {}).get("max_position_pct"))
        s["transaction_count"] = len(txs)
        return s

    def _cached_schwab_summary(user_id, max_age=1800):
        """The app's cached Schwab summary (up to 30 min old), or None."""
        import sys
        import time as _t
        legacy = sys.modules.get("app")
        cache = getattr(legacy, "_schwab_account_cache", None) if legacy else None
        entry = (cache or {}).get(user_id) or {}
        if entry.get("data") and _t.time() - (entry.get("ts") or 0) <= max_age:
            return entry["data"]
        # Not cached in this worker (each server process keeps its own, and a
        # restart empties it): load it through the app's own 60-second cache,
        # so the strip asks Schwab at most once a minute per process.
        fetch = getattr(legacy, "_get_schwab_data", None) if legacy else None
        if fetch is None:
            return None
        try:
            import schwab as _schwab
            if not (_schwab.token_status(user_id) or {}).get("connected"):
                return None
            data = fetch(user_id)
            return data if data and data.get("connected") else None
        except Exception as exc:
            logger.debug("schwab summary for cash: %s", exc)
            return None

    def broker_holdings_for(user_id, portfolio=None):
        """Read the latest broker snapshots; never fabricate ledger trades or tax lots."""
        import schwab_account_preferences as prefs
        allowed = prefs.get_preferences(user_id)
        selected = (str(portfolio.get("broker_account") or "") if portfolio else None)
        by_ticker = {}
        for row in wealth_store.list_broker_snapshots(user_id):
            key = row["account_key"]
            if not allowed.get(key, {}).get("include_wealth", True):
                continue
            if selected and key != selected:
                continue
            if portfolio and not selected:
                continue
            for h in row["snapshot"].get("holdings", []):
                ticker = str(h.get("ticker") or "")
                qty = _num(h.get("shares"))
                if not _TICKER.fullmatch(ticker) or qty is None or qty <= 0:
                    continue
                entry = by_ticker.setdefault(ticker, {"ticker": ticker, "shares": 0.0,
                    "market_value": 0.0, "basis": 0.0, "basis_known": True,
                    "source": "schwab_snapshot", "as_of": row["synced_at"]})
                entry["shares"] += qty
                mv = _num(h.get("market_value"))
                if mv is not None and entry["market_value"] is not None:
                    entry["market_value"] += mv
                else:
                    entry["market_value"] = None
                basis = _num(h.get("cost_basis_snapshot"))
                if basis is not None and basis > 0:
                    entry["basis"] += basis
                else:
                    entry["basis_known"] = False
        return list(by_ticker.values())

    RING_COLORS = ("#e5b94f", "#5fb3ff", "#4fd1a5", "#c98bff", "#ff8a5c", "#f06292", "#9ccc65", "#8d9db6")

    def sector_ring(sectors):
        """conic-gradient stops for the allocation ring (top 7 + Other)."""
        rows = [r for r in sectors if (r.get("pct") or 0) > 0]
        top, rest = rows[:7], rows[7:]
        if rest:
            top = top + [{"sector": "Other", "pct": sum(r["pct"] for r in rest)}]
        stops, at, legend = [], 0.0, []
        for i, r in enumerate(top):
            color = RING_COLORS[i % len(RING_COLORS)]
            end = min(100.0, at + r["pct"])
            stops.append(f"{color} {at:.2f}% {end:.2f}%")
            legend.append({"sector": r["sector"], "pct": r["pct"], "color": color})
            at = end
        if at < 99.9 and stops:
            stops.append(f"rgba(255,255,255,.06) {at:.2f}% 100%")
        return {"gradient": ", ".join(stops), "legend": legend} if stops else None

    # Broker snapshots are deliberately separate from the transaction ledger.
    # GET only: no orders, deposits, or synthetic cost-basis transactions.
    @bp.get("/api/wealth/brokerage/discovery")
    def brokerage_discovery():
        user_id = uid()
        try:
            snapshot = broker_summary(user_id)
        except Exception:
            logger.exception("wealth brokerage discovery failed")
            return jsonify({"ok": False, "error": "Brokerage data is temporarily unavailable."}), 503
        observed_at = datetime.now(timezone.utc)
        portfolios = wealth_store.list_portfolios(user_id)
        aliases = None
        if snapshot and snapshot.get("connected"):
            import sys
            legacy = sys.modules.get("app")
            cache = getattr(legacy, "_schwab_account_cache", None)
            accounts = snapshot.get("accounts") or []
            live_aliases = wealth_broker_sync.account_aliases(accounts)
            saved_snapshots = wealth_store.list_broker_snapshots(user_id)
            aliases = wealth_broker_sync.include_stored_aliases(live_aliases, saved_snapshots)
            unresolved = any(p.get("broker_account") and p["broker_account"] not in aliases for p in portfolios)
            if broker_summary is _default_broker and unresolved and any(
                    a.get("account_number") and a.get("account_hash") == a["account_number"] for a in accounts):
                # Older portfolios may have been stored with an opaque ID when
                # /accounts provided one. Ask Schwab for the exact mapping once
                # during sync so the account and its ledger can be reused.
                import schwab
                try:
                    hashes = schwab.fetch_account_hashes(user_id)
                    accounts = [dict(a, verified_account_hash=hashes.get(str(a.get("account_number"))))
                                for a in accounts]
                    live_aliases = wealth_broker_sync.account_aliases(accounts)
                    aliases = wealth_broker_sync.include_stored_aliases(live_aliases, saved_snapshots)
                except Exception:
                    logger.info("Schwab legacy account mapping unavailable")
            if any(key not in live_aliases for a in accounts for key in wealth_broker_sync.account_keys(a)):
                return jsonify(ok=False, error="Conflicting Schwab account identifiers."), 503
            if cache is not None and broker_summary is _default_broker:
                cache[user_id] = {"data": dict(snapshot, accounts=accounts), "ts": observed_at.timestamp()}
            import schwab_account_preferences as prefs
            preferences = prefs.get_preferences(user_id)
            accounts = [a for a in accounts
                        if wealth_broker_sync.is_in_wealth(wealth_broker_sync.preference_keys(a, aliases), preferences)]
            snapshot = dict(snapshot, accounts=accounts)
            mapped = {aliases.get(str(p.get("broker_account") or "")) for p in portfolios}
            for account in accounts:
                keys = wealth_broker_sync.account_keys(account)
                if not keys or keys[0] in mapped:
                    continue
                total = account.get("performance_liquidation_value", account.get("total_value"))
                if not (account.get("positions") or account.get("equity_positions")
                        or wealth_calc._f(total) is not None or wealth_broker_sync._cash(account) is not None):
                    continue
                try:
                    wealth_store.link_broker_portfolio(user_id, keys[0])
                    mapped.add(keys[0])
                except Exception:
                    logger.exception("Failed to provision brokerage portfolio")
            portfolios = wealth_store.list_portfolios(user_id)
        result = wealth_broker_sync.discover(
            snapshot, portfolios, wealth_store.list_transactions(user_id), aliases=aliases)
        portfolios_by_id = {p["id"]: p for p in portfolios}
        for account in result.get("accounts", []):
            key = account["account_id"]
            last_four = account["account_last_four"]
            account["account_id"] = f"•••• {last_four}" if last_four else None
            pid = account.get("portfolio_id")
            if pid is None:
                account["sync_error"] = "No Wealth portfolio could be linked for this account"
                continue
            try:
                # Preserve existing mappings and stored ledger history when the live identifier changes form.
                stored_key = portfolios_by_id[pid]["broker_account"]
                wealth_store.save_broker_snapshot(user_id, stored_key, {**account, "account_id": key},
                                                  observed_at=observed_at)
                txs = wealth_store.list_transactions(user_id, pid)
                ledger = wealth_ledger.build(txs)
                account["discrepancies"] = wealth_broker_sync.reconcile(
                    account, {ticker: sum(lot.shares for lot in lots) for ticker, lots in ledger.positions.items()})
            except Exception:
                logger.exception("Brokerage snapshot/reconciliation failure")
                account["sync_error"] = "Unable to persist or reconcile this account"
        return jsonify({"ok": result["connected"], **result})

    # ── Pages ────────────────────────────────────────────────────────────
    def balance_source_label(scope, sync):
        if scope["schwab"]:
            if not sync["live"] and not sync["stored"]:
                return "Schwab balance unavailable"
            source = "Schwab balances" if sync["live"] and not sync["stored"] else "Schwab snapshot"
            return source + " + manual Wealth" if scope["manual"] else source
        return "Manual Wealth accounts" if scope["manual"] else None

    @bp.get("/wealth")
    def dashboard():
        user_id = uid()
        portfolios = wealth_store.list_portfolios(user_id)
        current = owned(user_id, request.args.get("p"))
        s = summary_for(user_id, current) if portfolios else None
        balance = performance_payload(user_id, current, "all", balance_only=True)
        position = balance["position"]
        scope, sync = balance["account_scope"], balance["sync"]
        rows = position["holdings"]
        share_gaps = {}
        unrecorded = set()
        for account in balance["reconciliation"]:
            for gap in account["positions"]:
                if account["has_transactions"]:
                    share_gaps.setdefault(gap["ticker"], []).append(gap)
                if gap["status"] == "missing_history":
                    unrecorded.add(gap["ticker"])
        ledger_sectors = {row["ticker"]: row.get("sector") for row in (s or {}).get("holdings", [])}
        unrecorded.update(row["ticker"] for row in rows
                          if row["source"] == "schwab" and row["ticker"] not in ledger_sectors)
        values = [row["market_value"] for row in rows]
        subtotal = sum(values) if values and all(value is not None for value in values) else None
        observed_at = min(sync["as_of"], default=None)
        if observed_at:
            stamp = datetime.fromisoformat(observed_at)
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            observed_at = stamp.astimezone(ZoneInfo("America/New_York")).strftime("%b %d · %I:%M %p ET")
        import intrinsic_research
        points = intrinsic_research.portfolio_view([r["ticker"] for r in rows], user_id)
        import dollar_value
        limit = position_limit([current] if current else portfolios)
        value_ranking = dollar_value.rank(points, {row["ticker"]: row.get("weight_pct") for row in rows}, limit)
        valuation_exposure = intrinsic_research.exposure({r["ticker"]: r["market_value"] for r in rows}, points)
        verdict_mix = None
        try:
            import buy_decision
            from database import get_db as _get_db, get_user_setting as _gus
            _c = _get_db()
            try:
                fulls = {r["ticker"]: intrinsic_research.latest(_c, r["ticker"]) for r in rows}
            finally:
                _c.close()
            try:
                _h = buy_decision.hurdle(_gus(user_id, buy_decision.HURDLE_SETTING, None))
            except ValueError:
                _h = buy_decision.HURDLE_DEFAULT
            verdict_mix = buy_decision.portfolio_mix({r["ticker"]: r["market_value"] for r in rows}, points,
                                                     {t: f for t, f in fulls.items() if f}, hurdle_rate=_h)
        except Exception:
            logger.info("verdict mix unavailable", exc_info=True)
        return render_template("wealth_dashboard.html", portfolios=wealth_store.visible_portfolio_tabs(user_id, portfolios), current=current,
                               s=s, rows=rows, balance=position, balance_source=balance_source_label(scope, sync),
                               share_gaps=share_gaps, unrecorded=unrecorded, ledger_sectors=ledger_sectors,
                               broker_subtotal=subtotal,
                               intrinsic_points=points, intrinsic_exposure=valuation_exposure, value_ranking=value_ranking,
                               verdict_mix=verdict_mix,
                               broker_as_of=observed_at, schwab_in_scope=bool(scope["schwab"]),
                               ring=sector_ring((s or {}).get("sectors") or []),
                               kinds=wealth_store.KIND_LABELS, quick_start=QUICK_START)

    @bp.get("/wealth/ledger")
    def ledger_page():
        user_id = uid()
        portfolios = wealth_store.list_portfolios(user_id)
        current = owned(user_id, request.args.get("p")) or (portfolios[0] if portfolios else None)
        txs = wealth_store.list_transactions(user_id, current["id"]) if current else []
        lg = wealth_ledger.build(txs) if current else None
        transfers = [(tx, *performance.transfer_review(tx.get("note"))) for tx in reversed(txs)
                     if tx["type"] in performance.TRANSFER_TYPES]
        return render_template("wealth_ledger.html", portfolios=wealth_store.visible_portfolio_tabs(user_id, portfolios), current=current,
                               txs=list(reversed(txs)), ledger=lg, types=wealth_ledger.TYPES,
                               transfers=transfers, review_transfers=request.args.get("review") == "transfers",
                               kinds=wealth_store.KIND_LABELS, quick_start=QUICK_START)

    @bp.get("/wealth/scoreboard")
    def scoreboard_page():
        current = owned(uid(), request.args.get("p"))
        return redirect(url_for("wealth.performance_page", p=current["id"] if current else None,
                                _anchor="pc-return-history"))

    def performance_profiles(user_id, portfolios):
        goals, profiles = wealth_store.performance_settings(user_id)
        for p in portfolios:
            profiles.setdefault(p["id"], {})
        return goals, profiles

    def performance_broker(user_id, portfolios):
        import sys
        import schwab_account_preferences as prefs
        preferences = prefs.get_preferences(user_id)
        stored = {}
        aliases = {}
        saved_snapshots = wealth_store.list_broker_snapshots(user_id)
        for row in saved_snapshots:
            key = row["account_key"]
            snapshot = row["snapshot"]
            canonical = str(snapshot.get("account_id") or key)
            aliases[key] = canonical
            if wealth_broker_sync.is_in_wealth((canonical, key), preferences):
                if canonical not in stored or row["synced_at"] > stored[canonical]["as_of"]:
                    stored[canonical] = dict(snapshot, as_of=row["synced_at"], live=False)
        legacy = sys.modules.get("app")
        max_age = getattr(legacy, "_SCHWAB_CACHE_TTL", 60)
        cached = _cached_schwab_summary(user_id, max_age=max_age)
        entry = getattr(legacy, "_schwab_account_cache", {}).get(user_id) or {}
        stamp = entry.get("ts")
        if not cached or not cached.get("connected") or not stamp or time.time() - stamp >= max_age:
            return stored, aliases, preferences, False
        accounts = cached.get("accounts")
        if not isinstance(accounts, list) or any(not wealth_broker_sync.account_keys(a) for a in accounts):
            return stored, aliases, preferences, False
        live_aliases = wealth_broker_sync.account_aliases(accounts)
        if any(key not in live_aliases for a in accounts for key in wealth_broker_sync.account_keys(a)):
            return stored, aliases, preferences, False
        # The live roster is authoritative. A stored alias is useful only when
        # that exact canonical key also appears in the current response.
        aliases = wealth_broker_sync.include_stored_aliases(live_aliases, saved_snapshots)
        included = [a for a in accounts
                    if wealth_broker_sync.is_in_wealth(wealth_broker_sync.preference_keys(a, aliases), preferences)]
        discovered = wealth_broker_sync.discover(dict(cached, accounts=included), portfolios, [], aliases=aliases)
        observed_at = datetime.fromtimestamp(stamp, timezone.utc)
        as_of = observed_at.isoformat()
        stored_as_of = observed_at.replace(tzinfo=None).isoformat(timespec="microseconds")
        portfolios_by_id = {p["id"]: p for p in portfolios}
        snapshots = {}
        for account in discovered["accounts"]:
            key = account["account_id"]
            previous = stored.get(key, {})
            if previous.get("as_of", "") > stored_as_of:
                snapshots[key] = previous
                continue
            last_four = account.get("account_last_four") or previous.get("account_last_four")
            snapshots[key] = dict(account, account_last_four=last_four, as_of=as_of, live=True)
            if wealth_calc._f(account.get("total_value")) is not None and stored_as_of > previous.get("as_of", ""):
                portfolio = portfolios_by_id.get(account.get("portfolio_id"))
                stored_key = portfolio["broker_account"] if portfolio else key
                try:
                    wealth_store.save_broker_snapshot(user_id, stored_key,
                        dict(account, account_last_four=last_four), observed_at=observed_at)
                except Exception:
                    logger.warning("Unable to save the current Schwab observation", exc_info=True)
        excluded = {wealth_broker_sync.account_keys(a)[0] for a in accounts if a not in included}
        preferences.update({key: {"include_wealth": False} for key in excluded})
        return snapshots, aliases, preferences, True

    def performance_payload(user_id, current, strategy, *, balance_only=False):
        today = datetime.now(ZoneInfo("America/New_York")).date()
        portfolios = wealth_store.list_portfolios(user_id)
        goals, profiles = performance_profiles(user_id, portfolios)
        broker, aliases, preferences, roster_confirmed = performance_broker(user_id, portfolios)
        by_account = {}
        for tx in wealth_store.list_transactions(user_id):
            by_account.setdefault(tx["portfolio_id"], []).append(tx)
        all_ledgers = {p["id"]: wealth_ledger.build([tx for tx in by_account.get(p["id"], [])
                       if str(tx["date"])[:10] <= today.isoformat()]) for p in portfolios}
        paired, transfer_issues = performance.transfers(all_ledgers)

        def broker_key(portfolio):
            key = str(portfolio.get("broker_account") or "")
            return aliases.get(key, key)

        issues, available, groups = [], [], {}
        selection_issue = None
        for p in portfolios:
            key = broker_key(p)
            if key and not wealth_broker_sync.is_in_wealth((key, p["broker_account"]), preferences):
                if current and current["id"] == p["id"]:
                    selection_issue = "This account is excluded from Wealth in Schwab Account settings."
                continue
            if key and roster_confirmed and key not in broker and p["id"] not in by_account:
                issues.append("Unused Wealth entries absent from the latest Schwab account list were omitted.")
                continue
            available.append(p)
            if key:
                groups.setdefault(key, []).append(p)

        selected = [p for p in available if p["id"] == current["id"]] if current else available
        if current and not selected:
            selection_issue = selection_issue or "This Wealth entry is absent from the latest Schwab account list."
            issues.append(selection_issue)
        buckets = {key: {"ledgers": {}, "broker": [], "manual": {}, "history_issues": [], "reconciliation": []}
                   for key in performance.STRATEGIES}
        covered = set()
        for p in selected:
            pid = p["id"]
            profile = profiles[pid]
            bucket = buckets[profile.get("strategy", "unclassified")]
            key = broker_key(p)
            label = wealth_broker_sync.portfolio_label(p, broker.get(key))
            if key and (key in covered or len(groups.get(key, [])) > 1):
                bucket["history_issues"].append("Multiple ledger accounts reference the same Schwab account. Review the mappings.")
                if key not in covered and key in broker:
                    bucket["broker"].append(broker[key])
                covered.add(key)
                continue
            ledger = all_ledgers[pid]
            if key:
                covered.add(key)
                snapshot = broker.get(key)
                if snapshot is None:
                    bucket["history_issues"].append(f"{label}: Schwab snapshot unavailable.")
                    bucket["broker"].append({})
                else:
                    bucket["broker"].append(snapshot)
                    quantities = {ticker: sum(lot.shares for lot in lots) for ticker, lots in ledger.positions.items()}
                    discrepancies = wealth_broker_sync.reconcile(snapshot, quantities)
                    cash = wealth_calc._f(snapshot.get("cash"))
                    for discrepancy in discrepancies:
                        bucket["history_issues"].append(
                            f"{label}: {discrepancy['ticker']} ledger shares differ from Schwab by "
                            f"{discrepancy['difference']:g}.")
                    cash_difference = round(cash - ledger.cash, 2) if cash is not None else None
                    cash_matches = cash is not None and abs(cash - ledger.cash) <= .02
                    if not cash_matches:
                        bucket["history_issues"].append(f"{label}: Schwab cash cannot be reconciled with the ledger.")
                    bucket["reconciliation"].append(dict(account=label, portfolio_id=pid,
                        has_transactions=bool(ledger.first_date), history_confirmed=bool(profile.get("history_confirmed")),
                        ledger_start=ledger.first_date.isoformat() if ledger.first_date else None,
                        live=bool(snapshot.get("live")), unsupported_positions=snapshot.get("unsupported_positions"),
                        broker_cash=cash, cash_matches=cash_matches,
                        ledger_cash=round(ledger.cash, 2) if ledger.first_date else None,
                        cash_difference=cash_difference if ledger.first_date and not cash_matches else None,
                        positions=discrepancies, transfer_review_count=len(transfer_issues.get(pid, ()))))
                    if snapshot.get("unsupported_positions"):
                        bucket["history_issues"].append(f"{label}: the ledger cannot value one or more Schwab positions.")
                    if not profile.get("history_confirmed"):
                        bucket["history_issues"].append(f"{label}: confirm complete ledger coverage in Account settings.")
                    if not snapshot.get("live"):
                        bucket["history_issues"].append(f"{label}: refresh Schwab to verify current ledger balances.")
            elif ledger.first_date:
                bucket["manual"][pid] = ledger
            if ledger.first_date or ledger.issues:
                bucket["ledgers"][pid] = ledger
        if not current:
            for key, snapshot in broker.items():
                if key not in covered:
                    buckets["unclassified"]["broker"].append(snapshot)
                    label = wealth_broker_sync.portfolio_label({"name": "Schwab account"}, snapshot)
                    buckets["unclassified"]["history_issues"].append(
                        f"{label}: use Sync Schwab to add this account to the selector.")

        def combine(names):
            result = {"ledgers": {}, "broker": [], "manual": {}, "history_issues": [], "reconciliation": []}
            for name in names:
                bucket = buckets[name]
                result["ledgers"].update(bucket["ledgers"])
                result["broker"].extend(bucket["broker"])
                result["manual"].update(bucket["manual"])
                result["history_issues"].extend(bucket["history_issues"])
                result["reconciliation"].extend(bucket["reconciliation"])
            return result

        chosen = combine([strategy] if strategy != "all" else buckets)
        current_tickers = {ticker for ledger in chosen["manual"].values() for ticker in ledger.positions}
        quotes = (price_lookup(current_tickers) or {}) if current_tickers else {}
        quotes = {t: q for t, q in quotes.items() if (wealth_calc._f(q.get("price")) or 0) > 0}
        def balance(bucket):
            return wealth_service.performance_balance(bucket["manual"], bucket["broker"], quotes, today)

        sync = dict(live=sum(bool(b.get("live")) for b in chosen["broker"]),
                    stored=sum(bool(b.get("as_of")) and not b.get("live") for b in chosen["broker"]),
                    as_of=sorted({b["as_of"] for b in chosen["broker"] if b.get("as_of")}))
        if balance_only:
            return dict(ok=True, position=balance(chosen), sync=sync, reconciliation=chosen["reconciliation"],
                        account_scope=dict(schwab=len(chosen["broker"]), manual=len(chosen["manual"])),
                        strategies={name: {key: values[key] for key in ("value", "cash", "unrealized")}
                                    for name, values in ((name, balance(bucket)) for name, bucket in buckets.items())
                                    if strategy in ("all", name)})

        tickers = {ticker for ledger in chosen["ledgers"].values() for _, _, held in ledger.snapshots for ticker in held}
        tickers.update(event["ticker"] for ledger in chosen["ledgers"].values() for event in ledger.events
                       if event["transaction"]["type"] in ("TRANSFER_IN", "TRANSFER_OUT"))
        historical = history_for(tickers | {performance.BENCHMARK} | ({"SPY"} if chosen["ledgers"] else set()))
        closes = {t: historical[t][0] for t in tickers}
        splits = {t: historical[t][1] for t in tickers}
        provider_splits = {t: rows for t, rows in splits.items() if rows is not None}
        spy = historical.get("SPY", ([], None))[0]
        benchmark = historical.get(performance.BENCHMARK, ([], None))[0]
        from exchange_schedule import session_status
        session = session_status()
        now = datetime.now(ZoneInfo("America/New_York"))
        closing_hour = 13 if session["early_close"] else 16
        same_day_closed = session["known"] and now.hour >= closing_hour
        calendar = sorted({day for day, _ in [*spy, *benchmark]
                           if day < today or (day == today and same_day_closed)})
        sessions = set(calendar)
        benchmark = [(day, value) for day, value in benchmark if day in sessions]

        def calculate(bucket):
            ledgers = bucket["ledgers"]
            current_balance = balance(bucket)
            warnings = [*bucket["history_issues"],
                        *(issue for ledger in ledgers.values() for issue in performance.ledger_issues(ledger))]
            warnings.extend(issue for pid in ledgers for issue in transfer_issues.get(pid, ()))
            flow_stocks = provider_splits if len(provider_splits) == len(tickers) else None
            flows, security_flows, flow_issues = performance.external_flows(ledgers, paired, closes, flow_stocks)
            warnings.extend(flow_issues)
            for ledger in ledgers.values():
                warnings.extend(performance.split_issues(ledger, provider_splits, today))
            activity = performance.ledger_activity(ledgers, paired, today)
            trusted = bool(ledgers) and not warnings
            position = {**current_balance, "as_of": today.isoformat()}
            if trusted:
                rollup = {field: sum(year[field] for year in activity.values()) for field in (
                    "realized", "dividends", "interest", "fees", "deposits", "withdrawals")}
            else:
                rollup = dict.fromkeys(("realized", "dividends", "interest", "fees", "deposits", "withdrawals"))
            position.update(rollup)
            recorded = activity.get(today.year)
            position["recorded_activity_ytd"] = ({key: recorded[key] for key in
                ("deposits", "withdrawals", "dividends", "interest", "fees")} if recorded else None)
            position["recorded_options_ytd"] = ({key: recorded[key] for key in
                ("option_count", "option_realized", "option_fees")} if recorded and recorded["option_count"] else None)
            position["capital_flows_to_date"] = sum(value for _, value in flows) if trusted else None
            position["investment_profit"] = (position["value"] - position["capital_flows_to_date"]
                if trusted and position["value"] is not None else None)
            for field in ("dividends", "fees"):
                position[f"{field}_ytd"] = activity.get(today.year, {}).get(field, 0.) if trusted else None
            if not trusted or not calendar:
                history = {"ok": False, "reason": (warnings[0] if warnings else
                           selection_issue or ("Daily market history is unavailable." if ledgers else
                                               "Add or import activity in Transactions."))}
            else:
                series = wealth_history.build_series(list(ledgers.values()), closes, calendar, today=today,
                                                      flows=flows, provider_splits=flow_stocks)
                if series["ok"]:
                    history = {"ok": True, **performance.analyze(series, benchmark, ledgers, security_flows, goals)}
                    history["dividends_by_year"] = {point: row["dividends"] for point, row in activity.items()}
                    history["reinvested"] = sum(e["transaction"]["type"] == "REINVEST" for ledger in ledgers.values()
                                                for e in ledger.events)
                else:
                    history = series
            return position, history, sorted(set(warnings)), activity if trusted else {}

        position, history, warnings, activity = calculate(chosen)
        strategies = {}
        for name, bucket in buckets.items():
            if strategy != "all" and strategy != name:
                continue
            p, h, _, _ = calculate(bucket) if strategy == "all" else (position, history, warnings, activity)
            strategies[name] = {key: p[key] for key in ("value", "cash", "unrealized", "realized", "dividends_ytd")}
            strategies[name]["return_pct"] = (h.get("periods") or [{}] * 5)[4].get("portfolio")
        year = today.year
        year_rows = []
        all_accounts = not current and strategy == "all"
        monthly = performance.monthly_contributions(chosen["ledgers"], paired, today) if activity and all_accounts else None
        first_recorded = min((ledger.first_date for ledger in chosen["ledgers"].values() if ledger.first_date), default=None)
        for point in sorted({year, year + 1, *activity, *goals, *(int(y) for y in history.get("years", {}))}, reverse=True):
            goal = goals.get(point, performance.DEFAULT_GOAL)
            row = activity.get(point)
            net = row["deposits"] - row["withdrawals"] if row is not None else (
                0. if activity and min(activity) < point <= year else None)
            plan = goal.get("contribution_plan")
            projection = performance.contribution_projection(
                point, plan, goal["contribution"], net, today, all_accounts=all_accounts)
            chart = performance.contribution_chart(point, plan, goal["contribution"], today,
                                                   monthly if net is not None else None, first_recorded)
            year_rows.append(dict(year=point, **goal, projection=projection, contribution_chart=chart,
                                  net=net, planned=point > year, saved=point in goals,
                                  remaining=max(0., goal["contribution"] - net) if net is not None else None,
                                  actual_return=history.get("years", {}).get(point)))
        reference = None if history["ok"] else performance.reference_history(
            benchmark, today, goals.get(year, performance.DEFAULT_GOAL))
        return dict(ok=True, position=position, history=history, reference=reference, warnings=sorted(set(issues + warnings)),
                    strategies=strategies, goals=year_rows, reconciliation=chosen["reconciliation"],
                    selected_goal=next(row for row in year_rows if row["year"] == year),
                    accounts=[dict(id=p["id"], name=p["name"],
                                   label=wealth_broker_sync.portfolio_label(p, broker.get(broker_key(p))),
                                   linked=bool(p.get("broker_account")),
                                   strategy=profiles[p["id"]].get("strategy", "unclassified"),
                                   history_confirmed=bool(profiles[p["id"]].get("history_confirmed")))
                              for p in available],
                    benchmark=dict(label=performance.BENCHMARK_LABEL, symbol=performance.BENCHMARK,
                                   source="Yahoo Finance", as_of=benchmark[-1][0].isoformat() if benchmark else None),
                    sync=sync, days_left=(date(year, 12, 31) - today).days)

    @bp.get("/api/wealth/scoreboard")
    def scoreboard_api():
        user_id = uid()
        current = owned(user_id, request.args.get("p"))
        return jsonify(performance_payload(user_id, current, "all")["history"])

    @bp.get("/wealth/performance")
    def performance_page():
        user_id = uid()
        current = owned(user_id, request.args.get("p"))
        plan_year = request.args.get("year", type=int)
        return render_template("wealth_performance.html", current=current, plan_year=plan_year,
                               portfolios=wealth_store.list_portfolios(user_id), strategies=performance.STRATEGIES)

    @bp.get("/api/wealth/performance")
    def performance_api():
        user_id = uid()
        current = owned(user_id, request.args.get("p"))
        strategy = request.args.get("strategy", "all")
        if strategy != "all" and strategy not in performance.STRATEGIES:
            abort(400)
        return jsonify(performance_payload(user_id, current, strategy,
                                           balance_only=request.args.get("view") == "balance"))

    # ── Outlook: projection, goal odds, stress tests, income, holdings ──
    _OUTLOOK_BARS: dict = {}
    _OUTLOOK_THESIS: dict = {}

    def outlook_bars(ticker):
        import time as _t
        hit = _OUTLOOK_BARS.get(ticker)
        if hit and _t.time() - hit[0] < 6 * 3600:
            return hit[1]
        try:
            bars = bars_lookup(ticker)
        except Exception as exc:
            logger.debug("outlook bars %s: %s", ticker, exc)
            bars = None
        _OUTLOOK_BARS[ticker] = (_t.time(), bars)
        return bars

    def outlook_inputs(user_id, current):
        payload = performance_payload(user_id, current, "all", balance_only=True)
        position = payload.get("position") or {}
        holdings = [{"ticker": h["ticker"], "value": h.get("market_value") or 0.0,
                     "cost": h.get("cost_basis"), "shares": h.get("shares")}
                    for h in position.get("holdings") or [] if (h.get("market_value") or 0) > 0]
        today = datetime.now(ZoneInfo("America/New_York")).date()
        goals, _ = wealth_store.performance_settings(user_id)
        goal = goals.get(today.year) or goals.get(today.year - 1) or {}
        cutoff = (today - timedelta(days=365)).isoformat()
        pids = {current["id"]} if current else {p["id"] for p in wealth_store.list_portfolios(user_id)}
        divs = sum(wealth_calc._f(tx.get("amount")) or 0.0 for tx in wealth_store.list_transactions(user_id)
                   if tx["portfolio_id"] in pids and tx["type"] == "DIVIDEND" and str(tx["date"])[:10] >= cutoff)
        return position, holdings, goal, divs, today

    @bp.get("/api/wealth/outlook")
    def outlook_api():
        import wealth_outlook
        user_id = uid()
        current = owned(user_id, request.args.get("p"))
        position, holdings, goal, divs, today = outlook_inputs(user_id, current)
        cash = wealth_calc._f(position.get("cash")) or 0.0
        contrib = wealth_calc._f(request.args.get("contribution"))
        if contrib is None or not 0 <= contrib <= 1e8:
            # Same goal the page header shows: the saved one, else the
            # performance default, so the two never disagree.
            import wealth_performance as _wp
            contrib = (wealth_calc._f(goal.get("contribution"))
                       or wealth_calc._f(_wp.DEFAULT_GOAL.get("contribution")) or 0.0)
        if not holdings and cash <= 0:
            return jsonify(ok=False, error="No holdings or cash to project yet.")
        # Daily history for every holding plus SPY, fetched side by side
        # (one at a time made a cold Performance load wait on each in turn).
        names = list(dict.fromkeys([h["ticker"] for h in holdings] + ["SPY"]))
        with ThreadPoolExecutor(max_workers=6) as pool:
            fetched = dict(zip(names, pool.map(outlook_bars, names)))
        bars = {h["ticker"]: fetched.get(h["ticker"]) for h in holdings}
        result = wealth_outlook.build(holdings, cash, contrib, bars, fetched.get("SPY"), divs)
        if not result.get("ok"):
            return jsonify(result)
        target = wealth_calc._f(request.args.get("target"))
        by = request.args.get("by", type=int)
        value = result["value"]
        goals_out = []
        if target and by and by > today.year:
            goals_out.append(wealth_outlook.goal_odds(value, contrib, result["mu"], result["sigma"],
                                                      target, by - today.year))
        for mult, yrs in ((2, 5), (5, 10), (10, 20)):
            t = max(10000.0, round(value * mult, -3))
            goals_out.append(wealth_outlook.goal_odds(value, contrib, result["mu"], result["sigma"], t, yrs))
        result["goals"] = goals_out
        result["year0"] = today.year
        try:
            import globe_sectors as _gs
            smap = _gs.sector_map(h["ticker"] for h in holdings)
        except Exception:
            smap = {}
        by_t = {h["ticker"]: h for h in holdings}
        for h in result["holdings"]:
            src = by_t.get(h["ticker"]) or {}
            h["value"] = round(src.get("value") or 0, 2)
            h["cost"] = src.get("cost")
            h["sector"] = smap.get(h["ticker"]) or "Other"
        # The daily value record: today's value, kept going forward.
        scope = f"p{current['id']}" if current else "all"
        try:
            invested = sum(h["value"] for h in holdings)
            wealth_store.record_value(user_id, scope, today.isoformat(), value, invested)
            result["value_log"] = wealth_store.value_log(user_id, scope)
        except Exception as exc:
            logger.debug("value log: %s", exc)
            result["value_log"] = []
        return jsonify(result)

    @bp.get("/api/wealth/outlook/holdings")
    def outlook_holdings_api():
        import time as _t
        import thesis as _th
        user_id = uid()
        current = owned(user_id, request.args.get("p"))
        _, holdings, _, _, _ = outlook_inputs(user_id, current)
        def thesis_row(t):
            hit = _OUTLOOK_THESIS.get(t)
            if not hit or _t.time() - hit[0] > 6 * 3600:
                row = {"ticker": t}
                try:
                    data, _fetched = fundamentals_lookup(t)
                    v = (_th.build_thesis(data or {}, t) or {}).get("value") or {}
                    z = (v.get("zones") or {}).get("meta") or {}
                    pro = v.get("pro") or {}
                    lens = pro.get("fcf_lens") or {}
                    row.update(zone=z.get("label"), zone_short=z.get("short"), zone_tone=z.get("tone"),
                               implied=lens.get("implied"), implied_fmt=lens.get("implied_fmt"),
                               word=lens.get("word"), tone=lens.get("tone"),
                               delivered=pro.get("delivered"), delivered_fmt=pro.get("delivered_fmt"))
                except Exception as exc:
                    logger.debug("outlook thesis %s: %s", t, exc)
                hit = (_t.time(), row)
                _OUTLOOK_THESIS[t] = hit
            return dict(hit[1], weight=None)
        # Side by side: each holding is a filings lookup plus share-count and
        # TTM calls, so twelve in a row could hold the card for half a minute.
        with ThreadPoolExecutor(max_workers=6) as pool:
            rows = list(pool.map(thesis_row, [h["ticker"] for h in holdings[:12]]))
        total = sum(h["value"] for h in holdings) or 0
        for r, h in zip(rows, holdings):
            r["value"] = h["value"]
            r["weight"] = round(h["value"] / total, 4) if total else None
            r["return_pct"] = round((h["value"] / h["cost"] - 1) * 100, 2) if h.get("cost") else None
        return jsonify(ok=True, holdings=rows)

    @bp.post("/api/wealth/performance/sync")
    def performance_sync():
        result = brokerage_discovery()
        if isinstance(result, tuple):
            return jsonify(ok=False), result[1]
        data = result.get_json()
        accounts = data.get("accounts", [])
        failed = sum(bool(account.get("sync_error")) for account in accounts)
        return jsonify(ok=bool(data.get("ok")) and not failed, synced=len(accounts) - failed)

    def history_portfolio(user_id, pid):
        portfolio = owned(user_id, pid)
        if not portfolio:
            abort(404)
        return portfolio

    def history_signer():
        return URLSafeTimedSerializer(current_app.secret_key, salt="wealth-schwab-history-v1")

    def history_mapping_tag(key):
        secret = current_app.secret_key
        if isinstance(secret, str):
            secret = secret.encode()
        return hmac.digest(secret, ("wealth-schwab-history:" + key).encode(), "sha256").hex()

    @bp.get("/api/wealth/performance/history/<int:pid>")
    def performance_recent_transactions(pid):
        user_id = uid()
        history_portfolio(user_id, pid)
        return jsonify(ok=True, transactions=wealth_store.recent_transactions(user_id, pid))

    @bp.post("/api/wealth/performance/history/<int:pid>/preview")
    def performance_history_preview(pid):
        import schwab
        import schwab_account_preferences as prefs

        user_id = uid()
        portfolio = history_portfolio(user_id, pid)
        broker_key = str(portfolio.get("broker_account") or "")
        if not broker_key:
            return jsonify(ok=False, error="Select a Schwab-linked account or upload a CSV."), 400
        values = request.get_json(silent=True)
        if not isinstance(values, dict):
            abort(400)
        today = datetime.now(ZoneInfo("America/New_York")).date()
        try:
            start = date.fromisoformat(values.get("start_date")) if values.get("start_date") else today - timedelta(days=364)
            end = date.fromisoformat(values.get("end_date")) if values.get("end_date") else today
        except (TypeError, ValueError):
            return jsonify(ok=False, error="Enter valid start and end dates."), 400
        if end > today or not 0 <= (end - start).days <= 364:
            return jsonify(ok=False, error="Choose a date window up to 365 days, ending today or earlier."), 400
        try:
            accounts = schwab.fetch_account_hashes(user_id)
            matches = [(number, key) for number, key in accounts.items() if broker_key in (number, key)]
            if len(matches) != 1:
                return jsonify(ok=False, error="This account could not be matched. Sync Schwab or upload its CSV."), 409
            number, account_hash = matches[0]
            if not wealth_broker_sync.is_in_wealth((account_hash, number), prefs.get_preferences(user_id)):
                return jsonify(ok=False, error="This account is excluded from Wealth."), 409
            raw = schwab.fetch_transaction_history(account_hash, start, end, user_id=user_id)
        except Exception:
            logger.info("Read-only Schwab history request unavailable")
            return jsonify(ok=False, error="Schwab history is unavailable. Try again or upload the account's CSV."), 503
        if len(raw) > 1000:
            return jsonify(ok=False, error="This range has too many transactions to review at once. Choose a shorter range."), 400
        result = wealth_schwab_history.normalize(raw, start, end)
        token = history_signer().dumps({"user": user_id, "portfolio": pid,
                                      "mapping": history_mapping_tag(broker_key), "rows": result["transactions"]})
        return jsonify(ok=True, **result, token=token, start=start.isoformat(), end=end.isoformat())

    @bp.post("/api/wealth/performance/history/<int:pid>/commit")
    def performance_history_commit(pid):
        user_id = uid()
        portfolio = history_portfolio(user_id, pid)
        broker_key = str(portfolio.get("broker_account") or "")
        values = request.get_json(silent=True)
        if not isinstance(values, dict) or not isinstance(values.get("token"), str) or len(values["token"]) > 500_000:
            abort(400)
        try:
            preview = history_signer().loads(values["token"], max_age=900)
        except BadData:
            return jsonify(ok=False, error="Preview expired or invalid. Preview Schwab history again."), 400
        if preview["user"] != user_id or preview["portfolio"] != pid:
            abort(404)
        if not broker_key or not hmac.compare_digest(preview["mapping"], history_mapping_tag(broker_key)):
            return jsonify(ok=False, error="The portfolio's Schwab link changed. Preview history again."), 409
        indexes = values.get("indexes")
        rows = preview["rows"]
        if (not isinstance(indexes, list) or not 0 < len(indexes) <= len(rows)
                or any(type(i) is not int or not 0 <= i < len(rows) for i in indexes)):
            return jsonify(ok=False, error="Select transactions from the preview."), 400
        result = wealth_store.add_transactions(user_id, pid, [rows[i] for i in sorted(set(indexes))],
                                               source="schwab_api", broker_key=broker_key)
        if result.get("mapping_changed"):
            return jsonify(ok=False, error="The portfolio's Schwab link changed. Preview history again."), 409
        return jsonify(ok=True, **result)

    @bp.post("/api/wealth/performance/goals/<int:year>/preview")
    @bp.put("/api/wealth/performance/goals/<int:year>")
    def performance_goals(year):
        user_id = uid()
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            abort(400)
        rate, amount = wealth_calc._f(data.get("return_pct")), wealth_calc._f(data.get("contribution"))
        today = datetime.now(ZoneInfo("America/New_York")).date()
        if not 1900 <= year <= today.year + 1:
            return jsonify(error="Choose the current year, next year, or a historical goal year."), 400
        if amount is None or not 0 < amount <= 1e10:
            return jsonify(error="Enter a positive annual contribution goal."), 400
        try:
            plan = performance.clean_contribution_plan(year, data.get("contribution_plan"))
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        if request.method == "POST":
            return jsonify(projection=performance.contribution_projection(year, plan, amount, None, today))
        if rate is None or not -100 < rate <= 10000:
            return jsonify(error="Enter a return target above −100% and no more than 10,000%."), 400
        if "contribution_plan" not in data:
            goals, _ = wealth_store.performance_settings(user_id)
            plan = goals.get(year, {}).get("contribution_plan")
        setting = {"return_pct": rate, "contribution": amount}
        if plan is not None:
            setting["contribution_plan"] = plan
        wealth_store.save_performance_setting(user_id, "goal", year, setting)
        return jsonify(ok=True)

    # ── Risk Center ──────────────────────────────────────────────────────
    @bp.get("/wealth/risk")
    def risk_page():
        user_id = uid()
        current = owned(user_id, request.args.get("p"))
        import wealth_risk
        return render_template("wealth_risk.html", current=current, portfolios=wealth_store.list_portfolios(user_id),
                               assumptions=wealth_risk.assumptions(), recovery=wealth_risk.DEFAULT_RECOVERY_PCT)

    @bp.get("/api/wealth/risk")
    def risk_api():
        import wealth_outlook
        import wealth_risk
        user_id = uid()
        current = owned(user_id, request.args.get("p"))
        recovery = wealth_calc._f(request.args.get("recovery"))
        if recovery is None or not 0 <= recovery <= 30:
            recovery = wealth_risk.DEFAULT_RECOVERY_PCT
        try:
            position, holdings, _goal, _divs, today = outlook_inputs(user_id, current)
        except Exception as exc:
            logger.warning("risk inputs failed: %s", exc)
            return jsonify(ok=False, error="Portfolio data is unavailable right now. Try again shortly."), 503
        cash = max(0.0, wealth_calc._f(position.get("cash")) or 0.0)
        if not holdings and cash <= 0:
            return jsonify(ok=False, empty=True, error="No holdings yet. Sync Schwab or add transactions first.")
        try:
            import globe_sectors as _gs
            smap = _gs.sector_map(h["ticker"] for h in holdings)
        except Exception:
            smap = {}
        rows = [{"ticker": h["ticker"], "value": float(h["value"]),
                 "sector": wealth_risk.sector_name(smap.get(h["ticker"]), h["ticker"])} for h in holdings]
        names = list(dict.fromkeys([h["ticker"] for h in rows] + ["SPY"]))
        with ThreadPoolExecutor(max_workers=6) as pool:
            fetched = dict(zip(names, pool.map(outlook_bars, names)))
        bars = {h["ticker"]: fetched.get(h["ticker"]) for h in rows}
        measured = wealth_risk.measured(rows, cash, bars, fetched.get("SPY"))
        betas = {t: v.get("beta") for t, v in measured["per_holding"].items()}
        conc = wealth_risk.concentration(rows, cash)
        plan = (wealth_store.roadmap(user_id) or {}).get("plan")
        historical = wealth_outlook.stress(rows, bars, {t: b or 1.2 for t, b in betas.items()}, conc["total"], cash)
        try:
            import wealth_etf_lookthrough as etf_lookthrough
            snaps = etf_lookthrough.load_snapshots([h["ticker"] for h in rows])
        except Exception:
            snaps = {}
        priced = [h for h in position.get("holdings") or [] if h.get("price_source")]
        position_meta = {"value": conc["total"], "as_of": position.get("as_of"),
                         "sources": sorted({str(h["price_source"]) for h in priced}),
                         "latest_price": max((str(h.get("price_as_of")) for h in priced if h.get("price_as_of")), default=None),
                         "stale": sorted({h["ticker"] for h in position.get("holdings") or [] if h.get("stale")})}
        return jsonify(ok=True, today=today.isoformat(), concentration=conc, measured=measured,
                       overlap=wealth_risk.overlap(rows, snaps, conc["total"]),
                       stress=wealth_risk.stress(rows, cash, betas, plan=plan, today=today, recovery_pct=recovery,
                                                 historical=historical),
                       recovery_pct=recovery, has_plan=bool(plan),
                       position=position_meta, scope="account" if current else "all",
                       account=current["name"] if current else None)

    # ── Millionaire Roadmap ──────────────────────────────────────────────
    def roadmap_today():
        return datetime.now(ZoneInfo("America/New_York")).date()

    def roadmap_record(user_id):
        """The saved roadmap; the app owner's own plan is filled in on first visit."""
        data = wealth_store.roadmap(user_id)
        if data.get("plan") is None and (current_user() or {}).get("is_admin"):
            plan = dict(roadmap.OWNER_PLAN)
            base = roadmap.baseline(plan)
            data["plan"] = plan
            data["baselines"] = [{"saved_at": roadmap_today().isoformat(), "plan": plan, "goal_date": base["goal_date"],
                                  "years": base["years"], "path": base["path"], "note": "Starting plan"}]
            wealth_store.save_roadmap(user_id, data)
        return data

    @bp.route("/wealth/legacy", methods=["GET", "POST"])
    def legacy_page():
        from database import get_user_setting, set_user_setting
        import json

        user_id = uid()
        current = owned(user_id, request.args.get("p"))
        defaults = {"other_assets": "", "debts": "", "years": "20", "growth": "5", "target": ""}
        key = f"wealth_legacy_plan:{current['id'] if current else 'all'}"
        try:
            saved_plan = json.loads(get_user_setting(user_id, key, "{}"))
        except (TypeError, ValueError):
            saved_plan = {}
        plan = {**defaults, **saved_plan} if isinstance(saved_plan, dict) else defaults.copy()
        error = None
        if request.method == "POST":
            plan = {key: request.form.get(key, "").strip()[:24] for key in defaults}
            parsed = {key: _num(value) for key, value in plan.items()}
            asset_keys = ("other_assets", "debts")
            if (not all(parsed[field] is not None and 0 <= parsed[field] <= 1_000_000_000_000
                        for field in asset_keys)
                    or (plan["target"] and (parsed["target"] is None or not 0 <= parsed["target"] <= 1_000_000_000_000))
                    or parsed["years"] not in range(1, 61) or parsed["growth"] is None
                    or not -50 <= parsed["growth"] <= 30):
                error = "Enter nonnegative amounts, 1–60 whole years and a growth rate from −50% to 30%."
            else:
                set_user_setting(user_id, key, json.dumps(plan))
                return redirect(url_for("wealth.legacy_page", p=current["id"] if current else None, saved=1))
        payload = performance_payload(user_id, current, "all", balance_only=True)
        position = payload.get("position") or {}
        investment = _num(position.get("value"))
        assets, debts = _num(plan["other_assets"]), _num(plan["debts"])
        net = investment + assets - debts if investment is not None and assets is not None and debts is not None else None
        projection = None
        if net is not None and not error:
            projection = investment * (1 + float(plan["growth"]) / 100) ** int(float(plan["years"])) + assets - debts
        return render_template("wealth_legacy.html", current=current, plan=plan, error=error,
                               investment=investment, net=net, projection=projection, target=_num(plan["target"]),
                               saved=request.args.get("saved") == "1", as_of=(payload.get("sync", {}).get("as_of") or [None])[-1])

    @bp.get("/wealth/roadmap")
    def roadmap_page():
        user_id = uid()
        current = owned(user_id, request.args.get("p"))
        return render_template("wealth_roadmap.html", current=current,
                               portfolios=wealth_store.list_portfolios(user_id),
                               presets=roadmap.PRESETS, frequencies=list(roadmap.FREQUENCIES))

    @bp.get("/api/wealth/roadmap")
    def roadmap_api():
        user_id = uid()
        current = owned(user_id, request.args.get("p"))
        today = roadmap_today()
        record = roadmap_record(user_id)
        plan = record.get("plan")
        try:
            payload = performance_payload(user_id, current, "all")
        except Exception as exc:  # the page shows its error state; nothing is guessed
            logger.warning("roadmap performance payload failed: %s", exc)
            return jsonify(ok=False, error="Portfolio data is unavailable right now. Try again shortly."), 503
        position = payload.get("position") or {}
        value = wealth_calc._f(position.get("value"))
        sync = payload.get("sync") or {}
        if sync.get("live"):
            source = "schwab_live"
        elif sync.get("stored"):
            source = "schwab_stored"
        elif value is not None:
            source = "ledger"
        else:
            source = None
        history = payload.get("history") or {}
        net_by_year = {row["year"]: row.get("net") for row in payload.get("goals") or []}
        goals, _ = wealth_store.performance_settings(user_id)
        scope = f"p{current['id']}" if current else "all"
        log = []
        try:
            if value is not None and source in ("schwab_live", "ledger"):
                wealth_store.record_value(user_id, scope, today.isoformat(), value)
            log = wealth_store.value_log(user_id, scope)
        except Exception as exc:
            logger.debug("roadmap value log: %s", exc)
        meta = dict(ok=True, warnings=payload.get("warnings") or [], sync=sync, value_source=source,
                    scope="account" if current else "all", account=current["name"] if current else None,
                    baselines=[{k: b.get(k) for k in ("saved_at", "goal_date", "note", "plan")}
                               for b in record.get("baselines") or []])
        if not plan:
            suggestion = dict(roadmap.DEFAULT_PLAN)
            suggestion.update(start_balance=round(value, 2) if value is not None else None,
                              start_year=today.year + 1 if today.month >= 11 else today.year,
                              annual_contribution=(goals.get(today.year) or {}).get("contribution"))
            return jsonify(needs_setup=True, suggestion=suggestion, value=value, **meta)
        baselines = record.get("baselines") or []
        result = roadmap.build(plan, today=today, value_now=value, value_source=source or "none", history=history,
                               net_by_year=net_by_year, year_targets=goals,
                               saved_baseline=baselines[-1] if baselines else None,
                               recorded_milestones=record.get("milestones"), value_log=log)
        # Remember the first day a milestone was seen on a verified balance.
        if source in ("schwab_live", "ledger") and value is not None:
            seen = dict(record.get("milestones") or {})
            new = {str(int(m["amount"])): today.isoformat() for m in result["milestones"]
                   if m["source"] == "today" and str(int(m["amount"])) not in seen}
            if new:
                seen.update(new)
                record["milestones"] = seen
                wealth_store.save_roadmap(user_id, record)
        return jsonify({**result, **meta})

    @bp.put("/api/wealth/roadmap")
    def roadmap_save():
        user_id = uid()
        data = request.get_json(silent=True)
        today = roadmap_today()
        try:
            plan = roadmap.clean_plan((data or {}).get("plan"), today)
        except ValueError as exc:
            return jsonify(ok=False, error=str(exc)), 400
        record = wealth_store.roadmap(user_id)
        changed = record.get("plan") != plan
        record["plan"] = plan
        if changed or not record.get("baselines"):
            # The old plan stays on file; the new one becomes the baseline.
            base = roadmap.baseline(plan)
            note = str((data or {}).get("note") or "")[:120] or ("Plan updated" if record.get("baselines") else "Starting plan")
            record.setdefault("baselines", []).append({"saved_at": today.isoformat(), "plan": plan,
                                                       "goal_date": base["goal_date"], "years": base["years"],
                                                       "path": base["path"], "note": note})
        wealth_store.save_roadmap(user_id, record)
        synced = []
        if (data or {}).get("sync_goals"):
            # Same targets on the Performance and Contributions pages for the
            # years they track (this year and next), once the plan has begun.
            goals, _ = wealth_store.performance_settings(user_id)
            for year in (today.year, today.year + 1):
                if year < plan["start_year"]:
                    continue
                raises = year - plan["start_year"]
                amount = round(plan["annual_contribution"] * (1 + plan["contribution_increase_pct"] / 100) ** raises, 2)
                if amount <= 0:
                    continue
                setting = {"return_pct": plan["return_pct"], "contribution": amount}
                if (goals.get(year) or {}).get("contribution_plan") is not None:
                    setting["contribution_plan"] = goals[year]["contribution_plan"]
                wealth_store.save_performance_setting(user_id, "goal", year, setting)
                synced.append(year)
        return jsonify(ok=True, changed=changed, synced_years=synced)

    @bp.post("/api/wealth/roadmap/simulate")
    def roadmap_simulate():
        uid()
        data = request.get_json(silent=True) or {}
        f = wealth_calc._f
        start_balance, contrib = f(data.get("start_balance")), f(data.get("annual_contribution"))
        target, years = f(data.get("target")), data.get("years")
        increase = f(data.get("increase_pct")) or 0.0
        freq = data.get("frequency") or "monthly"
        try:
            years = int(years)
            begin = date.fromisoformat(str(data.get("start_date") or roadmap_today().isoformat())[:10])
        except (TypeError, ValueError):
            return jsonify(ok=False, error="Check the duration and start date."), 400
        if (start_balance is None or not 0 <= start_balance <= 1e10 or contrib is None or not 0 <= contrib <= 1e9
                or target is None or not 0 < target <= 1e12 or not 1 <= years <= 60
                or freq not in roadmap.FREQUENCIES or not 0 <= increase <= 100):
            return jsonify(ok=False, error="Check the simulator inputs."), 400
        custom = f(data.get("custom_return"))
        returns = None
        picked = data.get("presets")
        if isinstance(picked, list):
            returns = [pct for key, _, pct in roadmap.PRESETS if key in picked]
        if custom is not None and -50 <= custom <= 100:
            returns = sorted(set((returns if returns is not None else [p for _, _, p in roadmap.PRESETS]) + [custom]))
        rows = roadmap.scenarios(start_balance, contrib, start=roadmap_today(), years=years, frequency=freq,
                                 increase_pct=increase, target=target, contribution_start=begin, returns=returns)
        labels = {pct: label for _, label, pct in roadmap.PRESETS}
        for row in rows:
            row["label"] = labels.get(row["return_pct"], f"Custom {row['return_pct']:g}%")
        return jsonify(ok=True, scenarios=rows, hypothetical=True)

    @bp.put("/api/wealth/performance/accounts/<int:pid>")
    def performance_account(pid):
        user_id = uid()
        owned(user_id, pid)
        data = request.get_json(silent=True)
        if (not isinstance(data, dict) or data.get("strategy") not in performance.STRATEGIES
                or not isinstance(data.get("history_confirmed"), bool)):
            abort(400)
        wealth_store.save_performance_setting(user_id, "account", pid, {
            "strategy": data["strategy"], "history_confirmed": data["history_confirmed"]})
        return jsonify(ok=True)

    @bp.after_request
    def prevent_performance_cache(response):
        if request.path.startswith(("/api/wealth/performance", "/api/wealth/scoreboard", "/api/wealth/roadmap",
                                    "/api/wealth/risk")):
            response.headers["Cache-Control"] = "private, no-store"
        return response

    @bp.get("/wealth/lab")
    def lab_page():
        user_id = uid()
        portfolios = wealth_store.list_portfolios(user_id)
        current = owned(user_id, request.args.get("p"))
        s = summary_for(user_id, current) if portfolios else None
        holdings = [{"ticker": h["ticker"], "shares": h["shares"], "avg_cost": h["avg_cost"],
                     "price": h["price"], "price_source": h.get("price_source"), "price_as_of": h.get("price_as_of")}
                    for h in (s or {}).get("holdings", [])]
        for bh in broker_holdings_for(user_id, current):
            holdings = [h for h in holdings if h["ticker"] != bh["ticker"]]
            basis = bh["basis"] / bh["shares"] if bh["basis_known"] else None
            price = bh["market_value"] / bh["shares"] if bh["market_value"] is not None else None
            holdings.append({"ticker": bh["ticker"], "shares": bh["shares"], "avg_cost": basis,
                             "price": price, "price_source": "Schwab snapshot", "price_as_of": bh["as_of"],
                             "source": "schwab_snapshot"})
        return render_template("wealth_lab.html", portfolios=wealth_store.visible_portfolio_tabs(user_id, portfolios), current=current, holdings=holdings,
                               total_value=(s or {}).get("total_value"), cash=(s or {}).get("cash"),
                               ticker=(request.args.get("ticker") or "").upper()[:10])

    # ── Portfolios ───────────────────────────────────────────────────────
    @bp.post("/api/wealth/portfolios")
    def portfolio_create():
        user_id = uid()
        d = request.get_json(silent=True) or {}
        name = str(d.get("name") or "").strip()
        if not name:
            return jsonify({"ok": False, "error": "Give the portfolio a name."}), 400
        if len(wealth_store.list_portfolios(user_id)) >= 20:
            return jsonify({"ok": False, "error": "Up to 20 portfolios."}), 400
        pid = wealth_store.create_portfolio(user_id, name, d.get("kind") or "taxable",
                                            _num(d.get("target_cash_pct")), _num(d.get("max_position_pct")))
        return jsonify({"ok": True, "id": pid})

    @bp.post("/api/wealth/portfolios/<int:pid>")
    def portfolio_update(pid):
        user_id = uid()
        owned(user_id, pid)
        d = request.get_json(silent=True) or {}
        fields = {k: d[k] for k in ("name", "kind", "broker_account") if k in d}
        for k in ("target_cash_pct", "max_position_pct"):
            if k in d:
                fields[k] = _num(d[k])
        wealth_store.update_portfolio(user_id, pid, **fields)
        return jsonify({"ok": True})

    @bp.delete("/api/wealth/portfolios/<int:pid>")
    def portfolio_delete(pid):
        user_id = uid()
        owned(user_id, pid)
        wealth_store.delete_portfolio(user_id, pid)
        return jsonify({"ok": True})

    # ── Transactions ─────────────────────────────────────────────────────
    def _clean_tx(d):
        tx = {"date": str(d.get("date") or "")[:10], "type": str(d.get("type") or "").upper(),
              "ticker": str(d.get("ticker") or "").upper().strip() or None,
              "shares": _num(d.get("shares")), "price": _num(d.get("price")), "amount": _num(d.get("amount")),
              "fees": _num(d.get("fees")) or 0.0, "ratio": _num(d.get("ratio")),
              "note": str(d.get("note") or "")[:200]}
        ty = str(d.get("tax_year") or "").strip()
        tx["tax_year"] = int(ty) if ty.isdigit() and 1990 <= int(ty) <= 2100 else None
        if tx["type"] in wealth_ledger.OPTION_TYPES and tx["ticker"]:
            tx["ticker"] = wealth_ledger.normalize_option_symbol(tx["ticker"]) or tx["ticker"]
        errs = wealth_ledger.validate(tx)
        if tx["tax_year"] and tx["type"] == "DEPOSIT":
            try:
                dy = date.fromisoformat(tx["date"]).year
                if tx["tax_year"] not in (dy, dy - 1) or (tx["tax_year"] == dy - 1 and tx["date"][5:] > "04-15"):
                    errs.append("An IRA deposit can count toward this year, or the prior year only until April 15.")
            except ValueError:
                pass
        if tx["ticker"] and tx["type"] not in wealth_ledger.OPTION_TYPES and not _TICKER.fullmatch(tx["ticker"]):
            errs.append("Ticker looks wrong.")
        return tx, errs

    @bp.post("/api/wealth/transactions")
    def tx_add():
        user_id = uid()
        d = request.get_json(silent=True) or {}
        p = owned(user_id, d.get("portfolio_id"))
        if not p:
            return jsonify({"ok": False, "error": "Choose a portfolio."}), 400
        tx, errs = _clean_tx(d)
        if errs:
            return jsonify({"ok": False, "error": " ".join(errs)}), 400
        wealth_store.add_transactions(user_id, p["id"], [tx], source="manual")
        lg = wealth_ledger.build(wealth_store.list_transactions(user_id, p["id"]))
        return jsonify({"ok": True, "issues": lg.issues[-3:]})

    @bp.put("/api/wealth/transactions/<int:tx_id>")
    def tx_update(tx_id):
        user_id = uid()
        tx, errs = _clean_tx(request.get_json(silent=True) or {})
        if errs:
            return jsonify({"ok": False, "error": " ".join(errs)}), 400
        if not wealth_store.update_transaction(user_id, tx_id, tx):
            abort(404)
        return jsonify({"ok": True})

    @bp.delete("/api/wealth/transactions/<int:tx_id>")
    def tx_delete(tx_id):
        if not wealth_store.delete_transaction(uid(), tx_id):
            abort(404)
        return jsonify({"ok": True})

    @bp.patch("/api/wealth/transactions/<int:tx_id>/transfer")
    def review_ledger_transfer(tx_id):
        user_id = uid()
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify(ok=False, error="Choose a transfer classification."), 400
        note, mode, reference = [data.get(key, "") for key in ("note", "mode", "reference")]
        if not all(isinstance(item, str) for item in (note, mode, reference)) or len(note) > 200:
            return jsonify(ok=False, error="Choose a valid transfer classification."), 400
        try:
            updated = performance.transfer_note(note, mode, reference.strip())
        except ValueError as error:
            return jsonify(ok=False, error=str(error)), 400
        if not wealth_store.update_transfer_note(user_id, tx_id, note, updated):
            return jsonify(ok=False, error="This entry is unavailable or changed. Reload the ledger and try again."), 409
        return jsonify(ok=True, note=updated)

    # ── CSV import: preview, then commit ─────────────────────────────────
    @bp.post("/api/wealth/import/preview")
    def import_preview():
        uid()
        f = request.files.get("file")
        if f:
            raw = f.read(2_000_001)
            if len(raw) > 2_000_000:
                return jsonify({"ok": False, "error": "File is over 2 MB."}), 400
            text = raw.decode("utf-8-sig", errors="replace")
        else:
            text = (request.get_json(silent=True) or {}).get("text") or ""
        if not isinstance(text, str) or len(text) > 2_000_000:
            return jsonify(ok=False, error="Upload CSV text up to 2 MB."), 400
        parsed = wealth_csv.parse(text)
        if len(parsed["transactions"]) > 5000:
            return jsonify(ok=False, error="Import up to 5,000 rows at a time."), 400
        if not parsed["format"]:
            return jsonify({"ok": False, "error": parsed["skipped"][0]["reason"]}), 400
        return jsonify({"ok": True, **parsed})

    @bp.post("/api/wealth/import/commit")
    def import_commit():
        user_id = uid()
        d = request.get_json(silent=True)
        if not isinstance(d, dict) or not isinstance(d.get("transactions"), list):
            return jsonify(ok=False, error="Choose transactions to import."), 400
        p = owned(user_id, d.get("portfolio_id"))
        if not p:
            return jsonify({"ok": False, "error": "Choose a portfolio."}), 400
        if len(d["transactions"]) > 5000:
            return jsonify({"ok": False, "error": "Import up to 5,000 rows at a time."}), 400
        rows, bad = [], []
        for i, raw in enumerate(d["transactions"]):
            if not isinstance(raw, dict):
                bad.append({"index": i, "error": "Invalid transaction."})
                continue
            tx, errs = _clean_tx(raw)
            if errs:
                bad.append({"index": i, "error": " ".join(errs)})
                continue
            fingerprint = raw.get("fingerprint")
            tx["fingerprint"] = fingerprint if isinstance(fingerprint, str) and re.fullmatch(
                r"[a-f0-9]{24}", fingerprint) else wealth_csv.fingerprint(tx)
            tx["source"] = "schwab_csv" if raw.get("source") == "schwab_csv" else "csv"
            rows.append(tx)
        res = wealth_store.add_transactions(user_id, p["id"], rows, source="csv")
        return jsonify({"ok": True, **res, "rejected": bad})

    @bp.get("/api/wealth/template.csv")
    def template():
        uid()
        return Response(wealth_csv.template_csv(), mimetype="text/csv",
                        headers={"Content-Disposition": "attachment; filename=wealth-architect-template.csv"})

    # ── Command Center: your money today ─────────────────────────────────
    @bp.get("/api/wealth/etf-overlap")
    def etf_overlap_api():
        import globe_intelligence as gi
        import wealth_etf_refresh
        from wealth_etf_ingestion import configured_feeds
        from wealth_etf_lookthrough import load_snapshots

        user_id = uid()
        if not user_id:
            return jsonify(error="Sign in to see ETF overlap."), 401
        candidate, peer = (request.args.get(key, "").upper().strip() for key in ("fund", "peer"))
        if candidate not in gi.SYMBOLS or (peer and (peer not in gi.SYMBOLS or candidate == peer)):
            return jsonify(error="Choose two different funds from the ETF directory."), 400
        position = performance_payload(user_id, None, "all", balance_only=True)["position"]
        positions = {h["ticker"]: value for h in position["holdings"]
                     if (value := gi.number(h.get("market_value"))) and value > 0}
        funds = {candidate, peer} | set(positions)
        snapshots = load_snapshots(funds)
        configured = configured_feeds(include_public=True)
        priority = [t for t in (candidate, peer, *sorted(positions, key=positions.get, reverse=True))
                    if t in configured and t not in snapshots]
        fetched, _, _ = wealth_etf_refresh.refresh(list(dict.fromkeys(priority))[:4], include_public=True)
        snapshots.update(fetched)
        result = gi.overlap(candidate, peer, positions, snapshots, gi.number(position.get("value")))
        result["uncovered"] = sorted((funds & (set(gi.SYMBOLS) | configured.keys())) - snapshots.keys())
        return jsonify(result), 200, {"Cache-Control": "no-store"}

    @bp.get("/api/wealth/today")
    def today_api():
        """Use the Performance balance and calculate position price moves separately."""
        user_id = uid()
        data = performance_payload(user_id, None, "all", balance_only=True)
        s = data["position"]
        scope = data["account_scope"]
        if not any(scope.values()):
            return jsonify({"ok": True, "empty": True})
        source = "wealth"
        if scope["schwab"]:
            source = "mixed" if scope["manual"] else "schwab"
        holdings = s["holdings"]
        cash, value = s["cash"], s["value"]
        tickers = [h["ticker"] for h in holdings if h["shares"]]
        try:
            import market_engine as _me
            session = _me.pulse_session()
        except Exception:
            session = "closed"
        closes = {t: data[0] for t, data in history_for(tickers, verified=False).items()}
        live = price_lookup(tickers) if (tickers and session == "regular") else {}
        today = datetime.now(ZoneInfo("America/New_York")).date()
        moves, day_label = [], None
        for h in holdings:
            rows = closes.get(h["ticker"]) or []
            if len(rows) < 2 or not h["shares"]:
                continue
            # The close before today: the base for today's live move.
            prior = next((c for d, c in reversed(rows) if d < today), None)
            if session == "regular" and (live.get(h["ticker"]) or {}).get("price"):
                prev = prior
                now_px = float(live[h["ticker"]]["price"])
            else:
                prev, now_px = rows[-2][1], rows[-1][1]
                day_label = rows[-1][0].strftime("%a")
            if not prev:
                continue
            pct = (now_px / prev - 1) * 100
            moves.append({"ticker": h["ticker"], "pct": round(pct, 2),
                          "dollars": round((now_px - prev) * h["shares"], 2),
                          # For the strip to keep ticking between polls:
                          # the price this move used, the close it is
                          # measured from, and the latest official close
                          # (the base for a pre / after-hours / 24H move).
                          "now": round(now_px, 4), "prev": round(float(prev), 4),
                          "last_close": round(float(rows[-1][1]), 4),
                          "prior_close": round(float(prior), 4) if prior else None,
                          "shares": float(h["shares"])})
        day_dollars = round(sum(m["dollars"] for m in moves), 2)
        base = sum(m["prev"] * m["shares"] for m in moves)
        ranked = sorted(moves, key=lambda m: m["pct"])
        # Per-holding value + today's move, for the globe's My Portfolio view.
        by_move = {m["ticker"]: m for m in moves}
        sized = []
        for h in holdings:
            if not h["shares"]:
                continue
            mv = h.get("market_value")
            if not mv or mv <= 0:
                continue
            m = by_move.get(h["ticker"]) or {}
            row = {"ticker": h["ticker"], "value": round(float(mv), 2),
                   "pct": m.get("pct"), "dollars": m.get("dollars"),
                   "price": round(float(mv) / float(h["shares"]), 4),
                   "shares": round(float(h["shares"]), 6)}
            cb = h.get("cost_basis")
            if cb:
                row["cost_basis"] = round(float(cb), 2)
                row["avg_cost"] = round(float(cb) / float(h["shares"]), 4)
                row["unrealized"] = round(float(mv) - float(cb), 2)
                row["unrealized_pct"] = round((float(mv) / float(cb) - 1) * 100, 2)
            sized.append(row)
        try:
            import globe_sectors as _gs
            tickers = [row["ticker"] for row in sized]
            smap = _gs.sector_map(tickers)
            _gs.resolve_unknown_async(tickers, known=smap)
        except Exception:
            smap = {}
        for x in sized:
            x["sector"] = smap.get(x["ticker"]) or None
        invested = sum(x["value"] for x in sized)
        for x in sized:
            x["weight"] = round(x["value"] / invested * 100, 2) if invested > 0 else None
        sized.sort(key=lambda x: -x["value"])
        # Pre-market / after-hours / overnight move per holding, from the same
        # live overlay as the tape (ext_* only when such a print exists), and
        # what it is worth in dollars on your shares.
        ext_dollars, ext_base, ext_n = 0.0, 0.0, 0
        try:
            import market_engine as _me2
            over = {i["symbol"]: i for i in _me2.overlay_live_tape(
                [{"symbol": x["ticker"], "price": x.get("price"), "change_pct": x.get("pct")} for x in sized])}
        except Exception:
            over = {}
        for x in sized:
            o = over.get(x["ticker"]) or {}
            if o.get("ext") and o.get("ext_pct") is not None and o.get("ext_price"):
                xp, xpct = float(o["ext_price"]), float(o["ext_pct"])
                close = xp / (1 + xpct / 100)
                d = (xp - close) * x["shares"]
                x.update(ext=o["ext"], ext_pct=round(xpct, 2), ext_price=round(xp, 2), ext_dollars=round(d, 2))
                ext_dollars += d; ext_base += close * x["shares"]; ext_n += 1
        basis, open_pnl = s["basis"], s["unrealized"]
        unrealized = {"cost_basis": round(basis, 2), "market_value": round(basis + open_pnl, 2),
                      "dollars": round(open_pnl, 2),
                      "pct": round(open_pnl / basis * 100, 2)} if basis and open_pnl is not None else None
        stored = [a for a in (data["sync"].get("as_of") or [])]
        oldest = stored[0] if stored and data["sync"].get("stored") else None
        stale_days = None
        if oldest:
            try:
                stamp = datetime.fromisoformat(str(oldest).replace("Z", "+00:00"))
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=timezone.utc)
                stale_days = (datetime.now(timezone.utc) - stamp).total_seconds() / 86400
            except ValueError:
                stale_days = None
        return jsonify({"ok": True, "empty": False, "source": source, "value": value, "cash": cash,
                        "value_partial": s.get("value_partial"), "value_missing": s.get("value_missing") or [],
                        "cash_partial": s.get("cash_partial"),
                        # Schwab has not answered live since this snapshot: the app
                        # cannot refresh it until the connection is renewed.
                        "schwab_stale_days": round(stale_days, 1) if stale_days is not None else None,
                        "schwab_reconnect_url": "/schwab/account" if stale_days and stale_days >= 1 else None,
                        "account_scope": scope, "schwab_sync": data["sync"],
                        "balance_source": balance_source_label(scope, data["sync"]),
                        "unrealized_total": unrealized,
                        "holdings": sized[:40],
                        "ext_dollars": round(ext_dollars, 2) if ext_n else None,
                        "ext_pct": round(ext_dollars / ext_base * 100, 2) if ext_n and ext_base > 0 else None,
                        "ext_count": ext_n,
                        "invested": round(invested, 2),
                        "day_dollars": day_dollars,
                        "day_pct": round(day_dollars / base * 100, 2) if base > 0 else None,
                        "best": ranked[-1] if ranked else None, "worst": ranked[0] if ranked else None,
                        "moves": moves[:60],
                        "positions": len(tickers), "priced": len(moves), "tickers": tickers[:40],
                        "session": session, "day_label": None if session == "regular" else day_label,
                        "unpriced": s.get("unpriced") or []})

    @bp.get("/api/wealth/today/live")
    def today_live_api():
        """Latest prices for your holdings, every few seconds — never blocks.

        The Command Center strip loads /api/wealth/today once a minute and
        ticks between those loads from this: the shared live-quote feed (the
        same 3-second prices as the tape), so today's position moves and the
        best and worst holding update between balance snapshots.
        """
        syms = []
        for t in (request.args.get("symbols") or "").split(","):
            t = t.strip().upper()
            if t and len(t) <= 12 and t.replace(".", "").replace("-", "").isalnum() and t not in syms:
                syms.append(t)
        syms = syms[:60]
        quotes, session = {}, "closed"
        try:
            import market_engine as _me
            session = _me.pulse_session()
            for sym, q in (_me.live_quotes(syms) or {}).items():
                if q and q.get("price"):
                    quotes[sym] = {"price": round(float(q["price"]), 4), "ext": q.get("ext"),
                                   "epoch": q.get("epoch")}
        except Exception as exc:
            logger.debug("wealth live quotes: %s", exc)
        resp = jsonify({"ok": True, "session": session, "quotes": quotes})
        resp.headers["Cache-Control"] = "no-store"
        return resp

    # ── Data ─────────────────────────────────────────────────────────────
    @bp.get("/api/wealth/summary")
    def summary_api():
        user_id = uid()
        s = summary_for(user_id, owned(user_id, request.args.get("p")))
        s["flows"] = [(d.isoformat(), a) for d, a in s["flows"]]
        return jsonify({"ok": True, **s})

    @bp.get("/api/wealth/benchmark")
    def benchmark_api():
        """The same deposits and withdrawals, put into SPY on the same days."""
        user_id = uid()
        s = summary_for(user_id, owned(user_id, request.args.get("p")))
        if not s["flows"]:
            return jsonify({"ok": False, "reason": "Add deposits to compare with the S&P 500."})
        if s["unpriced"]:
            return jsonify({"ok": False, "reason": "Some holdings have no price, so the total is incomplete."})
        try:
            bars = bars_lookup("SPY")
        except Exception as exc:
            logger.debug("SPY bars: %s", exc)
            bars = None
        spy = price_lookup(["SPY"]).get("SPY") or {}
        shadow = wealth_service.spy_shadow(s["flows"], bars, date.today(), spy.get("price"))
        if not shadow:
            return jsonify({"ok": False, "reason": "S&P 500 history is unavailable right now."})
        return jsonify({"ok": True, "portfolio_value": s["total_value"], "portfolio_mwr_pct": s["money_weighted_pct"],
                        "spy": shadow, "spy_price_source": spy.get("source"), "spy_as_of": spy.get("as_of"),
                        "note": "Each deposit buys SPY at that day's close; withdrawals sell it. "
                                "Price return of SPY; its dividends are not added."})

    @bp.post("/api/wealth/lab")
    def lab_api():
        uid()
        d = request.get_json(silent=True) or {}
        r = wealth_calc.simulate_purchase(
            existing_shares=d.get("existing_shares"), existing_avg_cost=d.get("existing_avg_cost"),
            purchase_price=d.get("purchase_price"), invest_amount=d.get("invest_amount"),
            future_price=d.get("future_price"), current_price=d.get("current_price"),
            fees=d.get("fees"), fractional=bool(d.get("fractional", True)),
            cash_available=d.get("cash_available"), portfolio_value=d.get("portfolio_value"))
        return jsonify(r), (200 if r.get("ok") else 400)

    @bp.route("/api/wealth/lab/scenarios", methods=["GET", "POST"])
    def lab_scenarios_api():
        import wealth_lab_scenarios
        user_id = uid()
        if request.method == "GET":
            return jsonify({"ok": True, "scenarios": wealth_lab_scenarios.list_scenarios(user_id)})
        d = request.get_json(silent=True) or {}
        data = d.get("data") or {}
        ticker = str(data.get("ticker") or "").upper().strip()
        if not _TICKER.fullmatch(ticker):
            return jsonify({"ok": False, "error": "Invalid ticker"}), 400
        if not wealth_calc.simulate_purchase(
            existing_shares=data.get("existing_shares"), existing_avg_cost=data.get("existing_avg_cost"),
            purchase_price=data.get("purchase_price"), invest_amount=data.get("invest_amount"),
            future_price=data.get("future_price"), current_price=data.get("current_price"),
            fees=data.get("fees"), fractional=data.get("fractional", True)).get("ok"):
            return jsonify({"ok": False, "error": "Run a valid simulation before saving"}), 400
        try:
            wealth_lab_scenarios.save_scenario(user_id, d.get("name"), data)
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        return jsonify({"ok": True, "scenarios": wealth_lab_scenarios.list_scenarios(user_id)})

    @bp.delete("/api/wealth/lab/scenarios/<int:scenario_id>")
    def lab_scenario_delete(scenario_id):
        import wealth_lab_scenarios
        wealth_lab_scenarios.delete_scenario(uid(), scenario_id)
        return jsonify({"ok": True})

    @bp.get("/api/wealth/lab/compare")
    def lab_compare_api():
        user_id = uid()
        ticker = str(request.args.get("ticker") or "").upper().strip()
        if not _TICKER.fullmatch(ticker):
            return jsonify({"ok": False, "error": "Invalid ticker"}), 400
        data = mcff_for(user_id, ticker)
        point = data["intrinsic"] or {}
        return jsonify({"ok": True, "ticker": ticker, "price": data["price"],
                        "intrinsic": {k: point.get(k) for k in ("value", "price_as_of", "confidence", "model_version")},
                        "maximum_entry": data["evaluation"]["valuation"].get("buy_high"),
                        "sector": data["sector"], "evaluation": data["evaluation"],
                        "value_zone": data["value_zone"], "price_as_of": data["price_as_of"]})

    @bp.get("/api/wealth/reconcile")
    def reconcile_api():
        user_id = uid()
        p = owned(user_id, request.args.get("p"))
        if not p:
            return jsonify({"ok": False, "reason": "Choose a portfolio."}), 400
        try:
            summ = broker_summary(user_id)
        except Exception as exc:
            logger.debug("reconcile broker: %s", exc)
            summ = None
        if not summ or not summ.get("connected"):
            return jsonify({"ok": False, "reason": "Schwab is not connected. Connect it under Account → Brokers "
                                                   "to compare this ledger with your Schwab positions."})
        accounts = summ.get("accounts") or []
        choices = [{"id": a.get("account_number"), "label": f"{a.get('account_type') or 'Account'} …{str(a.get('account_number'))[-4:]}"}
                   for a in accounts]
        want = request.args.get("account") or p.get("broker_account")
        acct = next((a for a in accounts if str(a.get("account_number")) == str(want)), None)
        if not acct:
            return jsonify({"ok": True, "needs_account": True, "accounts": choices})
        if str(p.get("broker_account") or "") != str(acct.get("account_number")):
            wealth_store.update_portfolio(user_id, p["id"], broker_account=str(acct.get("account_number")))
        lg = wealth_ledger.build(wealth_store.list_transactions(user_id, p["id"]))
        rec = wealth_service.reconcile(lg.holdings(), lg.cash, acct)
        return jsonify({"ok": True, "accounts": choices, "account": acct.get("account_number"), **rec})

    # ── M.C.F.F. research ────────────────────────────────────────────────
    def mcff_refresh(user_id, ticker):
        """Re-evaluate and record M.C.F.F. so saved quality follows the current gate rules."""
        try:
            return mcff_for(user_id, ticker, record="review")["evaluation"]
        except Exception as exc:
            logger.debug("mcff refresh %s: %s", ticker, exc)

    bp.mcff_refresh = mcff_refresh

    def research_quote(ticker):
        """Use the Thesis/Terminal print for a single company. Keep batches on the shared feed."""
        import intrinsic_research
        if live_lookup:
            try:
                quote = intrinsic_research.market(live_lookup(ticker), datetime.now(timezone.utc).date())
                if quote["current"]:
                    return {**quote, "live": True}
            except Exception as exc:
                logger.debug("Terminal quote unavailable for %s: %s", ticker, type(exc).__name__)
        try:
            return (price_lookup([ticker]) or {}).get(ticker) or {}
        except Exception as exc:
            logger.debug("Stored quote unavailable for %s: %s", ticker, type(exc).__name__)
            return {}

    def review_inputs(ticker):
        try:
            fund, fetched = fundamentals_lookup(ticker)
        except Exception as exc:
            logger.debug("mcff fundamentals %s: %s", ticker, exc)
            fund, fetched = None, None
        fin = wealth_mcff.financials_gate(fund, fetched_at=fetched)
        event = wealth_store.mcff_events([ticker]).get(ticker)
        fin = wealth_mcff.attach_events(fin, event)
        fin["review_event"] = event
        return fund, fin

    def mcff_for(user_id, ticker, research=None, fair=False, record=False, force=False, use_terminal=False):
        research = research if research is not None else (wealth_store.get_research(user_id, ticker) or {})
        fund, fin = review_inputs(ticker)
        q = research_quote(ticker) if use_terminal else (price_lookup([ticker]) or {}).get(ticker) or {}
        price = q.get("price")
        import intrinsic_research
        modeled = intrinsic_research.portfolio_view([ticker], user_id, quotes={ticker: q}).get(ticker)
        import valuation_view
        answer = valuation_view.from_intrinsic(ticker, modeled)
        zone = valuation_view.as_badge_zone(answer) if answer else None
        if modeled and modeled.get("price") is not None and not (
                use_terminal and q.get("live") and not modeled.get("value")):
            price = modeled["price"]
            q = {"source": modeled["price_source"], "as_of": modeled["price_as_of"]}
        import mcff_drafts
        drafts = mcff_drafts.drafts(fund)
        ev = wealth_mcff.evaluate(research, fin, price=price, value_zone=zone, drafts=drafts)
        ev = valuation_view.decision_zone(modeled, ev)
        pe = ((fund or {}).get("valuation") or {}).get("pe")
        defaults = wealth_mcff.default_assumptions(fund, pe)
        assumptions = research.get("assumptions") or {}
        yrs = int(assumptions.get("years") or defaults["years"])
        defaults = {**defaults, **defaults["by_years"].get(yrs, {})}     # starting points for this horizon
        merged = {"years": yrs,
                  "growth": {c: ((assumptions.get("growth") or {}).get(c) if (assumptions.get("growth") or {}).get(c) is not None
                                 else defaults["growth"][c]) for c in ("conservative", "base", "optimistic")},
                  "exit_pe": {c: ((assumptions.get("exit_pe") or {}).get(c) if (assumptions.get("exit_pe") or {}).get(c) is not None
                                  else defaults["exit_pe"][c]) for c in ("conservative", "base", "optimistic")}}
        # Fair Price (preview): four methods, median, quality-tuned buy ladder.
        import fair_price
        qs = [wealth_mcff._f((research.get(g) or {}).get("score")) for g in ("moat", "ceo")
              if (research.get(g) or {}).get("origin") == "investor"]
        qs = [q for q in qs if q is not None]
        try:
            fbars = outlook_bars(ticker) if fair else None
        except Exception:
            fbars = None
        fair = fair_price.from_fundamentals(fund, ticker, price, bars=fbars,
                                            quality=(sum(qs) / len(qs)) if len(qs) == 2 else None) if fair else None
        # M.C.F.F. 2.0: score history, reassessment, thesis checks, alerts.
        import mcff_history
        try:
            hist = wealth_store.mcff_history(user_id, ticker)
            if record and (research.get("moat") or research.get("ceo") or research.get("future")):
                hist, moved = mcff_history.append(hist, mcff_history.snapshot(ev, source=record, fund=fund), force=force)
                if moved:
                    wealth_store.save_mcff_history(user_id, ticker, hist)
                    if modeled:
                        modeled = intrinsic_research.portfolio_view([ticker], user_id, quotes={ticker: {
                            "price": modeled["price"], "source": modeled["price_source"], "as_of": modeled["price_as_of"],
                        }}).get(ticker) or modeled
        except Exception as exc:
            logger.debug("mcff history %s: %s", ticker, exc)
            hist = []
        v2 = mcff_history.build(hist, ev, research, fund)
        try:
            import auto_mcff
            walk = auto_mcff.walkthrough(auto_mcff.screen(fund, fin, ticker=ticker), ev, drafts)
        except Exception as exc:
            logger.debug("mcff walkthrough %s: %s", ticker, exc)
            walk = None
        import mcff_validation
        validation_shadow = None
        if mcff_validation.enabled():
            try:
                validation_shadow = mcff_validation.shadow(fund, fin.get("retrieved_at"), fin.get("review_event"),
                                                           research, modeled, ev)
            except Exception as exc:
                logger.warning("mcff shadow comparison unavailable %s: %s", ticker, type(exc).__name__)
        return {"ticker": ticker, "company": (fund or {}).get("company_name"), "sector": (fund or {}).get("sector"),
                "fair_price": fair, "v2": v2, "walkthrough": walk, "validation_shadow": validation_shadow,
                "price": price, "price_source": q.get("source"), "price_as_of": q.get("as_of"), "pe": pe,
                "value_zone": zone, "evaluation": ev, "research": research, "intrinsic": modeled,
                "assumptions": merged, "defaults": defaults,
                "scenarios": wealth_mcff.scenarios(price, pe, merged),
                "drafts": drafts,
                "draft_ids": {g: mcff_policy.draft_id(user_id, ticker, g, research.get(g) or {}, fin.get("basis"))
                              for g in mcff_policy.JUDGED},
                "prompts": wealth_mcff.GATE_PROMPTS, "labels": wealth_mcff.GATE_LABELS}

    # Intelligence Hub: dossier/holdings/morning endpoints and the consumer
    # that reassesses M.C.F.F. when a verified earnings release lands.
    import intel_routes
    intel_routes.install(bp, uid=uid, mcff_for=mcff_for, ledgers_for=ledgers_for)
    import intrinsic_routes
    intrinsic_routes.install(bp, uid=uid, fundamentals_lookup=fundamentals_lookup, price_lookup=price_lookup,
                             bars_lookup=outlook_bars, mcff_for=mcff_for, intel_routes=intel_routes,
                             research_quote=research_quote)

    def _tk(ticker):
        t = (ticker or "").upper().strip()
        if not _TICKER.match(t):
            abort(404)
        return t

    # ── Valuation Intelligence ───────────────────────────────────────────
    def valuation_for(user_id, ticker, raw_assumptions=None, *, track_zone=True):
        """Fair value, DCF, reverse DCF, scenarios and zones for one ticker.
        Quality (investor-scored moat + CEO) only tunes the margin of safety;
        cost basis is never read."""
        import fair_price
        import valuation_engine
        research = wealth_store.get_research(user_id, ticker) or {}
        try:
            fund, fetched = fundamentals_lookup(ticker)
        except Exception as exc:
            logger.debug("valuation fundamentals %s: %s", ticker, exc)
            fund, fetched = None, None
        q = (price_lookup([ticker]) or {}).get(ticker) or {}
        price = q.get("price")
        qs = [wealth_mcff._f((research.get(g) or {}).get("score")) for g in ("moat", "ceo")
              if (research.get(g) or {}).get("origin") == "investor"]
        qs = [x for x in qs if x is not None]
        quality = (sum(qs) / len(qs)) if len(qs) == 2 else None
        try:
            bars = outlook_bars(ticker)
        except Exception:
            bars = None
        fair = fair_price.from_fundamentals(fund, ticker, price, bars=bars, quality=quality)
        stored = wealth_store.valuation_zone(user_id, ticker) if track_zone else {}
        out = valuation_engine.analyze(fair, fund, price, assumptions=raw_assumptions, quality=quality,
                                       previous=stored.get("current"))
        if track_zone and out.get("available") and not out.get("edited") and out.get("zone"):
            # The zone record follows the default assumptions only, so trying
            # numbers in the sliders never rewrites the history.
            now = out["snapshot"]
            cur = stored.get("current")
            if not cur or cur.get("zone") != now["zone"]:
                change = out.get("change") if cur else None
                try:
                    wealth_store.save_valuation_zone(user_id, ticker, {"current": now, "change": change})
                except Exception as exc:
                    logger.debug("valuation zone save %s: %s", ticker, exc)
                out["change"] = change
            elif stored.get("change") and stored["change"].get("to") == now["zone"]:
                out["change"] = {**stored["change"], "recorded": True}
        out.update({"ticker": ticker, "company": (fund or {}).get("company_name"),
                    "sector": (fund or {}).get("sector"), "industry": (fund or {}).get("industry"),
                    "price_source": q.get("source"), "price_as_of": q.get("as_of"), "fundamentals_as_of": fetched,
                    "quality_scored": quality is not None})
        return out

    @bp.get("/wealth/valuation")
    def valuation_page():
        raw = (request.args.get("ticker") or "").upper().strip()
        ticker = raw if _TICKER.match(raw) else ""
        user_id = uid()
        try:
            held = {t for lg in ledgers_for(user_id, None)[0].values() for t in lg.positions}
            held |= {h["ticker"] for h in broker_holdings_for(user_id)}
        except Exception as exc:
            logger.debug("valuation held list: %s", exc)
            held = set()
        return render_template("valuation.html", ticker=ticker, held=sorted(held)[:24])

    @bp.get("/api/wealth/valuation/<ticker>")
    def valuation_api(ticker):
        ticker = _tk(ticker)
        raw = {k: request.args.get(k) for k in ("discount", "growth", "terminal", "years") if request.args.get(k)}
        for k in ("discount", "growth", "terminal"):
            if k in raw:
                v = wealth_calc._f(raw[k])
                raw[k] = v / 100 if v is not None else None       # the page sends percents
        user_id = uid()
        try:
            out = valuation_for(user_id, ticker, raw or None, track_zone=request.args.get("comparison") != "1")
        except Exception as exc:
            logger.warning("valuation %s failed: %s", ticker, exc)
            return jsonify(ok=False, error="Valuation is unavailable right now. Try again shortly."), 503
        return jsonify({"ok": True, **out})

    # ── Investment Committee ─────────────────────────────────────────────
    def committee_dossier(user_id, ticker):
        """One data pull for all seven analysts. Cost basis is left out."""
        import investment_committee as ic
        m = mcff_for(user_id, ticker)
        try:
            v = valuation_for(user_id, ticker)
        except Exception as exc:
            logger.debug("committee valuation %s: %s", ticker, exc)
            v = None
        position = portfolio = None
        try:
            pos, holdings, _goal, _divs, _today = outlook_inputs(user_id, None)
            cash = max(0.0, wealth_calc._f(pos.get("cash")) or 0.0)
            total = sum(float(h["value"]) for h in holdings) + cash
            if total > 0:
                top = sorted(((h["ticker"], float(h["value"]) / total) for h in holdings), key=lambda x: -x[1])
                portfolio = {"total": total, "cash": cash, "top": top}
                mine = next((h for h in holdings if h["ticker"] == ticker), None)
                position = ({"held": True, "shares": wealth_calc._f(mine.get("shares")) or 0.0,
                             "value": float(mine["value"]), "weight": float(mine["value"]) / total}
                            if mine else {"held": False})
        except Exception as exc:
            logger.debug("committee portfolio %s: %s", ticker, exc)
        plan = (wealth_store.roadmap(user_id) or {}).get("plan")
        d = ic.dossier(ticker, mcff=m, valuation=v, position=position, portfolio=portfolio, roadmap=plan)
        return d, (m.get("evaluation") or {}).get("status")

    def _committee_budget(user_id):
        import investment_committee as ic
        b = _ai_budget(user_id)
        return {**b, "estimate": ic.ESTIMATE, "depths": {k: v["label"] for k, v in ic.DEPTHS.items()}}

    @bp.get("/wealth/committee")
    def committee_page():
        import investment_committee as ic
        raw = (request.args.get("ticker") or "").upper().strip()
        ticker = raw if _TICKER.match(raw) else ""
        user_id = uid()
        try:
            held = {t for lg in ledgers_for(user_id, None)[0].values() for t in lg.positions}
            held |= {h["ticker"] for h in broker_holdings_for(user_id)}
        except Exception as exc:
            logger.debug("committee held list: %s", exc)
            held = set()
        return render_template("committee.html", ticker=ticker, held=sorted(held)[:24], roles=ic.ROLES,
                               ai_on=bool(committee_ai or _ai_configured()))

    @bp.get("/api/wealth/committee/<ticker>")
    def committee_api(ticker):
        """The dossier the committee would read, past meetings and the budget. No AI call."""
        user_id = uid()
        t = _tk(ticker)
        try:
            d, status = committee_dossier(user_id, t)
        except Exception as exc:
            logger.warning("committee dossier %s: %s", t, exc)
            return jsonify(ok=False, error="Couldn't gather the data for the committee. Try again shortly."), 503
        return jsonify(ok=True, ticker=t, dossier=d, mcff_status=status,
                       sessions=wealth_store.committee_sessions(user_id, t),
                       budget=_committee_budget(user_id), ai_on=bool(committee_ai or _ai_configured()))

    @bp.post("/api/wealth/committee/<ticker>")
    def committee_convene(ticker):
        """Start a meeting in the background (the AI call can take 20-60 s)."""
        import time as _time
        import uuid as _uuid
        import investment_committee as ic
        user_id = uid()
        t = _tk(ticker)
        if not (committee_ai or _ai_configured()):
            return jsonify(ok=False, error="AI is off on this server (no ANTHROPIC_API_KEY)."), 503
        depth = (request.get_json(silent=True) or {}).get("depth")
        depth = depth if depth in ic.DEPTHS else "quick"
        key = t + "#IC"
        now = _time.time()
        with _JOBS_LOCK:
            running = wealth_store.ai_job_running(user_id, key, now - 300)
            if running:
                return jsonify(ok=False, pending=True, job=running)
            budget = _committee_budget(user_id)
            if budget["spent"] + ic.ESTIMATE[depth] > budget["cap"]:
                return jsonify(ok=False, budget=budget, error=(
                    f"Daily AI limit reached: ${budget['spent']:.2f} of ${budget['cap']:.2f} spent today. "
                    "Raise it on the M.C.F.F. tab, or try tomorrow.")), 402
            d, status = committee_dossier(user_id, t)
            jid = _uuid.uuid4().hex[:12]
            wealth_store.ai_job_start(jid, user_id, key, now)

        def run():
            try:
                raw, model, spent = (committee_ai or _anthropic_committee)(d, depth)
                at = datetime.now(ZoneInfo("America/New_York")).isoformat(timespec="minutes")
                res = ic.session(raw, d, status, model=model, cost=spent, at=at, depth=depth)
                if not res["views"]:
                    res = {"ok": False, "error": "The committee answered in a form the app could not read.", "cost": spent}
                else:
                    wealth_store.save_committee_session(user_id, t, res, keep=ic.KEEP)
            except Exception as exc:
                logger.warning("committee %s: %s", t, exc)
                res = {"ok": False, "error": _ai_error(exc), "cost": 0}
            try:
                wealth_store.ai_job_finish(jid, res)
            except Exception as exc:
                logger.warning("committee save %s: %s", t, exc)
        threading.Thread(target=run, daemon=True, name=f"committee-{t}").start()
        return jsonify(ok=False, pending=True, job=jid)

    @bp.get("/api/wealth/committee/<ticker>/job/<job>")
    def committee_job(ticker, job):
        import time as _time
        j = wealth_store.ai_job(str(job)[:40])
        if not j or j["user_id"] != uid() or j["ticker"] != _tk(ticker) + "#IC":
            return jsonify(ok=False, error="That meeting is no longer available — convene it again."), 404
        if j["status"] == "running":
            if _time.time() - j["started"] > 300:
                return jsonify(ok=False, error="The meeting stopped (the server restarted) — convene it again.")
            return jsonify(ok=False, pending=True, job=job, seconds=int(_time.time() - j["started"]))
        return jsonify(j["result"] or {"ok": False, "error": "No result."})

    @bp.get("/wealth/research")
    def research_list_page():
        user_id = uid()
        portfolios = wealth_store.list_portfolios(user_id)
        researched = wealth_store.list_research(user_id)
        held = sorted({t for lg in ledgers_for(user_id, None)[0].values() for t in lg.positions})
        broker_tickers = {h["ticker"] for h in broker_holdings_for(user_id)}
        return render_template("wealth_research_list.html", portfolios=wealth_store.visible_portfolio_tabs(user_id, portfolios), current=None,
                               researched=researched, held=sorted(set(held) | broker_tickers), kinds=wealth_store.KIND_LABELS,
                               quick_start=QUICK_START, labels=wealth_mcff.GATE_LABELS)

    @bp.get("/wealth/research/<ticker>")
    def research_page(ticker):
        """M.C.F.F. now lives in the Fundamentals Analyzer, beside the numbers it scores."""
        return redirect(url_for("fundamentals_page", ticker=_tk(ticker), tab="mcff"), code=302)

    @bp.get("/api/wealth/position/<ticker>")
    def position_api(ticker):
        """'Your position' strip in the Fundamentals Analyzer: ledger first, Schwab snapshot as fallback."""
        import wealth_capital_journal
        user_id = uid()
        t = _tk(ticker)
        s = summary_for(user_id, None)
        h = next((x for x in s.get("holdings") or [] if x["ticker"] == t), None)
        out = {"ok": True, "ticker": t, "held": False}
        if h:
            out.update(held=True, source="ledger", shares=h["shares"], avg_cost=h.get("avg_cost"),
                       market_value=h.get("market_value"), weight_pct=h.get("weight_pct"),
                       unrealized=h.get("unrealized"), unrealized_pct=h.get("unrealized_pct"))
        else:
            b = next((x for x in broker_holdings_for(user_id) if x["ticker"] == t), None)
            if b:
                total = sum(x["market_value"] or 0 for x in broker_holdings_for(user_id)) or None
                avg = (b["basis"] / b["shares"]) if b.get("basis_known") and b.get("shares") else None
                unreal = (b["market_value"] - b["basis"]) if (b.get("market_value") is not None and b.get("basis_known") and b.get("basis")) else None
                out.update(held=True, source="schwab", shares=b["shares"], avg_cost=avg, market_value=b.get("market_value"),
                           weight_pct=(b["market_value"] / total * 100) if (total and b.get("market_value") is not None) else None,
                           unrealized=unreal, unrealized_pct=(unreal / b["basis"] * 100) if unreal is not None else None)
        try:
            last = next((d for d in wealth_capital_journal.list_decisions(user_id) if d["ticker"] == t), None)
        except Exception:
            last = None
        if last:
            out["last_decision"] = {k: last.get(k) for k in ("decision", "amount", "created_at", "review_date", "thesis")}
        return jsonify(out)

    @bp.get("/api/wealth/mcff/<ticker>")
    def mcff_api(ticker):
        user_id = uid()
        t = _tk(ticker)
        return jsonify({"ok": True, "ai_available": bool(ai_draft or _ai_configured()),
                        **mcff_for(user_id, t, record="review", use_terminal=True)})

    # ── Institutional buy targets (fundamental entry zones) ─────────────
    BT_SETTINGS = "buy_targets_zones"
    from database import get_user_setting, set_user_setting

    def _bt_position(user_id, ticker):
        """This stock's share of the whole portfolio and the investor's limit."""
        try:
            data = performance_payload(user_id, None, "all", balance_only=True)
        except Exception as exc:
            logger.debug("buy targets position %s: %s", ticker, exc)
            return None
        pos = data.get("position") or {}
        total = pos.get("value")
        if not any((data.get("account_scope") or {}).values()) or not total:
            return None
        mv = sum((h.get("market_value") or 0) for h in pos.get("holdings") or [] if (h.get("ticker") or "").upper() == ticker)
        limits = [_num(p.get("max_position_pct")) for p in wealth_store.list_portfolios(user_id)]
        limits = [x for x in limits if x]
        return {"weight_pct": mv / total * 100 if total else None, "limit_pct": min(limits) if limits else None}

    def buy_targets_for(user_id, ticker, position=False):
        import buy_price
        import buy_targets
        import intrinsic_research
        import intrinsic_value

        if position is False and getattr(bp, "intrinsic_ensure_model", None):
            from database import get_db
            _c = get_db()
            try:
                bp.intrinsic_ensure_model(_c, ticker)
            finally:
                _c.close()
        try:
            m = mcff_for(user_id, ticker)
        except Exception as exc:
            logger.debug("Buy targets M.C.F.F. %s: %s", ticker, exc)
            m = {}
        point = m.get("intrinsic") or {}
        methods = buy_price.cached_methods(ticker) or []
        settings = intrinsic_research.zone_settings(user_id)
        ladder = {"pricey": 1 + settings["premium"], "fair_low": 1 - settings["gradual"],
                  "accumulate_low": 1 - settings["strong"], "strong_low": 1 - settings["aggressive"],
                  "significant": 1 + settings["significant"], "zones6": settings}
        evaluation = m.get("evaluation") or {}
        checks = (m.get("v2") or {}).get("checks") or []
        failed = [c["rule"] for c in checks if c.get("ok") is False]
        thesis = ({"status": "deteriorated", "detail": ", ".join(failed)} if failed else
                  {"status": "ok"} if checks and all(c.get("ok") is True for c in checks) else {})
        conf = point.get("confidence") or {"level": "insufficient", "reasons": ["No filed intrinsic model is available"]}
        issues = []
        if not point.get("decision_current"):
            issues.append("The model or timestamped quote requires a refresh")
        if evaluation.get("status") in ("DO NOT BUY", "INSUFFICIENT EVIDENCE"):
            issues.append("M.C.F.F. qualification evidence is incomplete")
        decision = point.get("decision") or {}
        combined = point.get("model_value") is not None and len(decision.get("methods") or []) > 1
        fair_source = ("Combined estimate · " + " · ".join(f"{m['label']} ${m['value']:,.2f}" for m in decision["methods"])
                       if combined else point.get("method_label") or "")
        out = buy_targets.build(
            price=point.get("price"), fair=point.get("value"), bear=point.get("bear"), bull=point.get("bull"),
            scenario_base=point.get("model_value") if combined else None,
            fair_source=fair_source, confidence=conf, mcff=evaluation, data_issues=issues,
            thesis=thesis, position=_bt_position(user_id, ticker) if position is False and point.get("decision_current") else
            position if position is not False else None,
            settings=ladder, intrinsic=True,
            facts={"last_update": point.get("as_of"), "price_source": point.get("price_source"),
                   "price_as_of": point.get("price_as_of"), "source": point.get("filing_url"),
                   "verification": "Verified model inputs" if conf["level"] in ("medium", "high") else "Review required",
                   "version": point.get("model_version")})
        out["intrinsic"] = True
        from dollar_value import describe
        out["dollar_value"] = point.get("dollar_value") or describe({
            "price": m.get("price"), "price_as_of": m.get("price_as_of"),
        })
        out["reconciliation"] = [
            {"label": method.get("label"), "value": intrinsic_value.number(method.get("fair")),
             "note": method.get("note") or "", "source": method.get("source") or "",
             "formula": method.get("detail") or "",
             "confidence": "Comparison only" if method.get("usable") else "Insufficient comparison data",
             "reason": "Relative valuation based on earnings, estimates or multiples. Excluded from intrinsic targets."}
            for method in methods
        ]
        return out

    @bp.get("/api/wealth/buy-targets/<ticker>")
    def buy_targets_api(ticker):
        user_id = uid()
        t = _tk(ticker)
        bt = buy_targets_for(user_id, t)
        return jsonify({"ok": True, "ticker": t, "status": bt.get("status"), "actionable": bt.get("actionable", False),
                        "maximum_entry": bt.get("entry_target"), "dollar_value": bt["dollar_value"],
                        "html": render_template("_buy_targets.html", bt=bt, ticker=t,
                                                zones_only=request.args.get("view") == "zones")})

    @bp.post("/api/wealth/buy-targets/settings")
    def buy_targets_settings():
        import json as _json
        import buy_targets
        user_id = uid()
        d = request.get_json(silent=True) or {}
        import intrinsic_research
        import intrinsic_value
        # One store for the zone boundaries: the same one the valuation engine,
        # Dollar Value and the workbench read (previously this card saved to a
        # separate setting nothing read).
        if d.get("reset"):
            set_user_setting(user_id, BT_SETTINGS, "")
            return jsonify({"ok": True, "settings": intrinsic_research.save_zones(user_id, {}), "notes": []})
        raw = {k: (float(d[k]) / 100 if isinstance(d.get(k), (int, float)) and d[k] > 2 else d.get(k))
               for k in intrinsic_value.ZONE_DEFAULTS if d.get(k) not in (None, "")}
        try:
            s = intrinsic_research.save_zones(user_id, raw)
        except ValueError as exc:
            return jsonify({"ok": False, "notes": [str(exc)]}), 400
        return jsonify({"ok": True, "settings": s, "notes": []})

    def portfolio_valuation_for(user_id, current):
        import portfolio_valuation
        balance = performance_payload(user_id, current, "all", balance_only=True)
        pos = balance.get("position") or {}
        total = pos.get("value")
        s = summary_for(user_id, current) if wealth_store.list_portfolios(user_id) else None
        divs = {h["ticker"]: h.get("dividends") or 0.0 for h in (s or {}).get("holdings") or []}
        holdings = []
        for h in pos.get("holdings") or []:
            if not h.get("shares"):
                continue
            mv = h.get("market_value")
            holdings.append(dict(h, dividends=divs.get(h["ticker"], 0.0),
                                 price=(mv / h["shares"]) if mv and h["shares"] else None,
                                 weight_pct=(mv / total * 100) if mv and total else None))
        limits = [_num(p.get("max_position_pct")) for p in wealth_store.list_portfolios(user_id)]
        limits = [x for x in limits if x]
        limit = min(limits) if limits else None
        targets = {}
        for h in holdings[:40]:
            try:
                targets[h["ticker"]] = buy_targets_for(user_id, h["ticker"],
                                                       position={"weight_pct": h["weight_pct"], "limit_pct": limit})
            except Exception as exc:
                logger.debug("portfolio valuation %s: %s", h["ticker"], exc)
        out = portfolio_valuation.build({"holdings": holdings}, targets, limit)
        out["skipped"] = max(0, len(holdings) - 40)
        return out

    def position_limit(portfolios):
        return min((limit for p in portfolios if (limit := _num(p.get("max_position_pct"))) and limit > 0),
                   default=None)

    @bp.get("/api/wealth/dollar-value/ranking")
    def dollar_value_ranking():
        user_id = uid()
        tickers = [t for t in request.args.get("symbols", "").split(",")[:200] if _TICKER.fullmatch(t)]
        import dollar_value
        import intrinsic_research

        balance = performance_payload(user_id, None, "all", balance_only=True)
        position = balance["position"]
        eligible_scope = any(balance["account_scope"].values())
        weights = {}
        if eligible_scope and (position.get("value") or 0) > 0:
            # New candidates start at zero weight only when the combined book is priced.
            weights = dict.fromkeys(tickers, 0)
            weights.update({h["ticker"]: h.get("weight_pct") for h in position["holdings"]})
        quotes = price_lookup(tickers) if tickers else {}
        points = intrinsic_research.portfolio_view(tickers, user_id, quotes=quotes)
        return jsonify(ok=True, ranking=dollar_value.rank(
            points, weights, position_limit(wealth_store.list_portfolios(user_id))),
            watch=dollar_value.watch(points))

    @bp.get("/api/wealth/portfolio-valuation")
    def portfolio_valuation_api():
        user_id = uid()
        current = owned(user_id, request.args.get("p"))
        pv = portfolio_valuation_for(user_id, current)
        return jsonify({"ok": True, "html": render_template("_portfolio_valuation.html", pv=pv)})

    def _sotp_settings(user_id, t):
        import json as _json
        try:
            raw = get_user_setting(user_id, "sotp:" + t)
            return _json.loads(raw) if raw else None
        except Exception:
            return None

    def sotp_for(user_id, t):
        import intel_hub
        import sotp
        q = (price_lookup([t]) or {}).get(t) or {}
        try:
            fund, _ = fundamentals_lookup(t)
        except Exception:
            fund = None
        f = fund or {}
        import intrinsic_research
        from database import get_db
        conn = get_db()
        try:
            full = intrinsic_research.latest(conn, t)
        finally:
            conn.close()
        basis = sotp.capital_basis((full or {}).get("inputs"), f)
        try:
            seg = intel_hub.segments(t, background=True)
        except Exception as exc:
            logger.debug("sotp segments %s: %s", t, exc)
            seg = {"available": False, "note": "Segments couldn't be read right now."}
        return sotp.build(ticker=t, segments=seg, price=q.get("price") or (f.get("valuation") or {}).get("price"),
                          **basis, settings=_sotp_settings(user_id, t))

    @bp.get("/api/wealth/sotp/<ticker>")
    def sotp_api(ticker):
        t = _tk(ticker)
        r = sotp_for(uid(), t)
        return jsonify({"ok": True, "ticker": t, "pending": r.get("pending"),
                        "html": render_template("_sotp.html", s=r, ticker=t)})

    @bp.post("/api/wealth/sotp/<ticker>")
    def sotp_save(ticker):
        import sotp
        t = _tk(ticker)
        user_id = uid()
        d = request.get_json(silent=True) or {}
        if d.get("reset"):
            set_user_setting(user_id, "sotp:" + t, "")
        else:
            s, notes = sotp.clean_settings(d, t)
            if notes:
                return jsonify({"ok": False, "notes": notes}), 400
            set_user_setting(user_id, "sotp:" + t, sotp.dumps(s))
        r = sotp_for(user_id, t)
        return jsonify({"ok": True, "html": render_template("_sotp.html", s=r, ticker=t)})

    def research_conflict():
        return jsonify(ok=False, error="The evidence or saved research changed. Reload and review it again."), 409

    @bp.post("/api/wealth/mcff/<ticker>")
    def mcff_save(ticker):
        user_id, t = uid(), _tk(ticker)
        prev = wealth_store.get_research(user_id, t) or {}
        try:
            data = wealth_mcff.save_edits(prev, request.get_json(silent=True))
        except ValueError as exc:
            return jsonify(ok=False, error=str(exc)), 400
        if not wealth_store.save_research(user_id, t, data, previous=prev):
            return research_conflict()
        return jsonify(ok=True, **mcff_for(user_id, t, data, record="save", use_terminal=True))

    @bp.post("/api/wealth/mcff/<ticker>/confirm")
    def mcff_confirm(ticker):
        """Approve just one saved gate. Never accept replacement fields here."""
        user_id, t = uid(), _tk(ticker)
        body = request.get_json(silent=True)
        if (not isinstance(body, dict) or set(body) != {"gate", "draft_id"}
                or body["gate"] not in mcff_policy.JUDGED):
            return jsonify(ok=False, error="Choose one saved gate to confirm."), 400
        g = body["gate"]
        prev = wealth_store.get_research(user_id, t) or {}
        entry = prev.get(g) or {}
        _, fin = review_inputs(t)
        basis = fin.get("basis")
        if not entry or body["draft_id"] != mcff_policy.draft_id(user_id, t, g, entry, basis):
            return research_conflict()
        if not mcff_policy.current(fin.get("verified_on")):
            return jsonify(ok=False, error="Refresh financial evidence before confirming."), 400
        data = {k: v for k, v in prev.items() if k != "updated_at"}
        try:
            data[g] = mcff_policy.confirm(g, entry, basis, fin.get("latest_filing"))
        except ValueError as exc:
            return jsonify(ok=False, error=str(exc)), 400
        if not wealth_store.save_research(user_id, t, data, previous=prev):
            return research_conflict()
        return jsonify(ok=True, **mcff_for(user_id, t, data, record="confirm " + g, use_terminal=True))

    @bp.post("/api/wealth/mcff/<ticker>/thesis-checks")
    def mcff_save_checks(ticker):
        user_id, t = uid(), _tk(ticker)
        prev = wealth_store.get_research(user_id, t) or {}
        body = request.get_json(silent=True) or {}
        data = wealth_mcff.save_edits(prev, {"thesis_checks": body.get("checks")})
        if not wealth_store.save_research(user_id, t, data, previous=prev):
            return research_conflict()
        m = mcff_for(user_id, t, data)
        return jsonify({"ok": True, "v2": m["v2"]})

    @bp.post("/api/wealth/mcff/<ticker>/assumptions")
    def mcff_save_assumptions(ticker):
        user_id, t = uid(), _tk(ticker)
        prev = wealth_store.get_research(user_id, t) or {}
        try:
            merged = wealth_mcff.save_edits(prev, {"assumptions": request.get_json(silent=True) or {}})
        except ValueError as exc:
            return jsonify(ok=False, error=str(exc)), 400
        if not wealth_store.save_research(user_id, t, merged, previous=prev):
            return research_conflict()
        m = mcff_for(user_id, t, merged, fair=False)
        return jsonify({"ok": True, "assumptions": m["assumptions"], "scenarios": m["scenarios"]})

    @bp.delete("/api/wealth/mcff/<ticker>")
    def mcff_delete(ticker):
        wealth_store.delete_research(uid(), _tk(ticker))
        return jsonify({"ok": True})

    @bp.get("/api/wealth/mcff-status")
    def mcff_statuses():
        """Status for each researched ticker (and holdings), for lists and alerts."""
        user_id = uid()
        researched = wealth_store.list_research(user_id)
        asked = {t for t in request.args.get("tickers", "").upper().split(",") if _TICKER.match(t)}
        base = set() if request.args.get("only") else set(researched)
        want = sorted(base | asked)[:40]
        def one(t):
            try:
                m = mcff_for(user_id, t, researched.get(t) or {}, fair=False)
                ev = m["evaluation"]
                return {"ticker": t, "status": ev["status"], "reasons": ev["reasons"], "price": m["price"],
                        "gates": {g: ev["gates"][g]["passed"] for g in wealth_mcff.GATES},
                        "zone_text": ev["valuation"]["zone_text"], "researched": t in researched,
                        "draft_preview": ev.get("draft_preview"),
                        "alerts": [a for a in (m.get("v2") or {}).get("alerts") or [] if a["level"] != "info"],
                        "review_due": ((m.get("v2") or {}).get("review") or {}).get("due", 0)}
            except Exception as exc:
                logger.debug("mcff status %s: %s", t, exc)
                return {"ticker": t, "status": None, "researched": t in researched}
        with ThreadPoolExecutor(max_workers=6) as pool:
            rows = list(pool.map(one, want))
        return jsonify({"ok": True, "rows": rows})

    def _ai_configured():
        import os
        return bool(os.environ.get("ANTHROPIC_API_KEY"))

    _JOBS_LOCK = threading.Lock()
    _DRAFT_CACHE_DAYS = 90

    def _real_drafts(cached):
        """Saved drafts minus placeholder grades an earlier run wrote for a
        gate it had nothing on (those must not be offered as a 0/10)."""
        import mcff_research
        return {g: d for g, d in (cached or {}).items()
                if mcff_research._gate(d, wealth_mcff.CONFIDENCE) is not None}

    def _safe_draft(t, g, m):
        try:
            return (ai_draft or _anthropic_draft)(t, g, m)
        except Exception as exc:
            logger.warning("mcff draft %s %s: %s", t, g, exc)
            return None, _ai_error(exc)

    def _ai_work(t, m, want, depth="quick", available=0.0):
        """The slow part (30-60 s with web search). Runs off the request, so
        no gateway or worker timeout can cut it off."""
        why = None
        spent = 0.0
        if not ai_draft:
            import mcff_research
            def research(gates, focus):
                return _anthropic_research(t, m, depth, gates=gates, focus=focus)
            res = mcff_research.complete(research, want, depth, available)
            spent = float(res.get("cost") or 0)
            # The panel already has financial-data drafts. Do not launch more
            # paid unsourced calls after the bounded research sequence.
            drafts = {g: dict(d, notes=res.get("notes") or []) for g, d in (res.get("drafts") or {}).items()}
            return {**res, "drafts": drafts, "research": True, "depth": depth, "cost": round(spent, 4)}
        def one(g):
            return g, _safe_draft(t, g, m)
        with ThreadPoolExecutor(max_workers=3) as pool:
            results = list(pool.map(one, want))
        out = {}
        for g, (d, reason) in results:
            if d:
                spent += float(d.pop("cost", 0) or 0)
                out[g] = d
            else:
                why = reason or why
        return {"ok": bool(out), "drafts": out, "error": None if out else (why or "No draft."), "cost": round(spent, 4)}

    def _ai_budget(user_id):
        """Today's AI spend (New York day) and the user's daily limit."""
        import database as _db
        import mcff_research
        from datetime import datetime as _dt
        from zoneinfo import ZoneInfo
        midnight = _dt.now(ZoneInfo("America/New_York")).replace(hour=0, minute=0, second=0, microsecond=0)
        spent = wealth_store.ai_spend_since(user_id, midnight.timestamp())
        try:
            cap = float(_db.get_user_setting(user_id, "mcff_ai_cap", "1.00") or 1.0)
        except (TypeError, ValueError):
            cap = 1.0
        return {"spent": round(spent, 4), "cap": cap, "estimate": mcff_research.ESTIMATE,
                "max_followups": mcff_research.MAX_FOLLOWUPS,
                "depths": {k: v["label"] for k, v in mcff_research.DEPTHS.items()}}

    @bp.route("/api/wealth/mcff/ai-budget", methods=["GET", "POST"])
    def mcff_ai_budget():
        import database as _db
        user_id = uid()
        if request.method == "POST":
            try:
                cap = float((request.get_json(silent=True) or {}).get("cap"))
            except (TypeError, ValueError):
                return jsonify({"ok": False, "error": "Enter a dollar amount."}), 400
            if not 0.10 <= cap <= 50:
                return jsonify({"ok": False, "error": "Daily limit must be between $0.10 and $50."}), 400
            _db.set_user_setting(user_id, "mcff_ai_cap", f"{cap:.2f}")
        return jsonify({"ok": True, **_ai_budget(user_id)})

    _FAIR_CACHE: dict = {}

    @bp.get("/api/wealth/mcff/<ticker>/fair")
    def mcff_fair(ticker):
        """Fair Price on its own route: it needs share count, TTM figures and
        five years of daily prices (several outside calls), so the M.C.F.F.
        page loads first and this card fills in after. Cached 30 minutes."""
        import time as _time
        user_id = uid()
        t = _tk(ticker)
        key = (user_id, t)
        hit = _FAIR_CACHE.get(key)
        if hit and _time.time() - hit[0] < 1800:
            return jsonify({"ok": True, "fair_price": hit[1]})
        m = mcff_for(user_id, t, fair=True)
        _FAIR_CACHE[key] = (_time.time(), m["fair_price"])
        return jsonify({"ok": True, "fair_price": m["fair_price"]})

    @bp.post("/api/wealth/mcff/<ticker>/autodraft")
    def mcff_autodraft(ticker):
        """Start (or reuse) AI research for the judged gates. Returns at once:
        {pending, job} while it runs; the page polls the status route.
        Results are kept 90 days (a new filing or rubric change replaces them sooner). Page loads only read that cache (cache_only):
        a paid run starts only from a button. Drafts never count until confirmed."""
        import time as _time
        import uuid as _uuid
        import mcff_research
        user_id = uid()
        t = _tk(ticker)
        m = mcff_for(user_id, t, fair=False)
        body = request.get_json(silent=True) or {}
        # "all": re-research gates you already scored too; "gates": just these.
        asked = [g for g in (body.get("gates") or []) if g in ("moat", "ceo", "future")]
        want = asked or [g for g in ("moat", "ceo", "future")
                         if body.get("all") or not m["evaluation"]["gates"][g].get("counted")]
        if not want:
            return jsonify({"ok": True, "drafts": {}})
        now = _time.time()
        depth = body.get("depth") if body.get("depth") in ("quick", "deep") else "quick"
        from research_monitor import draft_basis
        basis = draft_basis(m["evaluation"]["gates"]["financials"], depth)
        # A run is reused for 90 days only on the same financial evidence and depth, unless
        # "Run AI research" asks for a fresh one.
        if not body.get("refresh"):
            cached = _real_drafts(wealth_store.ai_job_latest(user_id, t, now - _DRAFT_CACHE_DAYS * 86400, basis=basis))
            if cached and all(g in cached for g in want):
                return jsonify({"ok": True, "drafts": {g: cached[g] for g in want}, "cached": True})
        if body.get("cache_only"):
            return jsonify({"ok": False, "none": True, "budget": _ai_budget(user_id)})
        with _JOBS_LOCK:
            running = wealth_store.ai_job_running(user_id, t, now - mcff_research.JOB_TTL)
            if running:
                return jsonify({"ok": False, "pending": True, "job": running})
            # A run may have finished between the cache check above and here.
            if not body.get("refresh"):
                cached = _real_drafts(wealth_store.ai_job_latest(user_id, t, now - _DRAFT_CACHE_DAYS * 86400, basis=basis))
                if cached and all(g in cached for g in want):
                    return jsonify({"ok": True, "drafts": {g: cached[g] for g in want}, "cached": True})
            budget = _ai_budget(user_id)
            if budget["spent"] + budget["estimate"][depth] > budget["cap"]:
                return jsonify({"ok": False, "budget": budget, "error":
                                f"Daily AI limit reached: ${budget['spent']:.2f} of ${budget['cap']:.2f} spent today. "
                                "Raise the limit beside the Run AI research button, or try tomorrow."})
            jid = _uuid.uuid4().hex[:12]
            wealth_store.ai_job_start(jid, user_id, t, now)

        def run():
            try:
                res = _ai_work(t, m, want, depth, available=max(0, budget["cap"] - budget["spent"]))
            except Exception as exc:
                logger.warning("mcff ai job %s: %s", t, exc)
                res = {"ok": False, "drafts": {}, "error": _ai_error(exc)}
            try:
                wealth_store.ai_job_finish(jid, {**res, "evidence_basis": basis, "depth": depth})
            except Exception as exc:
                logger.warning("mcff ai job save %s: %s", t, exc)
        threading.Thread(target=run, daemon=True, name=f"mcff-ai-{t}").start()
        return jsonify({"ok": False, "pending": True, "job": jid})

    # ── Automatic AI research (holdings + watchlist, capped) ─────────────
    def _auto_tickers(user_id):
        import database as _db
        import mcff_auto
        try:
            held = [h["ticker"] for h in broker_holdings_for(user_id)]
        except Exception:
            logger.warning("mcff auto: holdings unavailable", exc_info=True)
            held = []
        return mcff_auto.pick(held, _db.get_user_tracked_tickers(user_id))

    def _auto_status(user_id):
        import database as _db
        import mcff_auto
        from datetime import datetime as _dt
        from zoneinfo import ZoneInfo
        now = _dt.now(ZoneInfo("America/New_York"))
        return {"enabled": mcff_auto.enabled(_db.get_user_setting(user_id, mcff_auto.ENABLED_KEY)),
                "cap": mcff_auto.monthly_cap(_db.get_user_setting(user_id, mcff_auto.CAP_KEY)),
                "spent": round(mcff_auto.spent_this_month(_db.get_user_setting(user_id, mcff_auto.MONTH_KEY), now), 4),
                "refresh_days": mcff_auto.REFRESH_DAYS}

    def _auto_sweep(user_id, *, limit=None):
        """Draft the judged gates for a few due stocks. Writes drafts only: nothing is
        confirmed here, buy zones stay withheld until you confirm, and the monthly and
        daily limits are checked before every paid run."""
        import time as _time
        import uuid as _uuid
        import database as _db
        import mcff_auto
        import mcff_research
        from datetime import datetime as _dt
        from research_monitor import draft_basis
        from zoneinfo import ZoneInfo
        limit = limit or mcff_auto.MAX_PER_SWEEP
        log = {"ran": [], "skipped": {}}
        if not mcff_auto.enabled(_db.get_user_setting(user_id, mcff_auto.ENABLED_KEY)):
            log["off"] = True
            return log
        for t in _auto_tickers(user_id):
            if len(log["ran"]) >= limit:
                break
            now_dt = _dt.now(ZoneInfo("America/New_York"))
            try:
                m = mcff_for(user_id, t, fair=False)
                gates = m["evaluation"]["gates"]
                want = mcff_auto.uncounted(gates)
                if not want:
                    log["skipped"][t] = "confirmed"
                    continue
                fin = gates["financials"]
                filing = mcff_auto.latest_periodic_filing(fin.get("research_context"))
                record = mcff_auto.parse_record(_db.get_user_setting(user_id, mcff_auto.RECORD_PREFIX + t))
                ok_due, why = mcff_auto.due(record, filing, now_dt.date())
                if not ok_due:
                    log["skipped"][t] = why
                    continue
                basis = draft_basis(fin, "quick")
                now = _time.time()
                cached = _real_drafts(wealth_store.ai_job_latest(user_id, t, now - _DRAFT_CACHE_DAYS * 86400, basis=basis))
                if cached and all(g in cached for g in want):
                    _db.set_user_setting(user_id, mcff_auto.RECORD_PREFIX + t,
                                         json.dumps({"at": now_dt.date().isoformat(), "filing": filing}))
                    log["skipped"][t] = "draft already saved"
                    continue
                estimate = mcff_research.ESTIMATE["quick"]
                month_raw = _db.get_user_setting(user_id, mcff_auto.MONTH_KEY)
                cap = mcff_auto.monthly_cap(_db.get_user_setting(user_id, mcff_auto.CAP_KEY))
                if not mcff_auto.room(mcff_auto.spent_this_month(month_raw, now_dt), cap, estimate):
                    log["stopped"] = f"monthly limit ${cap:.2f} reached"
                    break
                budget = _ai_budget(user_id)
                if budget["spent"] + estimate > budget["cap"]:
                    log["stopped"] = "daily AI limit reached"
                    break
                with _JOBS_LOCK:
                    if wealth_store.ai_job_running(user_id, t, now - mcff_research.JOB_TTL):
                        log["skipped"][t] = "already running"
                        continue
                    jid = _uuid.uuid4().hex[:12]
                    wealth_store.ai_job_start(jid, user_id, t, now)
                res = {"ok": False, "drafts": {}}
                try:
                    res = _ai_work(t, m, want, "quick", available=max(0, budget["cap"] - budget["spent"]))
                except Exception as exc:
                    logger.warning("mcff auto %s: %s", t, exc)
                    res = {"ok": False, "drafts": {}, "error": _ai_error(exc)}
                wealth_store.ai_job_finish(jid, {**res, "evidence_basis": basis, "depth": "quick", "auto": True})
                cost = float(res.get("cost") or 0)
                _db.set_user_setting(user_id, mcff_auto.MONTH_KEY, mcff_auto.add_spend(month_raw, now_dt, cost))
                if res.get("drafts"):
                    _db.set_user_setting(user_id, mcff_auto.RECORD_PREFIX + t,
                                         json.dumps({"at": now_dt.date().isoformat(), "filing": filing}))
                    log["ran"].append(t)
                else:
                    _db.set_user_setting(user_id, mcff_auto.RECORD_PREFIX + t,
                                         json.dumps({**record, "failed": now_dt.date().isoformat()}))
                    log["skipped"][t] = "no draft produced"
            except Exception:
                logger.warning("mcff auto %s failed", t, exc_info=True)
                log["skipped"][t] = "error"
        return log

    @bp.route("/api/wealth/mcff/auto", methods=["GET", "POST"])
    def mcff_auto_settings():
        import database as _db
        import mcff_auto
        user_id = uid()
        if request.method == "POST":
            body = request.get_json(silent=True) or {}
            if "enabled" in body:
                _db.set_user_setting(user_id, mcff_auto.ENABLED_KEY, "1" if body.get("enabled") else "0")
            if "cap" in body:
                try:
                    cap = float(body.get("cap"))
                except (TypeError, ValueError):
                    return jsonify({"ok": False, "error": "Enter a dollar amount."}), 400
                lo, hi = mcff_auto.CAP_RANGE
                if not lo <= cap <= hi:
                    return jsonify({"ok": False, "error": f"Monthly limit must be between ${lo:.0f} and ${hi:.0f}."}), 400
                _db.set_user_setting(user_id, mcff_auto.CAP_KEY, f"{cap:.2f}")
        return jsonify({"ok": True, **_auto_status(user_id)})

    @bp.post("/api/wealth/mcff/<ticker>/check-claims")
    def mcff_check_claims(ticker):
        """Compare the numbers in each gate's text with the filed figures. Free: no AI call."""
        import mcff_claims
        uid()
        body = request.get_json(silent=True) or {}
        texts = {g: str(v or "")[:6000] for g, v in (body.get("texts") or {}).items() if g in ("moat", "ceo", "future")}
        fund, _fin = review_inputs(_tk(ticker))
        return jsonify({"ok": True, "checks": mcff_claims.check(texts, fund)})

    def _auto_loop():
        """Every 6 hours, draft a few due stocks. One sweep per hour across workers."""
        import time as _time
        import database as _db
        import mcff_auto
        _time.sleep(600)
        while True:
            try:
                conn = _db.get_db()
                try:
                    users = [r["user_id"] for r in conn.execute("SELECT DISTINCT user_id FROM watchlists").fetchall()]
                finally:
                    conn.close()
                for u in users:
                    last = float(_db.get_user_setting(u, "mcff_auto_sweep_at", "0") or 0)
                    if _time.time() - last < 3600:
                        continue
                    _db.set_user_setting(u, "mcff_auto_sweep_at", str(_time.time()))
                    _auto_sweep(u)
            except Exception:
                logger.warning("mcff auto loop", exc_info=True)
            _time.sleep(6 * 3600)

    def _warm_loop():
        """Every 6 hours reload due holdings/watchlist fundamentals, one at a time, so pages open from cache."""
        import time as _time
        import database as _db
        import fundamentals_engine as _fe
        import fundamentals_warm as _warm
        import intel_engine as _intel

        def busy():
            try:
                if _intel._fh_is_rate_limited():
                    return True
            except Exception:
                pass
            if not _fe.EDGAR_FACTS_GATE.acquire(blocking=False):
                return True                  # someone is downloading filings right now
            _fe.EDGAR_FACTS_GATE.release()
            return False

        _time.sleep(900)
        while True:
            try:
                conn = _db.get_db()
                try:
                    users = [r["user_id"] for r in conn.execute("SELECT DISTINCT user_id FROM watchlists").fetchall()]
                finally:
                    conn.close()
                names = []
                for u in users:
                    names += _auto_tickers(u)
                due = _warm.pick(names, _db.get_fundamentals_cache_aged, _fe.SCORECARD_VERSION)
                def load(t):
                    aged = _db.get_fundamentals_cache_aged(t)      # the other worker may have just done it
                    if aged and aged[1] < _warm.WARM_AFTER_HOURS and aged[0].get("scorecard_version") == _fe.SCORECARD_VERSION:
                        return
                    _fe._get_fundamentals_cold(t, False)
                _warm.run(due, load=load, busy=busy, sleep=_time.sleep)
            except Exception:
                logger.warning("fundamentals warm loop", exc_info=True)
            _time.sleep(6 * 3600)

    bp.auto_sweep = _auto_sweep          # lets tests and a manual trigger reach it
    if os.environ.get("MCFF_AUTO_RUN", "1") == "1" and "pytest" not in sys.modules:
        threading.Thread(target=_auto_loop, daemon=True, name="mcff-auto").start()
    if os.environ.get("FUNDAMENTALS_WARM", "1") == "1" and "pytest" not in sys.modules:
        threading.Thread(target=_warm_loop, daemon=True, name="fundamentals-warm").start()

    # ── Why-I-own-it journal ────────────────────────────────────────────
    def _journal_decision(user_id, t):
        import buy_decision
        import intrinsic_research
        import wealth_service
        from database import get_db as _get_db, get_user_setting as _gus
        try:
            points = intrinsic_research.portfolio_view([t], user_id, quotes=wealth_service.default_price_lookup([t])) or {}
            _c = _get_db()
            try:
                full = intrinsic_research.latest(_c, t)
            finally:
                _c.close()
            try:
                h = buy_decision.hurdle(_gus(user_id, buy_decision.HURDLE_SETTING, None))
            except ValueError:
                h = buy_decision.HURDLE_DEFAULT
            return buy_decision.decide(point=points.get(t), full=full, hurdle_rate=h)
        except Exception as exc:
            logger.debug("journal decision %s: %s", t, exc)
            return {}

    @bp.route("/api/wealth/own-journal/<ticker>", methods=["GET", "POST"])
    def own_journal_api(ticker):
        import mcff_history
        import own_journal
        user_id, t = uid(), _tk(ticker)
        decision = _journal_decision(user_id, t)
        if request.method == "POST":
            body = request.get_json(silent=True) or {}
            try:
                own_journal.save(user_id, t, body.get("reasons"), decision)
            except ValueError as exc:
                return jsonify({"ok": False, "error": str(exc)}), 400
        journal = own_journal.load(user_id, t)
        result = None
        if journal:
            try:
                fund, _ = fundamentals_lookup(t)
            except Exception:
                fund = None
            result = own_journal.review(journal, fund or {}, decision)
        return jsonify({"ok": True, "html": render_template(
            "_own_journal.html", j=journal, r=result, ticker=t, metrics=mcff_history.METRICS, ops=mcff_history.OPS)})

    # ── Investment Thesis Intelligence ──────────────────────────────────
    def _thesis_facts(user_id, t):
        import thesis_intel
        try:
            fund, _ = fundamentals_lookup(t)
        except Exception:
            fund = None
        try:
            import annual_filings
            fund = annual_filings.for_thesis(t, fund)
        except Exception as exc:
            logger.warning("Annual statement check failed for %s: %s", t, exc)
            fund = dict(fund or {}, annual_warning="Could not verify the latest annual filing.")
        try:
            import intel_hub
            seg = None if t == "TSM" else intel_hub.segments(t, background=True)
        except Exception:
            seg = None
        try:
            m = mcff_for(user_id, t, fair=False)
        except Exception as exc:
            logger.debug("thesis intel mcff %s: %s", t, exc)
            m = {}
        checks = (m.get("v2") or {}).get("checks") or []
        facts = thesis_intel.facts(t, fund or {}, segments=seg, evaluation=m.get("evaluation"), user_checks=checks)
        facts["pending"] = bool((seg or {}).get("pending"))
        if t == "TSM":
            import tsm_statements
            mix = tsm_statements.revenue_mix()
            facts["revenue_mix"] = mix or {"available": False, "note":
                "Waiting for a current TSMC 6-K with platform totals that match quarterly revenue."}
        return facts

    @bp.get("/api/wealth/thesis-intel/<ticker>")
    def thesis_intel_view(ticker):
        import time as _time
        user_id = uid()
        t = _tk(ticker)
        f = _thesis_facts(user_id, t)
        saved = (wealth_store.ai_job_latest(user_id, "THESIS:" + t, _time.time() - 120 * 86400) or {}).get("thesis")
        return jsonify({"ok": True, "pending": f.get("pending"), "html": render_template("_thesis_intel.html", ti=f, ai=saved, ticker=t,
                                                            budget=_ai_budget(user_id))})

    @bp.post("/api/wealth/thesis-intel/<ticker>/draft")
    def thesis_intel_draft(ticker):
        """Start an AI-researched thesis draft (web search, sourced). Returns a
        job to poll; spend counts toward the same daily AI limit as M.C.F.F."""
        import time as _time
        import uuid as _uuid
        import mcff_research
        user_id = uid()
        t = _tk(ticker)
        key = "THESIS:" + t
        depth = (request.get_json(silent=True) or {}).get("depth")
        depth = depth if depth in ("quick", "deep") else "quick"
        now = _time.time()
        with _JOBS_LOCK:
            running = wealth_store.ai_job_running(user_id, key, now - 300)
            if running:
                return jsonify({"ok": False, "pending": True, "job": running})
            budget = _ai_budget(user_id)
            estimate = mcff_research.ESTIMATE[depth] * 2
            if budget["spent"] + estimate > budget["cap"]:
                return jsonify({"ok": False, "budget": budget, "error":
                                f"Daily AI limit reached: ${budget['spent']:.2f} of ${budget['cap']:.2f} spent today."})
            jid = _uuid.uuid4().hex[:12]
            wealth_store.ai_job_start(jid, user_id, key, now)
        f = _thesis_facts(user_id, t)

        def work():
            try:
                res = (thesis_ai or _anthropic_thesis)(f, depth)
            except Exception as exc:
                logger.warning("thesis ai %s: %s", t, exc)
                res = {"ok": False, "error": _ai_error(exc)}
            if res.get("ok"):
                res = {"ok": True, "cost": res.get("cost") or 0,
                       "drafts": {"thesis": {**res, "at": _time.strftime("%Y-%m-%d"), "depth": depth}}}
            try:
                wealth_store.ai_job_finish(jid, res)
            except Exception as exc:
                logger.warning("thesis ai save %s: %s", t, exc)
        threading.Thread(target=work, daemon=True, name=f"thesis-ai-{t}").start()
        return jsonify({"ok": False, "pending": True, "job": jid})

    @bp.get("/api/wealth/thesis-intel/<ticker>/draft/<job>")
    def thesis_intel_status(ticker, job):
        import time as _time
        j = wealth_store.ai_job(str(job)[:40])
        if not j or j["user_id"] != uid() or j["ticker"] != "THESIS:" + _tk(ticker):
            return jsonify({"ok": False, "error": "That AI run is no longer available — run it again."}), 404
        if j["status"] == "running":
            if _time.time() - j["started"] > 300:
                return jsonify({"ok": False, "error": "The AI run stopped (the server restarted) — run it again."})
            return jsonify({"ok": False, "pending": True, "seconds": int(_time.time() - j["started"])})
        res = j["result"] or {}
        return jsonify({"ok": bool(res.get("ok")), "error": res.get("error")})

    @bp.get("/api/wealth/mcff/<ticker>/autodraft/<job>")
    def mcff_autodraft_status(ticker, job):
        import time as _time
        import mcff_research
        j = wealth_store.ai_job(str(job)[:40])
        if not j or j["user_id"] != uid() or j["ticker"] != _tk(ticker):
            return jsonify({"ok": False, "error": "That AI run is no longer available — run it again."}), 404
        if j["status"] == "running":
            if _time.time() - j["started"] > mcff_research.JOB_TTL:
                return jsonify({"ok": False, "error": "The AI run stopped (the server restarted) — run it again."})
            return jsonify({"ok": False, "pending": True, "job": job, "seconds": int(_time.time() - j["started"])})
        result = j["result"] or {"ok": False, "error": "No result."}
        if result.get("ok"):
            from research_monitor import draft_basis
            _, fin = review_inputs(j["ticker"])
            if result.get("evidence_basis") != draft_basis(fin, result.get("depth")):
                return jsonify({"ok": False, "error": "Evidence changed during research. Review the new filings before starting another draft."})
        return jsonify({**result, "budget": _ai_budget(uid())})

    @bp.post("/api/wealth/mcff/<ticker>/draft")
    def mcff_draft(ticker):
        """An AI-written starting point for one judged gate. Labeled as
        interpretation; it only counts once the investor saves it."""
        user_id = uid()
        t = _tk(ticker)
        gate = (request.get_json(silent=True) or {}).get("gate")
        if gate not in ("moat", "ceo", "future"):
            return jsonify({"ok": False, "error": "Choose Moat, CEO or Future."}), 400
        m = mcff_for(user_id, t, fair=False)
        drafter = ai_draft or _anthropic_draft
        try:
            draft, why = drafter(t, gate, m)
        except Exception as exc:
            logger.warning("mcff draft %s %s: %s", t, gate, exc)
            draft, why = None, _ai_error(exc)
        if not draft:
            return jsonify({"ok": False, "error": why or "No draft."}), 503
        return jsonify({"ok": True, "gate": gate, "draft": draft})

    # ── Next Dollar ──────────────────────────────────────────────────────
    @bp.get("/wealth/next-dollar")
    def next_dollar_page():
        user_id = uid()
        portfolios = wealth_store.list_portfolios(user_id)
        current = owned(user_id, request.args.get("p")) or (portfolios[0] if portfolios else None)
        researched = sorted(wealth_store.list_research(user_id))
        held = sorted({t for lg in (ledgers_for(user_id, current)[0].values() if current else []) for t in lg.positions})
        broker_tickers = {h["ticker"] for h in broker_holdings_for(user_id, current)}
        return render_template("wealth_next_dollar.html", portfolios=wealth_store.visible_portfolio_tabs(user_id, portfolios), current=current,
                               candidates=sorted(set(researched) | set(held) | broker_tickers), researched=researched,
                               kinds=wealth_store.KIND_LABELS, quick_start=QUICK_START)

    @bp.post("/api/wealth/next-dollar")
    def next_dollar_api():
        user_id = uid()
        d = request.get_json(silent=True) or {}
        p = owned(user_id, d.get("portfolio_id"))
        amount = _num(d.get("amount"))
        if not amount or amount <= 0:
            return jsonify({"ok": False, "error": "Enter an amount to invest."}), 400
        tickers = []
        for t in (d.get("tickers") or [])[:12]:
            t = str(t).upper().strip()
            if _TICKER.match(t) and t not in tickers:
                tickers.append(t)
        if not tickers:
            return jsonify({"ok": False, "error": "Pick at least one candidate."}), 400
        s = summary_for(user_id, p)
        holdings = {h["ticker"]: h["market_value"] or 0.0 for h in s["holdings"]}
        sectors = {r["sector"]: r["value"] for r in s["sectors"] if r["sector"] != "Cash"}
        researched = wealth_store.list_research(user_id)

        def one(t):
            m = mcff_for(user_id, t, researched.get(t) or {}, fair=False)
            return {"ticker": t, "price": m["price"], "sector": m["sector"] or (wealth_store.sectors_for([t]).get(t) or (None,))[0],
                    "evaluation": m["evaluation"], "scenarios": m["scenarios"], "company": m["company"],
                    "dollar_value": (m.get("intrinsic") or {}).get("dollar_value")}
        with ThreadPoolExecutor(max_workers=6) as pool:
            cands = list(pool.map(one, tickers))
        intel = intel_routes.evidence(user_id, tickers)
        for c in cands:
            c["intel"] = intel.get(c["ticker"])
        out = wealth_nextdollar.rank(amount, cands, total_value=s["total_value"], holdings=holdings, sectors=sectors,
                                     max_position_pct=(p or {}).get("max_position_pct"), hurdle_pct=_num(d.get("hurdle_pct")),
                                     cash_available=s.get("cash"), max_sector_pct=40)
        out["cash_available"] = s["cash"]
        out["over_cash"] = amount > (s["cash"] or 0) + 0.005
        out["scenarios"] = {c["ticker"]: c["scenarios"] for c in cands}
        out["dollar_value"] = {c["ticker"]: c["dollar_value"] for c in cands}
        return jsonify({"ok": True, **out})

    # ── Capital Deployment: read-only balanced investment decisions ───────
    @bp.get("/wealth/capital")
    def capital_page():
        """Merged into Next Dollar's Split tab; old links and bookmarks still land."""
        args = {k: v for k, v in request.args.items() if k == "p"}
        return redirect(url_for("wealth.next_dollar_page", **args) + "#split", code=302)

    @bp.post("/api/wealth/capital/rank")
    def capital_rank_api():
        import wealth_capital
        import intrinsic_research
        user_id = uid()
        d = request.get_json(silent=True) or {}
        p = owned(user_id, d.get("portfolio_id"))
        amount = _num(d.get("amount"))
        if amount is None or amount <= 0 or amount > 1000000000:
            return jsonify({"ok": False, "error": "Enter a valid amount"}), 400
        tickers = []
        for raw in (d.get("tickers") or [])[:12]:
            t = str(raw).upper().strip()
            if _TICKER.fullmatch(t) and t not in tickers:
                tickers.append(t)
        if not tickers:
            return jsonify({"ok": False, "error": "Choose at least one ticker"}), 400
        summary = summary_for(user_id, p)
        brokers = broker_holdings_for(user_id, p)
        state = wealth_capital.portfolio_state(summary, brokers)
        balance = performance_payload(user_id, p, "all", balance_only=True)
        if balance["account_scope"]["schwab"]:
            pos = balance["position"]
            state.update(holdings={h["ticker"]: h["market_value"] for h in pos["holdings"] if h["market_value"] is not None},
                         cash=pos["available_cash"] or 0, total_value=pos["value"] or 0,
                         unknown_market_values=[h["ticker"] for h in pos["holdings"] if h["market_value"] is None]
                         + pos["unpriced"] + (["Unverified brokerage concentration"]
                         if not pos["concentration"] and (pos["holdings"] or any(
                             a.get("unsupported_positions") for a in balance["reconciliation"])) else []))
        saved = intrinsic_research.portfolio_view(list(set(state["holdings"]) | set(tickers)), user_id,
                                                 quotes=intrinsic_routes._quotes(tickers, price_lookup))
        sectors_lookup = wealth_store.sectors_for(list(state["holdings"]) + tickers)
        sectors = {}
        for ticker, value in state["holdings"].items():
            sector = (sectors_lookup.get(ticker) or ("Unclassified",))[0] or "Unclassified"
            sectors[sector] = sectors.get(sector, 0) + value
        state["sectors"] = sectors
        state["unknown_sectors"] = [t for t in state["holdings"] if t not in sectors_lookup]
        research = wealth_store.list_research(user_id)
        def one(t):
            m = mcff_for(user_id, t, research.get(t) or {}, fair=False)
            sector = (sectors_lookup.get(t) or (None,))[0]
            zone = m.get("value_zone") or {}
            price_date = str(m.get("price_as_of") or "")[:10]
            try:
                age = (datetime.now(timezone.utc).date() - date.fromisoformat(price_date)).days
            except (ValueError, TypeError):
                age = None
            modeled = m.get("intrinsic")
            valuation_verified = m["evaluation"].get("valuation", {}).get("zone_source") == "intrinsic"
            return {"ticker": t, "price": m["price"], "company": m["company"],
                    "sector": sector, "sector_verified": bool(sector and sector != "Unclassified" and not state["unknown_sectors"]),
                    "valuation_verified": valuation_verified, "valuation_as_of": price_date,
                    "evaluation": m["evaluation"], "intrinsic": modeled}
        with ThreadPoolExecutor(max_workers=6) as pool:
            candidates = list(pool.map(one, tickers))
        try:
            position_limit = _num(d.get("position_limit")) or 25
            sector_limit = _num(d.get("sector_limit")) or 40
            if not (1 <= position_limit <= 100 and 1 <= sector_limit <= 100):
                return jsonify({"ok": False, "error": "Limits must be 1–100%"}), 400
            profile_limit = _num((p or {}).get("max_position_pct"))
            if profile_limit is not None and 1 <= profile_limit <= 100:
                position_limit = min(position_limit, profile_limit)
            objective = _num(d.get("return_objective"))
            if objective is not None:
                objective = objective / 100 if objective > 1 else objective
                if not 0.01 <= objective <= 1:
                    return jsonify({"ok": False, "error": "Return objective must be 1–100%"}), 400
                set_user_setting(user_id, "capital_return_objective", str(objective))
            else:
                try:
                    objective = float(get_user_setting(user_id, "capital_return_objective", "0.20") or 0.20)
                except (TypeError, ValueError):
                    objective = 0.20
            result = wealth_capital.balanced_rank(
                amount, candidates, state, position_limit=position_limit,
                sector_limit=sector_limit, cash_is_existing=bool(d.get("existing_cash")),
                cash_reserve=_num(d.get("cash_reserve")) or 0, return_objective=objective)
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        import wealth_portfolio_intelligence as intelligence
        classifications = {t: intelligence.classify(t, (sectors_lookup.get(t) or (None,))[0]) for t in state["holdings"]}
        result["exposure"] = intelligence.exposure(state, classifications)
        result["intrinsic_exposure"] = intrinsic_research.exposure(state["holdings"], saved)
        existing_cash = bool(d.get("existing_cash"))
        reserve = max(0, _num(d.get("cash_reserve")) or 0)
        denominator = result["portfolio_value"] + (0 if existing_cash else amount)
        sector_room = {sector: max(0, denominator * sector_limit / 100 - value)
                       for sector, value in state["sectors"].items()}
        budget = min(amount, max(0, (state.get("cash") or 0) - reserve)) if existing_cash else max(0, amount - reserve)
        result["allocation_plans"] = intelligence.split_options(
            amount, result["rows"], budget=budget, sector_room=sector_room)
        result["allocation_budget"] = round(budget, 2)
        result["data_quality"] = intelligence.quality_monitor(candidates, state)
        import wealth_etf_lookthrough as etf_lookthrough
        fund_snapshots = etf_lookthrough.load_snapshots(state["holdings"])
        result["etf_lookthrough"] = etf_lookthrough.lookthrough(state, fund_snapshots)
        import wealth_etf_ingestion as issuer_ingestion
        import wealth_etf_refresh as etf_refresh
        fetched, feed_errors, feed_statuses = etf_refresh.refresh(state["holdings"])
        fund_snapshots.update(fetched)
        result["etf_lookthrough"] = etf_lookthrough.lookthrough(state, fund_snapshots)
        result["etf_lookthrough"]["configured"] = bool(fund_snapshots)
        result["etf_lookthrough"]["feed_errors"] = feed_errors
        result["etf_lookthrough"]["feed_statuses"] = feed_statuses
        result["etf_lookthrough"]["refresh_policy"] = "On-demand, at most hourly per server process; not scheduled or persisted"
        result["etf_lookthrough"]["overlap"] = issuer_ingestion.company_overlap(state, fund_snapshots)
        import wealth_security_identity as security_identity
        result["security_identity"] = {}
        if "SPCX" in state["holdings"]:
            broker_spcx = next((h for h in brokers if str(h.get("ticker") or h.get("symbol") or "").upper() == "SPCX"), {})
            identity = security_identity.identity("SPCX", cusip=broker_spcx.get("cusip"),
                                                 description=broker_spcx.get("description"))
            result["security_identity"]["SPCX"] = identity
            from wealth_data_confidence import data_confidence
            result["security_data_confidence"] = {"SPCX": data_confidence(
                "SPCX", broker_cusip=broker_spcx.get("cusip"),
                broker_description=broker_spcx.get("description"))}
            result["etf_lookthrough"]["identity_warnings"] = ([] if identity["verified"] else [identity["reason"]])
        else:
            result["etf_lookthrough"]["identity_warnings"] = []
        result["allocation_evidence"] = {"lookthrough_in_ranking": False,
            "reason": "ETF look-through is informational only until broker identifiers and all issuer sector data are verified; unverified exposure must not relax concentration gates."}

        return jsonify({"ok": True, **result, "snapshot": {"total_value": state["total_value"],
                        "cash": state["cash"], "holdings": state["holdings"],
                        "unknown_market_values": state["unknown_market_values"]}})

    @bp.route("/api/wealth/capital/journal", methods=["GET", "POST"])
    def capital_journal_api():
        import wealth_capital_journal
        user_id = uid()
        if request.method == "GET":
            return jsonify({"ok": True, "decisions": wealth_capital_journal.list_decisions(user_id)})
        d = request.get_json(silent=True) or {}
        ticker = str(d.get("ticker") or "").upper().strip()
        if not _TICKER.fullmatch(ticker):
            return jsonify({"ok": False, "error": "Invalid ticker"}), 400
        try:
            wealth_capital_journal.add_decision(user_id, d)
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        return jsonify({"ok": True})

    # ── Seasonal Planner ─────────────────────────────────────────────────
    @bp.get("/wealth/planner")
    def planner_page():
        user_id = uid()
        portfolios = wealth_store.list_portfolios(user_id)
        try:
            year = int(request.args.get("year") or date.today().year)
        except ValueError:
            year = date.today().year
        year = max(2000, min(2100, year))
        current = owned(user_id, request.args.get("p"))
        current_year = datetime.now(ZoneInfo("America/New_York")).date()
        goals, _ = wealth_store.performance_settings(user_id)
        goal = goals.get(year) or (performance.DEFAULT_GOAL if year in (current_year.year, current_year.year + 1) else None)
        portfolio_goal = {"target": goal["contribution"], "schedule": performance.contribution_projection(
            year, goal.get("contribution_plan"), goal["contribution"], None, current_year)} if goal else None
        return render_template("wealth_planner.html", portfolios=wealth_store.visible_portfolio_tabs(user_id, portfolios),
                               current=current, year=year, portfolio_goal=portfolio_goal,
                               kinds=wealth_store.KIND_LABELS, quick_start=QUICK_START,
                               months=wealth_planner.MONTHS, seasons=wealth_planner.SEASONS,
                               ira_kinds=wealth_planner.IRA_KINDS)

    def _plan_view(user_id, year):
        portfolios = wealth_store.list_portfolios(user_id)
        plan = wealth_store.get_plan(user_id, year) or {"entries": [], "goals": {}, "targets": {}}
        actual = [t for t in wealth_store.list_transactions(user_id) if t["type"] == "DEPOSIT"]
        view = wealth_planner.schedule(plan, year, portfolios, actual)
        return {"plan": plan, "view": view}

    @bp.get("/api/wealth/plan/<int:year>")
    def plan_get(year):
        return jsonify({"ok": True, **_plan_view(uid(), year)})

    @bp.post("/api/wealth/plan/<int:year>")
    def plan_save(year):
        user_id = uid()
        ids = {p["id"] for p in wealth_store.list_portfolios(user_id)}
        plan = wealth_planner.clean_plan(request.get_json(silent=True) or {}, year, ids)
        wealth_store.save_plan(user_id, year, plan)
        return jsonify({"ok": True, **_plan_view(user_id, year)})

    return bp


def _anthropic_committee(d: dict, depth: str = "quick"):
    """One Investment Committee call. Returns (raw views, model, dollars)."""
    import os
    import anthropic
    import investment_committee as ic
    import mcff_research
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        raise RuntimeError("No ANTHROPIC_API_KEY is set on this server.")
    spec = ic.DEPTHS.get(depth) or ic.DEPTHS["quick"]
    model = os.environ.get("COMMITTEE_MODEL_DEEP" if depth == "deep" else "COMMITTEE_MODEL") or spec["model"]
    client = anthropic.Anthropic(api_key=key, timeout=120.0, max_retries=0)
    try:
        raw, resp = ic.call(client, model, d, max_tokens=spec["max_tokens"])
    except anthropic.NotFoundError:
        from quarter_brief import MODEL
        model = MODEL
        raw, resp = ic.call(client, model, d, max_tokens=spec["max_tokens"])
    spent = mcff_research.cost(model, getattr(resp, "usage", None))
    if not ic.readable(raw, d):
        # One retry asking for a shorter answer: the usual cause is a reply
        # cut off at the token limit or views sent in an unexpected shape.
        logger.warning("committee %s: unreadable answer (stop=%s, keys=%s); retrying compact",
                       d.get("ticker"), getattr(resp, "stop_reason", None),
                       sorted(raw)[:10] if isinstance(raw, dict) else type(raw).__name__)
        raw2, resp2 = ic.call(client, model, d, max_tokens=spec["max_tokens"], compact=True)
        spent += mcff_research.cost(model, getattr(resp2, "usage", None))
        if ic.readable(raw2, d):
            raw = raw2
        elif getattr(resp2, "stop_reason", None) == "max_tokens":
            raise RuntimeError("The committee's answer was cut off before it finished. Try Quick, or try again.")
    return raw, model, spent


def _anthropic_thesis(f: dict, depth: str = "quick") -> dict:
    """Web-searched, sourced thesis draft (thesis_intel.run)."""
    import os
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        return {"ok": False, "error": "No ANTHROPIC_API_KEY is set on this server, so AI research is off."}
    import anthropic
    import mcff_research
    import thesis_intel
    from quarter_brief import MODEL
    client = anthropic.Anthropic(api_key=key, timeout=150.0, max_retries=0)
    spec = mcff_research.DEPTHS.get(depth) or mcff_research.DEPTHS["quick"]
    model = (os.environ.get("MCFF_MODEL_DEEP") if depth == "deep" else os.environ.get("MCFF_MODEL")) or spec["model"]
    try:
        return thesis_intel.run(client, model, f, searches=spec["searches"] + 2)
    except anthropic.NotFoundError:
        return thesis_intel.run(client, MODEL, f, searches=spec["searches"] + 2)


def _ai_error(exc) -> str:
    """A reason the investor (and I) can act on, never a bare status code.
    Anthropic error messages do not contain the key."""
    name = type(exc).__name__
    msg = str(exc)
    hints = {"AuthenticationError": "The Anthropic key was rejected — check ANTHROPIC_API_KEY on Render.",
             "PermissionDeniedError": "This Anthropic key is not allowed to use that model or web search.",
             "NotFoundError": "The AI model name was not found for this key.",
             "RateLimitError": "Anthropic rate limit — try again in a minute.",
             "APITimeoutError": "The AI took too long — try again.",
             "APIConnectionError": "The server could not reach Anthropic."}
    head = hints.get(name, "The AI run failed.")
    return f"{head} ({name}: {msg[:180]})"


def _anthropic_research(ticker: str, m: dict, depth: str = "quick", *, gates=None, focus=None) -> dict:
    """Web-search research run for all three judged gates (mcff_research).
    depth "quick" = Haiku + 2 searches, "deep" = Sonnet + 3."""
    import os
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        return {"ok": False, "error": "No ANTHROPIC_API_KEY is set on this server, so AI research is off."}
    try:
        import anthropic
        import mcff_research
        from quarter_brief import MODEL
        # One attempt with a hard ceiling, so a slow search can't hold the card
        # for minutes; the quick per-card drafts are the fallback after it.
        client = anthropic.Anthropic(api_key=key, timeout=90.0, max_retries=0)
        spec = mcff_research.DEPTHS.get(depth) or mcff_research.DEPTHS["quick"]
        model = (os.environ.get("MCFF_MODEL_DEEP") if depth == "deep" else os.environ.get("MCFF_MODEL")) or spec["model"]
        try:
            return mcff_research.run(client, model, ticker, m, wealth_mcff.GATE_LABELS, wealth_mcff.GATE_PROMPTS,
                                     searches=spec["searches"], gates=gates, focus=focus)
        except anthropic.NotFoundError:
            return mcff_research.run(client, MODEL, ticker, m, wealth_mcff.GATE_LABELS, wealth_mcff.GATE_PROMPTS,
                                     searches=spec["searches"], gates=gates, focus=focus)
    except Exception as exc:
        logger.warning("mcff research %s: %s", ticker, exc)
        return {"ok": False, "error": _ai_error(exc)}


def _anthropic_draft(ticker: str, gate: str, m: dict):
    """(draft dict, reason-if-none). Uses only facts the app holds; anything
    from general knowledge must be marked as such by the model."""
    import json as _json
    import os
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        return None, "No ANTHROPIC_API_KEY is set on this server, so AI drafts are off."
    try:
        import anthropic
        from quarter_brief import MODEL
    except ImportError:
        return None, "The anthropic package is not installed on this server."
    fin = m["evaluation"]["gates"]["financials"]
    import mcff_intelligence as intelligence
    ctx = fin.get("research_context") or {}
    facts = []
    for e in (fin.get("evidence") or [])[:40]:
        meta = e.get("metadata") or {}
        facts.append(f"{e.get('label')}: {e.get('value')} | {meta.get('period_kind') or 'unknown'} "
                     f"ending {meta.get('period_end') or 'unknown'} | {e.get('status') or 'unknown'}")
    prompt = f"""Company: {m.get('company') or ticker} ({ticker}); sector: {m.get('sector') or 'unknown'}.
Gate to draft: {wealth_mcff.GATE_LABELS[gate]} — {wealth_mcff.GATE_PROMPTS[gate]}

FINANCIAL SCORECARD (not all facts are verified; only VERIFIED/DERIVED rows have traceable inputs):
{chr(10).join(facts) or 'none available'}
Period comparisons: {_json.dumps(ctx.get('period_comparisons') or [])}

This is a fallback WITHOUT web access. Do not claim to have researched or verified CEO ownership,
competitive advantages or future demand. Financial ratios are context, not proof of any of these.
Identify these missing independent criteria: {_json.dumps(intelligence.CRITERIA[gate])}.
Do not invent facts, names, sources, or dates. Label every unsupported statement "(unverified)".
Give a tentative score only if there is enough context, otherwise omit the gate.
Write JSON with score (0–10), evidence (specific available context and gaps), risks,
confidence (low), check (specific questions/documents an investor should inspect)."""
    client = anthropic.Anthropic(api_key=key, timeout=45.0, max_retries=0)
    import mcff_research
    draft_model = os.environ.get("MCFF_MODEL") or mcff_research.DEPTHS["quick"]["model"]
    # The grade comes back as a required tool call's JSON (mcff_research.submit),
    # so it is always readable — no prose, no code fences.
    system = ("You draft investment research notes for an individual investor. You are careful, "
              "plain-spoken, and you never fabricate data or sources.")
    try:
        data, resp = mcff_research.submit(client, draft_model, system, prompt + "\n\nRecord the grade with submit_grades.",
                                          [gate], max_tokens=1200)
    except anthropic.NotFoundError:
        draft_model = MODEL
        data, resp = mcff_research.submit(client, MODEL, system, prompt + "\n\nRecord the grade with submit_grades.",
                                          [gate], max_tokens=1200)
    out = (data or {}).get(gate) if isinstance(data, dict) else None
    if isinstance(out, dict) and mcff_research._gate(out, wealth_mcff.CONFIDENCE) is None:
        return None, "The AI had nothing to go on for this gate — score it yourself or run AI research."
    if not isinstance(out, dict):
        text = "".join(getattr(b, "text", "") or "" for b in resp.content or [])
        logger.warning("mcff draft %s %s unreadable (stop=%s): %r", ticker, gate, getattr(resp, "stop_reason", None), text[:300])
        return None, "The AI answered in a form the app could not read."
    validated = mcff_research._gate(out, wealth_mcff.CONFIDENCE)
    if not validated:
        return None, "No usable draft."
    return {**intelligence.attach(gate, validated, {}, [], ctx),
            "cost": mcff_research.cost(draft_model, getattr(resp, "usage", None))}, None
