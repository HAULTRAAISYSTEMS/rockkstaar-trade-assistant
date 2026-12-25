"""
app.py - Rockkstaar Trade Assistant
Flask web app for premarket stock watchlist scanning.
"""

import json as _json 
import logging
import os
import pathlib
import re
import secrets
import hashlib
import hmac
import ipaddress
from urllib.parse import unquote, urlsplit
import threading
import time as _time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from flask import Flask, abort, render_template, request, redirect, url_for, flash, jsonify, session, Response, send_from_directory
from flask_sock import Sock
from flask_wtf.csrf import CSRFProtect, generate_csrf  # type: ignore[import-untyped]
from flask.sessions import SecureCookieSessionInterface
from werkzeug.exceptions import HTTPException

logger = logging.getLogger(__name__)
from database import (
    init_db,
    DEFAULT_WATCHLISTS, PERSONAL_WATCHLISTS,
    get_setting, set_setting,
    get_user_setting, set_user_setting,
    create_user, get_user_by_id, get_user_by_username,
    get_all_users, update_user_password, delete_user, check_user_password,
    ensure_user_watchlists,
    get_all_watchlists, get_watchlist_by_id, create_watchlist,
    rename_watchlist, delete_watchlist,
    get_watchlist_stocks, get_user_tracked_tickers, get_watchlist_stock_counts, get_watchlist_structure,
    create_watchlist_section, rename_watchlist_section, delete_watchlist_section,
    move_watchlist_ticker, save_watchlist_order,
    add_ticker_to_watchlist, remove_ticker_from_watchlist,
    remove_ticker_from_defaults,
    get_ticker_watchlist_ids, set_ticker_watchlists, sync_ticker_auto_bucket,
    upsert_stock_data, get_stock_data, get_all_stock_data,
    update_live_fields,
    set_stock_classify, set_auto_classify,
    set_ticker_state, upsert_loading_placeholder,
    get_note, save_note, get_all_notes, update_setup_type,
    save_quarter_entry, get_quarter_entries, get_quarter_entry,
    delete_quarter_entry, get_quarter_brief, save_quarter_brief,
    get_trade_plan, save_trade_plan, get_all_trade_plans,
    add_journal_entry, update_journal_entry, delete_journal_entry,
    get_journal_entry, get_all_journal_entries, get_journal_entries_for_date,
    get_daily_session, upsert_daily_session, lock_daily_session, unlock_daily_session,
    add_scanner_alert, get_scanner_alerts, mark_scanner_alerts_seen,
    get_unseen_scanner_alert_count, clear_scanner_alerts,
    create_price_alert, get_price_alerts, set_price_alert_enabled,
    delete_price_alert,
    get_insider_alert_rules, set_insider_alert_rules,
    save_setup_outcome, get_setup_outcome_stats,
    save_study_log_entry, get_study_log, delete_study_log_entry,
    get_concept_reviews, save_concept_review, reset_concept_reviews,
    get_fundamentals_cache,
    get_ai_briefing, save_ai_briefing,
    get_score_narration, save_score_narration,
    get_journal_summary, save_journal_summary,
    get_earnings_digest, save_earnings_digest,
    get_paper_account, get_paper_positions, get_paper_orders, execute_paper_order,
)
from mock_data import generate_stock_data, load_mock_watchlist, live_refresh_stock, _swing_defaults, _zone_defaults
from data_fetcher import _et_now, market_session_now, orb_phase_now
from scoring import (catalyst_score_breakdown, SETUP_TYPES, SWING_SETUP_TYPES, SWING_STATUSES,
                     compute_swing_grade, compute_continuation_score)
from classifier import classify, classify_stock, A_PLUS_READY
from alerts import generate_alerts, get_alerts, get_alert_count, clear_alerts as _clear_alerts
from news_fetcher import CATALYST_CATEGORIES as _CAT_DEFS, freshness_label as _fl
import scanner as _scanner
import intel_engine as _intel
import schwab as _schwab
from watchlist_utils import parse_watchlist_symbols
_mkt = None  # set below if market_engine is available
try:
    import market_engine as _mkt
    _MKT_AVAILABLE = True
except Exception:
    _MKT_AVAILABLE = False

app = Flask(__name__)
from static_assets import install_asset_versions
install_asset_versions(app)
_is_production = bool(
    os.environ.get("RENDER")
    or os.environ.get("DATABASE_URL")
    or os.environ.get("APP_ENV", "").lower() == "production"
)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=_is_production,
    MAX_CONTENT_LENGTH=2 * 1024 * 1024,
    # A CSRF token lives as long as the session that owns it.
    #
    # Unset, Flask-WTF defaults this to 3600 — one hour — and that is wrong
    # for an app people leave open. A page loaded on a phone or an iPad sits
    # there while the device sleeps; an hour later the first button that
    # posts anything fails with "The CSRF token has expired" and a 400, and
    # nothing on the page tells the reader that reloading is what fixes it.
    # The user's session is fine. The form in front of them is not.
    #
    # None does not weaken the protection. The token is still a per-session
    # secret that another origin cannot read, and the session cookie is
    # SameSite=Lax and HttpOnly. The expiry only ever guarded against a
    # token stolen and replayed much later — and anyone able to steal the
    # token has the cookie it is bound to, which is good for 30 days either
    # way. Rotating the session is what ends a stolen token's life, and
    # signing out, changing a password and the credential stamp in
    # _require_login all do exactly that.
    WTF_CSRF_TIME_LIMIT=None,
)

# ---------------------------------------------------------------------------
# Secret key — always supplied by the deployment environment.
# Refuse to start without it so sessions and CSRF tokens can never be signed
# with a public, predictable fallback value.
# ---------------------------------------------------------------------------
_secret_key = os.environ.get("SECRET_KEY")
if not _secret_key:
    raise RuntimeError(
        "SECRET_KEY environment variable is required. "
        "Set it to a long, random value before starting Tradestaar Elite."
    )
app.secret_key = _secret_key
app.permanent_session_lifetime = timedelta(days=30)

# ---------------------------------------------------------------------------
# CSRF protection — validates csrf_token on every POST/PUT/PATCH/DELETE form.
# The /risk/trading-mode AJAX route sends the token via X-CSRFToken header.
# ---------------------------------------------------------------------------
csrf = CSRFProtect(app)

# Request timing (/admin/speed) and a worker-freeze detector that names the
# request responsible in the logs. Installed first so it times everything.
import perf_monitor as _perf
_perf.install(app)
# Per-provider health (Schwab, FMP, SEC, FRED, Yahoo, AI): one hook on the
# HTTP clients records each call's outcome for the admin Data health page.
import data_health as _data_health
_data_health.install()


class _QuietPollSessionInterface(SecureCookieSessionInterface):
    """Don't re-send the session cookie on read-only API polls.

    Permanent sessions are re-issued on every response by default. The Today
    pulse, the Terminal chart and the quote rail now poll every few seconds,
    so every response carried a Set-Cookie holding whatever session that
    request started with. A poll in flight when a page wrote something new
    into the session — most importantly a freshly minted CSRF token — landed
    afterwards and put the old cookie back, and the next form post failed
    the security check. A GET to /api/ that did not change the session has
    nothing to say about the cookie, so it no longer says it. Page loads
    still refresh it, which is what keeps an active session alive.
    """

    def should_set_cookie(self, app, session):
        try:
            if (request.method in ("GET", "HEAD") and request.path.startswith("/api/")
                    and not session.modified):
                return False
        except RuntimeError:
            pass
        return super().should_set_cookie(app, session)


app.session_interface = _QuietPollSessionInterface()

# One database connection per request, released when the request ends.
# Without this every get_db() call opened its own connection: 23 of them to
# render Today, 18 on each four-second Terminal poll. See database.get_db.
import database as _database
app.teardown_appcontext(_database.close_request_db)

# ---------------------------------------------------------------------------
# Multi-user session auth helpers
# ---------------------------------------------------------------------------

def current_user_id() -> int:
    """The signed-in user's id.

    This defaulted to 1 — the bootstrap admin — for any caller without a
    session. Almost everything is behind _require_login, so it rarely
    mattered, but a handler reached without one operated as the admin rather
    than failing, and the public-path allowlist is the only thing standing
    between that default and an account-takeover primitive. Anonymous callers
    now get 0, which owns nothing.
    """
    return int(session.get("user_id") or 0)


def current_user() -> dict | None:
    """Return the full user dict from session, or None if not logged in."""
    uid = session.get("user_id")
    if uid is None:
        return None
    return {"id": uid, "username": session.get("username", ""), "is_admin": session.get("is_admin", 0)}


def _auth_required() -> bool:
    """Return True if the users table has at least one user (auth is active)."""
    if _is_production:
        return True
    try:
        return bool(get_all_users())
    except Exception:
        # A production database outage must never silently turn authentication off.
        return _is_production


def _registration_enabled() -> bool:
    """Require explicit opt-in before exposing public self-registration."""
    allow = os.environ.get("ALLOW_REGISTRATION", "").strip().lower()
    if allow in {"1", "true", "yes", "on"}:
        return True
    if _is_production or allow in {"0", "false", "no", "off"}:
        return False
    try:
        return not bool(get_all_users())
    except Exception:
        return False


def _credential_stamp(user):
    """Invalidate signed cookies when the stored password changes, without exposing its hash."""
    return hmac.new(str(app.secret_key).encode(),
                    str(user.get("password_hash", "")).encode(), hashlib.sha256).hexdigest()


def _safe_login_next(value):
    # Browsers normalize backslashes and encoded separators differently. Only
    # accept a root-relative path, including after repeated percent decoding.
    candidate = value or ""
    for _ in range(4):
        if (not candidate.startswith("/") or candidate.startswith("//")
                or "\\" in candidate or any(ord(c) < 32 or ord(c) == 127 for c in candidate)):
            return url_for("liquidity_page")
        try:
            if urlsplit(candidate).netloc:
                return url_for("liquidity_page")
        except ValueError:
            return url_for("liquidity_page")
        decoded = unquote(candidate)
        if decoded == candidate:
            return value
        candidate = decoded
    return url_for("liquidity_page")


def _login_client_address():
    """Ignore spoofable forwarding headers unless a trusted proxy count is configured."""
    direct = request.remote_addr or ""
    try:
        hops = int(os.environ.get("TRUSTED_PROXY_HOPS", "0"))
        forwarded = request.headers.get("X-Forwarded-For", "").split(",")
        if 0 < hops <= 8 and len(forwarded) >= hops:
            return str(ipaddress.ip_address(forwarded[-hops].strip()))
    except ValueError:
        pass
    return direct


def require_admin(f):
    """Decorator — 403 unless logged-in user is admin."""
    from functools import wraps
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get("is_admin"):
            # The conditional used to sit inside the tuple, so a non-API path
            # returned (Response, (html, 403)) — Flask read the inner tuple as
            # headers and raised, turning every 403 into a 500 and never
            # rendering the login page it was meant to show.
            if request.path.startswith("/api/"):
                return jsonify({"ok": False, "error": "admin required"}), 403
            return render_template(
                "login.html", error="Admin access required.", next=""), 403
        return f(*args, **kwargs)
    return decorated


# Read-only API polls (prices every few seconds from every open page) used
# to re-read the user row from the database on every request. Those reuse a
# verification for a short window; page loads and anything that writes still
# check the database every time, so a deleted user or a revoked admin is
# refused on their next real action and, at worst, a few seconds of price
# polling later.
_POLL_VERIFY_TTL_S = 30
_POLL_VERIFY_CACHE: dict = {}
# Only the price polls. Session and account endpoints always hit the database.
_POLL_PATHS = (
    "/api/command/gameplan",
    "/api/live/bundle", "/api/market-tape", "/api/today/pulse",
               "/api/terminal/quotes", "/api/terminal/live/", "/api/quick",
               "/api/dashboard", "/api/live-board", "/api/mood", "/api/stock/",
               "/api/briefing/voice", "/api/notifications", "/api/depth/", "/api/today/breadth",
               # The Command Center money strip polls every 3 s (and its
               # minute load); without this every poll opened a fresh
               # database connection just to re-check the sign-in.
               "/api/wealth/today", "/api/command/orbit", "/api/thesis/zones")


def _verified_user_for_request(uid):
    is_poll = request.method in ("GET", "HEAD") and request.path.startswith(_POLL_PATHS)
    now = _time.time()
    if is_poll:
        hit = _POLL_VERIFY_CACHE.get(uid)
        if hit and now - hit[0] < _POLL_VERIFY_TTL_S:
            return hit[1]
    user = get_user_by_id(uid)
    if user:
        _POLL_VERIFY_CACHE[uid] = (now, user)
        if len(_POLL_VERIFY_CACHE) > 2000:
            _POLL_VERIFY_CACHE.clear()
    else:
        _POLL_VERIFY_CACHE.pop(uid, None)
    return user


@app.before_request
def _require_login():
    # Re-check production identities on every authenticated request. A signed
    # cookie must not keep a deleted user or a revoked admin alive for 30 days.
    if _is_production and session.get("user_id") and not request.path.startswith("/static/"):
        try:
            user = _verified_user_for_request(current_user_id())
        except Exception:
            logger.exception("Session verification unavailable")
            return jsonify({"ok": False, "error": "Sign-in verification temporarily unavailable."}), 503
        stamp = str(session.get("credential_stamp", ""))
        if not user or not hmac.compare_digest(stamp, _credential_stamp(user)):
            session.clear()
        else:
            # Only write what changed: an assignment marks the session
            # modified and re-sends the cookie even when the value is the same.
            if session.get("is_admin") != user["is_admin"]:
                session["is_admin"] = user["is_admin"]
            if session.get("username") != user["username"]:
                session["username"] = user["username"]
    # Always public — Schwab OAuth callback must stay reachable; callback validates PKCE/state.
    if (request.path in ("/login", "/login/verify", "/logout", "/register", "/favicon.ico", "/health",
                         "/service-worker.js", "/schwab/callback", "/api/csrf-token",
                         # App Store / Google Play: reachable without an account.
                         "/privacy", "/terms", "/support", "/.well-known/assetlinks.json")
            or request.path.startswith("/static/")):
        return
    if session.get("user_id"):
        return  # Already authenticated
    # If no users exist yet, allow open access (fresh unconfigured deploy)
    if not _auth_required():
        return
    # API / WebSocket — JSON 401
    if request.path.startswith(("/api/", "/ws/")):
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    # Page routes — redirect to login
    return redirect(url_for("login_page", next=request.path))


# ---------------------------------------------------------------------------
# Write-endpoint auth — HTTP Basic Auth on every state-mutating request.
# Set APP_USER + APP_PASS env vars to enable. Both must be set; if either is
# missing the guard is disabled so local dev works without credentials.
# ---------------------------------------------------------------------------
@app.before_request
def _check_write_auth():
    _user = os.environ.get("APP_USER", "")
    _pass = os.environ.get("APP_PASS", "")
    if not _user or not _pass:
        return  # auth not configured — allow all (local dev / first deploy)
    if request.method in ("GET", "HEAD", "OPTIONS") or request.path == "/health":
        return  # read-only requests and health check always pass
    auth = request.authorization
    if not auth or auth.username != _user or auth.password != _pass:
        return Response(
            "Unauthorized",
            401,
            {"WWW-Authenticate": 'Basic realm="Tradestaar Elite"'},
        )

sock = Sock(app)


def _same_origin_referrer() -> str:
    """The page this request came from, when it is one of ours.

    Used only to offer a way back from an error page. The referrer is
    attacker-influenced, so anything with a host that is not this one, or
    that is not a plain root-relative path, is discarded rather than put in
    an href.
    """
    raw = request.headers.get("Referer") or ""
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
    except ValueError:
        return ""
    if parts.netloc and parts.netloc != request.host:
        return ""
    path = parts.path or "/"
    if not path.startswith("/") or path.startswith("//") or "\\" in path:
        return ""
    if any(ord(c) < 32 or ord(c) == 127 for c in path + (parts.query or "")):
        return ""
    # Never send them back to the thing that just failed.
    if path == request.path:
        return ""
    return path + (f"?{parts.query}" if parts.query else "")


# ---------------------------------------------------------------------------
# Global JSON error handler — ensures /api/* routes NEVER return HTML
# ---------------------------------------------------------------------------
@app.errorhandler(Exception)
def _handle_all_errors(e):
    """Return JSON for /api/ errors; let Flask handle HTTP errors on frontend routes."""
    code = e.code if isinstance(e, HTTPException) else 500
    if request.path.startswith("/api/"):
        if code != 404:
            logger.error("Unhandled error on %s: %s", request.path, e, exc_info=True)
        return jsonify({
            "ok": False,
            "errors": ["Service temporarily unavailable. Please try again." if code >= 500 else e.description],
            "news": [], "market_news": [],
            "earnings": {"today": [], "tomorrow": [], "this_week": []},
            "splits": [], "dividends": [], "economic_events": [],
            "from_cache": False, "refreshing": False, "last_updated": "—",
        }), code
    if isinstance(e, HTTPException) and type(e).__name__ == "CSRFError":
        recovered = _recover_from_stale_form()
        if recovered is not None:
            return recovered
    if isinstance(e, HTTPException):
        headers = [(key, value) for key, value in e.get_headers()
                   if key.lower() not in {"content-type", "content-length"}]
        return render_template(
            "error.html", code=code,
            csrf_failure=type(e).__name__ == "CSRFError",
            # A failed POST leaves the browser sitting on the posted URL, so
            # "reload the page" is advice that cannot be followed — there is
            # no form here to reload. The page the form was on is the one
            # worth offering.
            back=_same_origin_referrer(),
        ), code, headers
    # Unexpected server errors on frontend routes — log and show a simple message
    logger.error("Unhandled error on %s: %s", request.path, e, exc_info=True)
    return render_template("error.html", code=500), 500


def _recover_from_stale_form():
    """Turn the common stale-form failures into the thing the user wanted.

    On an iPhone the session cookie is dropped when Safari or the home-screen
    app is suspended (unless "Remember me" was ticked), while the page itself
    is restored from memory with its old form token. The next post then
    failed the security check and showed an error page — and on the sign-in
    page, every attempt failed the same way. None of these needed an error:

    - Sign in / register: show the form again, freshly tokened, with a note.
    - Sign out: the user wants to be signed out. Do it.
    - Any other form while signed out: send them to sign in, then back.

    A signed-in user posting a stale form still gets the error page; that
    one is a real mismatch and is not retried automatically.
    """
    path = request.path
    if path == "/logout":
        session.clear()
        return redirect(url_for("login_page"))
    if path == "/register":
        session.pop("csrf_token", None)
        return render_template(
            "register.html",
            error="The sign-up form had expired. Please submit it again.",
            username=(request.form.get("username") or "").strip(),
        ), 200
    if path == "/login":
        session.pop("csrf_token", None)
        return render_template(
            "login.html",
            next=_safe_login_next(request.form.get("next") or ""),
            error="Your sign-in form had expired. Please sign in again.",
            registration_enabled=_registration_enabled(),
        ), 200
    if not session.get("user_id") and _auth_required():
        back = _same_origin_referrer() or ""
        args = {"expired": 1}
        if back:
            args["next"] = back
        return redirect(url_for("login_page", **args))
    return None


@app.route("/api/csrf-token")
def api_csrf_token():
    """A fresh form token for the current session.

    csrf.js calls this before submitting a form that has been sitting open,
    and when a page is restored from the back/forward cache, so a page left
    open on a phone does not post a token the session no longer holds. The
    token is bound to the caller's own cookie and the response is not
    readable cross-origin, so handing it out leaks nothing.
    """
    resp = jsonify({"ok": True, "token": generate_csrf(),
                    "signed_in": bool(session.get("user_id"))})
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/favicon.ico")
def favicon():
    return send_from_directory(app.static_folder or "static", "favicon-32.png", mimetype="image/png")


@app.get("/api/session-status")
def session_status_api():
    from exchange_schedule import session_status
    return jsonify(session_status())


@app.route("/service-worker.js")
def service_worker():
    """Serve the PWA worker from the site root so it can cover every app route."""
    response = send_from_directory(
        app.static_folder or "static", "service-worker.js", mimetype="application/javascript"
    )
    response.headers["Service-Worker-Allowed"] = "/"
    response.headers["Cache-Control"] = "no-cache"
    return response


# Today's read bullets that the page already says elsewhere: VIX sits in the
# Market-now card.
_STORY_REPEAT_PREFIXES = ("vix ",)


@app.template_filter("release_money")
def _release_money(v):
    import earnings_release
    return earnings_release.money(v)


@app.template_test("story_repeat")
def _story_repeat(bullet) -> bool:
    return str(bullet or "").strip().lower().startswith(_STORY_REPEAT_PREFIXES)


@app.template_filter("et_time")
def et_time_filter(value: str | None) -> str:
    """Convert a stored timestamp to a clean ET time string for UI display.
    Handles both new format ("%Y-%m-%d %I:%M %p") and old UTC format ("%Y-%m-%d %H:%M:%S").
    Returns e.g. "8:05 PM".
    """
    if not value:
        return "—"
    s = str(value).strip()
    # New ET format: "2026-04-18 08:05 PM"
    try:
        dt = datetime.strptime(s[:19], "%Y-%m-%d %I:%M %p")
        return dt.strftime("%I:%M %p").lstrip("0")
    except ValueError:
        pass
    # Old server/UTC format: "2026-04-18 00:05:06" — convert naive UTC → ET
    try:
        from datetime import timezone
        import zoneinfo as _zi
        dt_utc = datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        dt_et  = dt_utc.astimezone(_zi.ZoneInfo("America/New_York"))
        return dt_et.strftime("%I:%M %p").lstrip("0")
    except Exception:
        pass
    return s


@app.template_filter("quote_time")
def quote_time_filter(value: str | None) -> str:
    """Turn a quote timestamp like "2026-09-28T20:00:00+00:00" into
    "Sep 28, 4:00 PM ET" for display. Date-only input renders as "Sep 28".
    Unknown formats pass through unchanged rather than going blank.
    """
    if not value:
        return "—"
    s = str(value).strip()
    if len(s) <= 10:
        try:
            return datetime.strptime(s[:10], "%Y-%m-%d").strftime("%b %d").replace(" 0", " ")
        except ValueError:
            return s
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return s
    try:
        from datetime import timezone
        import zoneinfo as _zi
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        dt_et = dt.astimezone(_zi.ZoneInfo("America/New_York"))
        return dt_et.strftime("%b %d, %I:%M %p ET").replace(" 0", " ")
    except Exception:
        return s


# /health MUST be registered immediately — before any code that could crash
# during import. If anything below line 44 raises an exception, gunicorn
# still has this route and Render's health check succeeds.
@app.route("/admin/speed")
@app.route("/api/admin/speed")
@require_admin
def admin_speed():
    """Slowest endpoints, requests in flight and recent freezes (this worker)."""
    data = _perf.report()
    if request.path.startswith("/api/") or request.args.get("format") == "json":
        return jsonify(data)
    return render_template("admin_speed.html", perf=data)


@app.route("/admin/data-health")
@app.route("/api/admin/data-health")
@require_admin
def admin_data_health():
    """Which outside data sources are answering, and when each last worked."""
    rows = _data_health.status()
    if request.path.startswith("/api/") or request.args.get("format") == "json":
        return jsonify(ok=True, providers=rows)
    return render_template("admin_data_health.html", providers=rows)


@app.route("/admin/data-coverage")
@app.route("/api/admin/data-coverage")
@require_admin
def admin_data_coverage():
    """Nightly SEC data-coverage check: every tracked stock with a figure the
    app couldn't read, and the concepts the company filed that look like it."""
    import data_coverage
    data = data_coverage.report()
    if request.path.startswith("/api/") or request.args.get("format") == "json":
        return jsonify(ok=True, **data)
    return render_template("admin_data_coverage.html", r=data)


@app.route("/api/admin/data-map/<ticker>")
@require_admin
def admin_data_map(ticker):
    """Every figure the valuation reads for one company, its SEC source, and what is missing."""
    import data_coverage
    t = (ticker or "").strip().upper()
    if not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,9}", t):
        return jsonify(ok=False, error="Enter a valid ticker"), 400
    return jsonify(ok=True, **data_coverage.data_map(t))


@app.route("/admin/data-coverage/check", methods=["POST"])
@require_admin
def admin_data_coverage_check():
    """Check one stock now (one SEC download)."""
    import data_coverage
    t = (request.form.get("ticker") or (request.get_json(silent=True) or {}).get("ticker") or "").strip().upper()
    if not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,9}", t):
        return jsonify(ok=False, error="Enter a valid ticker"), 400
    result = data_coverage.check(t)
    if request.accept_mimetypes.best == "application/json" or request.is_json:
        return jsonify(ok=True, result=result)
    return redirect(url_for("admin_data_coverage") + f"#{t}")


@app.route("/admin/earnings-scanner")
@app.route("/api/admin/earnings-scanner")
@require_admin
def admin_earnings_scanner():
    """Earnings scanner health: last checks, per-source status, error log."""
    import earnings_scanner
    data = earnings_scanner.status()
    if request.path.startswith("/api/") or request.args.get("format") == "json":
        return jsonify(ok=True, **{k: v for k, v in data.items()})
    return render_template("admin_earnings_scanner.html", s=data)


@app.route("/admin/earnings-scanner/scan", methods=["POST"])
@require_admin
def admin_earnings_scan_now():
    """Full sweep now: refresh the schedule and check every watched company."""
    import earnings_scanner
    try:
        out = earnings_scanner.run_once(force_sweep=True)
    except Exception as exc:
        logger.warning("earnings scan now failed: %s", exc)
        return jsonify(ok=False, error=f"Scan failed: {type(exc).__name__}"), 500
    return jsonify(ok=True, **out)


@app.route("/admin/earnings-scanner/feeds", methods=["POST"])
@require_admin
def admin_earnings_feeds():
    import earnings_scanner
    body = request.get_json(silent=True) or {}
    ticker = str(body.get("ticker") or "").upper().strip()
    url = str(body.get("url") or "").strip()
    if not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,9}", ticker):
        return jsonify(ok=False, error="Enter a ticker."), 400
    if url and not re.match(r"https://[^\s]+$", url):
        return jsonify(ok=False, error="Use the feed's https:// address."), 400
    earnings_scanner.set_feed(ticker, url or None)
    return jsonify(ok=True, feeds=earnings_scanner.status()["feeds"])


@app.route("/health")
def health():
    try:
        from database import get_db
        conn = get_db()
        conn.execute("SELECT 1")
        conn.close()
        return jsonify({"ok": True, "database": "ready"}), 200
    except Exception:
        logger.exception("health check failed")
        return jsonify({"ok": False, "database": "unavailable"}), 503


# ---------------------------------------------------------------------------
# Security headers — applied to every response
# ---------------------------------------------------------------------------
@app.after_request
def _add_security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault("Content-Security-Policy", "base-uri 'self'; object-src 'none'; frame-ancestors 'self'")
    # Some integrations catch exceptions in their own routes. Never expose
    # upstream credentials, SQL or internal paths through those JSON errors.
    if request.path.startswith("/api/") and response.status_code >= 500 and response.is_json:
        payload = response.get_json(silent=True)
        if isinstance(payload, dict):
            safe = "Service temporarily unavailable. Please try again."
            for key in ("error", "message", "detail"):
                if key in payload:
                    payload[key] = safe
            if "errors" in payload:
                payload["errors"] = [safe]
            response.set_data(app.json.dumps(payload))
    if _is_production:
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


# ---------------------------------------------------------------------------
# Nothing signed-in gets cached
# ---------------------------------------------------------------------------
@app.after_request
def _do_not_cache_private_pages(response):
    """Pages and API responses were going out with no cache headers at all.

    Not "cache this for a while" — nothing. No Cache-Control, no ETag, no
    Expires, no Last-Modified. A browser given nothing to go on does not
    refetch; it applies heuristic caching, and Safari on iOS is the most
    willing of the lot. So a phone kept serving a page whose JavaScript was
    weeks old against JSON that was just as stale: a saved quarter came back
    with a revenue figure the database had not held since it was corrected,
    and the drill graded nothing because the page doing the grading was not
    the page that had been deployed. On the desktop, freshly loaded, the same
    account worked perfectly \u2014 which is exactly how a caching fault
    presents, and exactly why it looks like the server is broken when it is
    not.

    It is also a privacy fault. Account balances, positions and saved work
    were sitting in whatever cache the device or an intermediary kept.

    Static files are left alone: Flask gives those a Last-Modified and an
    ETag, so they revalidate rather than going stale, and they carry nothing
    about anybody.
    """
    if request.path.startswith("/static/"):
        return response
    content_type = (response.headers.get("Content-Type") or "")
    if request.path.startswith("/api/") or content_type.startswith("text/html"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"          # HTTP/1.0 caches
        response.headers["Expires"] = "0"
    return response


# ---------------------------------------------------------------------------
# /debug/status — production health check (no secret values exposed)
# ---------------------------------------------------------------------------
@app.route("/debug/status")
@require_admin
def debug_status():
    """
    Read-only diagnostics endpoint.
    Returns PASS/FAIL for each system component.
    Never exposes secret values — only checks presence and reachability.
    """
    checks = {}

    # 1. Database connected
    try:
        from database import get_db
        conn = get_db()
        conn.execute("SELECT 1")
        conn.close()
        checks["database"] = {"status": "PASS", "detail": "Connection OK"}
    except Exception as _e:
        checks["database"] = {"status": "FAIL", "detail": str(_e), "file": "database.py"}

    # 2. Required env vars
    _required_vars = {
        "SECRET_KEY":   os.environ.get("SECRET_KEY"),
        "DATABASE_URL": os.environ.get("DATABASE_URL"),  # optional — SQLite fallback
    }
    _optional_vars = {
        "TELEGRAM_BOT_TOKEN": os.environ.get("TELEGRAM_BOT_TOKEN"),
        "TELEGRAM_CHAT_ID":   os.environ.get("TELEGRAM_CHAT_ID"),
        "FINNHUB_API_KEY":    os.environ.get("FINNHUB_API_KEY"),
        "NEWS_API_KEY":       os.environ.get("NEWS_API_KEY"),
        "POLYGON_API_KEY":    os.environ.get("POLYGON_API_KEY"),
        # The fundamentals provider. Without it the peer comparison on the
        # fundamentals page has no peer list and no peer ratios to rank
        # against, so the panel says it cannot compare rather than inventing
        # an industry average.
        "FMP_API_KEY":        os.environ.get("FMP_API_KEY"),
        "ANTHROPIC_API_KEY":  os.environ.get("ANTHROPIC_API_KEY"),
        "SCHWAB_CLIENT_ID":   os.environ.get("SCHWAB_CLIENT_ID"),
        "ALPACA_OVERNIGHT":   (
            (os.environ.get("ALPACA_API_KEY") or os.environ.get("APCA_API_KEY_ID"))
            and (os.environ.get("ALPACA_SECRET_KEY") or os.environ.get("APCA_API_SECRET_KEY"))
        ),
    }
    env_detail = {}
    env_ok = True
    for k, v in _required_vars.items():
        if k == "SECRET_KEY" and not v:
            env_detail[k] = "MISSING (application startup blocked)"
            env_ok = False
        elif k == "DATABASE_URL":
            env_detail[k] = "set" if v else "not set (SQLite fallback)"
        else:
            env_detail[k] = "set" if v else "missing"
    checks["env_required"] = {
        "status": "PASS" if env_ok else "WARN",
        "detail": env_detail,
    }

    # 3. Optional env vars (PASS if set, WARN if missing)
    opt_detail = {k: ("set" if v else "not set") for k, v in _optional_vars.items()}
    checks["env_optional"] = {
        "status": "PASS" if all(_optional_vars.values()) else "WARN",
        "detail": opt_detail,
    }

    # 4. Telegram configured
    _tg_token  = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    _tg_chat   = os.environ.get("TELEGRAM_CHAT_ID", "")
    checks["telegram"] = {
        "status": "PASS" if (_tg_token and _tg_chat) else "WARN",
        "detail": "configured" if (_tg_token and _tg_chat) else "not configured (alerts will be skipped)",
    }

    # 5. Finnhub key loaded
    _fh_key = os.environ.get("FINNHUB_API_KEY", "").strip()
    checks["finnhub"] = {
        "status": "PASS" if _fh_key else "WARN",
        "detail": "key present" if _fh_key else "key missing (static fallback will be used)",
    }

    # 6. static/logo.png exists
    _logo = pathlib.Path(app.static_folder or "static") / "logo.png"
    checks["static_logo"] = {
        "status": "PASS" if _logo.exists() else "FAIL",
        "detail": str(_logo) if _logo.exists() else f"missing: {_logo}",
        "file": "static/logo.png",
    }

    # 7. Intel cache / API reachable (checks in-process only, no network call)
    try:
        data = _intel.get_intel_summary()
        intel_ok = isinstance(data, dict) and "earnings" in data
        checks["intel_api"] = {
            "status": "PASS" if intel_ok else "FAIL",
            "detail": f"ok  from_cache={data.get('from_cache')}  refreshing={data.get('refreshing')}",
        }
    except Exception as _ie:
        checks["intel_api"] = {"status": "FAIL", "detail": str(_ie), "file": "intel_engine.py"}

    # 8. Scanner running
    try:
        scan = _scanner.get_scan_results()
        checks["scanner"] = {
            "status": "PASS",
            "detail": f"ok  running={scan.get('running', False)}  results={len(scan.get('results', []))}",
        }
    except Exception as _se:
        checks["scanner"] = {"status": "FAIL", "detail": str(_se), "file": "scanner.py"}

    # 9. Watchlist / DB round-trip
    try:
        wls = get_all_watchlists()
        checks["watchlists"] = {
            "status": "PASS",
            "detail": f"{len(wls)} watchlist(s) found",
        }
    except Exception as _we:
        checks["watchlists"] = {"status": "FAIL", "detail": str(_we), "file": "database.py"}

    overall = "PASS" if all(
        c["status"] in ("PASS", "WARN") for c in checks.values()
    ) else "FAIL"
    failures = [k for k, c in checks.items() if c["status"] == "FAIL"]

    return jsonify({
        "overall": overall,
        "failures": failures,
        "checks": checks,
        "timestamp": datetime.utcnow().isoformat() + "Z",
    })


# ---------------------------------------------------------------------------
# Startup initialization — idempotent schema creation.
# Wrapped in try/except so a slow or unavailable DB (e.g. PG cold start on
# Render) does not crash the import and prevent gunicorn from binding its port.
# ---------------------------------------------------------------------------
def _core_tables_present():
    from database import get_db as _gd
    _c = _gd()
    try:
        _c.execute("SELECT 1 FROM users LIMIT 1")
        _c.execute("SELECT 1 FROM settings LIMIT 1")
        return True
    except Exception:
        return False
    finally:
        _c.close()


try:
    import startup_schema as _startup_schema
    if _startup_schema.run(init_db, schema_present=_core_tables_present, production=_is_production) == "degraded":
        _startup_schema.retry_in_background(init_db)
except Exception as _init_err:
    logger.error("init_db failed at startup: %s — will retry on first request", _init_err)
    if _is_production:
        raise

# init_db() creates the tables it knows about; anything added since ships as a
# migration, and until now nothing ran them. The two existing migrations were
# applied by hand, which is a deploy step nobody remembers and a table that
# quietly does not exist on the next environment. Migrations are idempotent and
# tracked in schema_migrations, so running them at startup costs one query when
# there is nothing to do.
try:
    from migration_runner import run_migrations as _run_migrations
    _applied = _run_migrations()
    if _applied:
        logger.info("migrations applied at startup: %s", ", ".join(_applied))
except Exception as _mig_err:
    # A failed migration must not take the process down: the app served every
    # page fine before this ran, and a crash loop is worse than a missing
    # feature.
    logger.error("migrations failed at startup: %s", _mig_err)

# Importing this module started five daemon threads that hit the network and
# write to the database: the momentum scanner, the intel alert loop, two cache
# pre-warms and the demo seed. That is right for the web process and wrong
# everywhere else — a test run, a management script, or anything that imports
# app.py to read one function fires all of it. TRADESTAAR_NO_BACKGROUND=1
# keeps the routes and leaves the daemons unstarted.
_BACKGROUND_ENABLED = os.environ.get("TRADESTAAR_NO_BACKGROUND", "").strip().lower() \
    not in ("1", "true", "yes", "on")

# Start the background momentum scanner daemon (no-op if already running).
try:
    if _BACKGROUND_ENABLED:
        _scanner.start_scanner()
except Exception as _scan_err:
    logger.error("scanner start failed at startup: %s", _scan_err)

# Start the background intel alert daemon — checks every 30 min during market hours.
def _intel_alert_loop():
    while True:
        try:
            now = _intel._et_now()
            # Weekday intel sweeps plus the Sunday evening weekly calendar.
            # Both gunicorn workers run this loop; only the leader sends, so
            # each alert arrives once. Checked every pass so the surviving
            # worker takes over when the leader is recycled.
            from background_leader import is_leader as _is_leader
            if _is_leader() and ((now.weekday() < 5 and 7 <= now.hour < 18) or (now.weekday() == 6 and 18 <= now.hour < 21)):
                _intel.check_and_send_intel_alerts()
        except Exception as _ie:
            logger.warning("intel alert loop error: %s", _ie)
        _time.sleep(1800)  # every 30 minutes

# Position Guardian: every 3 minutes in market hours, the leader worker checks
# open Schwab positions against their stops, VWAP, earnings and fresh news and
# alerts each new signal once a day (in-app + Telegram).
def _guardian_loop():
    while True:
        try:
            now = _intel._et_now()
            from background_leader import is_leader as _is_leader
            mins = now.hour * 60 + now.minute
            if _is_leader() and now.weekday() < 5 and 9 * 60 + 30 <= mins < 16 * 60 + 5:
                import position_guardian as _guardian
                from schwab import quotes_user_id as _quid
                _guardian.scan_and_alert(_quid())
        except Exception as _ge:
            logger.warning("guardian loop error: %s", _ge)
        _time.sleep(180)

try:
    if _BACKGROUND_ENABLED:
        threading.Thread(target=_intel_alert_loop, daemon=True, name="intel-alerts").start()
        threading.Thread(target=_guardian_loop, daemon=True, name="position-guardian").start()
        import price_alert_engine as _pae
        threading.Thread(target=_pae.loop, daemon=True, name="price-alerts").start()
        # Earnings results: checks watched companies every 60-120 s around
        # their release windows (SEC 8-K, IR feed, provider fallback).
        import earnings_scanner as _earn_scan
        _earn_scan.start_background()
        import analyst_actions as _analysts
        if _analysts.configured():
            def _analyst_loop():
                while True:
                    try:
                        from background_leader import is_leader
                        if is_leader():
                            _analysts.run_once()
                    except Exception as exc:
                        logger.warning("Analyst action scan failed: %s", type(exc).__name__)
                    _time.sleep(1800)
            threading.Thread(target=_analyst_loop, daemon=True, name="analyst-actions").start()
        # Red Alert: the market-wide wire every minute, scored for breaking
        # news on followed and held stocks; plus held movers with no headline.
        import breaking_news as _breaking
        threading.Thread(target=_breaking.loop, daemon=True, name="breaking-news").start()
        # Tradestaar Radar: the small-cap scan loop (free Schwab path in R1).
        import radar as _radar
        _radar.start_background()
        # Nightly SEC data-coverage check (1-5 AM ET, leader only, SEC data only).
        import data_coverage as _coverage
        _coverage.start_background()
except Exception as _loop_err:
    logger.error("intel alert loop failed to start: %s", _loop_err)

# Pre-warm the intel cache so the first page load is instant
try:
    if _BACKGROUND_ENABLED:
        _intel.trigger_background_refresh()
except Exception as _warm_err:
    logger.error("intel bg refresh failed at startup: %s", _warm_err)

# Pre-warm the market context cache (regime, sectors, RS baseline)
try:
    if _MKT_AVAILABLE and _BACKGROUND_ENABLED:
        _mkt.refresh_market_context_bg()
except Exception as _mkt_warm_err:
    logger.error("market context bg refresh failed at startup: %s", _mkt_warm_err)

# ---------------------------------------------------------------------------
# Startup migration: wipe stale mock-seeded prices from the DB.
#
# Old versions of mock_data.py seeded current_price directly from MOCK_STOCKS
# templates (NVDA=800, META=540, AMZN=190, etc.).  If these were written to
# the DB before the fix, the snapshot guard preserved them forever.
# On each startup we NULL out any price that exactly matches a known stale
# seed and set ticker_state=error so the auto-refresh retries the live fetch.
# ---------------------------------------------------------------------------
_STALE_MOCK_PRICES = {
    "NVDA": 800.0, "META": 540.0, "MRVL": 72.0,
    "AMZN": 190.0, "MU":   95.0,  "INTC": 23.0,
}

def _clear_stale_mock_prices():
    """Null out any DB prices that match the old mock seeds."""
    try:
        from database import get_db, get_stock_data
        for ticker, stale_price in _STALE_MOCK_PRICES.items():
            snap = get_stock_data(ticker)
            if snap and snap.get("current_price") == stale_price:
                conn = get_db()
                try:
                    conn.execute(
                        "UPDATE stock_data SET current_price = NULL, prev_close = NULL, "
                        "gap_pct = NULL, ticker_state = 'error' WHERE ticker = ?",
                        (ticker,),
                    )
                    conn.commit()
                finally:
                    conn.close()
                logger.warning(
                    "startup migration: cleared stale mock price %.1f for %s → ticker_state=error",
                    stale_price, ticker,
                )
    except Exception as _e:
        logger.error("_clear_stale_mock_prices failed: %s", _e)

try:
    _clear_stale_mock_prices()
except Exception as _mig_err:
    logger.error("startup migration failed: %s", _mig_err)

# Global refresh lock — prevents overlapping bulk-refresh requests.
# Uses a threading.Lock() so concurrent gunicorn workers each have their own
# flag (cross-process locking is not needed for UX safety on a single user app).
_refresh_all_lock   = threading.Lock()
_refresh_all_running = False

# Per-ticker single-refresh guard — prevents double-clicking "Refresh Data"
# from spawning two simultaneous fetches for the same ticker.
_single_refresh_lock   = threading.Lock()
_single_refresh_active: set = set()   # set of ticker strings currently being refreshed

# Loading timeout: tickers stuck in 'loading' for longer than this are
# transitioned to 'error' so the Loading badge never shows forever.
LOADING_TIMEOUT_SECS = 120


# ---------------------------------------------------------------------------
# App initialization
# ---------------------------------------------------------------------------

def _prev_trading_day() -> str:
    """
    Return the most recent past trading day as YYYY-MM-DD (Mon–Fri, weekend-aware).
    Uses US/Eastern time so the date is correct before/after midnight ET.
    Does not account for public holidays — weekend skipping is sufficient for
    the staleness check (a 3-day holiday gap still triggers a refresh which is fine).
    """
    try:
        import zoneinfo
        today = datetime.now(zoneinfo.ZoneInfo("America/New_York")).date()
    except Exception:
        from datetime import timezone
        today = datetime.now(timezone(timedelta(hours=-4))).date()
    candidate = today - timedelta(days=1)
    while candidate.weekday() >= 5:   # 5 = Saturday, 6 = Sunday
        candidate -= timedelta(days=1)
    return candidate.isoformat()


def auto_refresh_stale_closes(
    tickers: list, data_map: dict | None = None, user_id: int = 1
) -> list:
    """
    Identify stale tickers and kick off a background refresh for each one.

    The check (staleness detection) runs synchronously so we know which tickers
    need work, but the actual fetch (generate_stock_data) runs in a daemon
    thread so the dashboard HTTP response is NEVER blocked.

    A ticker is stale when:
      - It has not been refreshed today (last_updated date != today), OR
      - Its prev_close_date doesn't match the expected previous trading day.
    Error-state tickers always retry regardless of last_updated.

    ``data_map`` — optional pre-loaded {ticker: stock_dict} from the caller.
    When supplied, skips the per-ticker get_stock_data() calls entirely so the
    dashboard doesn't pay N individual DB round-trips just to check staleness.

    Returns the list of ticker symbols that were queued for background refresh.
    """
    expected  = _prev_trading_day()
    today_str = _et_now().strftime("%Y-%m-%d")
    queued: list[str] = []

    # Use the caller's already-loaded map; fall back to fetching only if needed.
    _snapshot = data_map if data_map is not None else {
        s["ticker"]: s for s in get_all_stock_data()
    }

    for ticker in tickers:
        stock = _snapshot.get(ticker)
        if not stock:
            continue

        last_updated  = (stock.get("last_updated") or "")[:10]
        current_state = stock.get("ticker_state") or "ready"
        is_error      = current_state == "error"

        if last_updated == today_str and not is_error:
            continue
        if (stock.get("prev_close_date") or "") == expected and not is_error:
            continue

        queued.append(ticker)
        logger.info(
            "auto_refresh  ticker=%s  stage=queued  prev_close_date=%s  "
            "expected=%s  state=%s",
            ticker,
            stock.get("prev_close_date") or "missing",
            expected,
            current_state,
        )

    if not queued:
        return []

    # Reuse the same snapshot in the worker thread — avoids a second full-table
    # scan. A second get_all_stock_data() here was the old double-fetch.
    _all_existing = _snapshot

    def _worker():
        for ticker in queued:
            try:
                logger.info("auto_refresh  ticker=%s  stage=start", ticker)
                fresh  = generate_stock_data(ticker)
                result = _upsert_or_keep_snapshot(fresh, existing=_all_existing.get(ticker))
                if result == "updated":
                    run_auto_classification(ticker, user_id)
                logger.info(
                    "auto_refresh  ticker=%s  stage=complete  "
                    "prev_close_date=%s  state=%s  result=%s",
                    ticker,
                    fresh.get("prev_close_date") or "—",
                    fresh.get("ticker_state"),
                    result,
                )
            except Exception as e:
                logger.warning(
                    "auto_refresh  ticker=%s  stage=error  err=%s", ticker, e
                )
                try:
                    existing = _all_existing.get(ticker)
                    if existing and existing.get("current_price"):
                        set_ticker_state(ticker, "stale")
                    else:
                        set_ticker_state(ticker, "error")
                except Exception:
                    pass

    t = threading.Thread(target=_worker, daemon=True, name=f"auto_refresh_{','.join(queued)}")
    t.start()
    logger.info("auto_refresh  stage=bg_thread_started  tickers=%s", queued)
    return queued


def _expire_stuck_loading(watchlist: list, data_map: dict | None = None) -> None:
    """
    Transition any ticker that has been in 'loading' state for longer than
    LOADING_TIMEOUT_SECS from 'loading' → 'error'.  Called on every dashboard
    load to prevent the Loading badge from persisting forever.

    Logs:
        expire_loading  ticker=X  age_secs=N  reason=timeout
    """
    now = _et_now().replace(tzinfo=None)
    for ticker in watchlist:
        stock = data_map.get(ticker) if data_map is not None else get_stock_data(ticker)
        if not stock or stock.get("ticker_state") != "loading":
            continue
        last_updated = stock.get("last_updated") or ""
        try:
            # Try current ET format first, then fall back to old UTC format
            try:
                updated_at = datetime.strptime(last_updated[:19], "%Y-%m-%d %I:%M %p")
            except ValueError:
                updated_at = datetime.strptime(last_updated[:19], "%Y-%m-%d %H:%M:%S")
            age_secs = (now - updated_at).total_seconds()
        except (ValueError, TypeError):
            age_secs = LOADING_TIMEOUT_SECS + 1  # unparseable timestamp → expire it

        if age_secs > LOADING_TIMEOUT_SECS:
            set_ticker_state(ticker, "error")
            logger.warning(
                "expire_loading  ticker=%s  age_secs=%.0f  reason=timeout  "
                "action=set_state_error",
                ticker, age_secs,
            )


def _upsert_or_keep_snapshot(fresh: dict, existing: dict | None = None) -> str:
    """
    Safe upsert: guards against overwriting a good DB snapshot when a live
    fetch fails.

    If ``fresh["ticker_state"] == "error"`` AND the existing DB record has a
    valid price, we keep the snapshot instead of writing NULL prices to the DB.
    The ticker state is set to "stale" so the UI badge updates accordingly.

    Returns one of:
        "updated"      — fresh data was upserted normally
        "stale_kept"   — live failed but a good snapshot exists; kept + marked stale
        "error_saved"  — live failed, no snapshot; error state upserted
    """
    ticker = fresh.get("ticker") or ""
    if fresh.get("ticker_state") == "error":
        snap = existing if existing is not None else get_stock_data(ticker)
        if snap and snap.get("current_price"):
            # Live fetch failed — protect the last-known-good snapshot
            fresh["data_source"] = "stale_snapshot"
            set_ticker_state(ticker, "stale")
            logger.warning(
                "_upsert_or_keep_snapshot  ticker=%s  live_failed=True  "
                "snapshot_price=%.2f  action=keep_snapshot  state=stale",
                ticker, float(snap["current_price"]),
            )
            return "stale_kept"
        else:
            # No usable snapshot — save the error state so the UI shows UNAVAILABLE
            fresh["data_source"] = "unavailable"
            upsert_stock_data(fresh)
            logger.info(
                "_upsert_or_keep_snapshot  ticker=%s  live_failed=True  "
                "snapshot=none  action=save_error",
                ticker,
            )
            return "error_saved"
    else:
        upsert_stock_data(fresh)
        return "updated"


def _get_mkt_ctx() -> dict:
    """Return cached market context (regime, RS, sectors). Never raises."""
    if _MKT_AVAILABLE:
        try:
            return _mkt.get_market_context()
        except Exception:
            pass
    return {
        "regime": "NEUTRAL", "regime_label": "Neutral",
        "qqq_trend": "Unknown", "spy_trend": "Unknown",
        "qqq_1d_pct": None, "spy_1d_pct": None,
        "signal": "", "longs_ok": True, "shorts_ok": True,
        "reduce_size": False, "no_trade": False,
        "sectors": [], "leading_sectors": [], "weak_sectors": [],
        "top_sector": None, "qqq_price": None, "spy_price": None,
        "vix_level": None,
        "fallback": True,  # market data unavailable — don't present as a read
    }


def _build_entry_trigger(stock: dict):
    """
    Return (trigger_text, css_class) — a specific, actionable entry instruction
    shown on the stock detail page so the trader knows EXACTLY when to execute.

    CSS classes: entry-trigger-confirmed | entry-trigger-preconf |
                 entry-trigger-continuation | entry-trigger-wait | entry-trigger-avoid

    Handles Long Bias, Short Bias, and detects when price has already moved
    past the entry zone so the trader is never told to enter a stale setup.
    """
    swing_status = stock.get("swing_status") or ""
    bias         = stock.get("trade_bias") or "Neutral"
    ema20        = stock.get("ema_20_daily")
    pct_ema20    = stock.get("pct_from_ema20")
    entry_low    = stock.get("entry_zone_low")
    entry_high   = stock.get("entry_zone_high")
    fib_618      = stock.get("fib_618")
    current      = stock.get("current_price") or 0
    stop         = stock.get("stop_level")

    is_short    = bias in ("Short Bias", "Short")
    dir_word    = "below" if is_short else "above"
    candle_word = "bearish" if is_short else "bullish"

    if bias == "Avoid":
        return ("DO NOT TRADE — avoid bias set. No valid edge present. Remove from watchlist.",
                "entry-trigger-avoid")

    # ── READY — LEVEL HOLDS ───────────────────────────────────────────────────
    if swing_status == "READY — LEVEL HOLDS":
        if entry_low and entry_high and stop:
            return (
                f"EXECUTE NOW — Entry zone ${entry_low:.2f}–${entry_high:.2f} confirmed. "
                f"Level holding with volume. Stop: ${stop:.2f}. Enter current zone.",
                "entry-trigger-confirmed")
        if entry_low and entry_high:
            return (
                f"EXECUTE NOW — Entry zone ${entry_low:.2f}–${entry_high:.2f} confirmed. "
                "Level holding with volume. Enter current zone.",
                "entry-trigger-confirmed")
        return ("EXECUTE NOW — Key level confirmed with volume. Enter at current price.",
                "entry-trigger-confirmed")

    # ── PRE-CONFIRMATION ──────────────────────────────────────────────────────
    if swing_status == "PRE-CONFIRMATION":
        if ema20 and pct_ema20 is not None and abs(pct_ema20) <= 3.5:
            return (
                f"WAIT FOR TRIGGER — 15m candle must close {dir_word} 20 EMA (${ema20:.2f}) "
                "on volume ≥ 1.2x avg. That close = entry signal. Do not jump early.",
                "entry-trigger-preconf")
        if fib_618 and current and abs(current - fib_618) / current * 100 <= 4.5:
            return (
                f"WAIT FOR TRIGGER — Approaching 61.8% Fib (${fib_618:.2f}). "
                f"Need 15m candle close {dir_word} level + volume ≥ 1.2x avg before entry.",
                "entry-trigger-preconf")
        if entry_low and entry_high:
            return (
                f"WAIT FOR TRIGGER — Price approaching entry zone ${entry_low:.2f}–${entry_high:.2f}. "
                f"Need 15m {candle_word} confirmation candle + volume ≥ 1.2x avg. Do not enter early.",
                "entry-trigger-preconf")
        return (
            f"WAIT FOR TRIGGER — Near key level. Need 15m {candle_word} candle + volume ≥ 1.2x avg before entry.",
            "entry-trigger-preconf")

    # ── TREND CONTINUATION ────────────────────────────────────────────────────
    if swing_status == "TREND CONTINUATION":
        if is_short:
            # Short continuation: ideal entry is a bounce UP into resistance, then short on rejection.
            # If price is already BELOW the entry zone it already broke down — entry was missed.
            if entry_low and entry_high:
                if current and current < entry_low:
                    return (
                        f"MISSED ENTRY — Price already broke below entry zone (${entry_low:.2f}). "
                        f"Wait for a bounce back to ${entry_low:.2f}–${entry_high:.2f} resistance, "
                        "then enter short on 15m bearish rejection candle.",
                        "entry-trigger-wait")
                if current and current > entry_high:
                    return (
                        f"SHORT CONTINUATION — Price above entry zone. "
                        f"Wait for pullback to ${entry_low:.2f}–${entry_high:.2f} resistance, "
                        "then enter short on 15m bearish rejection candle.",
                        "entry-trigger-continuation")
                return (
                    f"SHORT CONTINUATION — Price in resistance zone ${entry_low:.2f}–${entry_high:.2f}. "
                    "Wait for 15m bearish rejection candle + volume ≥ 1.2x avg, then enter short.",
                    "entry-trigger-continuation")
            if entry_high:
                return (
                    f"SHORT CONTINUATION — Wait for bounce to ${entry_high:.2f} resistance, "
                    "then enter short on 15m bearish rejection candle.",
                    "entry-trigger-continuation")
            return ("SHORT CONTINUATION — Wait for bounce to key resistance. Short the lower high with volume confirmation.",
                    "entry-trigger-continuation")
        else:
            # Long continuation: ideal entry is a pullback DOWN to support, then buy the hold.
            # If price is already BELOW the entry zone it broke through support — entry was missed.
            if entry_low and entry_high:
                if current and current < entry_low:
                    return (
                        f"MISSED ENTRY — Price already broke below entry zone (${entry_low:.2f}). "
                        f"Wait for new setup or bounce back to ${entry_low:.2f}–${entry_high:.2f} before re-evaluating.",
                        "entry-trigger-wait")
                return (
                    f"PULLBACK ENTRY — Wait for pullback to ${entry_low:.2f}–${entry_high:.2f}. "
                    "Buy the higher low. Need 15m momentum candle showing trend resuming.",
                    "entry-trigger-continuation")
            if entry_low:
                return (
                    f"PULLBACK ENTRY — Wait for pullback to ${entry_low:.2f}. "
                    "Buy the higher low. Need 15m momentum candle showing trend resuming.",
                    "entry-trigger-continuation")
            return ("TREND CONTINUATION — Wait for pullback to key level. Buy the higher low with volume confirmation.",
                    "entry-trigger-continuation")

    # WAIT or unknown
    return ("NOT READY — No valid entry signal. Monitor for READY — LEVEL HOLDS or PRE-CONFIRMATION status.",
            "entry-trigger-wait")


def build_ai_trade_plan(stock: dict) -> dict:
    """
    Build an institutional-style AI trade plan from existing stock data fields.
    Returns a dict consumed by the stock_detail template's trade plan panel.
    """
    swing_score  = stock.get("swing_score")  or 0
    cat_score    = stock.get("catalyst_score") or 0
    rr           = stock.get("risk_reward")
    swing_status = stock.get("swing_status") or ""
    swing_type   = stock.get("swing_setup_type") or ""
    zone_prob    = stock.get("zone_probability")
    zone_setup   = stock.get("zone_ai_setup") or ""
    cat_summary  = (stock.get("catalyst_summary") or "").strip()
    rvol         = stock.get("rel_volume") or 0
    daily_trend  = stock.get("daily_trend") or ""
    h4_trend     = stock.get("h4_trend") or ""
    fvg_bull     = stock.get("fvg_bullish") or False
    fvg_bear     = stock.get("fvg_bearish") or False
    demand_grade = stock.get("demand_zone_grade") or ""
    supply_grade = stock.get("supply_zone_grade") or ""
    rs_score     = stock.get("rs_score") or 50
    sector_etf   = stock.get("sector_etf") or ""
    pct_ema20    = stock.get("pct_from_ema20") or 0
    in_supply    = stock.get("in_supply_zone") or False
    bos_bull     = False
    bos_bear     = False
    try:
        sm = _json.loads(stock.get("smart_money_json") or "{}")
        bos_bull = bool(sm.get("bos_bullish"))
        bos_bear = bool(sm.get("bos_bearish"))
    except Exception:
        pass

    # Grade — read from the canonical classify() result instead of a
    # second, independently-tuned threshold table. This is the exact field
    # shown as the grade badge everywhere else for this ticker, so the AI
    # trade plan panel can never show a grade that contradicts the
    # dashboard table / Scanner Buckets / Best Swing Candidates badge.
    _plan_classification = classify(stock)
    grade = _plan_classification["grade"]
    grade_css = {
        "A+": "plan-aplus", "A": "plan-a",
        "B+": "plan-bplus", "B": "plan-b",
        "B-": "plan-bplus", "C": "plan-b", "D": "plan-b",
    }.get(grade, "plan-b")

    # Probability
    prob = zone_prob or max(30, min(90, 30 + swing_score * 4 + cat_score * 3))

    # Reasons (green signals)
    # The catalyst headline travels on its own field: mixed into the
    # technical reasons it was cut off mid-word and read as a chart signal.
    reasons = []
    if rvol >= 4:
        reasons.append(f"RVOL {rvol:.1f}x — institutional momentum")
    elif rvol >= 2:
        reasons.append(f"RVOL {rvol:.1f}x — above average volume")
    elif rvol >= 1.3:
        reasons.append(f"RVOL {rvol:.1f}x — moderate interest")
    if "Bullish" in daily_trend:
        reasons.append("Daily trend bullish — higher highs / higher lows")
    if "Bullish" in h4_trend:
        reasons.append("4H trend bullish — momentum aligning")
    if demand_grade in ("A+", "A"):
        reasons.append(f"Institutional demand zone ({demand_grade}) below")
    if fvg_bull:
        reasons.append("Bullish Fair Value Gap — liquidity void support")
    if bos_bull:
        reasons.append("Break of structure bullish — trend confirmed")
    if rs_score >= 75:
        reasons.append(f"Outperforming QQQ (RS {rs_score})")

    # Warnings (red flags / avoidance)
    warnings = []
    if in_supply or supply_grade in ("A+", "A"):
        warnings.append("Near supply zone — watch for rejection")
    if fvg_bear:
        warnings.append("Bearish Fair Value Gap overhead — possible resistance")
    if rvol < 0.8:
        warnings.append("Low relative volume — weak institutional interest")
    if rr and rr < 1.5:
        warnings.append(f"R:R {rr:.1f}:1 is too weak — minimum 1.5:1 needed")
    if pct_ema20 > 8:
        warnings.append(f"Extended {pct_ema20:.1f}% above 20 EMA — wait for pullback")
    if swing_status == "WAIT":
        warnings.append("No confirmed entry signal — monitor for setup")
    if rs_score < 30:
        warnings.append(f"Weak RS ({rs_score}) — underperforming QQQ")

    entry_low  = stock.get("entry_zone_low")
    entry_high = stock.get("entry_zone_high")
    entry_mid  = None
    if entry_low and entry_high:
        entry_mid = round((entry_low + entry_high) / 2, 2)

    return {
        "grade":       grade,
        "grade_css":   grade_css,
        "setup_label": zone_setup or swing_type or "Setup Forming",
        "probability": prob,
        "entry_low":   entry_low,
        "entry_high":  entry_high,
        "entry_mid":   entry_mid,
        "stop":        stock.get("stop_level"),
        "target1":     stock.get("target_1"),
        "target2":     stock.get("target_2"),
        "rr":          rr,
        "reasons":     reasons[:7],
        "catalyst":    cat_summary or "",
        "warnings":    warnings[:4],
        "has_plan":    bool(entry_low or stock.get("stop_level") or stock.get("target_1")),
        "swing_score": swing_score,
        "cat_score":   cat_score,
    }


def get_active_wl_id() -> int | None:
    """
    Return the active watchlist ID from the session.
    Falls back to the first watchlist if the session value is missing or stale.
    Returns None only when no watchlists exist at all.
    """
    all_wls = get_all_watchlists(current_user_id())
    if not all_wls:
        return None
    wl_id = session.get("active_wl_id")
    if wl_id and any(w["id"] == wl_id for w in all_wls):
        return wl_id
    return all_wls[0]["id"]


def run_auto_classification(ticker: str, user_id: int = 1):
    """
    Classify a ticker and, if auto_classify is ON, mirror it into the appropriate
    automatic setup bucket. Personal/custom memberships are preserved.

    Called after every upsert_stock_data (add, refresh, refresh-single).
    """
    stock = get_stock_data(ticker)
    if not stock:
        return

    target_name, reason = classify_stock(stock)

    # Always persist the reason (visible even when auto_classify is OFF)
    set_stock_classify(ticker, reason)

    # Respect manual override — do not move if auto_classify is OFF
    if stock.get("auto_classify", 1) == 0:
        return

    # Build a map of {name → id} for every default watchlist that exists in DB
    all_wls = get_all_watchlists(user_id)
    default_wl_map = {wl["name"]: wl["id"] for wl in all_wls
                      if wl["name"] in DEFAULT_WATCHLISTS}
    if not default_wl_map:
        return

    if target_name not in default_wl_map:
        return
    sync_ticker_auto_bucket(ticker, user_id, target_name)


def seed_demo_data():
    """
    Populate the first watchlist with mock data on the very first run only.

    The 'demo_seeded' flag in the settings table ensures this runs exactly once,
    even if the user later deletes all tickers (which would otherwise make the
    first watchlist appear empty and trigger a re-seed on the next server start).
    """
    if get_setting("demo_seeded") == "1":
        return   # Already seeded — never re-seed, even if watchlist is empty

    all_wls = get_all_watchlists(1)
    if not all_wls:
        return
    first_id = all_wls[0]["id"]
    for ticker in load_mock_watchlist():
        add_ticker_to_watchlist(first_id, ticker)
        upsert_stock_data(generate_stock_data(ticker))

    set_setting("demo_seeded", "1")


# ---------------------------------------------------------------------------
# Display helpers
# ---------------------------------------------------------------------------

def get_score_class(score):
    """CSS class for a 1-10 score (used for both setup_score and catalyst_score)."""
    if score is None:
        return "neutral"
    if score >= 7:
        return "strong"
    if score >= 4:
        return "moderate"
    return "weak"


def get_bias_class(bias):
    """CSS class for the trade bias label."""
    return {
        "Long Bias":  "bias-long",
        "Short Bias": "bias-short",
        "Neutral":    "bias-neutral",
        "Avoid":      "bias-avoid",
    }.get(bias, "bias-neutral")


def get_setup_type_class(setup_type):
    """CSS class for the setup type pill (day-trading and swing types)."""
    return {
        # Day-trading legacy types
        "Momentum Breakout":             "setup-momentum-breakout",
        "Momentum Runner":               "setup-momentum-runner",
        "Gap and Go":                    "setup-gap-go",
        "Breakdown":                     "setup-breakdown",
        "VWAP Reclaim":                  "setup-vwap",
        "Range Break":                   "setup-range",
        "ORB":                           "setup-orb",
        # Swing pullback / entry types
        "Pullback to Support":           "setup-pullback",
        "Pullback to 20 EMA":            "setup-pullback",
        "Pullback to 50 EMA":            "setup-pullback",
        "Breakout Retest":               "setup-breakout-retest",
        "Breakout Retest Forming":       "setup-breakout-retest",
        "Near 50% Retracement":          "setup-fib50",
        "Near 61.8% Retracement":        "setup-fib618",
        "Order Block Test":              "setup-order-block",
        # Continuation / run-up types (green/teal accent)
        "Breakout Continuation":         "setup-continuation",
        "Earnings Continuation":         "setup-continuation",
        "Bull Flag":                     "setup-bull-flag",
        "Relative Strength Leader":      "setup-rs-leader",
        "Trend Continuation":            "setup-trend-continuation",
        # Extended / chase (amber accent)
        "Extended — Wait for Pullback":  "setup-extended",
        "Extended — Wait":               "setup-extended",
        "Chase Zone — Do Not Enter":     "setup-chase",
        # Avoid
        "At Resistance — Avoid":         "setup-resistance-avoid",
        "At Resistance Avoid":           "setup-resistance-avoid",
        "Weak Structure — Avoid":        "setup-weak-structure",
        "Weak Structure Avoid":          "setup-weak-structure",
        "No Setup":                      "setup-none",
    }.get(setup_type, "setup-none")


def get_swing_status_class(swing_status: str) -> str:
    """CSS class for the swing status badge."""
    return {
        # ── Current 4-mode labels ─────────────────────────────────────────────
        "READY — LEVEL HOLDS":        "swing-status-ready",
        "PRE-CONFIRMATION":           "swing-status-pre-confirm",
        "TREND CONTINUATION":         "swing-status-continuation",
        "WAIT":                       "swing-status-wait",
        # ── Legacy labels (backward compat for DB values) ─────────────────────
        "GOOD SWING CANDIDATE":       "swing-status-ready",
        "READY IF LEVEL HOLDS":       "swing-status-ready",
        "WAIT FOR 15M CONFIRMATION":  "swing-status-pre-confirm",
        "WAIT FOR PULLBACK":          "swing-status-wait",
        "TOO EXTENDED":               "swing-status-extended",
        "NOT ENOUGH EDGE":            "swing-status-no-edge",
        "AVOID AT RESISTANCE":        "swing-status-avoid",
        "AVOID WEAK STRUCTURE":       "swing-status-avoid",
    }.get(swing_status or "", "swing-status-wait")


def get_confidence_class(confidence):
    """CSS class for the confidence level badge."""
    return {
        "High":   "conf-high",
        "Medium": "conf-medium",
        "Low":    "conf-low",
    }.get(confidence, "conf-low")


def get_orb_class(orb_ready):
    """CSS class for the ORB readiness badge."""
    return "orb-yes" if orb_ready == "YES" else "orb-no"


def get_ob_class(order_block):
    """CSS class for the order block badge."""
    return {
        "Demand":  "ob-demand",
        "Supply":  "ob-supply",
        "Neutral": "ob-neutral",
    }.get(order_block, "ob-neutral")


def get_entry_class(entry_quality):
    """CSS class for the entry quality badge."""
    return {
        "Perfect":  "entry-perfect",
        "Okay":     "entry-okay",
        "Extended": "entry-extended",
    }.get(entry_quality, "entry-okay")


def get_exec_class(exec_state):
    """CSS class for the execution state badge."""
    return {
        "TRIGGERED": "exec-triggered",
        "READY":     "exec-ready",
        "WAIT":      "exec-wait",
    }.get(exec_state, "exec-wait")


# ---------------------------------------------------------------------------
# Final action — single source of truth for the UI decision label
# ---------------------------------------------------------------------------

_SWING_STATUS_ACTION = {
    # ── Current 4-mode labels ─────────────────────────────────────────────────
    "READY — LEVEL HOLDS":        ("READY",              "exec-ready",        "Level confirmed — entry valid, manage risk"),
    "PRE-CONFIRMATION":           ("PRE-CONFIRMATION",   "exec-pre-confirm",  "Potential entry forming — waiting for confirmation candle"),
    "TREND CONTINUATION":         ("TREND CONTINUATION", "exec-continuation", "Breakout entry — trade the continuation, stop below breakout"),
    "WAIT":                       ("WAIT",               "exec-wait",         "No valid setup — no actionable edge right now"),
    # ── Legacy labels (backward compat) ──────────────────────────────────────
    "GOOD SWING CANDIDATE":       ("READY",              "exec-ready",        "High-quality swing setup — watch for entry"),
    "READY IF LEVEL HOLDS":       ("READY",              "exec-ready",        "Price at key level — confirm holds before entry"),
    "WAIT FOR 15M CONFIRMATION":  ("PRE-CONFIRMATION",   "exec-pre-confirm",  "Structure in place — wait for 15m confirmation candle"),
    "WAIT FOR PULLBACK":          ("WAIT",               "exec-wait",         "Trend is right but extended — wait for pullback to level"),
    "TOO EXTENDED":               ("DO NOT CHASE",       "exec-extended",     "Price too far from entry zone — do not chase"),
    "NOT ENOUGH EDGE":            ("WAIT",               "exec-wait",         "Insufficient edge — no actionable swing setup"),
    "AVOID AT RESISTANCE":        ("WAIT",               "exec-wait",         "At resistance — poor R:R, avoid long entry"),
    "AVOID WEAK STRUCTURE":       ("WAIT",               "exec-wait",         "Weak market structure — avoid this setup"),
}


def compute_swing_final_action(swing_status: str) -> tuple:
    """Map swing_status directly to a final_action tuple (action, css, reason)."""
    row = _SWING_STATUS_ACTION.get(swing_status or "")
    if row:
        return row
    return "WAIT", "exec-wait", "Monitoring — conditions not yet met"


_FINAL_ACTION_CSS = {
    "TRIGGERED":            "exec-triggered",
    "READY":                "exec-ready",
    "PRE-CONFIRMATION":     "exec-pre-confirm",
    "TREND CONTINUATION":   "exec-continuation",
    "WAIT":                 "exec-wait",
    "WAIT (LOW CONF)":      "exec-wait-low",
    "DO NOT CHASE":         "exec-extended",
    "NO SETUP":             "exec-no-setup",
}


def get_final_action_class(final_action: str) -> str:
    return _FINAL_ACTION_CSS.get(final_action, "exec-wait")


def compute_final_action(
    setup_score: int,
    cat_score: int,
    combined_confidence: str,
    entry_quality: str | None,
    display_exec_state: str,
) -> tuple:
    """
    Derive the single final decision shown everywhere in the UI.
    Returns (final_action: str, css_class: str, reason: str).

    Priority order:
      1. TRIGGERED  — ORB system confirmed all entry conditions (session-aware)
      2. DO NOT CHASE — price already extended; never enter late
      3. READY      — scores ≥ 4 / 4 and confidence ≥ Medium
      4. WAIT (LOW CONF) — scores ≥ 4 / 4 but confidence Low
      5. READY      — ORB system says READY even if scores are borderline
      6. NO SETUP   — setup_score < 3; nothing actionable
      7. WAIT       — default / conditions not yet met

    The DB exec_state is never modified here; only the display layer changes.
    """
    # 1. Triggered by ORB system during regular hours — strongest signal
    if display_exec_state == "TRIGGERED":
        reason = "All entry conditions confirmed — act now"
        logger.debug(
            "final_action=TRIGGERED  setup=%s cat=%s conf=%s entry=%s",
            setup_score, cat_score, combined_confidence, entry_quality,
        )
        return "TRIGGERED", "exec-triggered", reason

    # 2. Extended entry — do not chase regardless of scores
    if (entry_quality or "").lower() == "extended":
        reason = "Price extended above entry zone — wait for pullback"
        logger.debug(
            "final_action=DO NOT CHASE  setup=%s cat=%s conf=%s entry=Extended",
            setup_score, cat_score, combined_confidence,
        )
        return "DO NOT CHASE", "exec-extended", reason

    # 3 & 4. Score-based decision (setup ≥ 4 and catalyst ≥ 4)
    if setup_score >= 4 and cat_score >= 4:
        if combined_confidence in ("High", "Medium"):
            reason = (
                f"Setup {setup_score}/10 · Catalyst {cat_score}/10 · "
                f"{combined_confidence} confidence"
            )
            logger.debug(
                "final_action=READY  setup=%s cat=%s conf=%s entry=%s",
                setup_score, cat_score, combined_confidence, entry_quality,
            )
            return "READY", "exec-ready", reason
        else:
            reason = (
                f"Scores strong (setup {setup_score}, catalyst {cat_score}) "
                "but confidence Low — wait for confirmation"
            )
            logger.debug(
                "final_action=WAIT (LOW CONF)  setup=%s cat=%s conf=%s entry=%s",
                setup_score, cat_score, combined_confidence, entry_quality,
            )
            return "WAIT (LOW CONF)", "exec-wait-low", reason

    # 5. ORB system says READY even if scores are borderline
    if display_exec_state == "READY":
        reason = "ORB conditions met — watching for entry signal"
        logger.debug(
            "final_action=READY (ORB)  setup=%s cat=%s conf=%s entry=%s",
            setup_score, cat_score, combined_confidence, entry_quality,
        )
        return "READY", "exec-ready", reason

    # 6. No setup
    if setup_score < 3:
        reason = f"Setup score {setup_score}/10 — no actionable pattern yet"
        logger.debug(
            "final_action=NO SETUP  setup=%s cat=%s conf=%s entry=%s",
            setup_score, cat_score, combined_confidence, entry_quality,
        )
        return "NO SETUP", "exec-no-setup", reason

    # 7. Default
    reason = "Conditions not yet met — continue monitoring"
    logger.debug(
        "final_action=WAIT  setup=%s cat=%s conf=%s entry=%s",
        setup_score, cat_score, combined_confidence, entry_quality,
    )
    return "WAIT", "exec-wait", reason


def compute_pnl(direction: str, entry: float, exit_: float) -> tuple:
    """
    Compute directional P&L% and result label from a closed trade.
    Returns (pnl_pct: float, result: str).
    """
    try:
        entry  = float(entry)
        exit_  = float(exit_)
    except (TypeError, ValueError):
        return 0.0, "Break Even"

    if entry == 0:
        return 0.0, "Break Even"

    if direction == "Long":
        pnl_pct = (exit_ - entry) / entry * 100
    else:  # Short
        pnl_pct = (entry - exit_) / entry * 100

    pnl_pct = round(pnl_pct, 2)
    if pnl_pct > 0:
        result = "Win"
    elif pnl_pct < 0:
        result = "Loss"
    else:
        result = "Break Even"
    return pnl_pct, result


def compute_journal_summary(entries: list) -> dict:
    """
    Derive win-rate, P&L stats, and per-setup breakdown from journal entries.
    Returns a dict consumed directly by the journal template.
    """
    if not entries:
        return {"total": 0, "wins": 0, "losses": 0, "be": 0,
                "win_rate": None, "avg_win": None, "avg_loss": None,
                "total_pnl": 0.0, "setups": [], "momentum_bands": []}

    wins   = [e for e in entries if e.get("result") == "Win"]
    losses = [e for e in entries if e.get("result") == "Loss"]
    bes    = [e for e in entries if e.get("result") == "Break Even"]

    # Win rate is wins over decided trades — break-evens are neither wins
    # nor losses, so they don't dilute the rate or inflate the loss count.
    decided   = wins + losses
    win_rate  = round(len(wins) / len(decided) * 100, 1) if decided else None
    avg_win   = round(sum(e["pnl_pct"] for e in wins)   / len(wins),   2) if wins   else None
    avg_loss  = round(sum(e["pnl_pct"] for e in losses) / len(losses), 2) if losses else None
    total_pnl = round(sum(e.get("pnl_pct") or 0 for e in entries), 2)

    # Per-setup breakdown — rank by win rate (min 2 trades to appear in ranked list)
    setup_map = defaultdict(list)
    for e in entries:
        st = e.get("setup_type") or "Untagged"
        setup_map[st].append(e)

    setups = []
    for st, trades in setup_map.items():
        st_wins   = [t for t in trades if t.get("result") == "Win"]
        st_losses = [t for t in trades if t.get("result") == "Loss"]
        st_decided = st_wins + st_losses
        st_wr   = round(len(st_wins) / len(st_decided) * 100, 1) if st_decided else 0.0
        st_pnl  = round(sum(t.get("pnl_pct") or 0 for t in trades) / len(trades), 2)
        setups.append({
            "setup_type": st,
            "count":      len(trades),
            "win_rate":   st_wr,
            "avg_pnl":    st_pnl,
            "wins":       len(st_wins),
            "losses":     len(st_losses),
        })
    setups.sort(key=lambda s: (s["win_rate"], s["avg_pnl"]), reverse=True)

    # Momentum score bands: group 1-3 / 4-6 / 7-8 / 9-10
    bands = [("1-3", 1, 3), ("4-6", 4, 6), ("7-8", 7, 8), ("9-10", 9, 10)]
    momentum_bands = []
    for label, lo, hi in bands:
        band = [e for e in entries
                if e.get("momentum_score") and lo <= e["momentum_score"] <= hi]
        if not band:
            continue
        bw = [t for t in band if t.get("result") == "Win"]
        momentum_bands.append({
            "label":    label,
            "count":    len(band),
            "win_rate": round(len(bw) / len(band) * 100, 1),
            "avg_pnl":  round(sum(t.get("pnl_pct") or 0 for t in band) / len(band), 2),
        })

    return {
        "total":    len(entries),
        "wins":     len(wins),
        "losses":   len(losses),
        "be":       len(bes),
        "win_rate": win_rate,
        "avg_win":  avg_win,
        "avg_loss": avg_loss,
        "total_pnl": total_pnl,
        "setups":    setups,
        "momentum_bands": momentum_bands,
    }


def compute_rr(plan_bias, entry, stop, target):
    """
    Compute risk/reward ratio from plan fields.
    Returns (rr_ratio: float, rr_display: str, rr_class: str) or (None, '—', 'rr-neutral').
    Long:  reward = target - entry,  risk = entry - stop
    Short: reward = entry - target,  risk = stop  - entry
    """
    try:
        entry  = float(entry)
        stop   = float(stop)
        target = float(target)
    except (TypeError, ValueError):
        return None, "—", "rr-neutral"

    if plan_bias == "Long":
        reward = target - entry
        risk   = entry  - stop
    elif plan_bias == "Short":
        reward = entry  - target
        risk   = stop   - entry
    else:
        return None, "—", "rr-neutral"

    if risk <= 0 or reward < 0:
        return None, "Invalid", "rr-warn"

    ratio = reward / risk
    display = f"{ratio:.1f}:1"
    if ratio >= 2:
        css = "rr-good"
    elif ratio >= 1:
        css = "rr-okay"
    else:
        css = "rr-poor"
    return ratio, display, css


def compute_trade_coach(stock: dict, plan: dict, market_temp: dict, risk_settings: dict) -> dict:
    """
    Return a coaching verdict for the current stock + plan + market conditions.
    Output: {coach_status, message, level, css, reduce_size, signals}
    coach_status : "TRADE ALLOWED" | "WATCH" | "REDUCE SIZE" | "BLOCKED"
    level        : "go" | "watch" | "reduce" | "blocked"
    """
    mt        = market_temp or {}
    regime    = mt.get("regime", "NEUTRAL")
    longs_ok  = mt.get("longs_ok", True)
    shorts_ok = mt.get("shorts_ok", True)
    reduce_sz = mt.get("reduce_size", False)
    decision  = mt.get("decision_cmd", "")
    if decision in ("Loading…", "—", "", None):
        decision = ""

    tp       = stock.get("trade_permission") or {}
    perm     = tp.get("permission", "WATCH")
    perm_rsn = tp.get("reason", "")

    bias          = stock.get("trade_bias", "")
    swing_sc      = float(stock.get("swing_score") or 0)
    cat_sc        = float(stock.get("catalyst_score") or 0)
    rr            = float(stock.get("risk_reward") or 0)
    trend         = stock.get("daily_trend") or ""
    extended      = bool(stock.get("is_extended", False))
    entry_quality = stock.get("entry_quality") or ""
    momentum_sc   = float(stock.get("momentum_score") or 0)

    # Setup label: prefer mode-specific type, fallback to generic
    trading_mode = risk_settings.get("trading_mode", "SWING TRADE")
    is_day_trade = "DAY" in trading_mode.upper()
    setup_raw    = stock.get("setup_type") if is_day_trade else stock.get("swing_setup_type")
    setup_raw    = setup_raw or stock.get("setup_type") or stock.get("swing_setup_type") or ""
    setup_label  = setup_raw.strip() if setup_raw else "this setup"
    mode_label   = "Day trade" if is_day_trade else "Swing trade"

    has_entry  = bool(plan.get("entry_level"))
    has_stop   = bool(plan.get("stop_loss"))
    has_target = bool(plan.get("target_price"))

    signals = []
    missing = []

    # ── Hard blocks ──────────────────────────────────────────────────────────
    if regime == "NO_TRADE":
        return {
            "coach_status": "BLOCKED",
            "message": "Blocked. VIX is spiking and market conditions do not support any entries today. Sit out.",
            "level": "blocked", "css": "coach-blocked", "reduce_size": False,
            "signals": ["No-trade regime active (VIX spike)", "Wait for volatility to normalize"],
        }

    if perm == "BLOCKED":
        rsn = perm_rsn[:120] if perm_rsn else "Setup does not meet minimum entry criteria."
        return {
            "coach_status": "BLOCKED",
            "message": f"Blocked. {rsn}",
            "level": "blocked", "css": "coach-blocked", "reduce_size": False,
            "signals": [perm_rsn] if perm_rsn else ["Review setup quality and entry conditions"],
        }

    if bias == "Long" and longs_ok is False:
        return {
            "coach_status": "BLOCKED",
            "message": "Blocked. Market regime is risk-off — longs are not supported right now. Wait for a regime shift.",
            "level": "blocked", "css": "coach-blocked", "reduce_size": True,
            "signals": [f"Regime: {regime} — longs suppressed", "Consider waiting or flipping to short bias"],
        }

    if bias == "Short" and shorts_ok is False:
        return {
            "coach_status": "BLOCKED",
            "message": "Blocked. Market is trending up — shorting here is against the tape. Wait for a topping structure.",
            "level": "blocked", "css": "coach-blocked", "reduce_size": True,
            "signals": [f"Regime: {regime} — shorts suppressed", "Wait for clear topping structure or trend shift"],
        }

    # Fail-closed: when the market read is unknown (fetch failed / still
    # loading), never bless a trade. Cap the verdict at WATCH.
    if regime in ("UNKNOWN", "LOADING") or longs_ok is None or shorts_ok is None:
        return {
            "coach_status": "WATCH",
            "message": "Watch. Market data is unavailable right now, so no trade gets a green light until the read is back.",
            "level": "watch", "css": "coach-watch", "reduce_size": True,
            "signals": ["Market data unavailable — verdict capped at WATCH"],
        }

    # ── Missing plan elements ────────────────────────────────────────────────
    if has_entry and not has_stop:
        missing.append("no stop loss — cannot size position")
    if has_entry and has_stop and not has_target:
        missing.append("no target — R:R unknown")

    # ── Quality signals ──────────────────────────────────────────────────────
    if swing_sc >= 8:
        signals.append(f"A+ setup ({swing_sc:.0f}/10)")
    elif swing_sc >= 6:
        signals.append(f"Quality setup ({swing_sc:.0f}/10)")
    elif swing_sc > 0:
        signals.append(f"Weak setup ({swing_sc:.0f}/10)")

    if momentum_sc >= 7:
        signals.append(f"Strong momentum ({momentum_sc:.0f}/10)")
    elif momentum_sc >= 4:
        signals.append(f"Moderate momentum ({momentum_sc:.0f}/10)")
    elif momentum_sc > 0:
        signals.append(f"Weak momentum ({momentum_sc:.0f}/10)")

    if cat_sc >= 7:
        signals.append(f"Strong catalyst ({cat_sc:.0f}/10)")
    elif cat_sc >= 4:
        signals.append(f"Catalyst present ({cat_sc:.0f}/10)")
    elif cat_sc > 0:
        signals.append(f"Weak catalyst ({cat_sc:.0f}/10)")

    if rr >= 3:
        signals.append(f"Excellent R:R ({rr:.1f}:1)")
    elif rr >= 2:
        signals.append(f"Good R:R ({rr:.1f}:1)")
    elif rr >= 1:
        signals.append(f"Acceptable R:R ({rr:.1f}:1)")
    elif rr > 0:
        signals.append(f"Poor R:R ({rr:.1f}:1 — consider passing)")

    if trend:
        signals.append(f"Trend: {trend}")

    is_extended_entry = extended or entry_quality == "Extended"
    if is_extended_entry:
        signals.append("Price extended from ideal entry zone")

    _regime_labels = {
        "RISK_ON":  "Market: Risk-on (favorable)",
        "NEUTRAL":  "Market: Neutral",
        "CAUTION":  "Market: Caution/chop zone",
        "RISK_OFF": "Market: Risk-off",
    }
    if regime in _regime_labels:
        signals.append(_regime_labels[regime])

    # ── Determine if market requires size reduction ──────────────────────────
    reduce_flag = reduce_sz or regime in ("CAUTION", "RISK_OFF")

    # ── Build verdict ────────────────────────────────────────────────────────
    if perm == "TRADE ALLOWED":

        # Weak R:R hard gate
        if rr > 0 and rr < 1.5:
            if missing:
                signals.append("Note: " + "; ".join(missing))
            return {
                "coach_status": "BLOCKED",
                "message": f"Blocked. Risk/reward is too weak ({rr:.1f}:1) — need at least 1.5:1 to justify entry.",
                "level": "blocked", "css": "coach-blocked", "reduce_size": False,
                "signals": signals[:6],
            }

        # Extended entry: downgrade to WATCH regardless of permission
        if is_extended_entry:
            msg = (f"Watch only. {mode_label} entry is extended from the ideal zone. "
                   f"Do not chase — wait for a pullback into the entry zone.")
            if missing:
                msg += " Note: " + "; ".join(missing) + "."
            return {
                "coach_status": "WATCH",
                "message": msg,
                "level": "watch", "css": "coach-watch", "reduce_size": False,
                "signals": signals[:6],
            }

        # A+ setup fully confirmed
        if swing_sc >= 8 and cat_sc >= 5 and rr >= 2:
            if regime == "RISK_ON" and "Bullish" in trend and bias == "Long":
                msg = (f"Trade allowed. A+ {setup_label} — trend, structure, and market all aligned for longs. "
                       f"Execute with standard size.")
            elif "Bearish" in trend and bias == "Short":
                msg = (f"Trade allowed. A+ {setup_label} aligned for the short side. "
                       f"Confirm structure break before entry.")
            else:
                msg = (f"Trade allowed. A+ {setup_label} — quality setup with solid R:R. "
                       f"Confirm entry trigger before executing.")
            level, css, status = "go", "coach-go", "TRADE ALLOWED"

        # Solid setup with good R:R
        elif swing_sc >= 6 and rr >= 1.5:
            msg = (f"Trade allowed. Quality {setup_label} with acceptable R:R. "
                   f"Standard size, disciplined execution.")
            level, css, status = "go", "coach-go", "TRADE ALLOWED"

        # Below-average quality → REDUCE SIZE
        else:
            msg = (f"Trade allowed but {setup_label} quality is below ideal. "
                   f"Use reduced size and tight stop discipline.")
            level, css, status = "reduce", "coach-reduce", "REDUCE SIZE"
            reduce_flag = True

        # Override to REDUCE SIZE when market conditions are weak
        if reduce_flag and level == "go":
            size_note = f" ({decision})" if decision else ""
            msg += f" Reduce position size — market conditions are not fully supportive{size_note}."
            level, css, status = "reduce", "coach-reduce", "REDUCE SIZE"

    elif perm == "WATCH":
        if "Bullish pullback" in perm_rsn:
            msg = (
                "Watch — Bullish pullback in progress. Price is above both 20 EMA and 50 EMA "
                "with a healthy Fibonacci retracement. Trend structure (HH/HL) not yet confirmed "
                "— wait for a higher low to print before entering. Strong continuation candidate "
                "if demand holds here."
            )
        elif is_extended_entry:
            msg = ("Watch only. Price is extended from ideal entry — do not chase. "
                   "Wait for a pullback into the zone.")
        elif swing_sc >= 7:
            msg = (f"Watch only. {setup_label} looks promising but entry is not yet confirmed. "
                   f"Be patient and let the setup come to you.")
        elif swing_sc >= 5:
            msg = ("Watch only. Setup is forming but not confirmed. "
                   "Wait for a clearer signal before committing capital.")
        elif not has_entry:
            msg = ("Watch only. No entry level defined — build a trade plan before considering this.")
        else:
            msg = ("Watch only. Setup quality is too low to justify entry right now. "
                   "Check back when conditions improve.")
        level, css, status = "watch", "coach-watch", "WATCH"

        # Weak market makes WATCH more of a REDUCE SIZE warning
        if regime in ("RISK_OFF", "CAUTION"):
            msg += " Market conditions add extra reason to stay on the sidelines or go very small."
            level, css, status = "reduce", "coach-reduce", "REDUCE SIZE"

    else:
        msg = ("No clear action. Review setup quality and current market conditions before committing capital.")
        level, css, status = "watch", "coach-watch", "WATCH"

    if missing:
        msg += " Note: " + "; ".join(missing) + "."

    return {
        "coach_status": status,
        "message": msg,
        "level": level,
        "css": css,
        "reduce_size": reduce_flag,
        "signals": signals[:6],
    }


# ---------------------------------------------------------------------------
# Discipline & Risk Engine — pure functions (no DB, no Flask)
# ---------------------------------------------------------------------------

def get_risk_settings(user_id: int = 1) -> dict:
    """Load all risk settings from user_settings with safe defaults."""
    def _f(key, default):
        v = get_user_setting(user_id, key)
        if v is not None:
            return v
        # Fallback to global settings for backward compat during migration
        gv = get_setting(key)
        return gv if gv is not None else default

    def _sf(key, default):
        try:
            return float(_f(key, default))
        except (ValueError, TypeError):
            return float(default)

    def _si(key, default):
        try:
            return int(float(_f(key, default)))
        except (ValueError, TypeError):
            return int(default)

    return {
        "trading_mode":        _f("trading_mode",        "SWING TRADE"),
        "account_size":        _sf("account_size",        "10000"),
        "risk_pct":            _sf("risk_pct",            "1.0"),
        "max_trades_per_day":  _si("max_trades_per_day",  "3"),
        "max_daily_loss_pct":  _sf("max_daily_loss_pct",  "3.0"),
        "stop_after_2_losses": _f("stop_after_2_losses", "1") == "1",
    }


def compute_trade_permission(stock: dict, trade_mode: str) -> dict:
    """
    Returns {permission, css, reason}.
    permission: "TRADE ALLOWED" | "WATCH" | "BLOCKED"

    DAY TRADE:
      A+ = confirmed setup type (ORB / VWAP Reclaim / Momentum Breakout) with
           volume + momentum thresholds met. Catalyst boosts confidence but is not
           a hard gate — without it, volume and momentum thresholds are raised.
           Extension is independently checked beyond just the entry_quality label.

    SWING TRADE:
      A+ = trend aligned (4H + Daily) + valid structure (HH/HL) +
           price at tight key level (fib 61.8%/50%, pullback to 20/50 EMA) +
           R:R >= 1.5 + catalyst >= 3.
           Extension is independently detected from EMA distance.
    """
    bias  = stock.get("trade_bias") or ""
    entry = stock.get("entry_quality") or ""

    # Hard block — no directional edge
    if bias == "Avoid":
        return {"permission": "BLOCKED", "css": "perm-blocked",
                "reason": "Avoid bias — no directional edge, skip this stock"}

    # Label-based extension — hard block for day trades only.
    # Swing trades use the independent EMA-distance check below so they aren't
    # double-penalised when the label fires on a healthy pullback leg.
    if entry == "Extended" and trade_mode != "SWING TRADE":
        return {"permission": "BLOCKED", "css": "perm-blocked",
                "reason": "Entry extended — do not chase, wait for pullback to zone"}

    # ------------------------------------------------------------------ #
    # DAY TRADE                                                            #
    # ------------------------------------------------------------------ #
    if trade_mode == "DAY TRADE":
        setup_type   = (stock.get("setup_type") or "").upper()
        orb_ready    = stock.get("orb_ready") or "NO"
        orb_high     = stock.get("orb_high") or 0
        above_vwap   = bool(stock.get("price_above_vwap"))
        trend_struct = bool(stock.get("trend_structure"))   # HH + HL confirmed
        mom          = stock.get("momentum_score") or 0
        cat          = stock.get("catalyst_score") or 0
        rvol         = stock.get("rel_volume") or 0
        setup        = stock.get("setup_score") or 0
        current      = stock.get("current_price") or 0

        # Independent extension check — price >3% above ORB high = chasing
        if orb_high and current and current > orb_high * 1.03:
            pct_above = (current - orb_high) / orb_high * 100
            return {"permission": "BLOCKED", "css": "perm-blocked",
                    "reason": f"Entry extended {pct_above:.1f}% above ORB high — wait for pullback or base"}

        # ── ORB — Opening Range Breakout ──────────────────────────────
        # Catalyst >= 3: standard thresholds. No catalyst: raise volume + momentum bar.
        if orb_ready == "YES":
            if cat >= 3 and rvol >= 1.5 and mom >= 6:
                return {"permission": "TRADE ALLOWED", "css": "perm-allowed",
                        "reason": f"ORB confirmed — volume {rvol:.1f}x, momentum {mom}/10, catalyst {cat}/10"}
            if cat < 3 and rvol >= 2.0 and mom >= 7:
                return {"permission": "TRADE ALLOWED", "css": "perm-allowed",
                        "reason": f"ORB confirmed — volume {rvol:.1f}x, momentum {mom}/10 (no catalyst, higher vol/mom required)"}
            # Build exact WATCH reason
            needs = []
            if cat < 3:
                needs.append(f"catalyst {cat}/10 (need ≥3) OR volume ≥2.0x + momentum ≥7")
            else:
                if rvol < 1.5: needs.append(f"volume {rvol:.1f}x (need ≥1.5x)")
                if mom < 6:    needs.append(f"momentum {mom}/10 (need ≥6)")
            return {"permission": "WATCH", "css": "perm-watch",
                    "reason": "ORB forming — " + ", ".join(needs)}

        # ── VWAP Reclaim ──────────────────────────────────────────────
        if "VWAP" in setup_type or above_vwap:
            if not above_vwap:
                return {"permission": "WATCH", "css": "perm-watch",
                        "reason": f"VWAP setup detected but price not yet above VWAP — volume {rvol:.1f}x, momentum {mom}/10"}
            if cat >= 3 and rvol >= 1.3 and mom >= 5:
                return {"permission": "TRADE ALLOWED", "css": "perm-allowed",
                        "reason": f"VWAP reclaim confirmed — volume {rvol:.1f}x, momentum {mom}/10, catalyst {cat}/10"}
            if cat < 3 and rvol >= 1.8 and mom >= 6:
                return {"permission": "TRADE ALLOWED", "css": "perm-allowed",
                        "reason": f"VWAP reclaim confirmed — volume {rvol:.1f}x, momentum {mom}/10 (no catalyst, higher vol/mom required)"}
            needs = []
            if cat < 3:
                needs.append(f"catalyst {cat}/10 (need ≥3) OR volume ≥1.8x + momentum ≥6")
            else:
                if rvol < 1.3: needs.append(f"volume {rvol:.1f}x (need ≥1.3x)")
                if mom < 5:    needs.append(f"momentum {mom}/10 (need ≥5)")
            return {"permission": "WATCH", "css": "perm-watch",
                    "reason": "VWAP reclaim detected — " + ", ".join(needs)}

        # ── Momentum Breakout ─────────────────────────────────────────
        if "MOMENTUM" in setup_type or "BREAKOUT" in setup_type:
            if not trend_struct:
                return {"permission": "WATCH", "css": "perm-watch",
                        "reason": f"Momentum setup detected but HH/HL structure not confirmed — volume {rvol:.1f}x, momentum {mom}/10"}
            if cat >= 3 and rvol >= 1.5 and mom >= 7:
                return {"permission": "TRADE ALLOWED", "css": "perm-allowed",
                        "reason": f"Momentum breakout — HH/HL structure, volume {rvol:.1f}x, momentum {mom}/10, catalyst {cat}/10"}
            if cat < 3 and rvol >= 2.0 and mom >= 8:
                return {"permission": "TRADE ALLOWED", "css": "perm-allowed",
                        "reason": f"Momentum breakout — HH/HL structure, volume {rvol:.1f}x, momentum {mom}/10 (no catalyst, higher bar)"}
            needs = []
            if cat < 3:
                needs.append(f"catalyst {cat}/10 (need ≥3) OR volume ≥2.0x + momentum ≥8")
            else:
                if rvol < 1.5: needs.append(f"volume {rvol:.1f}x (need ≥1.5x)")
                if mom < 7:    needs.append(f"momentum {mom}/10 (need ≥7)")
            return {"permission": "WATCH", "css": "perm-watch",
                    "reason": "Momentum setup — " + ", ".join(needs)}

        # ── No confirmed setup type ───────────────────────────────────
        if setup >= 4 and (mom >= 4 or rvol >= 1.2):
            return {"permission": "WATCH", "css": "perm-watch",
                    "reason": f"Setup score {setup}/10, volume {rvol:.1f}x — no ORB/VWAP/Breakout pattern confirmed yet"}

        return {"permission": "BLOCKED", "css": "perm-blocked",
                "reason": f"No valid day trade setup — setup {setup}/10, volume {rvol:.1f}x, momentum {mom}/10"}

    # ------------------------------------------------------------------ #
    # SWING TRADE                                                          #
    # ------------------------------------------------------------------ #
    else:
        daily_trend = stock.get("daily_trend") or "Neutral"
        daily_hh_hl = bool(stock.get("daily_hh_hl"))
        h4_hh_hl    = bool(stock.get("h4_hh_hl"))
        pct_ema20   = stock.get("pct_from_ema20")   # positive = price above EMA
        pct_ema50   = stock.get("pct_from_ema50")
        fib_50      = stock.get("fib_50")
        fib_618     = stock.get("fib_618")
        current     = stock.get("current_price") or 0
        rr          = stock.get("risk_reward") or 0
        cat         = stock.get("catalyst_score") or 0
        swing       = stock.get("swing_score") or 0
        long_bias   = bias == "Long Bias"

        # Independent extension check — price too far from 20 EMA = chasing, not pullback
        # Long: >6% above 20 EMA means missed the move. Short: >6% below.
        if pct_ema20 is not None:
            if long_bias and pct_ema20 > 6.0:
                return {"permission": "BLOCKED", "css": "perm-blocked",
                        "reason": f"Entry extended — price {pct_ema20:+.1f}% above 20 EMA, wait for pullback to zone"}
            if not long_bias and pct_ema20 < -6.0:
                return {"permission": "BLOCKED", "css": "perm-blocked",
                        "reason": f"Entry extended — price {pct_ema20:+.1f}% below 20 EMA, wait for bounce to zone"}

        # Trend alignment — 4H and Daily must agree
        trend_bull    = long_bias      and daily_trend in ("Bullish", "Bullish Lean")
        trend_bear    = not long_bias  and daily_trend in ("Bearish", "Bearish Lean")
        trend_aligned = trend_bull or trend_bear

        if not trend_aligned:
            return {"permission": "BLOCKED", "css": "perm-blocked",
                    "reason": f"Trend not aligned — {bias or 'no bias'} vs {daily_trend} daily trend"}

        # Structure in the trade's direction — HH/HL for a long, LH/LL for a
        # short — on the daily or 4H, before any entry.
        from scoring import structure_for_bias
        structure_valid = structure_for_bias(stock, bias)
        if not structure_valid:
            # Classify as bullish pullback (WATCH) when price is above both EMAs
            # and within a healthy fib retracement — trend still intact, structure forming
            above_20ema = pct_ema20 is not None and pct_ema20 > 0
            above_50ema = pct_ema50 is not None and pct_ema50 > 0
            fib_705_val = stock.get("fib_705")
            in_fib_zone = bool(
                current and fib_618 and fib_705_val and
                fib_705_val <= current <= fib_618 * 1.02
            ) or bool(
                current and fib_50 and current >= fib_50 * 0.97
            )
            if long_bias and above_20ema and above_50ema and in_fib_zone:
                return {"permission": "WATCH", "css": "perm-watch",
                        "reason": ("Bullish pullback / continuation watch — price above 20 & 50 EMA "
                                   "within healthy fib zone; wait for HH/HL structure to confirm")}
            below_20ema = pct_ema20 is not None and pct_ema20 < 0
            below_50ema = pct_ema50 is not None and pct_ema50 < 0
            if not long_bias and below_20ema and below_50ema:
                return {"permission": "WATCH", "css": "perm-watch",
                        "reason": ("Bearish bounce / continuation watch — price below 20 & 50 EMA; "
                                   "wait for a lower high (LH/LL) to confirm before shorting")}
            need = "HH/HL" if long_bias else "LH/LL"
            return {"permission": "BLOCKED", "css": "perm-blocked",
                    "reason": f"No valid structure — need {need} confirmed on daily or 4H chart"}

        # At key level — tighter bands than before
        # Fib: within 1.5% | 20 EMA: within 2% pulling back | 50 EMA: within 3% pulling back
        # For longs, price should be AT or slightly below the EMA (pullback into zone).
        # Upper cap of +1.0% allows just-reclaimed EMA entries.
        FIB_TOL   = 1.5
        EMA20_TOL = 2.0
        EMA50_TOL = 3.0
        EMA_UPPER = 1.0   # price can be slightly above EMA on reclaim

        near_fib618 = bool(current and fib_618 and
                           abs(current - fib_618) / current * 100 <= FIB_TOL)
        near_fib50  = bool(current and fib_50 and
                           abs(current - fib_50) / current * 100 <= FIB_TOL)
        near_ema20  = (pct_ema20 is not None and
                       -EMA20_TOL <= pct_ema20 <= (EMA_UPPER if long_bias else EMA20_TOL))
        near_ema50  = (pct_ema50 is not None and
                       -EMA50_TOL <= pct_ema50 <= (EMA_UPPER if long_bias else EMA50_TOL))
        at_key_level = near_fib618 or near_fib50 or near_ema20 or near_ema50

        level_parts = []
        if near_fib618: level_parts.append("61.8% fib")
        if near_fib50:  level_parts.append("50% fib")
        if near_ema20 and pct_ema20 is not None:
            level_parts.append(f"20 EMA ({pct_ema20:+.1f}%)")
        if near_ema50 and pct_ema50 is not None:
            level_parts.append(f"50 EMA ({pct_ema50:+.1f}%)")

        # A+ — all gates pass
        if at_key_level and rr >= 1.5 and cat >= 3:
            level_str = " + ".join(level_parts) if level_parts else "key level"
            return {"permission": "TRADE ALLOWED", "css": "perm-allowed",
                    "reason": f"A+ swing — {level_str}, R:R {rr:.1f}:1, catalyst {cat}/10, score {swing}/10"}

        # WATCH — trend + structure aligned, one or more gates still open
        missing = []
        if not at_key_level:
            gap_parts = []
            if pct_ema20 is not None:
                gap_parts.append(f"20 EMA {pct_ema20:+.1f}% (pullback zone ±{EMA20_TOL}%)")
            if pct_ema50 is not None:
                gap_parts.append(f"50 EMA {pct_ema50:+.1f}% (pullback zone ±{EMA50_TOL}%)")
            if gap_parts:
                missing.append("not at level — " + ", ".join(gap_parts))
            else:
                missing.append("not at level — wait for pullback to 20/50 EMA or fib 50%/61.8%")
        if rr < 1.5:
            missing.append(f"R:R {rr:.1f}:1 (need ≥1.5:1)")
        if cat < 3:
            missing.append(f"catalyst {cat}/10 (need ≥3)")

        return {"permission": "WATCH", "css": "perm-watch",
                "reason": "Swing building — " + " · ".join(missing) if missing
                          else f"Swing score {swing}/10 — monitoring setup"}


def compute_options_risk(account_size: float, risk_pct: float,
                         premium: float | None, contracts: int | None) -> dict:
    """Calculate options risk metrics for the given account/risk parameters."""
    max_dollar_risk = round(account_size * (risk_pct / 100), 2)

    if premium and premium > 0:
        # Standard options lot = 100 shares per contract
        cost_per_contract = premium * 100
        suggested_contracts = max(1, int(max_dollar_risk / cost_per_contract))
        used_contracts  = contracts if (contracts and contracts > 0) else suggested_contracts
        total_cost      = round(used_contracts * cost_per_contract, 2)
    else:
        suggested_contracts = 0
        used_contracts      = contracts or 0
        total_cost          = 0

    return {
        "max_dollar_risk":    max_dollar_risk,
        "suggested_contracts": suggested_contracts,
        "total_cost":          total_cost,
    }


def compute_discipline_score(today_entries: list, risk_settings: dict,
                              locked: bool) -> dict:
    """
    Score today's trading discipline 0–100.
    Deductions: non-A+ setups (-15 each), excess trades (-10 each),
    broke stop (-10 each), trading locked (-25).
    """
    score      = 100
    deductions = []
    max_trades = risk_settings.get("max_trades_per_day", 3)

    if locked:
        score -= 25
        deductions.append("Daily limit hit — trading was locked (-25)")

    non_aplus = sum(1 for e in today_entries if not e.get("is_aplus_setup"))
    for _ in range(non_aplus):
        score -= 15
        deductions.append("Non-A+ setup taken (-15)")

    excess = max(0, len(today_entries) - max_trades)
    for _ in range(excess):
        score -= 10
        deductions.append("Over max trades per day (-10)")

    for e in today_entries:
        try:
            stop   = e.get("stop_price")
            exit_p = float(e.get("exit_price") or 0)
            if not stop:
                continue
            stop = float(stop)
            if e.get("direction") == "Long" and exit_p < stop - 0.01:
                score -= 10
                deductions.append(f"Stop broken on {e.get('ticker', '?')} (-10)")
            elif e.get("direction") == "Short" and exit_p > stop + 0.01:
                score -= 10
                deductions.append(f"Stop broken on {e.get('ticker', '?')} (-10)")
        except (TypeError, ValueError):
            pass

    score = max(0, min(100, score))

    if score >= 90:
        label, css = "Disciplined", "disc-high"
    elif score >= 70:
        label, css = "Average",     "disc-mid"
    else:
        label, css = "Undisciplined", "disc-low"

    return {"score": score, "label": label, "css": css, "deductions": deductions}


def check_auto_lock(today_entries: list, risk_settings: dict,
                    existing_session: dict) -> dict | None:
    """
    Check if today's journal entries trigger an auto-lock.
    Returns an updated session dict if locked, or None if no lock needed.
    """
    if existing_session.get("locked"):
        return None   # already locked — don't re-trigger

    max_trades   = risk_settings.get("max_trades_per_day", 3)
    stop_after_2 = risk_settings.get("stop_after_2_losses", True)

    if len(today_entries) >= max_trades:
        return {"locked": 1, "lock_reason": f"Max {max_trades} trades reached for today"}

    if stop_after_2:
        losses = sum(1 for e in today_entries if e.get("result") == "Loss")
        if losses >= 2:
            return {"locked": 1, "lock_reason": "2 losses reached — mandatory pause to protect capital"}

    return None


def compute_daily_banner(no_trade: dict, daily_session: dict) -> dict:
    """
    Return the top-of-dashboard banner based on trading conditions and session state.
    Priority: LOCKED > NO TRADE DAY > CAUTION > A+ ONLY
    """
    if daily_session.get("locked"):
        return {
            "type":  "locked",
            "text":  "TRADING LOCKED — PROTECT CAPITAL",
            "sub":   daily_session.get("lock_reason") or "Daily risk limit reached",
            "css":   "banner-locked",
        }

    severity = no_trade.get("severity", "none")
    reasons  = no_trade.get("reasons", [])
    sub_text = " · ".join(reasons) if reasons else ""

    if severity == "hard":
        return {
            "type": "no_trade",
            "text": "NO TRADE DAY — Protect Capital",
            "sub":  sub_text or "Market conditions are weak across the watchlist",
            "css":  "banner-no-trade",
        }

    if severity == "soft":
        return {
            "type": "caution",
            "text": "CAUTION — No A+ Setups Yet",
            "sub":  sub_text or "Wait for higher quality setups to develop",
            "css":  "banner-caution",
        }

    return {
        "type": "aplus",
        "text": "A+ ONLY MODE",
        "sub":  "Trade only the highest-quality setups — protect capital first",
        "css":  "banner-aplus",
    }


def compute_freshness(
    triggered_at: str | None,
    exec_state: str | None,
    session: str | None = None,
) -> tuple:
    """
    Determine the freshness / staleness label for a stock's exec state.
    Returns (label, css_class).  Both are None when exec_state != TRIGGERED.

    During regular market hours (session == 'regular'):
      triggered_at before 09:30 ET  → "Premarket Watch"   (reference, not live)
      elapsed < 15 min              → "Fresh Breakout"     (act now)
      elapsed 15–45 min             → "Active Move"        (still valid)
      elapsed > 45 min              → "Late Move"          (likely extended)

    Outside regular hours the trigger is stale regardless of elapsed time:
      pre_market                    → "Watch Next Session"
      after_hours / closed          → "Session Closed"
    """
    if exec_state != "TRIGGERED":
        return None, None

    # Determine session if not supplied
    if session is None:
        try:
            session = market_session_now()
        except Exception:
            session = "regular"

    # Outside regular hours — trigger is stale, show display-only label
    if session == "pre_market":
        return "Watch Next Session", "fresh-premarket"
    if session in ("after_hours", "closed"):
        return "Session Closed", "fresh-expired"

    # Regular hours — age-based freshness
    if not triggered_at:
        return "Premarket Watch", "fresh-premarket"

    try:
        ts = datetime.fromisoformat(triggered_at)
        # If the stored timestamp is timezone-aware, compare against a UTC-aware now
        # to avoid TypeError: can't subtract offset-naive and offset-aware datetimes.
        if ts.tzinfo is not None:
            from datetime import timezone as _tz
            now = datetime.now(tz=_tz.utc)
        else:
            now = datetime.now()

        # Triggered before this session's open → treat as premarket reference
        if ts.hour < 9 or (ts.hour == 9 and ts.minute < 30):
            return "Premarket Watch", "fresh-premarket"

        elapsed = (now - ts).total_seconds() / 60
        if elapsed < 15:
            return "Fresh Breakout", "fresh-breakout"
        if elapsed < 45:
            return "Active Move",    "fresh-active"
        return "Late Move", "fresh-late"
    except (ValueError, TypeError):
        return "Premarket Watch", "fresh-premarket"


def get_freshness_class(label: str | None) -> str:
    return {
        "Fresh Breakout":    "fresh-breakout",
        "Active Move":       "fresh-active",
        "Late Move":         "fresh-late",
        "Premarket Watch":   "fresh-premarket",
        "Watch Next Session":"fresh-premarket",
        "Session Closed":    "fresh-expired",
    }.get(label or "", "")


def get_orb_status_class(orb_status):
    """CSS class for the ORB price level status badge."""
    return {
        "ABOVE":     "orbs-above",
        "NEAR_HIGH": "orbs-near-high",
        "INSIDE":    "orbs-inside",
        "NEAR_LOW":  "orbs-near-low",
        "BELOW":     "orbs-below",
        "NO_ORB":    "orbs-none",
    }.get(orb_status, "orbs-none")


def get_orb_phase_label(orb_phase: str | None) -> tuple:
    """
    Return (label, css_class) for the ORB phase badge.
    Used in both stock detail and dashboard table.
    """
    return {
        "pre_market": ("Waiting for Open",  "orbp-pre"),
        "forming":    ("ORB Forming",        "orbp-forming"),
        "locked":     ("ORB Locked",         "orbp-locked"),
    }.get(orb_phase or "", ("", ""))


# ORB action directive — the trader-facing instruction for each ORB phase.
# These are the base entries used during regular market hours.
# Outside regular hours get_orb_action() overrides action/sub_label.
# Each entry: (action_word, sub_label, banner_class, action_class)
_ORB_ACTION_MAP = {
    "pre_market": (
        "WAIT",
        "Market opens at 9:30 AM ET — no ORB data yet",
        "orb-banner-pre",
        "orb-action-wait",
    ),
    "forming": (
        "OBSERVE",
        "ORB forming 9:30–10:00 AM ET — watch the range, do not enter yet",
        "orb-banner-forming",
        "orb-action-observe",
    ),
    "locked": (
        "EXECUTE",
        "ORB locked — use levels for breakout entries",
        "orb-banner-locked",
        "orb-action-execute",
    ),
}

# Session-level override labels shown when market is not in regular hours.
_SESSION_OVERRIDE = {
    "pre_market":  ("WAIT",        "Pre-market — levels for reference only",         "orb-action-wait"),
    "after_hours": ("WATCH LEVELS","After hours — ORB levels for reference only",    "orb-action-wait"),
    "closed":      ("CLOSED",      "Market closed — review levels for next session", "orb-action-wait"),
}


def get_orb_action(orb_phase: str | None, session: str | None = None) -> dict:
    """
    Return the action directive dict for a given ORB phase.

    When session is provided (and is not 'regular'), the action word and
    sub_label are replaced with a display-only override so EXECUTE is never
    shown outside regular market hours.  The banner_class (colour) still
    reflects the ORB phase so the UI stays informative.

    Keys: action, sub_label, banner_class, action_class.
    """
    row = _ORB_ACTION_MAP.get(orb_phase or "locked", _ORB_ACTION_MAP["locked"])
    action_word   = row[0]
    sub_label     = row[1]
    banner_class  = row[2]
    action_class  = row[3]

    if session and session != "regular":
        override = _SESSION_OVERRIDE.get(session)
        if override:
            action_word  = override[0]
            sub_label    = override[1]
            action_class = override[2]

    return {
        "action":       action_word,
        "sub_label":    sub_label,
        "banner_class": banner_class,
        "action_class": action_class,
    }


def get_orb_session_banner() -> dict:
    """
    Compute the current global ORB session state from live ET time.
    Used by the dashboard banner — independent of any single stock.
    Includes the market session so the frontend always knows whether
    signals are currently live or display-only.
    """
    phase   = orb_phase_now()
    session = market_session_now()
    label, phase_class = get_orb_phase_label(phase)
    action = get_orb_action(phase, session=session)
    return {
        "phase":        phase,
        "session":      session,
        "phase_label":  label,
        "phase_class":  phase_class,
        **action,
    }


def annotate(stock: dict, trade_mode: str | None = None) -> dict:
    """Add all display-only fields to a stock dict (non-destructive to DB fields)."""
    # ── Ticker state display ─────────────────────────────────────────────────
    _state = stock.get("ticker_state") or "ready"
    stock["ticker_state"] = _state
    stock["ticker_state_class"] = {
        "loading": "state-loading",
        "partial": "state-partial",
        "ready":   "state-ready",
        "error":   "state-error",
        "stale":   "state-stale",
    }.get(_state, "state-ready")
    stock["ticker_state_label"] = {
        "loading": "Loading",
        "partial": "Partial",
        "ready":   "",
        "error":   "Data Error",
        "stale":   "Stale",
    }.get(_state, "")

    # ── Data source — for debugging and display ──────────────────────────────
    # Tracks WHERE the price came from (live fetch vs snapshot vs unavailable).
    # "live"           — price confirmed from yfinance this session
    # "stale_snapshot" — using last-known-good DB price (live fetch failed)
    # "unavailable"    — no valid price at all
    _src = stock.get("data_source") or (
        "stale_snapshot" if _state == "stale" else
        "live"           if _state in ("ready", "partial") else
        "unavailable"
    )
    stock["data_source"] = _src
    stock["data_source_label"] = {
        "live":            "Live",
        "stale_snapshot":  "Stale snapshot",
        "unavailable":     "Unavailable",
    }.get(_src, "Unknown")

    # ── What the price on screen actually is ─────────────────────────────────
    # data_source above says which code path produced the number. It does not
    # say which feed answered, when the quote was taken, whether the market is
    # even open, or what the day change is measured against — and "Live" was
    # printed over a Friday close reloaded on a Sunday. quote_provenance reads
    # the timestamp and source the fetchers now keep, so every surface that
    # calls annotate() gets the same answer.
    try:
        import quote_provenance
        stock["quote"] = quote_provenance.describe(stock)
    except Exception as _qp_err:
        logger.warning("annotate  quote_provenance failed  err=%s", _qp_err)
        stock["quote"] = None

    # Score defaults are always applied — they're needed for JS filter/sort logic.
    _SCORE_DEFAULTS = {
        "catalyst_score":  0,
        "momentum_score":  0,
        "setup_score":     0,
    }
    for field, default in _SCORE_DEFAULTS.items():
        if stock.get(field) is None:
            stock[field] = default

    # Price fields: never force 0.0 — keep None so templates can show "—"/"N/A"
    # instead of misleading "$0.00". Only rel_volume gets a safe 0.0 default so
    # the "Nx" multiplier display renders without crashing.
    if stock.get("rel_volume") is None and _state not in ("error", "loading"):
        stock["rel_volume"] = 0.0

    stock["score_class"]           = get_score_class(stock.get("setup_score"))
    stock["cat_score_class"]       = get_score_class(stock.get("catalyst_score"))
    stock["mom_score_class"]       = get_score_class(stock.get("momentum_score"))
    stock["bias_class"]            = get_bias_class(stock.get("trade_bias"))
    stock["setup_type_class"]      = get_setup_type_class(stock.get("setup_type") or "No Setup")
    stock["cat_conf_class"]        = get_confidence_class(stock.get("catalyst_confidence") or "Low")
    stock["setup_conf_class"]      = get_confidence_class(stock.get("setup_confidence") or "Low")
    stock["mom_conf_class"]        = get_confidence_class(stock.get("momentum_confidence") or "Low")
    stock["orb_class"]             = get_orb_class(stock.get("orb_ready") or "NO")
    stock["ob_class"]              = get_ob_class(stock.get("order_block") or "Neutral")
    stock["entry_class"]           = get_entry_class(stock.get("entry_quality") or "Okay")
    # ── Session-aware display state ─────────────────────────────────────────
    # Get session once per annotate call so all derived fields are consistent.
    try:
        _session = market_session_now()
    except Exception:
        _session = "regular"

    # display_exec_state: what is shown in the UI.  Never stored in the DB.
    # The DB exec_state (TRIGGERED / READY / WAIT) is preserved for audit and
    # alert detection.  Outside regular hours we downgrade the display so stale
    # TRIGGERED states are never presented as immediately actionable.
    _raw_exec = stock.get("exec_state") or "WAIT"
    if _raw_exec == "TRIGGERED" and _session != "regular":
        _display_exec = "WAIT"          # downgrade display — not actionable now
    else:
        _display_exec = _raw_exec

    stock["display_exec_state"]    = _display_exec

    # ── Combined confidence (worst-of-two: catalyst + setup) ────────────────
    _confs = [
        stock.get("catalyst_confidence") or "Low",
        stock.get("setup_confidence")    or "Low",
    ]
    _combined_conf = "Low" if "Low" in _confs else ("Medium" if "Medium" in _confs else "High")
    stock["combined_confidence"]   = _combined_conf
    stock["combined_conf_class"]   = get_confidence_class(_combined_conf)

    # ── Final action — single source of truth for all UI decision labels ────
    _fa, _fa_class, _fa_reason = compute_final_action(
        setup_score         = stock.get("setup_score")    or 0,
        cat_score           = stock.get("catalyst_score") or 0,
        combined_confidence = _combined_conf,
        entry_quality       = stock.get("entry_quality"),
        display_exec_state  = _display_exec,
    )
    stock["final_action"]          = _fa
    stock["final_action_class"]    = _fa_class
    stock["final_action_reason"]   = _fa_reason
    stock["exec_class"]            = _fa_class          # drives every exec badge in the UI
    stock["orb_status_class"]      = get_orb_status_class(stock.get("orb_status") or "NO_ORB")
    orb_phase_label, orb_phase_class = get_orb_phase_label(stock.get("orb_phase"))
    stock["orb_phase_label"]       = orb_phase_label
    stock["orb_phase_class"]       = orb_phase_class
    orb_action                     = get_orb_action(stock.get("orb_phase"), session=_session)
    stock["orb_action"]            = orb_action["action"]
    stock["orb_action_class"]      = orb_action["action_class"]
    stock["orb_action_sub"]        = orb_action["sub_label"]
    freshness, freshness_class     = compute_freshness(
        stock.get("triggered_at"), _raw_exec, session=_session
    )
    stock["freshness"]             = freshness
    stock["freshness_class"]       = freshness_class or ""
    # ORB range visualization: position of current price on a 0-100% scale
    # Extended range = 40% padding on each side of the ORB range (1.8x total width)
    orb_h = stock.get("orb_high")
    orb_l = stock.get("orb_low")
    cur   = stock.get("current_price") or 0
    if orb_h and orb_l and cur and orb_h > orb_l:
        rng      = orb_h - orb_l
        vis_low  = orb_l - 0.4 * rng
        vis_rng  = rng * 1.8
        pct      = (cur - vis_low) / vis_rng * 100
        stock["orb_price_pct"] = round(max(2, min(98, pct)), 1)
    else:
        stock["orb_price_pct"] = 50.0
    # ── Gap calculation ─────────────────────────────────────────────────────
    # Primary: stored gap_pct from fetch_live_data().
    # Fallback: derive on the fly from current_price + prev_close.
    # This ensures gap is never missing when both price fields are available.
    gap = stock.get("gap_pct")
    if gap is None:
        _cp = stock.get("current_price")
        _pc = stock.get("prev_close")
        if _cp and _pc and _pc > 0:
            gap = round((_cp - _pc) / _pc * 100, 2)
            stock["gap_pct"] = gap

    if gap is not None:
        stock["gap_display"] = f"{'+' if gap >= 0 else ''}{gap:.2f}%"
        stock["gap_class"]   = "positive" if gap >= 0 else "negative"
    else:
        stock["gap_display"] = "—"
        stock["gap_class"]   = ""

    # ── Data availability flags (used by detail page to guard stale sections) ─
    # swing_data_available: True if EMA/fib data was fetched (swing pipeline ran)
    # swing_plan_valid:     True if a computed trade plan exists AND swing data is fresh
    # swing_plan_stale:     True if plan fields are in DB but swing data is missing
    _has_ema        = bool(stock.get("ema_20_daily"))
    _has_fibs       = bool(stock.get("fib_high") and stock.get("fib_low"))
    _has_plan_fields = bool(stock.get("entry_zone_low") or stock.get("stop_level"))
    stock["swing_data_available"] = _has_ema
    stock["fib_data_available"]   = _has_fibs
    stock["swing_plan_valid"]     = _has_plan_fields and _has_ema
    stock["swing_plan_stale"]     = _has_plan_fields and not _has_ema

    # Decode catalyst_category JSON → list of {key, label} dicts for templates
    raw_cats = stock.get("catalyst_category") or "[]"
    try:
        cat_keys = _json.loads(raw_cats) if isinstance(raw_cats, str) else list(raw_cats)
    except Exception:
        cat_keys = []
    stock["catalyst_tags"] = [
        {"key": k, "label": _CAT_DEFS[k]["label"]}
        for k in cat_keys if k in _CAT_DEFS
    ]
    # Human-readable headline freshness ("2m ago", "1h ago", …)
    def _headline_age_min(hfa):
        if not hfa:
            return None
        try:
            dt = datetime.fromisoformat(hfa)
            now = datetime.now(dt.tzinfo) if dt.tzinfo else datetime.now()
            return int((now - dt).total_seconds() / 60)
        except Exception:
            return None
    stock["headline_freshness"] = _fl(_headline_age_min(stock.get("headlines_fetched_at")))

    # ── Swing trading display fields ─────────────────────────────────────────
    _swing_score = stock.get("swing_score")
    if _swing_score is None:
        stock["swing_score"] = 0
    stock["swing_score_class"]      = get_score_class(stock.get("swing_score"))
    stock["swing_status_class"]     = get_swing_status_class(stock.get("swing_status") or "")
    stock["swing_setup_type_class"] = get_setup_type_class(stock.get("swing_setup_type") or "No Setup")
    stock["swing_grade"]            = compute_swing_grade(stock.get("swing_score") or 1)
    stock["continuation_score"]     = compute_continuation_score(stock)

    # ── Institutional zone display fields ─────────────────────────────────────
    _zones_str = stock.get("zones_json")
    try:
        stock["parsed_zones"] = _json.loads(_zones_str) if _zones_str else []
    except Exception:
        stock["parsed_zones"] = []

    _sm_str = stock.get("smart_money_json")
    try:
        stock["smart_money"] = _json.loads(_sm_str) if _sm_str else {}
    except Exception:
        stock["smart_money"] = {}

    _reason_str = stock.get("zone_ai_reason")
    try:
        stock["zone_ai_reasons"] = _json.loads(_reason_str) if _reason_str else []
    except Exception:
        stock["zone_ai_reasons"] = []

    # Separate demand/supply zones for template convenience
    _pz = stock.get("parsed_zones") or []
    stock["demand_zones"] = sorted(
        [z for z in _pz if z.get("zone_type") == "demand"],
        key=lambda z: z.get("final_score", 0), reverse=True
    )
    stock["supply_zones"] = sorted(
        [z for z in _pz if z.get("zone_type") == "supply"],
        key=lambda z: z.get("final_score", 0), reverse=True
    )

    # Zone grade CSS mapping
    _grade_css = {"A+": "zone-grade-aplus", "A": "zone-grade-a",
                  "B+": "zone-grade-bplus", "B": "zone-grade-b"}
    stock["demand_zone_grade_css"] = _grade_css.get(stock.get("demand_zone_grade") or "", "")
    stock["supply_zone_grade_css"] = _grade_css.get(stock.get("supply_zone_grade") or "", "")

    # ── Plan mode display helpers ─────────────────────────────────────────────
    _plan_mode = stock.get("plan_mode") or "none"
    stock["plan_mode_label"] = {
        "confirmed":        "CONFIRMED",
        "pre_confirmation": "PRE-CONFIRMATION SETUP",
        "continuation":     "TREND CONTINUATION",
        "watching":         "WATCHING",
    }.get(_plan_mode, "")
    stock["plan_mode_class"] = {
        "confirmed":        "plan-confirmed",
        "pre_confirmation": "plan-pre-confirm",
        "continuation":     "plan-continuation",
        "watching":         "plan-watching",
    }.get(_plan_mode, "")

    # ── Swing confidence display (1-3=Low, 4-6=Medium, 7-10=High) ────────────
    _sc = stock.get("swing_score") or 0
    stock["swing_confidence_label"] = (
        "High"   if _sc >= 7 else
        "Medium" if _sc >= 4 else
        "Low"
    )

    # ── Entry zone distance (how far current price is from the entry zone) ────
    _cur   = stock.get("current_price") or 0
    _ez_lo = stock.get("entry_zone_low")
    if _cur and _ez_lo:
        _d = (_cur - _ez_lo) / _ez_lo * 100
        if abs(_d) < 0.5:
            stock["entry_distance_pct"]     = 0.0
            stock["entry_distance_display"] = "AT ZONE"
            stock["entry_distance_class"]   = "dist-at-zone"
        elif 0 < _d <= 3.0:
            stock["entry_distance_pct"]     = round(_d, 1)
            stock["entry_distance_display"] = f"+{_d:.1f}%"
            stock["entry_distance_class"]   = "dist-near"
        elif _d > 3.0:
            stock["entry_distance_pct"]     = round(_d, 1)
            stock["entry_distance_display"] = f"+{_d:.1f}% above"
            stock["entry_distance_class"]   = "dist-extended"
        else:
            stock["entry_distance_pct"]     = round(_d, 1)
            stock["entry_distance_display"] = f"{abs(_d):.1f}% to zone"
            stock["entry_distance_class"]   = "dist-below"
    else:
        stock["entry_distance_pct"]     = None
        stock["entry_distance_display"] = "—"
        stock["entry_distance_class"]   = ""

    # Distance to T1 / first resistance target
    _t1 = stock.get("target_1")
    if _cur and _t1 and _t1 > _cur:
        stock["resistance_distance_display"] = f"+{(_t1 - _cur) / _cur * 100:.1f}% to T1"
    elif _cur and _t1 and _t1 < _cur:
        stock["resistance_distance_display"] = f"T1 below price"
    else:
        stock["resistance_distance_display"] = "—"

    # Extension flag (for dashboard filter: price >8% from 20 EMA in trend direction)
    _pct20 = stock.get("pct_from_ema20")
    _bias  = stock.get("trade_bias") or "Neutral"
    if _pct20 is not None:
        _ext_dir = (_bias == "Long Bias" and _pct20 > 0) or (_bias == "Short Bias" and _pct20 < 0)
        stock["is_extended"] = bool(_ext_dir and abs(_pct20) > 8.0)
    else:
        stock["is_extended"] = False

    # Pullback quality label (clean vs moderate vs weak)
    _stype  = stock.get("swing_setup_type") or ""
    _in_dem = stock.get("in_demand_zone", False)
    _hh_hl  = stock.get("daily_hh_hl", False)
    _h4_hh  = stock.get("h4_hh_hl", False)
    _clean_types = {"Order Block Test", "Near 61.8% Retracement", "Breakout Retest"}
    _mod_types   = {"Near 50% Retracement", "Pullback to 20 EMA", "Pullback to 50 EMA"}
    if _stype in _clean_types and (_hh_hl or _h4_hh or _in_dem):
        stock["pullback_quality"]       = "Clean"
        stock["pullback_quality_class"] = "pq-clean"
    elif _stype in _clean_types or (_stype in _mod_types and (_hh_hl or _h4_hh)):
        stock["pullback_quality"]       = "Good"
        stock["pullback_quality_class"] = "pq-good"
    elif _stype in _mod_types:
        stock["pullback_quality"]       = "Moderate"
        stock["pullback_quality_class"] = "pq-moderate"
    elif _stype in ("Extended — Wait", "At Resistance — Avoid", "Weak Structure — Avoid"):
        stock["pullback_quality"]       = "Weak"
        stock["pullback_quality_class"] = "pq-weak"
    else:
        stock["pullback_quality"]       = "Watch"
        stock["pullback_quality_class"] = "pq-watch"

    # Format entry zone as "low – high" display string
    ez_low  = stock.get("entry_zone_low")
    ez_high = stock.get("entry_zone_high")
    if ez_low and ez_high:
        stock["entry_zone_display"] = f"${ez_low:.2f} – ${ez_high:.2f}"
    elif ez_low:
        stock["entry_zone_display"] = f"~${ez_low:.2f}"
    else:
        stock["entry_zone_display"] = "—"

    # Format risk/reward
    rr = stock.get("risk_reward")
    if rr:
        stock["risk_reward_display"] = f"{rr:.1f}:1"
        stock["risk_reward_class"]   = "rr-good" if rr >= 2.0 else ("rr-okay" if rr >= 1.0 else "rr-poor")
    else:
        stock["risk_reward_display"] = "—"
        stock["risk_reward_class"]   = "rr-neutral"

    # R:R quality label — shown as a warning when R:R is poor
    if rr is not None:
        if rr < 1.0:
            stock["rr_quality_label"] = "Poor R:R — avoid"
            stock["rr_quality_class"] = "rr-poor-label"
        elif rr < 1.5:
            stock["rr_quality_label"] = "Weak R:R"
            stock["rr_quality_class"] = "rr-weak-label"
        else:
            stock["rr_quality_label"] = ""
            stock["rr_quality_class"] = ""
    else:
        stock["rr_quality_label"] = ""
        stock["rr_quality_class"] = ""

    # If swing_score is populated, override final_action from swing_status
    if stock.get("swing_score"):
        _sfa, _sfa_class, _sfa_reason = compute_swing_final_action(stock.get("swing_status") or "")
        stock["final_action"]       = _sfa
        stock["final_action_class"] = _sfa_class
        stock["final_action_reason"]= _sfa_reason
        stock["exec_class"]         = _sfa_class

    # ── Trade permission (requires trading mode from settings) ───────────────
    try:
        _trade_mode = trade_mode or get_setting("trading_mode") or "SWING TRADE"
        stock["trade_permission"] = compute_trade_permission(stock, _trade_mode)
    except Exception as _tp_exc:
        logger.warning("annotate  ticker=%s  trade_permission failed: %s", stock.get("ticker", "?"), _tp_exc)
        stock["trade_permission"] = {"permission": "WATCH", "css": "perm-watch", "reason": ""}

    # ── Canonical classification (single source of truth) ───────────────────
    # Previously this block independently re-derived an "A+ READY" / "B+
    # WATCH" / etc. badge from raw score fields with its own thresholds,
    # separate from classifier.classify_stock() (which drives watchlist
    # auto-membership) and separate again from build_ai_trade_plan()'s own
    # grade thresholds. That's exactly how the same ticker could show up
    # simultaneously as A+ READY in one widget and AVOID in another: every
    # widget was computing its own answer. Now every field below comes from
    # one classify(stock) call, and every other piece of UI (Scanner
    # Buckets, the Avoid/Blocked watchlist table, the top-5 "Best Swing
    # Candidates" cards, and the alerts feed) reads these same fields
    # instead of recomputing them.
    _classification = classify(stock)
    stock["classification"]          = _classification
    stock["bucket"]                  = _classification["bucket"]
    stock["simplified_action"]       = _classification["status_label"]
    stock["simplified_action_class"] = _classification["badge_css"]
    stock["avoid_blocked"]           = _classification["avoid_blocked"]
    stock["swing_grade"]             = _classification["grade"]
    stock["classify_reason"]         = _classification["reason"]

    # ── Relative Strength & Sector (market_engine) ────────────────────────────
    if _MKT_AVAILABLE:
        try:
            _mkt_ctx   = _get_mkt_ctx()
            _qqq_1d    = _mkt_ctx.get("qqq_1d_pct")
            _stock_gap = stock.get("gap_pct")
            _rs_db     = stock.get("rs_score")   # stored 20-day RS if available

            # Fast intraday RS from today's gap vs QQQ gap
            _rs_intra = _mkt.rs_score_intraday(_stock_gap, _qqq_1d)
            # Prefer stored 20-day RS; use intraday if not computed yet
            _rs_final = _rs_db if _rs_db else _rs_intra

            stock["rs_score_display"] = _rs_final
            stock["rs_label"]         = _mkt.rs_label(_rs_final)
            stock["rs_class"]         = _mkt.rs_css_class(_rs_final)
            stock["rs_vs_qqq_display"] = (
                f"{'+' if (_stock_gap or 0) - (_qqq_1d or 0) >= 0 else ''}"
                f"{((_stock_gap or 0) - (_qqq_1d or 0)):.1f}% vs QQQ"
            )

            # Sector for this ticker
            _etf = stock.get("sector_etf") or ""
            if not _etf and _MKT_AVAILABLE:
                _etf, _ = _mkt.get_sector_for_ticker(stock.get("ticker") or "")
                if _etf:
                    stock["sector_etf"] = _etf
            _leading = _mkt_ctx.get("leading_sectors") or []
            stock["sector_name"]    = _mkt.SECTOR_ETFS.get(_etf, "")
            stock["sector_leading"] = _etf in _leading if _etf else False
            stock["sector_class"]   = "sector-chip-leading" if stock["sector_leading"] else "sector-chip"

            # Market context for templates
            stock["mkt_regime"]       = _mkt_ctx.get("regime", "NEUTRAL")
            stock["mkt_regime_label"] = _mkt_ctx.get("regime_label", "Neutral")
        except Exception as _rs_exc:
            logger.debug("annotate RS/sector failed: %s", _rs_exc)
            stock.setdefault("rs_score_display", 50)
            stock.setdefault("rs_label",  "Neutral RS")
            stock.setdefault("rs_class",  "rs-avg")
            stock.setdefault("sector_name",    "")
            stock.setdefault("sector_leading", False)
            stock.setdefault("sector_class",   "sector-chip")
    else:
        stock.setdefault("rs_score_display", 50)
        stock.setdefault("rs_label",  "Neutral RS")
        stock.setdefault("rs_class",  "rs-avg")
        stock.setdefault("sector_name",    "")
        stock.setdefault("sector_leading", False)
        stock.setdefault("sector_class",   "sector-chip")

    # ── Trade Avoidance AI — warning flags ────────────────────────────────────
    _avoid_flags = []
    _pct_ema20 = stock.get("pct_from_ema20") or 0
    _rvol      = stock.get("rel_volume") or 0
    _rr_val    = stock.get("risk_reward")
    _in_sup    = stock.get("in_supply_zone") or False
    _fvg_b     = stock.get("fvg_bearish") or False
    _lh_ll     = stock.get("daily_lh_ll") or False
    _sup_grade = stock.get("supply_zone_grade") or ""
    _sw_stat   = stock.get("swing_status") or ""
    _price     = stock.get("current_price") or 0
    _pm_high   = stock.get("premarket_high") or 0
    _prev_day_high = stock.get("prev_day_high") or 0

    if _in_sup or _sup_grade in ("A+", "A"):
        _avoid_flags.append({"icon": "⚠", "text": "At institutional supply zone — watch for rejection", "level": "high"})
    if _fvg_b:
        _avoid_flags.append({"icon": "⬛", "text": "Bearish FVG overhead — institutional resistance", "level": "medium"})
    if abs(_pct_ema20) > 8 and _pct_ema20 > 0:
        _avoid_flags.append({"icon": "📈", "text": f"Extended {_pct_ema20:.1f}% above 20 EMA — high chase risk", "level": "high"})
    if _rvol < 0.8 and _price > 0:
        _avoid_flags.append({"icon": "📉", "text": "Low relative volume — weak institutional conviction", "level": "medium"})
    if _rr_val is not None and _rr_val < 1.5:
        _avoid_flags.append({"icon": "⚖", "text": f"Risk/reward {_rr_val:.1f}:1 — below 1.5:1 minimum", "level": "high"})
    if _lh_ll:
        _avoid_flags.append({"icon": "📉", "text": "Downtrend structure (LH/LL) — against institutional flow", "level": "medium"})
    if _pm_high and _price and _prev_day_high and _price > _prev_day_high * 1.05:
        _avoid_flags.append({"icon": "🔴", "text": "Significant gap up — late entry risk if chasing open", "level": "medium"})
    if _sw_stat in ("WAIT", "NOT ENOUGH EDGE"):
        _avoid_flags.append({"icon": "⏸", "text": "No confirmed entry setup — monitor only", "level": "low"})

    stock["avoidance_flags"]     = _avoid_flags
    stock["avoidance_flag_count"]= len(_avoid_flags)
    stock["avoidance_high"]      = any(f["level"] == "high" for f in _avoid_flags)

    # ── AI Trade Plan ─────────────────────────────────────────────────────────
    try:
        stock["ai_trade_plan"] = build_ai_trade_plan(stock)
    except Exception as _tp_err:
        logger.debug("annotate  ai_trade_plan failed: %s", _tp_err)
        stock["ai_trade_plan"] = {"has_plan": False, "grade": "B", "grade_css": "plan-b",
                                   "reasons": [], "warnings": [], "probability": 0}

    # ── Entry Trigger ─────────────────────────────────────────────────────────
    try:
        _trig_text, _trig_css = _build_entry_trigger(stock)
        stock["entry_trigger"]     = _trig_text
        stock["entry_trigger_css"] = _trig_css
    except Exception as _et_err:
        logger.debug("annotate entry_trigger failed: %s", _et_err)
        stock["entry_trigger"]     = ""
        stock["entry_trigger_css"] = "entry-trigger-wait"

    return stock


# ---------------------------------------------------------------------------
# Ranking & summary logic
# ---------------------------------------------------------------------------

def rank_stocks(stocks: list) -> list:
    """
    Rank stocks from strongest to weakest opportunity.
    Composite score weights:
      - setup_score    (primary — final composite: momentum + ORB + OB + entry)
      - momentum_score (secondary — raw energy/follow-through)
      - catalyst_score (tertiary — fundamental reason)
      - relative volume (market interest)
      - absolute gap % (size of the move)
      - ORB ready stocks get a tiebreaker bonus
      - Avoid stocks are always last
    """
    def composite(s):
        if s.get("trade_bias") == "Avoid":
            return -999
        # Swing score is primary when populated; fall back to day-trading setup_score
        _swing = s.get("swing_score") or 0
        _setup = s.get("setup_score") or 0
        primary  = (_swing * 8) if _swing else (_setup * 8)
        catalyst = (s.get("catalyst_score") or 0) * 2
        rvol     = min((s.get("rel_volume") or 0) * 1.5, 10)
        # Penalise extended/avoid statuses
        _status  = s.get("swing_status") or ""
        penalty  = -20 if _status in (
            "WAIT", "TOO EXTENDED", "AVOID AT RESISTANCE", "AVOID WEAK STRUCTURE"
        ) else (-5 if _status == "TREND CONTINUATION" else 0)
        return primary + catalyst + rvol + penalty

    return sorted(stocks, key=composite, reverse=True)


_CONT_TYPES_TOP5 = {"Breakout Continuation", "Gap and Go", "Earnings Continuation",
                    "Bull Flag", "Relative Strength Leader", "Trend Continuation"}


def compute_top5(ranked: list) -> list:
    """
    Select the "Best Swing Candidates" — the single shared definition used
    by both the server-rendered dashboard and the live WebSocket/poll
    payload (_build_dashboard_payload). These used to be two separate,
    independently-maintained copies of this same threshold logic; one of
    them excluded avoid statuses using strings without the em dash the
    live status labels actually use ("AVOID — AT RESISTANCE" vs "AVOID AT
    RESISTANCE"), so it silently failed to exclude some avoid-classified
    tickers. Having one function means the cards you see on first page
    load and the cards the 4-second auto-refresh patches in are always
    selected by the exact same rule.

    Excludes anything classify(stock) marked avoid_blocked — that flag
    already covers Avoid bias, weak R:R, low signal, and avoid swing
    statuses, so a ticker shown as AVOID / BLOCKED anywhere else in the UI
    can never also appear in Best Swing Candidates.
    """
    return [
        s for s in ranked
        if not s.get("avoid_blocked") and (
        (
            # Continuation stocks: lower score bar when setup type is actionable
            (s.get("swing_score") or 0) >= 5
            and s.get("swing_setup_type") in _CONT_TYPES_TOP5
            and s.get("trade_bias") != "Avoid"
        ) or (
            # Swing mode: good score + actionable status
            (s.get("swing_score") or 0) >= 6
            and s.get("trade_bias") != "Avoid"
        ) or (
            # Legacy day-trading fallback when swing fields absent
            not s.get("swing_score")
            and (s.get("momentum_score") or 0) >= 6
            and s.get("orb_ready") == "YES"
            and s.get("entry_quality") != "Extended"
            and s.get("trade_bias") != "Avoid"
        ))
    ][:5]


def compute_no_trade_assessment(ranked: list, top5: list) -> dict:
    """
    Analyse the full ranked watchlist to decide whether this is a no-trade day
    and to explain *why* conditions are poor.

    Returns a dict with these keys:
      is_no_trade   bool   — True when no A+ setups exist
      lock_signals  bool   — True when signal quality is so low that TRIGGERED
                             states should be suppressed (prevents false urgency)
      verdict       str    — Short headline ("NO TRADE DAY" or "")
      reasons       list   — Up to 3 specific reason strings
      severity      str    — "hard" | "soft" | "none"
                             hard → lock signals, show red panel
                             soft → show amber warning, do not lock
                             none → normal trading conditions

    Severity rules:
      hard  — top5 empty AND (avg momentum < 4 OR avg rvol < 1.2)
               Conditions are genuinely bad; locking signals protects discipline.
      soft  — top5 empty but some secondary setups exist with decent scores
               Environment is marginal; worth watching but not forcing trades.
      none  — top5 exists; normal flow.
    """
    if top5:
        return {
            "is_no_trade":  False,
            "lock_signals": False,
            "verdict":      "",
            "reasons":      [],
            "severity":     "none",
        }

    tradeable = [s for s in ranked if s.get("trade_bias") != "Avoid"]

    # ── Diagnose each weakness ───────────────────────────────────────────────
    reasons = []

    # 1. Swing score check (primary signal in swing mode)
    swing_scores = [s.get("swing_score") or 0 for s in tradeable]
    has_swing_data = any(swing_scores)
    max_swing = 0  # initialized here; set below if has_swing_data

    if has_swing_data:
        avg_swing = sum(swing_scores) / len(swing_scores) if swing_scores else 0
        max_swing = max(swing_scores) if swing_scores else 0
        low_swing = avg_swing < 4
        if low_swing:
            reasons.append(f"Low swing score across watchlist (avg {avg_swing:.1f}/10, best {max_swing}/10)")
        elif max_swing < 6:
            reasons.append(f"Best swing score is {max_swing}/10 — below the 6/10 threshold for A+ setups")

        # Check for structural issues
        avoid_count = sum(1 for s in tradeable if s.get("swing_status") in
                          ("TOO EXTENDED", "AVOID AT RESISTANCE", "AVOID WEAK STRUCTURE"))
        if avoid_count == len(tradeable):
            reasons.append("All stocks are extended or at resistance — wait for pullbacks")
        elif not any((s.get("swing_score") or 0) >= 6 for s in tradeable):
            reasons.append("No stocks have swing score ≥ 6 — no A+ setups forming")
    else:
        # Fall back to day-trading momentum assessment
        if tradeable:
            avg_mom = sum(s.get("momentum_score") or 0 for s in tradeable) / len(tradeable)
            max_mom = max((s.get("momentum_score") or 0) for s in tradeable)
        else:
            avg_mom = 0
            max_mom = 0

        low_momentum = avg_mom < 4
        if low_momentum:
            reasons.append(f"Low momentum across the board (avg {avg_mom:.1f}/10, best {max_mom}/10)")
        elif max_mom < 6:
            reasons.append(f"Best momentum is {max_mom}/10 — below the 6/10 threshold for A+ setups")

    # 2. Volume check
    if tradeable:
        avg_rvol = sum(s.get("rel_volume") or 0 for s in tradeable) / len(tradeable)
        max_rvol = max(s.get("rel_volume") or 0 for s in tradeable)
    else:
        avg_rvol = 0
        max_rvol = 0

    low_volume = avg_rvol < 0.8
    if low_volume:
        reasons.append(f"Low relative volume (avg {avg_rvol:.1f}x) — market participation weak")

    # Cap at 3 reasons
    reasons = reasons[:3]

    # ── Severity ─────────────────────────────────────────────────────────────
    if has_swing_data:
        hard = (not tradeable) or (max_swing < 4)
    else:
        avg_mom_val = sum(s.get("momentum_score") or 0 for s in tradeable) / max(len(tradeable), 1)
        hard = (avg_mom_val < 4 and avg_rvol < 1.2) or (not tradeable)
    severity = "hard" if hard else "soft"

    return {
        "is_no_trade":  True,
        "lock_signals": hard,
        "verdict":      "NO TRADE DAY — Protect Capital" if hard else "No A+ Setups — Caution",
        "reasons":      reasons,
        "severity":     severity,
    }


def compute_secondary_watchlist(ranked: list, top5_set: set) -> list:
    """
    Return B-setup / Watch-Only stocks that missed the Top 5 cut but are still worth tracking.

    Inclusion criteria (any one of):
      - momentum_score >= 4  (some energy but not A+)
      - rel_volume >= 1.5    (market is paying attention)
      - setup_score >= 5     (decent structure)

    Exclusion:
      - Already in Top 5
      - classify(stock)["avoid_blocked"] is True (covers trade_bias == "Avoid"
        plus the other AVOID / BLOCKED paths — weak R:R, low signal, etc. —
        so a ticker the rest of the UI shows as AVOID can never also appear
        "on the radar")
      - exec_state == "TRIGGERED" (already highlighted in alert banner)

    Each stock gets a tier label:
      "B Setup"    — momentum ≥ 4 AND setup ≥ 5 (worthy of active monitoring)
      "Watch Only" — everything else that qualifies (on the radar but not acting)
    """
    secondary = []
    for s in ranked:
        if s.get("ticker") in top5_set:
            continue
        if s.get("avoid_blocked") or s.get("trade_bias") == "Avoid":
            continue
        if s.get("display_exec_state") == "TRIGGERED":
            continue

        swing = s.get("swing_score")    or 0
        mom   = s.get("momentum_score") or 0
        rvol  = s.get("rel_volume")     or 0
        setup = s.get("setup_score")    or 0

        # Swing mode: score ≥ 4 qualifies; day-trading fallback otherwise
        if swing:
            qualifies = swing >= 4 or rvol >= 1.0
        else:
            qualifies = mom >= 4 or rvol >= 1.5 or setup >= 5
        if not qualifies:
            continue

        # Tier assignment
        if swing >= 6:
            s["secondary_tier"]       = "B Setup"
            s["secondary_tier_class"] = "tier-b-setup"
        elif swing >= 4 or (not swing and mom >= 4 and setup >= 5):
            s["secondary_tier"]       = "B Setup"
            s["secondary_tier_class"] = "tier-b-setup"
        else:
            s["secondary_tier"]       = "Watch Only"
            s["secondary_tier_class"] = "tier-watch"

        secondary.append(s)

    return secondary


def compute_summary_cards(stocks: list) -> dict:
    """
    Find the four featured stocks for the summary card row:
      best_gapper       — largest absolute gap %
      strongest_catalyst — highest catalyst_score
      highest_volume    — highest relative volume
      best_setup        — highest setup_score (Avoid excluded)
    Returns None for a slot if no suitable stock exists.
    """
    tradeable = [s for s in stocks if s.get("trade_bias") != "Avoid"]
    if not tradeable:
        return {"best_gapper": None, "strongest_catalyst": None,
                "highest_volume": None, "best_setup": None}
    return {
        "best_gapper":        max(tradeable, key=lambda s: abs(s.get("gap_pct")        or 0)),
        "strongest_catalyst": max(tradeable, key=lambda s:     s.get("catalyst_score") or 0),
        "highest_volume":     max(tradeable, key=lambda s:     s.get("rel_volume")     or 0),
        "best_setup":         max(tradeable, key=lambda s:     s.get("swing_score") or s.get("setup_score") or 0),
    }


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
# ROUTE REFERENCE — keep this list in sync when adding/renaming routes.
# Every url_for() call in templates MUST use one of these endpoint names.
#
#   Endpoint name          Method   Path
#   ─────────────────────────────────────────────────────────────────────
#   dashboard              GET      /
#   watchlist_add          POST     /watchlist/add
#   watchlist_remove       POST     /watchlist/remove/<ticker>
#   refresh_all            POST     /refresh
#   stock_detail           GET      /stock/<ticker>
#   refresh_single         POST     /stock/<ticker>/refresh
#   save_stock_plan        POST     /stock/<ticker>/plan
#   save_stock_note        POST     /stock/<ticker>/notes
#   set_setup_type         POST     /stock/<ticker>/setup_type
#   stock_set_watchlists   POST     /stock/<ticker>/watchlists
#   toggle_auto_classify   POST     /stock/<ticker>/auto_classify
#   watchlist_activate     POST     /watchlists/activate/<wl_id>
#   watchlist_create       POST     /watchlists/create
#   watchlist_rename       POST     /watchlists/rename/<wl_id>
#   watchlist_delete       POST     /watchlists/delete/<wl_id>
#   journal                GET      /journal
#   journal_add            POST     /journal/add
#   journal_edit           POST     /journal/<entry_id>/edit
#   journal_delete         POST     /journal/<entry_id>/delete
#   quick_mode             GET      /quick
#   api_dashboard          GET      /api/dashboard
#   api_stock_live         GET      /api/stock/<ticker>/live
#   api_watchlist          GET      /api/watchlist
# ---------------------------------------------------------------------------

_DASHBOARD_EMPTY = dict(
    ranked=[], top5=[], triggered=[], summary={},
    missing=[], watchlist=[], notes={}, secondary=[],
    scanner_buckets={"aplus": [], "forming": [], "chase": [], "avoid": []},
    alt_modes=[], all_wls=[], active_wl=None, wl_counts={},
    no_trade={"is_no_trade": False, "lock_signals": False, "verdict": "",
              "reasons": [], "severity": "none"},
    orb_session={},
    alerts=[],
    risk_settings={"trading_mode": "SWING TRADE", "account_size": 10000,
                   "risk_pct": 1.0, "max_trades_per_day": 3,
                   "max_daily_loss_pct": 3.0, "stop_after_2_losses": True},
    daily_session={"locked": 0, "lock_reason": None},
    discipline={"score": 100, "label": "Disciplined", "css": "disc-high", "deductions": []},
    daily_banner={"type": "aplus", "text": "A+ ONLY MODE",
                  "sub": "Trade only the highest-quality setups", "css": "banner-aplus"},
    trades_today=0,
    losses_today=0,
    market_temp={"regime": "UNKNOWN", "label": "—", "css": "mt-unknown",
                 "reason": "", "action_msg": "—", "longs_ok": None,
                 "shorts_ok": None, "reduce_size": False,
                 "score": None, "meter_score": 50, "error": True,
                 "spy_price": None, "spy_pct_ema20": None, "spy_vs_vwap": None,
                 "qqq_price": None, "qqq_pct_ema20": None, "qqq_vs_vwap": None,
                 "vix_level": None, "vix_direction": None,
                 "decision_cmd": "—", "risk_pct_rec": None, "size_multiplier": None,
                 "size_zone": "unknown", "why": "",
                 "mode_desc": "—", "es_price": None, "es_change_pct": None,
                 "es_above_vwap": None, "sectors": {}},
    mkt_context={
        "regime": "NEUTRAL", "regime_label": "Neutral",
        "qqq_trend": "Unknown", "spy_trend": "Unknown",
        "qqq_1d_pct": None, "spy_1d_pct": None,
        "signal": "", "longs_ok": True, "shorts_ok": True,
        "sectors": [], "leading_sectors": [], "weak_sectors": [],
        "top_sector": None, "vix_level": None,
        "qqq_price": None, "spy_price": None,
    },
)


@app.route("/setups")
def dashboard():
    """SETUPS — swing-setup scanner (buckets, market temp, best candidates,
    radar, watchlist table). Endpoint name kept as `dashboard` so existing
    url_for('dashboard') redirects (watchlist add/remove/refresh) still land
    here after mutations."""
    try:
        return _dashboard_inner()
    except Exception as exc:
        logger.error("dashboard  route=/setups  unhandled_error=%s", exc, exc_info=True)
        flash("Scanner error — please refresh the page.", "error")
        return render_template("dashboard.html", **_DASHBOARD_EMPTY)


def _snaptrade_connected(user_id: int) -> bool:
    """Is any brokerage linked through SnapTrade? False on any failure.

    The Account page must render on a deploy where SnapTrade was never set up,
    so this answers rather than raises.
    """
    try:
        import snaptrade as _snaptrade
        return _snaptrade.is_connected(user_id)
    except Exception as exc:
        logger.debug("snaptrade connected check failed: %s", exc)
        return False


@app.route("/account")
def account():
    """ACCOUNT & Performance — Schwab balances/positions, journal performance
    (win rate), and discipline counters. Read-only view over the existing
    Schwab, Journal, and Risk data sources (no new logic)."""
    uid = current_user_id()

    # Every connected brokerage, added up — Schwab direct, the rest through
    # SnapTrade. One balance, because the money is one balance.
    acct = None
    try:
        combined = _get_portfolio_data(uid)
        acct = combined if combined.get("connected") else None
    except Exception as _ae:
        logger.debug("account: portfolio fetch skipped: %s", _ae)

    # Journal performance (same store the Journal page uses)
    entries = get_all_journal_entries(uid)
    summary = compute_journal_summary(entries)

    # Discipline counters (today) — same computation as the Risk page
    today_str     = _et_now().strftime("%Y-%m-%d")
    daily_session = get_daily_session(today_str, uid)
    today_entries = get_journal_entries_for_date(today_str, uid)
    risk_s        = get_risk_settings(uid)
    discipline    = compute_discipline_score(today_entries, risk_s,
                                             bool(daily_session.get("locked")))
    trades_today  = len(today_entries)
    losses_today  = sum(1 for e in today_entries if e.get("result") == "Loss")

    return render_template(
        "account.html",
        acct=acct,
        entries=entries,
        summary=summary,
        discipline=discipline,
        daily_session=daily_session,
        trades_today=trades_today,
        losses_today=losses_today,
        risk_settings=risk_s,
        snap_connected=_snaptrade_connected(uid),
        market_closed=market_session_now() == "closed",
    )


def _paper_snapshot(uid: int) -> dict:
    account = get_paper_account(uid)
    positions = get_paper_positions(uid)
    quotes = {s["ticker"]: s for s in get_all_stock_data()}
    market_value = unrealized = 0.0
    for pos in positions:
        quote = quotes.get(pos["ticker"], {})
        # Never silently value a position at its cost basis: a missing
        # quote means "unknown", not "$0.00 P&L". Show — instead.
        raw_last = quote.get("current_price")
        if raw_last:
            last = float(raw_last)
            pos["last_price"] = last
            pos["market_value"] = round(last * pos["quantity"], 2)
            pos["unrealized_pnl"] = round((last - pos["avg_price"]) * pos["quantity"], 2)
            pos["quote_stale"] = False
            market_value += pos["market_value"]
            unrealized += pos["unrealized_pnl"]
        else:
            pos["last_price"] = None
            pos["market_value"] = None
            pos["unrealized_pnl"] = None
            pos["quote_stale"] = True
    orders = get_paper_orders(uid)
    realized = round(sum(float(o.get("realized_pnl") or 0) for o in orders), 2)
    equity = round(float(account["cash_balance"]) + market_value, 2)
    total_pnl = round(equity - float(account["starting_cash"]), 2)
    return {"account": account, "positions": positions, "orders": orders,
            "market_value": round(market_value, 2), "unrealized": round(unrealized, 2),
            "realized": realized, "equity": equity, "total_pnl": total_pnl,
            "return_pct": round(total_pnl / float(account["starting_cash"]) * 100, 2)}


@app.route("/paper")
def paper_trading():
    """Account-isolated, long-only paper portfolio and performance screen."""
    return render_template("paper.html", paper=_paper_snapshot(current_user_id()))


@app.route("/paper/order", methods=["POST"])
def paper_order():
    ticker = (request.form.get("ticker") or "").strip().upper()
    side = (request.form.get("side") or "BUY").strip().upper()
    try:
        quantity = int(request.form.get("quantity") or 0)
    except (TypeError, ValueError):
        quantity = 0
    if not re.fullmatch(r"[A-Z]{1,6}", ticker) or side not in ("BUY", "SELL") or quantity < 1:
        flash("Enter a valid ticker, side, and whole-share quantity.", "error")
        return redirect(url_for("paper_trading"))
    stock = get_stock_data(ticker)
    price = float(stock.get("current_price") or 0) if stock else 0
    if price <= 0:
        flash(f"No verified quote is available for {ticker}; no paper order was filled.", "error")
        return redirect(url_for("paper_trading"))
    try:
        fill = execute_paper_order(current_user_id(), ticker, side, quantity, price)
        flash(f"Paper {side.lower()} filled: {quantity} {ticker} @ ${price:,.2f}.", "success")
    except ValueError as exc:
        flash(str(exc), "error")
    return redirect(url_for("paper_trading"))


def _dashboard_inner():
    uid          = current_user_id()
    all_wls      = get_all_watchlists(uid)
    active_wl_id = get_active_wl_id()
    active_wl    = get_watchlist_by_id(active_wl_id) if active_wl_id else None
    wl_counts    = get_watchlist_stock_counts(uid)

    watchlist = get_watchlist_stocks(active_wl_id) if active_wl_id else []

    # Single DB read — reused for staleness checks, expiry, and rendering.
    all_data = get_all_stock_data()
    data_map = {s["ticker"]: s for s in all_data}
    logger.info("dashboard  route=/  wl_id=%s  tickers=%s", active_wl_id, watchlist)

    # Fetch trade_mode once — passed into annotate() to avoid N DB calls.
    _trade_mode = get_setting("trading_mode") or "SWING TRADE"

    # Pass data_map so auto_refresh and expire don't make additional DB calls.
    if watchlist:
        auto_refresh_stale_closes(watchlist, data_map=data_map, user_id=uid)
        _expire_stuck_loading(watchlist, data_map=data_map)

    # Annotate per ticker — one bad ticker must not crash the whole dashboard
    stocks = []
    for t in watchlist:
        if t not in data_map:
            continue
        try:
            stocks.append(annotate(data_map[t], trade_mode=_trade_mode))
        except Exception as exc:
            logger.error("dashboard  ticker=%s  stage=annotate  err=%s", t, exc, exc_info=True)
            s = data_map[t]
            s["ticker_state"]       = "error"
            s["ticker_state_class"] = "state-error"
            s["ticker_state_label"] = "Data Error"
            stocks.append(s)

    missing = [t for t in watchlist if t not in data_map]

    ranked     = rank_stocks(stocks)

    # Best Swing Candidates — shared with the live WebSocket/poll payload,
    # see compute_top5() for why that matters.
    top5 = compute_top5(ranked)

    # Generate swing alerts from the current ranked list
    generate_alerts(ranked)
    dashboard_alerts = get_alerts(limit=10)

    # No-trade assessment — must run before triggered list is built
    no_trade = compute_no_trade_assessment(ranked, top5)

    # Triggered: suppress entirely when signal lock is active (no-trade day)
    if no_trade["lock_signals"]:
        triggered = []
    else:
        triggered = [s for s in ranked if s.get("display_exec_state") == "TRIGGERED"]

    summary = compute_summary_cards(stocks)

    # Secondary watchlist — B setups and watch-only when Top 5 is thin/empty
    top5_tickers = {s["ticker"] for s in top5}
    secondary    = compute_secondary_watchlist(ranked, top5_tickers)

    # ── Scanner buckets: 4-quadrant view of the full watchlist ───────────────
    # Grouped strictly by the canonical classify(stock)["scanner_key"] —
    # the exact same field that produced this ticker's bucket badge and
    # avoid_blocked flag a few lines ago in annotate(). Previously this
    # grouping re-matched on simplified_action/trade_bias/setup_type
    # strings with its own ad hoc rules, which is how a ticker could be
    # bucketed AVOID here while showing A+ READY everywhere else.
    _SCANNER_CAPS = {"avoid": 6, "chase": 8, "aplus": 6, "forming": 10}
    scanner_buckets: dict = {"aplus": [], "forming": [], "chase": [], "avoid": []}
    for _sb in ranked:
        _scanner_key = (_sb.get("classification") or {}).get("scanner_key", "forming")
        if _scanner_key not in scanner_buckets:
            _scanner_key = "forming"
        if len(scanner_buckets[_scanner_key]) < _SCANNER_CAPS.get(_scanner_key, 10):
            scanner_buckets[_scanner_key].append(_sb)

    # alt_modes kept for backward compat but no_trade replaces them in template
    alt_modes = []

    # Notes: pass a set of tickers that have notes for the indicator column
    notes_map = get_all_notes(uid)

    # ── Risk engine context ──────────────────────────────────────────────────
    risk_settings   = get_risk_settings(uid)
    today_str       = _et_now().strftime("%Y-%m-%d")
    daily_session   = get_daily_session(today_str, uid)
    today_entries   = get_journal_entries_for_date(today_str, uid)

    # Auto-lock check: fires when a new journal entry pushes over limits
    _lock_update = check_auto_lock(today_entries, risk_settings, daily_session)
    if _lock_update:
        lock_daily_session(_lock_update["lock_reason"], today_str, uid)
        daily_session = get_daily_session(today_str, uid)

    discipline      = compute_discipline_score(today_entries, risk_settings,
                                               bool(daily_session.get("locked")))
    daily_banner    = compute_daily_banner(no_trade, daily_session)
    trades_today    = len(today_entries)
    losses_today    = sum(1 for e in today_entries if e.get("result") == "Loss")

    market_temp = _get_market_temperature()

    # Market regime + sector strength from market_engine (cached, 60 min TTL)
    mkt_context = _get_mkt_ctx()

    # Display sort — grade first (A+ → … → ungraded), then swing score desc.
    # Presentation only; does not alter rank_stocks / scoring.
    def _grade_sort_key(s):
        return (_ugrade_info(s.get("swing_grade"))[1], s.get("swing_score") or 0)
    ranked = sorted(ranked, key=_grade_sort_key, reverse=True)
    top5   = sorted(top5,   key=_grade_sort_key, reverse=True)

    return render_template(
        "dashboard.html",
        ranked=ranked,
        top5=top5,
        triggered=triggered,
        summary=summary,
        missing=missing,
        watchlist=watchlist,
        notes=notes_map,
        secondary=secondary,
        scanner_buckets=scanner_buckets,
        alt_modes=alt_modes,
        no_trade=no_trade,
        all_wls=all_wls,
        active_wl=active_wl,
        wl_counts=wl_counts,
        orb_session=get_orb_session_banner(),
        alerts=dashboard_alerts,
        risk_settings=risk_settings,
        daily_session=daily_session,
        discipline=discipline,
        daily_banner=daily_banner,
        trades_today=trades_today,
        losses_today=losses_today,
        market_temp=market_temp,
        mkt_context=mkt_context,
    )


def _onboard_ticker_bg(ticker: str, user_id: int = 1) -> None:
    """
    Background onboarding pipeline for a newly added ticker.

    Stage 1 — Core data (fast):
        Fetch current_price, prev_close, gap_pct, volume from yfinance.
        If price > 0  → save a 'partial' snapshot so the row shows real data.
        If price = 0  → set state = 'error' and return.

    Stage 2 — Full analysis (slow, may take 15-30 s on Render):
        Run the full generate_stock_data() pipeline (EMAs, Fib, zones, scoring).
        Result is 'ready', 'partial', or 'error' depending on what succeeded.

    Logs at every transition so Render logs can be followed in real time.

    State flow:  loading → partial (after Stage 1) → ready/partial/error (after Stage 2)
    """
    logger.info("onboard_bg  ticker=%s  stage=start", ticker)

    # ── Stage 1: Core price data ───────────────────────────────────────────
    stage1_ok = False
    try:
        from data_fetcher import fetch_live_data as _fetch_live
        live = _fetch_live(ticker)
        price = float(live.get("current_price") or 0) if live else 0.0
        if live and price > 0:
            gap = float(live.get("gap_pct") or 0)
            partial = {
                "ticker":               ticker,
                "current_price":        price,
                "prev_close":           live.get("prev_close"),
                "gap_pct":              gap,
                "prev_close_date":      live.get("prev_close_date"),
                "premarket_high":       live.get("premarket_high"),
                "premarket_low":        live.get("premarket_low"),
                "prev_day_high":        live.get("prev_day_high"),
                "prev_day_low":         live.get("prev_day_low"),
                "avg_volume":           live.get("avg_volume", 0),
                "rel_volume":           live.get("rel_volume", 1.0),
                "earnings_date":        live.get("earnings_date"),
                "vwap":                 live.get("vwap"),
                "orb_phase":            live.get("orb_phase", "pre_market"),
                "orb_high":             None,
                "orb_low":              None,
                "trade_bias":           ("Long Bias"  if gap >  3 else
                                         "Short Bias" if gap < -3 else "Neutral"),
                # Scoring defaults — analysis not yet complete
                "catalyst_summary":         "Analysis pending…",
                "news_headlines":           "[]",
                "catalyst_category":        "[]",
                "headlines_fetched_at":     None,
                "catalyst_score":           0,
                "catalyst_reason":          "Pending",
                "catalyst_confidence":      "Low",
                "momentum_score":           0,
                "momentum_reason":          None,
                "momentum_confidence":      "Low",
                "setup_score":              0,
                "setup_reason":             None,
                "setup_confidence":         "Low",
                "setup_type":               "No Setup",
                "swing_score":              1,
                "swing_reason":             None,
                "swing_confidence":         "Low",
                "swing_setup_type":         "No Setup",
                "swing_status":             "NOT ENOUGH EDGE",
                "exec_state":               "WAIT",
                "orb_ready":                "NO",
                "orb_status":               "NO_ORB",
                "order_block":              "Neutral",
                "entry_quality":            "Okay",
                "position_size":            "normal",
                "entry_note":               None,
                "momentum_breakout":        False,
                "candles_above_orb":        0,
                "orb_hold":                 False,
                "trend_structure":          False,
                "higher_highs":             False,
                "higher_lows":              False,
                "strong_candle_bodies":     False,
                "price_above_vwap":         False,
                "momentum_runner":          False,
                "structure_momentum_score": 0,
                "ticker_state":             "partial",
                "last_updated":             _et_now().strftime("%Y-%m-%d %I:%M %p"),
            }
            # Fill all swing/zone analysis keys so upsert_stock_data doesn't
            # fail on named-param binding for missing columns.
            _swing_defaults(partial)
            _zone_defaults(partial)
            upsert_stock_data(partial)
            stage1_ok = True
            logger.info(
                "onboard_bg  ticker=%s  stage=1_complete  state=partial  price=%.2f",
                ticker, price,
            )
        else:
            logger.warning(
                "onboard_bg  ticker=%s  stage=1_failed  reason=no_price  live=%s",
                ticker, bool(live),
            )
    except Exception as exc:
        logger.error(
            "onboard_bg  ticker=%s  stage=1_error  err=%s",
            ticker, exc, exc_info=True,
        )

    if not stage1_ok:
        set_ticker_state(ticker, "error")
        logger.warning("onboard_bg  ticker=%s  stage=1_complete  state=error", ticker)
        return

    # ── Stage 2: Full analysis (EMAs, Fib, zones, scoring) ────────────────
    # Use Stage 1 snapshot as the "existing" reference so that if live fetch
    # fails again in Stage 2 we preserve the good Stage 1 price (not error).
    _stage1_snap = get_stock_data(ticker)
    try:
        fresh  = generate_stock_data(ticker)
        result = _upsert_or_keep_snapshot(fresh, existing=_stage1_snap)
        if result == "updated":
            run_auto_classification(ticker, user_id)
        logger.info(
            "onboard_bg  ticker=%s  stage=2_complete  state=%s  result=%s",
            ticker, fresh.get("ticker_state"), result,
        )
    except Exception as exc:
        logger.error(
            "onboard_bg  ticker=%s  stage=2_error  err=%s",
            ticker, exc, exc_info=True,
        )
        # Stage 1 data is still in the DB — keep it as partial, not error.
        if _stage1_snap and _stage1_snap.get("current_price"):
            set_ticker_state(ticker, "partial")
            logger.warning(
                "onboard_bg  ticker=%s  stage=2_complete  state=partial  "
                "reason=analysis_failed",
                ticker,
            )
        else:
            set_ticker_state(ticker, "error")


@app.route("/watchlist/add", methods=["POST"])
def watchlist_add():
    """Add one or more tickers to an owned list (active list by default)."""
    uid = current_user_id()
    owned_wls = {w["id"]: w for w in get_all_watchlists(uid)}
    requested_id = request.form.get("watchlist_id", "")
    wl_id = int(requested_id) if requested_id.isdigit() and int(requested_id) in owned_wls else get_active_wl_id()
    raw    = request.form.get("tickers", "")
    queued = []
    failed = []
    already = []
    existing = set(get_watchlist_stocks(wl_id)) if wl_id else set()
    for t in parse_watchlist_symbols(raw):
        if not wl_id:
            failed.append(t)
            continue
        if t in existing:
            already.append(t)
            continue
        # Claim the watchlist slot + insert a Loading placeholder so the
        # ticker appears on the dashboard immediately.
        add_ticker_to_watchlist(wl_id, t)
        if t not in set(get_watchlist_stocks(wl_id)):
            failed.append(t)
            continue
        upsert_loading_placeholder(t)
        logger.info("watchlist_add  ticker=%s  wl_id=%s  stage=placeholder_queued", t, wl_id)
        # Fire the two-stage onboarding pipeline in a background thread so the
        # HTTP response returns immediately and the UI shows the Loading badge.
        threading.Thread(
            target=_onboard_ticker_bg,
            args=(t, uid),
            daemon=True,
            name=f"onboard-{t}",
        ).start()
        queued.append(t)

    if wl_id:
        session["active_wl_id"] = wl_id

    # Added from inside a section on the Watchlists board: file the tickers
    # there straight away. One already in the list moves to that section,
    # which is what typing it into that section's box asks for.
    section_name = None
    section_id = request.form.get("section_id", "").strip()
    if wl_id and section_id.isdigit() and (queued or already):
        moved = [t for t in queued + already if move_watchlist_ticker(wl_id, t, section_id)]
        if moved:
            structure = get_watchlist_structure(wl_id)
            section_name = next((s["name"] for s in structure.get("sections", [])
                                 if str(s["id"]) == section_id), None)
            if already and section_name:
                moved_already = [t for t in already if t in moved]
                if moved_already:
                    flash(f"Moved {', '.join(moved_already)} to {section_name}.", "success")
                already = [t for t in already if t not in moved]

    if queued:
        flash(
            (f"Adding {', '.join(queued)} to {section_name}… " if section_name else
             f"Adding {', '.join(queued)}… ") +
            "The row shows Loading → Partial → Ready as data arrives. "
            "The page auto-refreshes when it's ready.",
            "success",
        )
        logger.info("watchlist_add  queued=%s  wl_id=%s", queued, wl_id)
    if already:
        flash(f"Already in {owned_wls.get(wl_id, {}).get('name', 'this list')}: {', '.join(already)}.", "info")
    if failed:
        flash(f"Could not add {', '.join(failed)}. Please try again.", "error")
    if not queued and not already and not failed:
        flash("No valid tickers found. Use symbols such as NVDA, BRK.B, or BF-B.", "error")
    return _wl_next()


@app.route("/watchlist/remove/<ticker>", methods=["POST"])
def watchlist_remove(ticker):
    """
    Remove a ticker from the active watchlist.

    Also removes it from ALL other default watchlists so auto-classification
    cannot silently move it back into a different default list after deletion.
    The ticker stays in any user-created custom watchlists (those are never
    touched by auto-classification anyway).
    """
    t = ticker.upper()
    wl_id = get_active_wl_id()
    if wl_id:
        logger.info("WATCHLIST REMOVE  ticker=%s wl_id=%s", t, wl_id)
        # Remove from the specific watchlist the user is viewing
        remove_ticker_from_watchlist(wl_id, t)
        # Remove from all other default lists so auto-classify can't re-add it
        remove_ticker_from_defaults(t, current_user_id())
        remaining = get_watchlist_stocks(wl_id)
        logger.info("WATCHLIST SAVED  wl_id=%s contents=%s", wl_id, remaining)
    flash(f"Removed {t} from watchlist.", "info")
    return _wl_next()


def _refresh_all_worker(watchlist: list, user_id: int = 1) -> None:
    """
    Background worker for refresh_all.  Runs in a daemon thread so the HTTP
    response returns immediately (no gunicorn timeout).
    """
    global _refresh_all_running
    try:
        _all_existing = {s["ticker"]: s for s in get_all_stock_data()}
        logger.info("refresh_all  bg_worker  tickers=%s", watchlist)
        for ticker in watchlist:
            try:
                fresh  = generate_stock_data(ticker)
                result = _upsert_or_keep_snapshot(fresh, existing=_all_existing.get(ticker))
                if result == "updated":
                    run_auto_classification(ticker, user_id)
                logger.info(
                    "refresh_all  ticker=%s  state=%s  result=%s",
                    ticker, fresh.get("ticker_state"), result,
                )
            except Exception as exc:
                logger.error("refresh_all  ticker=%s  err=%s", ticker, exc, exc_info=True)
                try:
                    existing = get_stock_data(ticker)
                    if existing and existing.get("current_price"):
                        set_ticker_state(ticker, "stale")
                    else:
                        set_ticker_state(ticker, "error")
                except Exception:
                    pass
    finally:
        _refresh_all_running = False
        logger.info("refresh_all  bg_worker  done")





def _refresh_on_signin(user_id: int):
    """Kick off a silent background data refresh after sign-in.

    The user shouldn't have to hit refresh to see fresh numbers — this
    warms the watchlist quotes and market context in a daemon thread so
    the landing page renders current data.
    """
    try:
        if not _refresh_all_lock.acquire(blocking=False):
            return  # a refresh is already running
        try:
            global _refresh_all_running
            if _refresh_all_running:
                return
            wl_id = get_active_wl_id()
            watchlist = get_watchlist_stocks(wl_id) if wl_id else []
            if not watchlist:
                return
            _refresh_all_running = True
            t = threading.Thread(
                target=_refresh_all_worker,
                args=(watchlist, user_id),
                daemon=True,
                name="signin_refresh",
            )
            t.start()
            logger.info("signin_refresh  stage=bg_thread_started  tickers=%d", len(watchlist))
        finally:
            _refresh_all_lock.release()
    except Exception as exc:
        logger.debug("signin_refresh skipped: %s", exc)


@app.route("/refresh", methods=["POST"])
def refresh_all():
    """
    Kick off a background refresh of all tickers and return immediately.
    The actual data fetch runs in a daemon thread so gunicorn never times out.

    Uses _refresh_all_lock.acquire(blocking=False) so the in-progress check
    and flag-set are atomic — prevents two near-simultaneous POST requests
    (e.g. double-click) from spawning two background workers.
    """
    global _refresh_all_running

    if not _refresh_all_lock.acquire(blocking=False):
        # Lock already held — a refresh is actively running
        flash("Refresh already in progress — check back in a moment.", "warning")
        logger.warning("refresh_all  skipped=lock_held")
        return redirect(url_for("dashboard"))

    try:
        if _refresh_all_running:
            flash("Refresh already in progress — check back in a moment.", "warning")
            logger.warning("refresh_all  skipped=flag_set")
            return redirect(url_for("dashboard"))

        wl_id     = get_active_wl_id()
        watchlist = get_watchlist_stocks(wl_id) if wl_id else []
        if not watchlist:
            flash("No tickers in watchlist to refresh.", "warning")
            return redirect(url_for("dashboard"))

        _refresh_all_running = True
        t = threading.Thread(
            target=_refresh_all_worker,
            args=(watchlist, current_user_id()),
            daemon=True,
        )
        t.start()
        logger.info("refresh_all  stage=bg_thread_started  tickers=%s", watchlist)
    finally:
        _refresh_all_lock.release()

    flash(
        f"Refreshing {len(watchlist)} tickers in the background — "
        "prices will update automatically. Reload in ~30 s.",
        "info",
    )
    return redirect(url_for("dashboard"))


@app.route("/stock/<ticker>")
def stock_detail(ticker):
    """Detailed view for a single stock."""
    ticker = ticker.upper()
    logger.info("stock_detail  ticker=%s  route=/stock/%s", ticker, ticker)
    stock  = get_stock_data(ticker)
    if stock is None:
        flash(f"No data found for {ticker}.", "error")
        return redirect(url_for("dashboard"))

    # The stock snapshot's legacy Yahoo calendar field is frequently blank on
    # cloud hosts. Reuse the multi-source Intel calendar so the profile and the
    # dedicated Calendar screen present one consistent next earnings date.
    if not stock.get("earnings_date"):
        try:
            _earnings = (_intel.get_intel_summary() or {}).get("earnings") or {}
            _matches = [
                item
                for bucket in ("today", "tomorrow", "this_week", "coming_up")
                for item in (_earnings.get(bucket) or [])
                if str(item.get("ticker") or "").upper() == ticker
            ]
            if _matches:
                _next = min(_matches, key=lambda item: item.get("date") or "9999-12-31")
                stock["earnings_date"] = _next.get("date")
                stock["earnings_time"] = _next.get("time_label") or "TBD"
                stock["earnings_source"] = _next.get("source") or "intel_calendar"
        except Exception as _earnings_err:
            logger.debug("stock_detail  ticker=%s  earnings_enrich=failed  err=%s", ticker, _earnings_err)

    # ── Live price enrichment pass ───────────────────────────────────────────
    # On the detail page, always try the chart API to fill in any missing price
    # fields so the user always sees current data regardless of DB state.
    # This is a lightweight read-only call (~200ms) — it does NOT write to the DB.
    #
    # Session guard: outside regular hours the chart API's "current" price is
    # the last regular-session close, not the live print — overwriting with it
    # makes first paint show yesterday's close while the terminal shows the
    # pre-market print. Only refresh current_price during the regular session.
    # Skipped when the shared live feed already has this ticker: that print is
    # newer, and the Yahoo call can take up to ~16 s when Yahoo is slow.
    try:
        import stock_page as _sp0
        _lq0 = _sp0.live_quote(ticker)
    except Exception:
        _lq0 = None
    try:
        from data_fetcher import _fetch_price_via_chart_api
        _chart = None if _lq0 else _fetch_price_via_chart_api(ticker)
        _regular_session = market_session_now() == "regular"
        if _chart:
            _src_map = {}
            for _field in ("current_price", "prev_close", "prev_day_high", "prev_day_low"):
                _db_val   = stock.get(_field)
                _live_val = _chart.get(_field)
                if _field == "current_price" and not _regular_session:
                    _src_map[_field] = "db_only_outside_hours"
                    continue
                if _live_val:
                    if _db_val != _live_val:
                        stock[_field] = _live_val   # always prefer freshly-fetched
                        _src_map[_field] = "chart_api"
                    else:
                        _src_map[_field] = "db_matches_live"
                else:
                    _src_map[_field] = "db_only" if _db_val else "unavailable"
            # Also recompute gap_pct from live current_price + prev_close
            _cp, _pc = stock.get("current_price"), stock.get("prev_close")
            if _cp and _pc and _pc > 0:
                stock["gap_pct"] = round((_cp - _pc) / _pc * 100, 2)
            logger.info(
                "stock_detail  ticker=%s  live_enrich=ok  sources=%s  "
                "price=%.2f  prev_close=%s  gap_pct=%s  "
                "ema_20=%s  fib_high=%s",
                ticker, _src_map,
                stock.get("current_price") or 0,
                stock.get("prev_close"),
                stock.get("gap_pct"),
                stock.get("ema_20_daily"),
                stock.get("fib_high"),
            )
    except Exception as _enrich_err:
        logger.warning("stock_detail  ticker=%s  live_enrich=failed  err=%s", ticker, _enrich_err)

    # The shared live print (Schwab by day, the 24H session overnight) wins
    # over the stored snapshot, so this page agrees with the Terminal.
    try:
        import stock_page as _sp
        _sp.overlay_live(stock, _sp.live_quote(ticker))
    except Exception as _lq_err:
        logger.debug("stock_detail  ticker=%s  live_overlay=failed  err=%s", ticker, _lq_err)

    # Annotate — guarded so a single bad field can't crash the whole detail page
    try:
        annotate(stock)
    except Exception as exc:
        logger.error("stock_detail  ticker=%s  stage=annotate  err=%s", ticker, exc, exc_info=True)
        stock.setdefault("ticker_state",       "error")
        stock.setdefault("ticker_state_class", "state-error")
        stock.setdefault("ticker_state_label", "Data Error")
        # Apply critical display defaults so the template doesn't crash
        for _f, _v in [
            ("final_action", "WAIT"), ("exec_class", "exec-wait"),
            ("final_action_class", "exec-wait"), ("final_action_reason", ""),
            ("bias_class", "bias-neutral"), ("swing_score_class", "neutral"),
            ("swing_status_class", "swing-status-wait"),
            ("swing_setup_type_class", "setup-none"),
            ("swing_grade", "F"), ("gap_display", "—"), ("gap_class", ""),
            ("entry_zone_display", "—"), ("entry_distance_display", "—"),
            ("entry_distance_class", ""), ("risk_reward_display", "—"),
            ("risk_reward_class", "rr-neutral"), ("resistance_distance_display", "—"),
            ("pullback_quality", "Watch"), ("pullback_quality_class", "pq-watch"),
            ("headline_freshness", ""), ("catalyst_tags", []),
            ("combined_confidence", "Low"), ("combined_conf_class", "conf-low"),
            ("orb_price_pct", 50.0), ("display_exec_state", "WAIT"),
        ]:
            stock.setdefault(_f, _v)

    uid  = current_user_id()
    note = get_note(ticker, uid)

    try:
        breakdown = catalyst_score_breakdown(stock) or []
    except Exception as exc:
        logger.error("stock_detail  ticker=%s  stage=breakdown  err=%s", ticker, exc)
        breakdown = []

    plan = get_trade_plan(ticker, uid)

    try:
        rr_ratio, rr_display, rr_class = compute_rr(
            plan.get("plan_bias"),
            plan.get("entry_level"),
            plan.get("stop_loss"),
            plan.get("target_price"),
        )
        stock.setdefault("risk_reward", rr_ratio)
    except Exception:
        rr_display, rr_class = "—", "rr-neutral"

    all_wls       = get_all_watchlists(uid)
    ticker_wl_ids = get_ticker_watchlist_ids(ticker, uid)
    rs            = get_risk_settings(uid)
    market_temp   = _get_market_temperature()

    try:
        coach = compute_trade_coach(stock, plan, market_temp, rs)
    except Exception as _ce:
        logger.warning("stock_detail  ticker=%s  coach_err=%s", ticker, _ce)
        coach = {
            "message": "Coach unavailable — could not evaluate signals.",
            "level": "caution", "css": "coach-caution",
            "reduce_size": False, "signals": [],
        }

    logger.info("stock_detail  ticker=%s  state=%s  coach=%s", ticker, stock.get("ticker_state"), coach.get("level"))

    try:
        import stock_page as _sp
        ladder = _sp.price_ladder(stock)
        watch = _sp.watch_items(stock)
    except Exception as _sp_err:
        logger.warning("stock_detail  ticker=%s  ladder_err=%s", ticker, _sp_err)
        ladder, watch = [], []

    try:
        import trade_call as _tc
        call = _tc.build(stock, market_temp, watch, rs)
    except Exception as _tc_err:
        logger.warning("stock_detail  ticker=%s  call_err=%s", ticker, _tc_err)
        call = None

    return render_template(
        "stock_detail.html",
        call=call,
        stock=stock,
        note=note,
        breakdown=breakdown,
        setup_types=SWING_SETUP_TYPES + [s for s in SETUP_TYPES if s not in SWING_SETUP_TYPES],
        plan=plan,
        rr_display=rr_display,
        rr_class=rr_class,
        all_wls=all_wls,
        ticker_wl_ids=ticker_wl_ids,
        get_setup_type_class=get_setup_type_class,
        risk_settings=rs,
        market_temp=market_temp,
        coach=coach,
        ladder=ladder,
        watch=watch,
        session_label=_session_label(market_session_now()),
    )


@app.route("/api/stock/<ticker>/chart")
def stock_chart(ticker):
    """Return a compact daily price series for the mobile stock profile."""
    ticker = ticker.upper().strip()
    if not ticker or len(ticker) > 10 or not all(c.isalnum() or c in ".-" for c in ticker):
        return jsonify({"ok": False, "error": "Invalid ticker"}), 400
    try:
        from data_fetcher import _fetch_ohlcv_via_chart_api
        bars = _fetch_ohlcv_via_chart_api(ticker, interval="1d", range_str="3mo")
        if not bars or not bars.get("closes"):
            return jsonify({"ok": False, "error": "Chart data unavailable"}), 503
        highs = bars.get("highs") or []
        lows = bars.get("lows") or []
        have_hl = len(highs) == len(bars["closes"]) and len(lows) == len(bars["closes"])
        points = []
        for i, (ts, close) in enumerate(zip(bars.get("timestamps", []), bars["closes"])):
            pt = {"t": int(ts), "c": round(float(close), 2)}
            if have_hl:
                pt["h"] = round(float(highs[i]), 2)
                pt["l"] = round(float(lows[i]), 2)
            points.append(pt)
        points = points[-65:]
        return jsonify({"ok": True, "ticker": ticker, "points": points})
    except Exception as exc:
        logger.warning("stock_chart ticker=%s err=%s", ticker, exc)
        return jsonify({"ok": False, "error": "Chart data unavailable"}), 503


# ── Market Temperature cache ─────────────────────────────────────────────────
_market_temp_cache: dict = {"data": None, "ts": 0.0}
_market_temp_lock  = threading.Lock()   # guards the spawn-once check
_MARKET_TEMP_TTL   = 90    # 90-second refresh (was 5 min)


def _get_market_temperature() -> dict:
    """The dashboard meter / Trade Coach reading, speaking the one verdict."""
    data = _get_market_temperature_raw()
    if not data or data.get("regime") in ("LOADING",):
        return data
    try:
        import market_verdict as _mv
        return _mv.apply_temperature(data, market_verdict_now())
    except Exception:
        return data


def _get_market_temperature_raw() -> dict:
    """Return cached market regime; trigger background refresh when stale."""
    _LOADING: dict = {
        "regime": "LOADING", "label": "Loading…", "css": "mt-loading",
        "reason": "Fetching market data…",
        "longs_ok": None, "shorts_ok": None,
        "reduce_size": False, "score": None, "meter_score": 50, "error": False,
        "spy_price": None, "spy_pct_ema20": None, "spy_vs_vwap": None,
        "qqq_price": None, "qqq_pct_ema20": None, "qqq_vs_vwap": None,
        "vix_level": None, "vix_direction": None,
        "es_price": None, "es_change_pct": None, "es_above_vwap": None,
        "sectors": {}, "mode_desc": "—",
        "action_msg": "—", "decision_cmd": "Loading…", "risk_pct_rec": None,
        "size_multiplier": None, "size_zone": "unknown", "why": "Fetching market data…",
    }
    now = _time.time()
    if _market_temp_cache["ts"] and now - _market_temp_cache["ts"] < _MARKET_TEMP_TTL:
        return _market_temp_cache["data"]

    # Atomic check-and-spawn: acquire the lock before reading/writing `fetching`
    # so two simultaneous requests cannot both see fetching=False and both spawn
    # a background thread (which would double-fetch and double-write the cache).
    with _market_temp_lock:
        # Re-check inside the lock — another thread may have just refreshed.
        if _market_temp_cache["ts"] and now - _market_temp_cache["ts"] < _MARKET_TEMP_TTL:
            return _market_temp_cache["data"]
        if _market_temp_cache.get("fetching"):
            return _market_temp_cache["data"] or _LOADING
        _market_temp_cache["fetching"] = True

    def _bg():
        try:
            from data_fetcher import compute_market_temperature
            data = compute_market_temperature()
            _market_temp_cache["data"] = data
            _market_temp_cache["ts"]   = _time.time()
            logger.info(
                "market_temperature  regime=%s  score=%s",
                data.get("regime"), data.get("score"),
            )
        except Exception as _e:
            logger.warning("_get_market_temperature bg failed: %s", _e)
        finally:
            _market_temp_cache["fetching"] = False

    threading.Thread(target=_bg, daemon=True).start()
    return _market_temp_cache["data"] or _LOADING


# ── Market Context cache (ES futures + sectors, 30 s TTL) ────────────────────
_market_ctx_cache: dict = {"data": None, "ts": 0.0}
_market_ctx_lock  = threading.Lock()
_MARKET_CTX_TTL   = 30   # 30-second refresh for live ES + sector display


def _get_market_context() -> dict:
    """Return cached ES + sector context; refresh in background when stale."""
    _EMPTY = {
        "es": {"price": None, "change_pct": None, "above_vwap": None, "error": True},
        "sectors": {},
        "after_hours": False,
    }
    now = _time.time()
    if _market_ctx_cache["ts"] and now - _market_ctx_cache["ts"] < _MARKET_CTX_TTL:
        return _market_ctx_cache["data"]

    with _market_ctx_lock:
        if _market_ctx_cache["ts"] and now - _market_ctx_cache["ts"] < _MARKET_CTX_TTL:
            return _market_ctx_cache["data"]
        if _market_ctx_cache.get("fetching"):
            return _market_ctx_cache["data"] or _EMPTY
        _market_ctx_cache["fetching"] = True

    def _bg():
        try:
            from data_fetcher import fetch_market_context
            data = fetch_market_context()
            _market_ctx_cache["data"] = data
            _market_ctx_cache["ts"]   = _time.time()
        except Exception as _e:
            logger.warning("_get_market_context bg failed: %s", _e)
        finally:
            _market_ctx_cache["fetching"] = False

    threading.Thread(target=_bg, daemon=True).start()
    return _market_ctx_cache["data"] or _EMPTY


# ── Options contract server-side cache ───────────────────────────────────────
_options_cache: dict    = {}   # {ticker: {"data": dict, "ts": float}}
_options_rl_until: dict = {}   # {ticker: float} — epoch when rate-limit backoff expires

# TTL and backoff scale with market session so we never hammer Yahoo after hours
_OPT_TTL = {
    "regular":     90,    # market open — refresh up to every 90 s
    "pre_market":  180,   # pre-market — prices move, but slower
    "after_hours": 600,   # after hours — data barely changes, don't re-fetch for 10 min
    "closed":      900,   # overnight / weekend — 15 min TTL, serve from cache
}
_OPT_RL_BACKOFF = {
    "regular":     120,   # 2 min backoff after 429 during market hours
    "pre_market":  300,   # 5 min backoff pre-market
    "after_hours": 600,   # 10 min backoff after hours — Yahoo is throttled hardest here
    "closed":      900,   # 15 min backoff overnight
}


def _options_session_ttl() -> tuple[int, int, str, bool]:
    """Return (cache_ttl, rl_backoff, session_label, is_after_hours)."""
    try:
        session = market_session_now()
    except Exception:
        session = "closed"
    ttl      = _OPT_TTL.get(session, 300)
    backoff  = _OPT_RL_BACKOFF.get(session, 300)
    after_hours = session in ("after_hours", "closed")
    return ttl, backoff, session, after_hours


@app.route("/api/options/<ticker>")
def api_option_contracts(ticker):
    """
    Return filtered option contracts for the options contract selector.

    Caching strategy scales with market session:
      regular     → TTL  90 s, RL backoff  120 s
      pre_market  → TTL 180 s, RL backoff  300 s
      after_hours → TTL 600 s, RL backoff  600 s
      closed      → TTL 900 s, RL backoff  900 s  (weekend / overnight)

    Every response includes `market_session` and `after_hours` so the client
    can show the "After hours — options data may be delayed" label without
    any extra request.

    Calls/Puts/All filtering is entirely client-side — this route always
    returns both lists regardless of the `mode` query param.
    Dashboard auto-refresh never calls this route.
    """
    ticker     = ticker.upper()
    trade_mode = request.args.get("mode", "SWING TRADE")
    now        = _time.time()

    cache_ttl, rl_backoff, session, after_hours = _options_session_ttl()
    cached_entry = _options_cache.get(ticker)

    def _annotate(d: dict, *, is_cached: bool, is_stale: bool) -> dict:
        """Stamp session / after-hours context onto every outgoing response."""
        d["market_session"] = session
        d["after_hours"]    = after_hours
        d["cached"]         = is_cached
        d["stale"]          = is_stale
        return d

    # ── Fresh cache hit ───────────────────────────────────────────────
    if cached_entry and (now - cached_entry["ts"]) < cache_ttl:
        age = int(now - cached_entry["ts"])
        logger.info(
            "options  ticker=%s  CACHE HIT  session=%s  age=%ds  ttl=%ds  "
            "calls=%d  puts=%d",
            ticker, session, age, cache_ttl,
            len(cached_entry["data"].get("calls", [])),
            len(cached_entry["data"].get("puts",  [])),
        )
        result = dict(cached_entry["data"])
        result["cache_age_s"] = age
        return jsonify(_annotate(result, is_cached=True, is_stale=False))

    # ── Rate-limit backoff still active ──────────────────────────────
    rl_until = _options_rl_until.get(ticker, 0)
    if now < rl_until:
        wait = int(rl_until - now)
        logger.warning(
            "options  ticker=%s  RATE LIMIT BACKOFF  session=%s  wait=%ds  "
            "after_hours=%s  cache_exists=%s",
            ticker, session, wait, after_hours, bool(cached_entry),
        )
        if cached_entry:
            result = dict(cached_entry["data"])
            result["cache_age_s"]   = int(now - cached_entry["ts"])
            result["rate_limited"]  = True
            result["retry_after_s"] = wait
            logger.info(
                "options  ticker=%s  serving STALE cache during backoff  age=%ds",
                ticker, result["cache_age_s"],
            )
            return jsonify(_annotate(result, is_cached=True, is_stale=True))
        return jsonify(_annotate({
            "error":          "Options source rate-limited — try again later",
            "calls": [], "puts": [], "price": None,
            "best_day": None, "best_swing": None,
            "rate_limited":   True,
            "retry_after_s":  wait,
        }, is_cached=False, is_stale=False))

    # ── Upstream call ─────────────────────────────────────────────────
    logger.info(
        "options  ticker=%s  UPSTREAM CALL  session=%s  after_hours=%s  "
        "trade_mode=%s",
        ticker, session, after_hours, trade_mode,
    )
    try:
        stock = get_stock_data(ticker)
        price = float(stock.get("current_price") or 0) if stock else 0.0
        from data_fetcher import fetch_option_contracts
        result = fetch_option_contracts(ticker, current_price=price or None,
                                        trade_mode=trade_mode)

        if result.get("rate_limited"):
            _options_rl_until[ticker] = now + rl_backoff
            logger.warning(
                "options  ticker=%s  RATE LIMITED  session=%s  after_hours=%s  "
                "backoff=%ds",
                ticker, session, after_hours, rl_backoff,
            )
            if cached_entry:
                stale = dict(cached_entry["data"])
                stale["cache_age_s"]   = int(now - cached_entry["ts"])
                stale["rate_limited"]  = True
                stale["retry_after_s"] = rl_backoff
                logger.info(
                    "options  ticker=%s  serving STALE cache after rate limit  age=%ds",
                    ticker, stale["cache_age_s"],
                )
                return jsonify(_annotate(stale, is_cached=True, is_stale=True))
            result["retry_after_s"] = rl_backoff
            return jsonify(_annotate(result, is_cached=False, is_stale=False))

        # Success — cache it
        if not result.get("error"):
            _options_cache[ticker] = {"data": result, "ts": now}
            logger.info(
                "options  ticker=%s  CACHED  session=%s  calls=%d  puts=%d  "
                "partial=%s  ttl=%ds",
                ticker, session,
                len(result.get("calls", [])), len(result.get("puts", [])),
                result.get("partial", False), cache_ttl,
            )

        return jsonify(_annotate(result, is_cached=False, is_stale=False))

    except Exception as exc:
        logger.warning(
            "options  ticker=%s  EXCEPTION  session=%s  err=%s", ticker, session, exc,
        )
        if cached_entry:
            stale = dict(cached_entry["data"])
            stale["cache_age_s"]  = int(now - cached_entry["ts"])
            stale["rate_limited"] = False
            return jsonify(_annotate(stale, is_cached=True, is_stale=True))
        return jsonify(_annotate({
            "error": "options data unavailable", "calls": [], "puts": [],
            "price": None, "best_day": None, "best_swing": None,
            "rate_limited": False,
        }, is_cached=False, is_stale=False))


@app.route("/stock/<ticker>/plan", methods=["POST"])
def save_stock_plan(ticker):
    """Save the pre-market structured trade plan for a ticker."""
    t = ticker.upper()
    save_trade_plan(
        ticker      = t,
        plan_bias   = request.form.get("plan_bias", ""),
        entry_level = request.form.get("entry_level", ""),
        stop_loss   = request.form.get("stop_loss", ""),
        target_price= request.form.get("target_price", ""),
        user_id     = current_user_id(),
    )
    flash("Pre-market plan saved.", "success")
    return redirect(url_for("stock_detail", ticker=t) + "#plan")


@app.route("/stock/<ticker>/notes", methods=["POST"])
def save_stock_note(ticker):
    """Save trade plan notes for a stock."""
    save_note(ticker.upper(), request.form.get("note_text", ""), current_user_id())
    flash("Notes saved.", "success")
    return redirect(url_for("stock_detail", ticker=ticker.upper()))


@app.route("/api/fib-override/<ticker>", methods=["POST"])
def fib_override(ticker):
    """
    Apply manual Fibonacci anchors for a ticker.
    Accepts: fib_manual_high, fib_manual_low (float, POST form).
    Recomputes all fib levels from the given anchors and saves to DB.
    """
    t = ticker.upper()
    try:
        hi = float(request.form.get("fib_manual_high") or 0)
        lo = float(request.form.get("fib_manual_low")  or 0)
    except (TypeError, ValueError):
        flash("Invalid fib values — enter numeric prices.", "error")
        return redirect(url_for("stock_detail", ticker=t))

    if hi <= lo or hi <= 0 or lo <= 0:
        flash("Swing high must be greater than swing low.", "error")
        return redirect(url_for("stock_detail", ticker=t))

    rng = hi - lo
    from database import get_db
    update_data = {
        "ticker":        t,
        "fib_high":      round(hi, 2),
        "fib_low":       round(lo, 2),
        "fib_236":       round(hi - 0.236 * rng, 2),
        "fib_382":       round(hi - 0.382 * rng, 2),
        "fib_50":        round(hi - 0.500 * rng, 2),
        "fib_618":       round(hi - 0.618 * rng, 2),
        "fib_65":        round(hi - 0.650 * rng, 2),
        "fib_786":       round(hi - 0.786 * rng, 2),
        "fib_mode":      "manual",
        "fib_direction": "bullish",
        "fib_confidence": 10.0,
    }
    try:
        conn = get_db()
        conn.execute("""
            UPDATE stock_data SET
                fib_high      = :fib_high,
                fib_low       = :fib_low,
                fib_236       = :fib_236,
                fib_382       = :fib_382,
                fib_50        = :fib_50,
                fib_618       = :fib_618,
                fib_65        = :fib_65,
                fib_786       = :fib_786,
                fib_mode      = :fib_mode,
                fib_direction = :fib_direction,
                fib_confidence = :fib_confidence
            WHERE ticker = :ticker
        """, update_data)
        conn.commit()
        conn.close()
        flash(f"Manual fib anchors saved for {t}: High ${hi:.2f} / Low ${lo:.2f}", "success")
    except Exception as exc:
        logger.error("fib_override: %s", exc)
        flash("Failed to save fib override.", "error")

    return redirect(url_for("stock_detail", ticker=t))


@app.route("/stock/<ticker>/refresh", methods=["POST"])
def refresh_single(ticker):
    """Refresh and re-score a single ticker."""
    global _single_refresh_active
    t = ticker.upper()

    # ── Per-ticker overlap guard ─────────────────────────────────────────────
    # Prevents a double-click or rapid reload from spawning two simultaneous
    # fetches for the same ticker.  If a refresh is already in progress for
    # this ticker, redirect immediately with a warning.
    with _single_refresh_lock:
        if t in _single_refresh_active:
            logger.warning("refresh_single  ticker=%s  skipped=already_in_progress", t)
            flash(f"Refresh already in progress for {t} — please wait.", "warning")
            referrer = request.referrer or ""
            if "stock/" not in referrer:
                return redirect(url_for("dashboard"))
            return redirect(url_for("stock_detail", ticker=t))
        _single_refresh_active.add(t)

    logger.info("refresh_single  ticker=%s  stage=start", t)
    _existing = get_stock_data(t)
    try:
        fresh  = generate_stock_data(t)
        result = _upsert_or_keep_snapshot(fresh, existing=_existing)
        if result == "updated":
            run_auto_classification(t, current_user_id())
        logger.info(
            "refresh_single  ticker=%s  stage=complete  state=%s  result=%s  "
            "price=%s  ema_20=%s  fib_high=%s",
            t, fresh.get("ticker_state"), result,
            fresh.get("current_price"), fresh.get("ema_20_daily"), fresh.get("fib_high"),
        )
        if result == "stale_kept":
            flash(f"Live data unavailable for {t}. Showing last known data (STALE).", "warning")
        else:
            flash(f"Refreshed {t}.", "success")
    except Exception as exc:
        logger.error(
            "refresh_single  ticker=%s  stage=error  err=%s  "
            "snapshot_price=%s",
            t, exc, _existing.get("current_price") if _existing else None,
            exc_info=True,
        )
        if _existing and _existing.get("current_price"):
            set_ticker_state(t, "stale")
            flash(f"Refresh failed for {t}. Showing last known data.", "warning")
        else:
            set_ticker_state(t, "error")
            flash(f"Refresh failed for {t}. Data unavailable.", "error")
    finally:
        with _single_refresh_lock:
            _single_refresh_active.discard(t)
        logger.debug("refresh_single  ticker=%s  stage=lock_released", t)

    # If we came from the dashboard (missing-ticker row), stay on dashboard
    referrer = request.referrer or ""
    if "stock/" not in referrer:
        return redirect(url_for("dashboard"))
    return redirect(url_for("stock_detail", ticker=t))


@app.route("/stock/<ticker>/setup_type", methods=["POST"])
def set_setup_type(ticker):
    """
    Persist a manual setup type override for a ticker.
    Only updates the setup_type column — leaves all other data intact.
    The override survives refreshes until the user changes it again.
    """
    chosen = request.form.get("setup_type", "").strip()
    all_types = set(SETUP_TYPES) | set(SWING_SETUP_TYPES)
    if chosen in all_types:
        update_setup_type(ticker.upper(), chosen)
        flash(f"Setup type updated to '{chosen}'.", "success")
    else:
        flash("Invalid setup type.", "error")
    return redirect(url_for("stock_detail", ticker=ticker.upper()))


# ---------------------------------------------------------------------------
# Trade Journal routes
# ---------------------------------------------------------------------------

@app.route("/journal")
def journal():
    """Trade journal — full history + summary stats."""
    uid = current_user_id()
    entries = get_all_journal_entries(uid)
    summary = compute_journal_summary(entries)
    edit_entry = None
    edit_id = request.args.get("edit")
    if edit_id:
        try:
            edit_entry = get_journal_entry(int(edit_id), uid)
        except (ValueError, TypeError):
            pass
    today_str     = _et_now().strftime("%Y-%m-%d")
    risk_settings = get_risk_settings(uid)
    return render_template(
        "journal.html",
        entries=entries,
        summary=summary,
        setup_types=SETUP_TYPES + [s for s in SWING_SETUP_TYPES if s not in SETUP_TYPES],
        edit_entry=edit_entry,
        today=today_str,
        risk_settings=risk_settings,
    )


class JournalFormError(ValueError):
    """A journal field the user typed cannot be read as a number."""


# People type prices the way they read them: $182.50, 1,240, 47.90 with a
# stray space. The form has no client-side validation, so all of that arrived
# at a bare float() and returned a 500 error page with the trade unsaved and
# the form cleared.
_MONEY_STRIP = str.maketrans("", "", "$, \t\u00a0")


def _parse_money(raw: str, label: str):
    """A price field as a number, or None when the field was left empty."""
    text = (raw or "").strip().translate(_MONEY_STRIP)
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        raise JournalFormError(
            f"{label} must be a number — {raw.strip()!r} could not be read.")


def _parse_journal_form(form) -> dict:
    """Parse all journal form fields (shared by add and edit routes).

    Raises JournalFormError when a number field cannot be read, so the route
    can say which field and keep the trade unsaved rather than crashing.
    """
    direction   = form.get("direction", "Long")
    entry_price = _parse_money(form.get("entry_price", ""), "Entry price")
    exit_price  = _parse_money(form.get("exit_price", ""), "Exit price")
    pnl_pct, result = compute_pnl(direction, entry_price or 0, exit_price or 0)

    def _int(k, label):
        v = (form.get(k, "") or "").strip().translate(_MONEY_STRIP)
        if not v:
            return None
        try:
            return int(float(v))
        except ValueError:
            raise JournalFormError(
                f"{label} must be a whole number — {form.get(k).strip()!r} "
                f"could not be read.")

    def _float(k, label):
        return _parse_money(form.get(k, ""), label)

    is_aplus = form.get("is_aplus_setup") == "1"

    return dict(
        direction      = direction,
        entry_price    = entry_price if entry_price is not None else 0,
        exit_price     = exit_price  if exit_price  is not None else 0,
        shares         = _int("shares", "Shares"),
        setup_type     = form.get("setup_type", ""),
        momentum_score = _int("momentum_score", "Momentum score"),
        pnl_pct        = pnl_pct,
        result         = result,
        notes          = form.get("notes", ""),
        trade_mode     = form.get("trade_mode") or None,
        option_side    = form.get("option_side") or None,
        option_premium = _float("option_premium", "Option premium"),
        contracts      = _int("contracts", "Contracts"),
        stop_price     = _float("stop_price", "Stop price"),
        is_aplus_setup = is_aplus,
    )


@app.route("/journal/add", methods=["POST"])
def journal_add():
    """Add a new journal entry."""
    uid = current_user_id()
    try:
        f = _parse_journal_form(request.form)
    except JournalFormError as exc:
        flash(str(exc), "warning")
        return redirect(url_for("journal"))
    add_journal_entry(
        ticker         = request.form.get("ticker", "").upper(),
        trade_date     = request.form.get("trade_date", _et_now().strftime("%Y-%m-%d")),
        user_id        = uid,
        **f,
    )
    pnl_pct = f["pnl_pct"]
    result  = f["result"]

    # Auto-lock check after adding a trade
    today_str     = _et_now().strftime("%Y-%m-%d")
    risk_settings = get_risk_settings(uid)
    today_entries = get_journal_entries_for_date(today_str, uid)
    daily_session = get_daily_session(today_str, uid)
    lock_update   = check_auto_lock(today_entries, risk_settings, daily_session)
    if lock_update:
        lock_daily_session(lock_update["lock_reason"], today_str, uid)
        flash(f"⚠ {lock_update['lock_reason']} — Trading locked for today.", "warning")

    flash(f"Trade logged — {result} ({'+' if pnl_pct >= 0 else ''}{pnl_pct:.2f}%).", "success")
    return redirect(url_for("journal"))


@app.route("/journal/<int:entry_id>/edit", methods=["POST"])
def journal_edit(entry_id):
    """Update an existing journal entry."""
    try:
        f = _parse_journal_form(request.form)
    except JournalFormError as exc:
        flash(str(exc), "warning")
        return redirect(url_for("journal"))
    update_journal_entry(
        entry_id   = entry_id,
        ticker     = request.form.get("ticker", "").upper(),
        trade_date = request.form.get("trade_date", ""),
        user_id    = current_user_id(),
        **f,
    )
    flash("Trade updated.", "success")
    return redirect(url_for("journal"))


@app.route("/journal/<int:entry_id>/delete", methods=["POST"])
def journal_delete(entry_id):
    """Delete a journal entry."""
    delete_journal_entry(entry_id, current_user_id())
    flash("Trade removed.", "info")
    return redirect(url_for("journal"))


# ---------------------------------------------------------------------------
# Risk Settings & Daily Session routes
# ---------------------------------------------------------------------------

@app.route("/risk", methods=["GET", "POST"])
def risk_settings():
    """Risk settings page — account size, risk %, trade limits, trading mode."""
    uid           = current_user_id()
    today_str     = _et_now().strftime("%Y-%m-%d")
    daily_session = get_daily_session(today_str, uid)
    today_entries = get_journal_entries_for_date(today_str, uid)
    trades_today  = len(today_entries)
    losses_today  = sum(1 for e in today_entries if e.get("result") == "Loss")

    if request.method == "POST":
        action = request.form.get("action", "save")

        if action == "unlock":
            unlock_daily_session(today_str, uid)
            flash("Trading unlocked for today.", "success")
            return redirect(url_for("risk_settings"))

        # Save risk settings — validate numerics before storing
        def _clamp_float(key, default, lo, hi):
            try:
                v = float(request.form.get(key, default))
                return str(max(lo, min(hi, v)))
            except (ValueError, TypeError):
                return str(default)

        def _clamp_int(key, default, lo, hi):
            try:
                v = int(float(request.form.get(key, default)))
                return str(max(lo, min(hi, v)))
            except (ValueError, TypeError):
                return str(default)

        uid = current_user_id()
        tm = request.form.get("trading_mode", "SWING TRADE")
        if tm not in ("DAY TRADE", "SWING TRADE"):
            tm = "SWING TRADE"
        set_user_setting(uid, "trading_mode",       tm)
        set_user_setting(uid, "account_size",       _clamp_float("account_size",       "10000", 0, 10_000_000))
        set_user_setting(uid, "risk_pct",           _clamp_float("risk_pct",           "1.0",   0.1, 10))
        set_user_setting(uid, "max_trades_per_day", _clamp_int(  "max_trades_per_day", "3",     1,   20))
        set_user_setting(uid, "max_daily_loss_pct", _clamp_float("max_daily_loss_pct", "3.0",   0.1, 20))
        set_user_setting(uid, "stop_after_2_losses",
                         "1" if request.form.get("stop_after_2_losses") else "0")
        flash("Risk settings saved.", "success")
        return redirect(url_for("risk_settings"))

    risk_s = get_risk_settings(uid)
    discipline = compute_discipline_score(
        today_entries, risk_s, bool(daily_session.get("locked"))
    )
    return render_template(
        "risk_settings.html",
        risk_settings=risk_s,
        daily_session=daily_session,
        discipline=discipline,
        trades_today=trades_today,
        losses_today=losses_today,
        today=today_str,
    )


@app.route("/risk/trading-mode", methods=["POST"])
def set_trading_mode():
    """AJAX: Switch DAY TRADE / SWING TRADE mode. Returns JSON."""
    mode = request.json.get("mode", "SWING TRADE") if request.is_json else request.form.get("mode", "SWING TRADE")
    if mode in ("DAY TRADE", "SWING TRADE"):
        set_user_setting(current_user_id(), "trading_mode", mode)
        return jsonify({"ok": True, "mode": mode})
    return jsonify({"ok": False, "error": "invalid mode"}), 400


# ---------------------------------------------------------------------------
# Watchlist management routes
# ---------------------------------------------------------------------------

def _wl_next():
    """Redirect back to the submitting page via a safe relative `next` form
    field (e.g. the Watchlists settings view), defaulting to the Setups
    scanner. Backward-compatible: callers that don't send `next` get dashboard."""
    nxt = request.form.get("next", "")
    if nxt.startswith("/") and not nxt.startswith("//"):
        return redirect(nxt)
    return redirect(url_for("dashboard"))


def _owned_watchlist(wl_id: int):
    """Resolve a watchlist only when it belongs to the signed-in user."""
    watchlist = get_watchlist_by_id(wl_id)
    if watchlist and watchlist.get("user_id") == current_user_id():
        return watchlist
    return None


def _board_quotes(tickers, stock_data, today=None):
    """What each card on the Watchlists board shows beside the ticker.

    The last stored price and its move against the previous close, and the
    days to earnings when they are two weeks out or less. These are the
    stored values the rest of the app reads, not a fresh quote, and the card
    says so on hover.
    """
    from datetime import date as _date
    today = today or _date.today()
    out = {}
    for t in tickers or []:
        row = stock_data.get(t) or {}
        price, prev = row.get("current_price"), row.get("prev_close")
        chg = None
        try:
            if price is not None and prev:
                chg = (float(price) / float(prev) - 1) * 100
        except (TypeError, ValueError, ZeroDivisionError):
            chg = None
        er_days = None
        try:
            er = str(row.get("earnings_date") or "")[:10]
            if er:
                d = (_date.fromisoformat(er) - today).days
                er_days = d if 0 <= d <= 14 else None
        except ValueError:
            er_days = None
        def _int(v):
            try:
                return int(v)
            except (TypeError, ValueError):
                return None
        rvol = row.get("rel_volume")
        try:
            rvol = float(rvol) if rvol is not None else None
        except (TypeError, ValueError):
            rvol = None
        setup_type = (row.get("setup_type") or "").strip()
        out[t] = {"price": price, "chg": chg, "er_days": er_days,
                  "as_of": row.get("last_updated"),
                  # What the scanner saw, for the automatic lists.
                  "setup": _int(row.get("setup_score")),
                  "catalyst": _int(row.get("catalyst_score")),
                  "setup_type": "" if setup_type.lower() in ("no setup", "none") else setup_type,
                  "bias": (row.get("trade_bias") or "").strip(),
                  "rvol": rvol,
                  # For the ticker mark: company logo, its name, and a colour
                  # of its own for the monogram when there's no logo.
                  "name": (row.get("company_name") or "").strip(),
                  "logo": (row.get("company_logo_url") or "").strip()
                          or (_mkt.logo_url(t) if _mkt is not None else ""),
                  "hue": sum(ord(ch) * (i + 7) for i, ch in enumerate(t)) * 37 % 360}
    return out


def _scanner_rows(tickers, quotes):
    """An automatic list's tickers, strongest setup first, then by name."""
    def key(t):
        q = quotes.get(t) or {}
        return (-(q.get("setup") if q.get("setup") is not None else -1), t)
    return sorted(tickers or [], key=key)


def _zone_preload(tickers, quotes) -> dict:
    """Use shared intrinsic badges and retain legacy research context during loading."""
    from flask import has_request_context
    from thesis import restate_zone
    import valuation_view
    tickers = list(tickers or [])
    user_id = current_user_id() if has_request_context() else None
    answers = valuation_view.resolve(user_id, tickers, quotes)
    out = {t: valuation_view.as_badge_zone(a) for t, a in answers.items() if a.get("badge")}
    missing = [t for t in tickers if t not in out]
    _load_value_zones(missing)
    for t in missing:
        zone = _value_zones_cached(t)
        if not (zone or {}).get("available"):
            continue
        price = (quotes.get(t) or {}).get("price")
        if isinstance(price, (int, float)) and price > 0:
            zone = restate_zone(zone, float(price))
        out[t] = valuation_view.research_zone(zone)
    return out


@app.route("/watchlists")
def watchlists_page():
    """Watchlists settings — create / rename / activate / delete lists and
    add / remove tickers. Reuses the existing watchlist store and the existing
    POST routes; no new data logic."""
    uid       = current_user_id()
    all_wls   = get_all_watchlists(uid)
    active_id = get_active_wl_id()
    # The scanner's five lists live on the Setup Pipeline page; this page is
    # the investor's own lists. If the active list is a scanner list, show
    # the first personal list here (the active list itself is unchanged).
    scanner_wls = [w for w in all_wls if w["name"] in DEFAULT_WATCHLISTS]
    all_wls = [w for w in all_wls if w["name"] not in DEFAULT_WATCHLISTS]
    if all_wls and not any(w["id"] == active_id for w in all_wls):
        active_id = all_wls[0]["id"]
    wl_counts = {}
    for w in all_wls:
        try:
            wl_counts[w["id"]] = len(get_watchlist_stocks(w["id"]) or [])
        except Exception:
            wl_counts[w["id"]] = 0
    active_tickers = get_watchlist_stocks(active_id) if active_id else []
    active_wl      = get_watchlist_by_id(active_id) if active_id else None
    active_structure = get_watchlist_structure(active_id) if active_id else {"sections": [], "unsectioned": []}
    can_organize = bool(active_wl and active_wl.get("name") not in DEFAULT_WATCHLISTS)
    stock_data     = {row["ticker"]: row for row in get_all_stock_data()}
    board_quotes   = _board_quotes(active_tickers, stock_data)
    import intrinsic_research
    intrinsic_points = intrinsic_research.portfolio_view(active_tickers, uid, quotes=board_quotes)
    price_alerts   = get_price_alerts(uid)
    for alert in price_alerts:
        quote = stock_data.get(alert["ticker"], {})
        current = quote.get("current_price")
        alert["current_price"] = current
        alert["triggered"] = bool(alert.get("triggered_at")) or bool(
            alert["enabled"] and alert.get("discount_bps") is None and current is not None and
            ((alert["direction"] == "above" and current >= alert["target_price"]) or
             (alert["direction"] == "below" and current <= alert["target_price"]))
        )
        # An alert reads as a present-tense claim — "NVDA is above your
        # target" — and it was computed from whatever price the table held,
        # which can be a Friday close being looked at on a Sunday. The
        # crossing is real; when it happened is the part that was missing.
        try:
            import quote_provenance as _qp
            alert["quote"] = _qp.describe(dict(quote))
        except Exception as exc:
            logger.debug("watchlists: alert provenance unavailable: %s", exc)
            alert["quote"] = None
    return render_template(
        "watchlists.html",
        all_wls=all_wls, active_id=active_id, active_wl=active_wl,
        wl_counts=wl_counts, active_tickers=active_tickers,
        active_structure=active_structure, can_organize=can_organize,
        price_alerts=price_alerts, personal_watchlists=PERSONAL_WATCHLISTS,
        board_quotes=board_quotes, intrinsic_points=intrinsic_points,
        scanner_rows=_scanner_rows(active_tickers, board_quotes) if not can_organize else [],
        automatic_watchlists=DEFAULT_WATCHLISTS,
        pipeline_status=_pipeline_status(scanner_wls),
    )


# ── Setup Pipeline: the scanner's five lists as lanes, best to worst ───────
PIPELINE_LANES = (("A+ READY", "ready", "A+ Ready", "Score and confirmation are there"),
                  ("SETUPS FORMING", "forming", "Setups Forming", "Close — waiting on a level or a trigger"),
                  ("TREND WATCH", "trend", "Trend Watch", "In a trend, no entry yet"),
                  ("EXTENDED / CHASE ZONE", "extended", "Extended", "Already ran — wait for a pullback"),
                  ("AVOID / BLOCKED", "avoid", "Avoid", "Broken structure or blocked by a rule"))


def _pipeline_status(scanner_wls) -> dict:
    """Ticker → {lane key, label} across the scanner lists (best lane wins)."""
    out = {}
    names = {name: (key, label) for name, key, label, _ in PIPELINE_LANES}
    order = [n for n, *_ in PIPELINE_LANES]
    for w in sorted(scanner_wls or [], key=lambda w: order.index(w["name"]) if w["name"] in order else 99):
        key, label = names.get(w["name"], (None, None))
        if not key:
            continue
        try:
            for t in get_watchlist_stocks(w["id"]) or []:
                out.setdefault(t, {"lane": key, "label": label})
        except Exception:
            continue
    return out


@app.route("/pipeline")
def setup_pipeline():
    """The scanner's lists side by side, best lane on the left. Tickers that
    changed lane since this user last opened the page are marked."""
    import json as _json
    uid = current_user_id()
    wls = {w["name"]: w for w in get_all_watchlists(uid)}
    stock_data = {row["ticker"]: row for row in get_all_stock_data()}
    rank = {key: i for i, (_n, key, _l, _w) in enumerate(PIPELINE_LANES)}
    try:
        seen = _json.loads(get_user_setting(uid, "pipeline_seen", "{}") or "{}")
    except (TypeError, ValueError):
        seen = {}
    lanes, now_seen, all_t = [], {}, []
    for name, key, label, why in PIPELINE_LANES:
        w = wls.get(name)
        tickers = get_watchlist_stocks(w["id"]) if w else []
        quotes = _board_quotes(tickers, stock_data)
        rows = []
        for t in _scanner_rows(tickers, quotes):
            if t in now_seen:  # already shown in a better lane
                continue
            prev = seen.get(t)
            move = None
            if seen and prev is None:
                move = "new"
            elif prev in rank and prev != key:
                move = "up" if rank[prev] > rank[key] else "down"
            rows.append({"ticker": t, "q": quotes.get(t) or {}, "move": move, "from": prev})
            now_seen.setdefault(t, key)
            all_t.append(t)
        lanes.append({"name": name, "key": key, "label": label, "why": why, "rows": rows,
                      "id": w["id"] if w else None})
    try:
        set_user_setting(uid, "pipeline_seen", _json.dumps(now_seen))
    except Exception as exc:
        logger.debug("pipeline seen: %s", exc)
    moved = sum(1 for l in lanes for r in l["rows"] if r["move"] in ("up", "down"))
    return render_template("pipeline.html", lanes=lanes, moved=moved, first_visit=not seen,
                           zone_preload=_zone_preload(all_t[:80], {}), total=len(all_t))


@app.route("/watchlists/<int:wl_id>/sections/create", methods=["POST"])
def watchlist_section_create(wl_id):
    if not _owned_watchlist(wl_id):
        return ("Not found", 404)
    name = request.form.get("name", "").strip()[:40]
    if not name:
        flash("Enter a section name such as Foundation, Growth, or Safe Haven.", "error")
    else:
        try:
            create_watchlist_section(wl_id, name)
            flash(f"Section '{name}' created.", "success")
        except Exception:
            flash("That section name already exists in this watchlist.", "error")
    session["active_wl_id"] = wl_id
    return redirect(url_for("watchlists_page") + "#organize-watchlist")


@app.route("/watchlists/<int:wl_id>/sections/<int:section_id>/rename", methods=["POST"])
def watchlist_section_rename(wl_id, section_id):
    if not _owned_watchlist(wl_id):
        return ("Not found", 404)
    name = request.form.get("name", "").strip()[:40]
    if name:
        try:
            rename_watchlist_section(section_id, wl_id, name)
            flash(f"Section renamed to '{name}'.", "success")
        except Exception:
            flash("That section name is already used.", "error")
    session["active_wl_id"] = wl_id
    return redirect(url_for("watchlists_page") + "#organize-watchlist")


@app.route("/watchlists/<int:wl_id>/sections/<int:section_id>/delete", methods=["POST"])
def watchlist_section_delete(wl_id, section_id):
    if not _owned_watchlist(wl_id):
        return ("Not found", 404)
    delete_watchlist_section(section_id, wl_id)
    session["active_wl_id"] = wl_id
    flash("Section removed. Its tickers are now in Unsorted.", "info")
    return redirect(url_for("watchlists_page") + "#organize-watchlist")


@app.route("/watchlists/<int:wl_id>/ticker/<ticker>/section", methods=["POST"])
def watchlist_ticker_section(wl_id, ticker):
    if not _owned_watchlist(wl_id):
        return ("Not found", 404)
    section_id = request.form.get("section_id") or None
    if move_watchlist_ticker(wl_id, ticker, section_id):
        flash(f"Moved {ticker.upper()}.", "success")
    else:
        flash("That ticker or section could not be found.", "error")
    session["active_wl_id"] = wl_id
    return redirect(url_for("watchlists_page") + "#organize-watchlist")


@app.route("/watchlists/<int:wl_id>/reorder", methods=["POST"])
def watchlist_reorder(wl_id):
    if not _owned_watchlist(wl_id):
        return jsonify({"ok": False, "error": "watchlist not found"}), 404
    payload = request.get_json(silent=True) or {}
    groups = payload.get("groups")
    if not isinstance(groups, list) or len(groups) > 100:
        return jsonify({"ok": False, "error": "invalid order payload"}), 400
    try:
        save_watchlist_order(wl_id, groups)
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "invalid order payload"}), 400
    session["active_wl_id"] = wl_id
    return jsonify({"ok": True})


@app.route("/price-alerts/create", methods=["POST"])
def price_alert_create():
    ticker = request.form.get("ticker", "").strip().upper()
    direction = request.form.get("direction", "above").strip().lower()
    try:
        target = float(request.form.get("target_price", ""))
    except (TypeError, ValueError):
        target = 0
    if not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,9}", ticker):
        flash("Enter a valid ticker symbol.", "error")
    elif direction not in ("above", "below") or target <= 0 or target > 10_000_000:
        flash("Enter a valid alert direction and target price.", "error")
    else:
        try:
            create_price_alert(current_user_id(), ticker, direction, round(target, 4))
            flash(f"Price alert created for {ticker}.", "success")
        except Exception:
            flash("That exact price alert already exists.", "error")
    return redirect(url_for("watchlists_page") + "#price-alerts")


def _price_alert_json(a: dict) -> dict:
    return {"id": a["id"], "ticker": a["ticker"], "direction": a["direction"],
            "price": float(a["target_price"]), "enabled": bool(a["enabled"]),
            "triggered_at": a.get("triggered_at"), "triggered_price": a.get("triggered_price"),
            "note": a.get("note") or "", "source": a.get("source") or ""}


@app.route("/api/alerts/price", methods=["GET", "POST"])
def api_price_alerts():
    """Chart price alerts: list (optionally for one ticker) or create one.

    POST {ticker, price, note?, drawing_id?, current?}. The direction comes
    from where price is now (the client's current price, else the live
    quote): an alert at a line fires when price reaches that line.
    """
    uid = current_user_id()
    if request.method == "GET":
        t = (request.args.get("ticker") or "").strip().upper()
        rows = [a for a in get_price_alerts(uid) if not t or a["ticker"] == t]
        return jsonify({"ok": True, "alerts": [_price_alert_json(a) for a in rows]})
    import price_alert_engine as pae
    body = request.get_json(silent=True) or {}
    ticker = str(body.get("ticker") or "").strip().upper()
    try:
        price = float(body.get("price"))
    except (TypeError, ValueError):
        price = 0.0
    if not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,9}", ticker):
        return jsonify({"ok": False, "error": "Enter a valid ticker"}), 400
    if not (0 < price < 10_000_000):
        return jsonify({"ok": False, "error": "Enter a valid price"}), 400
    existing = get_price_alerts(uid)
    if sum(1 for a in existing if a["enabled"]) >= pae.MAX_PER_USER:
        return jsonify({"ok": False, "error": f"You have {pae.MAX_PER_USER} active alerts — delete some first"}), 400
    current = None
    try:
        current = float(body.get("current")) if body.get("current") not in (None, "") else None
    except (TypeError, ValueError):
        current = None
    if current is None and _MKT_AVAILABLE:
        try:
            current = float((_mkt.live_quotes([ticker]).get(ticker) or {}).get("price") or 0) or None
        except Exception:
            current = None
    direction = pae.direction_for(price, current)
    target = round(price, 4)
    note = str(body.get("note") or "")[:120]
    drawing_id = str(body.get("drawing_id") or "")[:40]
    from database import get_db
    from zoneinfo import ZoneInfo
    conn = get_db()
    try:
        # Same line again: re-arm the old alert instead of failing on UNIQUE.
        conn.execute("DELETE FROM price_alerts WHERE user_id=? AND ticker=? AND direction=? AND target_price=?",
                     (uid, ticker, direction, target))
        cur = conn.execute(
            "INSERT INTO price_alerts (user_id, ticker, direction, target_price, enabled, created_at, note, source, drawing_id) "
            "VALUES (?, ?, ?, ?, 1, ?, ?, 'chart', ?)",
            (uid, ticker, direction, target, datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d %I:%M %p"),
             note, drawing_id), returning_id=True)
        conn.commit()
        new_id = cur.lastrowid
    finally:
        conn.close()
    return jsonify({"ok": True, "alert": {"id": new_id, "ticker": ticker, "direction": direction, "price": target,
                                          "enabled": True, "triggered_at": None, "note": note, "source": "chart"}})


@app.route("/api/alerts/price/<int:alert_id>", methods=["DELETE"])
def api_price_alert_delete(alert_id):
    delete_price_alert(alert_id, current_user_id())
    return jsonify({"ok": True})


@app.route("/price-alerts/<int:alert_id>/toggle", methods=["POST"])
def price_alert_toggle(alert_id):
    enabled = request.form.get("enabled") == "1"
    set_price_alert_enabled(alert_id, current_user_id(), enabled)
    flash("Price alert resumed." if enabled else "Price alert paused.", "success")
    return redirect(url_for("watchlists_page") + "#price-alerts")


@app.route("/price-alerts/<int:alert_id>/delete", methods=["POST"])
def price_alert_delete(alert_id):
    delete_price_alert(alert_id, current_user_id())
    flash("Price alert deleted.", "info")
    return redirect(url_for("watchlists_page") + "#price-alerts")


@app.route("/watchlists/activate/<int:wl_id>", methods=["POST"])
def watchlist_activate(wl_id):
    """Switch the active watchlist (stored in session)."""
    if not _owned_watchlist(wl_id):
        return ("Not found", 404)
    session["active_wl_id"] = wl_id
    return _wl_next()


@app.route("/watchlists/create", methods=["POST"])
def watchlist_create():
    """Create a new named watchlist."""
    name = request.form.get("name", "").strip()[:50]
    if name:
        try:
            new_id = create_watchlist(name, current_user_id())
            session["active_wl_id"] = new_id
            flash(f"Watchlist '{name}' created.", "success")
        except Exception:
            flash("A watchlist with that name already exists.", "error")
    else:
        flash("Please enter a watchlist name.", "error")
    return _wl_next()


@app.route("/watchlists/rename/<int:wl_id>", methods=["POST"])
def watchlist_rename(wl_id):
    """Rename an existing watchlist."""
    if not _owned_watchlist(wl_id):
        return ("Not found", 404)
    name = request.form.get("name", "").strip()[:50]
    if name:
        try:
            rename_watchlist(wl_id, name)
            flash(f"Watchlist renamed to '{name}'.", "success")
        except Exception:
            flash("That name is already taken.", "error")
    return _wl_next()


@app.route("/watchlists/delete/<int:wl_id>", methods=["POST"])
def watchlist_delete(wl_id):
    """Delete a watchlist. Refuses to delete the last one."""
    uid     = current_user_id()
    if not _owned_watchlist(wl_id):
        return ("Not found", 404)
    all_wls = get_all_watchlists(uid)
    if len(all_wls) <= 1:
        flash("Cannot delete the last watchlist.", "error")
        return _wl_next()
    delete_watchlist(wl_id)
    # If the deleted list was active, fall back to the first remaining list
    if session.get("active_wl_id") == wl_id:
        remaining = get_all_watchlists(uid)
        if remaining:
            session["active_wl_id"] = remaining[0]["id"]
    flash("Watchlist deleted.", "info")
    return _wl_next()


@app.route("/stock/<ticker>/watchlists", methods=["POST"])
def stock_set_watchlists(ticker):
    """Update which watchlists a stock belongs to (from the detail page)."""
    t = ticker.upper()
    raw_ids    = request.form.getlist("watchlist_ids")
    wl_ids     = [int(i) for i in raw_ids if i.isdigit()]
    set_ticker_watchlists(t, wl_ids, current_user_id())
    flash("Watchlist assignment updated.", "success")
    return redirect(url_for("stock_detail", ticker=t))


@app.route("/stock/<ticker>/auto_classify", methods=["POST"])
def toggle_auto_classify(ticker):
    """Toggle the auto-classification flag for a ticker."""
    t       = ticker.upper()
    enabled = request.form.get("auto_classify") == "1"
    set_auto_classify(t, enabled)
    if enabled:
        # Run classification immediately so the user sees the result
        run_auto_classification(t, current_user_id())
        flash(f"Auto-classification ON for {t}. Stock moved to its recommended list.", "success")
    else:
        flash(f"Auto-classification OFF for {t}. You control the watchlist placement.", "info")
    return redirect(url_for("stock_detail", ticker=t))


# ---------------------------------------------------------------------------
# JSON API
# ---------------------------------------------------------------------------

@app.route("/quick")
def quick_mode():
    """Legacy Execution page — merged into SETUPS (the swing scanner is the one
    primary setups view). Kept as a permanent redirect so old links still work.
    quick.html is retained in the repo but no longer served."""
    return redirect(url_for("dashboard"))


@app.route("/terminal")
def terminal():
    """Tradestaar Elite terminal — tape, watchlist, chart, ticket and positions.

    View/layout only. Reuses the exact same existing data sources as quick_mode
    (get_watchlist_stocks / get_all_stock_data / annotate / rank_stocks /
    _get_mkt_ctx / _get_schwab_data). No new API calls, no logic changes.
    """
    wl_id     = get_active_wl_id()
    active_wl = get_watchlist_by_id(wl_id) if wl_id else None
    watchlist = get_watchlist_stocks(wl_id) if wl_id else []

    # Seed a starter watchlist the first time the Terminal is opened empty.
    # Reuses the SAME onboarding path as /watchlist/add (Execution) — no new
    # write logic. Runs once (membership is added immediately, so it won't
    # re-seed on subsequent loads). Only for a first-time user whose one list
    # is empty: an empty list picked from the Terminal's switcher (AVOID,
    # a new list) must stay empty, not fill up with eight starter stocks.
    if wl_id and not watchlist and len(_terminal_watchlists()) <= 1:
        for t in ("SPY", "QQQ", "NVDA", "TSLA", "AAPL", "AMD", "MSFT", "SMH"):
            try:
                add_ticker_to_watchlist(wl_id, t)
                upsert_loading_placeholder(t)
                threading.Thread(target=_onboard_ticker_bg, args=(t, current_user_id()),
                                 daemon=True, name=f"seed-{t}").start()
            except Exception as _se:
                logger.debug("terminal seed %s failed: %s", t, _se)
        watchlist = get_watchlist_stocks(wl_id)

    _trade_mode = get_setting("trading_mode") or "SWING TRADE"
    all_data = get_all_stock_data()
    data_map = {s["ticker"]: s for s in all_data}

    if watchlist:
        auto_refresh_stale_closes(
            watchlist, data_map=data_map, user_id=current_user_id()
        )
    # First paint uses the shared live feed's price and previous close, not
    # the stored row, which can be a session behind.
    if watchlist and _MKT_AVAILABLE:
        try:
            import stock_page as _sp
            _live = _mkt.live_quotes(watchlist) or {}
            for _t, _q in _live.items():
                if _t in data_map and _q.get("price"):
                    _sp.overlay_live(data_map[_t], {"price": round(float(_q["price"]), 2),
                                                    "change_pct": _q.get("change_pct"),
                                                    "prev_close": _q.get("prev_close"),
                                                    "source": _q.get("source") or ""})
        except Exception as _lo:
            logger.debug("terminal live overlay: %s", _lo)
    stocks  = [annotate(data_map[t], trade_mode=_trade_mode) for t in watchlist if t in data_map]
    ranked  = rank_stocks(stocks)
    # The left rail follows the user's saved watchlist order. Ranking remains
    # available for the setups panel without silently rearranging the list.
    valid   = [s for s in stocks if s.get("trade_bias") != "Avoid"]
    valid_map = {s["ticker"]: s for s in valid}
    saved_structure = get_watchlist_structure(wl_id) if wl_id else {"sections": [], "unsectioned": []}
    terminal_groups = []
    grouped_tickers = set()
    for section in saved_structure["sections"]:
        group_stocks = [valid_map[t] for t in section["tickers"] if t in valid_map]
        grouped_tickers.update(s["ticker"] for s in group_stocks)
        if group_stocks:
            terminal_groups.append({"name": section["name"], "stocks": group_stocks})
    ungrouped = [valid_map[t] for t in saved_structure["unsectioned"] if t in valid_map]
    grouped_tickers.update(s["ticker"] for s in ungrouped)
    ungrouped.extend(s for s in valid if s["ticker"] not in grouped_tickers)
    if ungrouped:
        terminal_groups.append({"name": "Unsorted" if saved_structure["sections"] else "", "stocks": ungrouped})

    mkt_ctx = _get_mkt_ctx()

    # Win rate — from the same Journal store the Journal tab uses (None if no
    # logged trades → template shows a NOT WIRED badge).
    win_rate = None
    try:
        _uid = session.get("user_id") or 1
        win_rate = compute_journal_summary(get_all_journal_entries(_uid)).get("win_rate")
    except Exception as _we:
        logger.debug("terminal win_rate failed: %s", _we)

    # Account snapshot across every connected brokerage — Schwab direct, the
    # rest through SnapTrade. The Positions panel below merges them, so each
    # account carries the broker it came from.
    acct = None
    try:
        uid = current_user_id()
        combined = _get_portfolio_data(uid)
        acct = combined if combined.get("connected") else None
    except Exception as _ae:
        logger.debug("terminal: account fetch skipped: %s", _ae)
    # Today's Setups panel — top 3 by grade then swing score (display only)
    tradeable = [
        s for s in ranked
        if (s.get("entry_zone_display") or "—") != "—" and s.get("stop_level")
    ]
    today_setups = sorted(
        tradeable,
        key=lambda s: (_ugrade_info(s.get("swing_grade"))[1], s.get("swing_score") or 0),
        reverse=True,
    )[:3]

    # Whether the tape is moving or frozen is the first thing the page has to
    # say, so the session is rendered into the status line rather than left to
    # the first poll to discover.
    _session = market_session_now()

    # The chart always has a symbol. An empty list (no longer auto-seeded once
    # the user has several) or a list whose rows haven't loaded yet would
    # otherwise leave the chart on "No symbol" with nothing to tap.
    if valid:
        chart_symbol = valid[0]["ticker"]
    elif watchlist:
        chart_symbol = watchlist[0]
    else:
        chart_symbol = "SPY"
    # /terminal?ticker=NVDA (from a price alert, the chart grid, a link) opens
    # that symbol even when it isn't in the active list.
    requested_symbol = (request.args.get("ticker") or "").strip().upper()
    if not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,9}", requested_symbol):
        requested_symbol = ""
    if requested_symbol:
        chart_symbol = requested_symbol
    # Get every watchlist name's earnings markers ready in the background, so
    # they're there the moment a ticker opens on the chart.
    try:
        prewarm_chart_earnings([chart_symbol] + list(watchlist or [])[:40])
    except Exception as exc:
        logger.debug("prewarm earnings: %s", exc)

    return render_template(
        "terminal.html",
        requested_symbol=requested_symbol,
        stocks=valid,
        watchlist_count=len(watchlist),
        chart_symbol=chart_symbol,
        active_wl=active_wl,
        all_wls=_terminal_watchlists(),
        terminal_groups=terminal_groups,
        orb_session=get_orb_session_banner(),
        mkt=mkt_ctx,
        acct=acct,
        win_rate=win_rate,
        today_setups=today_setups,
        market_session=_session,
        market_session_label=_session_label(_session),
        # get_market_tape returns stale items rather than blocking the page,
        # so a frozen tape scrolled exactly like a moving one. The status line
        # says so past a minute.
        tape_age_seconds=_tape_age(),
    )


def _terminal_watchlists() -> list:
    """The signed-in user's lists, with how many symbols each holds, for the
    Terminal's switcher (so an empty list is visible before you pick it).
    Never raises."""
    try:
        wls = get_all_watchlists(current_user_id())
        for w in wls:
            try:
                w["count"] = len(get_watchlist_stocks(w["id"]))
            except Exception:
                w["count"] = None
        return wls
    except Exception as exc:
        logger.debug("terminal watchlists: %s", exc)
        return []


def _tape_age() -> float | None:
    """Age of the cached index tape in seconds, or None. Never raises."""
    try:
        return _mkt.tape_age_seconds() if _MKT_AVAILABLE else None
    except Exception:
        return None


# Terminal chart candle series — reuses the SAME price feed the watchlist /
# execution engine uses. Candle interval and visible history range are separate
# controls, matching professional charting conventions. The legacy tf mapping
# remains supported for sparklines and older clients.
_TERMINAL_TF_MAP = {
    "1D":  ("5m",  "1d"),
    "1W":  ("30m", "5d"),
    "1M":  ("1d",  "1mo"),
    "3M":  ("1d",  "3mo"),
    "1Y":  ("1d",  "1y"),
    "ALL": ("1d", "10y"),
}
_TERMINAL_INTERVALS = {
    "1m": {"fetch": "1m", "ranges": ("1d", "5d"), "default": "1d"},
    "5m": {"fetch": "5m", "ranges": ("1d", "5d", "1mo"), "default": "5d"},
    "15m": {"fetch": "15m", "ranges": ("1d", "5d", "1mo"), "default": "5d"},
    "1h": {"fetch": "1h", "ranges": ("5d", "1mo", "3mo", "1y"), "default": "1mo"},
    "4h": {"fetch": "1h", "ranges": ("5d", "1mo", "3mo", "1y"), "default": "3mo"},
    "1d": {"fetch": "1d", "ranges": ("1mo", "3mo", "6mo", "1y", "2y", "5y", "10y", "max"), "default": "1y"},
    # Weekly and monthly candles are built from the daily bars (same source,
    # same "today" candle as 1D) instead of a separate weekly feed.
    "1w": {"fetch": "1d", "ranges": ("1y", "2y", "5y", "10y", "max"), "default": "5y"},
    "1mo": {"fetch": "1d", "ranges": ("5y", "10y", "max"), "default": "max"},
}
_TERMINAL_CANDLE_CACHE: dict = {}  # (ticker, interval, range, session) -> {"ts", "ttl", "bars", ...}
# The cache was never trimmed: every symbol x interval x range stayed in memory
# for the life of the worker. A full-history chart is ~12k bars (~5 MB), so a
# session clicking through a 120-stock list pushed workers past Render's
# memory limit and the app restarted ("crashed"). Keep it bounded.
_CANDLE_CACHE_MAX_BARS = 120_000
_CANDLE_CACHE_MAX_ENTRIES = 300
_CANDLE_CACHE_LOCK = threading.Lock()


def _candle_cache_get(key, ttl: float):
    with _CANDLE_CACHE_LOCK:
        entry = _TERMINAL_CANDLE_CACHE.get(key)
        if not entry:
            return None
        if _time.time() - entry["ts"] >= ttl:
            _TERMINAL_CANDLE_CACHE.pop(key, None)
            return None
        # Most recently used goes to the end (dicts keep insertion order).
        _TERMINAL_CANDLE_CACHE[key] = _TERMINAL_CANDLE_CACHE.pop(key)
        return entry


def _candle_cache_put(key, entry: dict) -> None:
    with _CANDLE_CACHE_LOCK:
        _TERMINAL_CANDLE_CACHE.pop(key, None)
        _TERMINAL_CANDLE_CACHE[key] = entry
        now = _time.time()
        for k in [k for k, e in _TERMINAL_CANDLE_CACHE.items() if now - e["ts"] >= e.get("ttl", 300)]:
            _TERMINAL_CANDLE_CACHE.pop(k, None)
        total = sum(len(e.get("bars") or ()) for e in _TERMINAL_CANDLE_CACHE.values())
        while _TERMINAL_CANDLE_CACHE and (total > _CANDLE_CACHE_MAX_BARS
                                          or len(_TERMINAL_CANDLE_CACHE) > _CANDLE_CACHE_MAX_ENTRIES):
            oldest = next(iter(_TERMINAL_CANDLE_CACHE))
            if oldest == key and len(_TERMINAL_CANDLE_CACHE) == 1:
                break
            total -= len(_TERMINAL_CANDLE_CACHE.pop(oldest).get("bars") or ())


# What the Terminal's status pill says for each trading session. One place,
# because the page renders it and the quotes poll re-sends it.
SESSION_LABELS = {
    "pre_market":  "Pre-market",
    "regular":     "Live",
    "after_hours": "After hours",
    "closed":      "At the close",
}


def _session_label(session: str) -> str:
    """The pill text; 8 PM-4 AM on a trading night reads as the 24H session."""
    if session == "closed" and _MKT_AVAILABLE:
        try:
            if _mkt.overnight_window_start() is not None:
                return "Overnight 24H"
        except Exception:
            pass
    return SESSION_LABELS.get(session, "At the close")


@app.route("/api/terminal/quotes")
def api_terminal_quotes():
    """Live prices for the Terminal's tape, watchlist and market chips.

    The Terminal never registered a refresh function, so its tape, its
    watchlist column and its market chips were whatever the page happened to
    be rendered with — frozen from the moment of load, through the open and
    for as long as the tab stayed up. Every number on the busiest page in the
    app was quietly stale.

    This is polled every four seconds, so it does no fetching of its own. It
    kicks the same fire-and-forget background refresh the dashboard uses
    (rate-limited to one run per 45 s, in a thread) and then answers out of
    the database, which is where that refresh lands. A poll is therefore a
    read: no yfinance call is ever waited on inside a request.
    """
    try:
        wl_id = get_active_wl_id()
        watchlist = get_watchlist_stocks(wl_id) if wl_id else []
    except Exception as exc:
        logger.debug("terminal quotes: watchlist unavailable: %s", exc)
        wl_id, watchlist = None, []

    rows = []
    if watchlist:
        try:
            data_map = {d["ticker"]: d for d in (get_all_stock_data() or [])}
            _trigger_exec_state_refresh(wl_id)   # non-blocking; lands next poll
            for ticker in watchlist:
                stock = data_map.get(ticker)
                if not stock:
                    continue
                annotated = annotate(dict(stock))
                rows.append({
                    "ticker": ticker,
                    "price": annotated.get("current_price"),
                    "gap_pct": annotated.get("gap_pct"),
                    "gap_display": annotated.get("gap_display") or "0.00%",
                    "gap_class": annotated.get("gap_class") or "",
                    "bias": annotated.get("trade_bias") or "",
                    # The chart derives the header's percentage itself. Without
                    # the official previous close it used the previous day's
                    # last five-minute bar instead, which misses the closing
                    # auction — so SPY read -0.38% in the header and -0.39%
                    # everywhere else on the same screen.
                    "prev_close": annotated.get("prev_close"),
                    # Per-row provenance. The poll refreshes every row from
                    # the database, and a ticker whose live fetch failed sits
                    # on a stored snapshot — which looked identical in the
                    # rail to one that refreshed a second ago.
                    "live": bool((annotated.get("quote") or {}).get("live")),
                    "as_of": (annotated.get("quote") or {}).get("as_of") or "",
                    "source": (annotated.get("quote") or {}).get("source_name") or "",
                    "quote_note": (annotated.get("quote") or {}).get("caveat") or "",
                })
        except Exception as exc:
            logger.warning("terminal quotes: read failed: %s", exc)

    # Lay the shared live quotes over the database rows: the database is
    # refreshed every ~45 s, the live feed every few seconds.
    if rows and _MKT_AVAILABLE:
        try:
            live = _mkt.live_quotes([r["ticker"] for r in rows])
        except Exception as exc:
            logger.debug("terminal quotes live overlay: %s", exc)
            live = {}
        overnight = False
        try:
            overnight = _mkt.overnight_window_start() is not None
        except Exception:
            overnight = False
        for r in rows:
            q = live.get(r["ticker"])
            if not q or q.get("price") is None:
                continue
            if overnight:
                # Same rule as the chart header (/api/terminal/live): the newer
                # of the shared quote and the overnight ATS print. Without it
                # the header read SPY 757.27 while its own row read 757.67.
                q = _newer_overnight_print(r["ticker"], q)
            r["price"] = round(float(q["price"]), 2)
            if q.get("prev_close"):
                r["prev_close"] = q["prev_close"]
            if q.get("change_pct") is not None:
                r["gap_pct"] = q["change_pct"]
                r["gap_display"] = f"{q['change_pct']:+.2f}%"
                r["gap_class"] = "positive" if q["change_pct"] >= 0 else "negative"
            r["live"] = True
            r["source"] = q.get("source") or r.get("source") or ""
            # Extended hours: what the stock is doing since the bell. After
            # hours that is measured from today's regular close (the day's own
            # % stays separate); pre-market from yesterday's close.
            ext = q.get("ext")
            r["ext"] = ext
            base = q.get("day_close") if ext in ("post", "overnight") else q.get("prev_close")
            if ext and base:
                r["regular_close"] = round(float(base), 2)
                r["ext_pct"] = round((float(q["price"]) / float(base) - 1) * 100, 2)
                r["ext_chg"] = round(float(q["price"]) - float(base), 2)
                if ext in ("post", "overnight") and q.get("prev_close"):
                    r["day_pct"] = round((float(base) / float(q["prev_close"]) - 1) * 100, 2)
            if q.get("epoch"):
                from zoneinfo import ZoneInfo as _ZI
                r["as_of"] = datetime.fromtimestamp(q["epoch"], _ZI("America/New_York")).strftime("%-I:%M:%S %p ET")
            r["quote_note"] = ""

    chips = {}
    try:
        mkt = _get_mkt_ctx() or {}
        chips = {
            "regime": "" if mkt.get("fallback") else (mkt.get("regime_label") or mkt.get("regime") or ""),
            "vix": mkt.get("vix_level"),
            "spy": mkt.get("spy_1d_pct"),
        }
    except Exception as exc:
        logger.debug("terminal quotes: market context unavailable: %s", exc)

    _session = market_session_now()
    return jsonify({
        "ok": True,
        "quotes": rows,
        "chips": chips,
        "session": _session,
        "session_label": _session_label(_session),
        "server_epoch": int(_time.time()),
        "server_time": _et_now().strftime("%I:%M %p").lstrip("0") + " ET",
    })


@app.route("/api/live/bundle")
def api_live_bundle():
    """Everything a page polls for, in one request.

    Every open page used to fire 3-4 separate polls every 3 seconds (banner
    tape, Today pulse, Terminal rows, chart live price). Each was a full
    request through the worker pool. live_hub.js now asks once:
        /api/live/bundle?want=tape,pulse,quotes,live&ticker=SPY
    and hands each part to the code that used to fetch it. Each part is the
    exact JSON its own endpoint returns (those stay for anything else), and
    one part failing never takes the others down.
    """
    want = {w for w in (request.args.get("want") or "").split(",") if w}
    # Several open tabs and devices on one account poll the same thing every
    # 3 s; answer them from one build instead of rebuilding it per tab.
    _bkey = (current_user_id(), ",".join(sorted(want)), (request.args.get("ticker") or "").strip().upper())
    _hit = _BUNDLE_CACHE.get(_bkey)
    if _hit and _time.time() - _hit[0] < _BUNDLE_TTL_S:
        resp = jsonify(_hit[1])
        resp.headers["Cache-Control"] = "no-store"
        return resp
    parts = {}
    handlers = {
        "tape": api_market_tape,
        "pulse": api_today_pulse,
        "quotes": api_terminal_quotes,
    }
    for name, view in handlers.items():
        if name in want:
            parts[name] = _bundle_part(view)
    if "live" in want:
        ticker = (request.args.get("ticker") or "").strip()
        parts["live"] = _bundle_part(lambda: api_terminal_live(ticker)) if ticker else None
    payload = {"ok": True, "parts": parts, "server_epoch": int(_time.time())}
    if len(_BUNDLE_CACHE) > 500:
        _BUNDLE_CACHE.clear()
    _BUNDLE_CACHE[_bkey] = (_time.time(), payload)
    resp = jsonify(payload)
    resp.headers["Cache-Control"] = "no-store"
    return resp


_BUNDLE_CACHE: dict = {}
_BUNDLE_TTL_S = 1.5


def _bundle_part(view):
    try:
        rv = view()
        resp = rv[0] if isinstance(rv, tuple) else rv
        return resp.get_json(silent=True)
    except Exception as exc:
        logger.debug("live bundle part failed: %s", exc)
        return None


@app.route("/api/live/status")
def api_live_status():
    """Which source the 3-second live feed is getting prices from, and why not.

    Open it in the browser: quotes_by_source shows Schwab / Alpaca / Yahoo
    counts from the last refresh, and schwab_market_data says whether Schwab
    is answering (and the HTTP error if not).
    """
    status = {"available": _MKT_AVAILABLE}
    if _MKT_AVAILABLE:
        try:
            status.update(_mkt.live_quotes_status())
        except Exception as exc:
            status["error"] = f"{type(exc).__name__}: {exc}"
    resp = jsonify(status)
    resp.headers["Cache-Control"] = "no-store"
    return resp


_OVERNIGHT_BAR_CACHE: dict = {}


def _terminal_overnight_bar(ticker: str):
    """Latest overnight bar for one symbol — never blocks the request.

    Returns what the last background fetch found and starts a new fetch when
    that is older than 15 s, so a slow provider can't tie up a worker thread.
    """
    if not _BACKGROUND_ENABLED:
        return None
    now = _time.time()
    hit = _OVERNIGHT_BAR_CACHE.get(ticker)
    if (hit is None or now - hit[0] >= 15) and not _OVERNIGHT_BAR_CACHE.get(("busy", ticker)):
        _OVERNIGHT_BAR_CACHE[("busy", ticker)] = True

        def _work():
            try:
                from overnight_data import latest_overnight_bar
                bar = latest_overnight_bar(ticker)
                _OVERNIGHT_BAR_CACHE[ticker] = (_time.time(), bar)
            except Exception as exc:
                logger.debug("overnight bar %s: %s", ticker, exc)
                _OVERNIGHT_BAR_CACHE[ticker] = (_time.time(), (hit or (0, None))[1])
            finally:
                _OVERNIGHT_BAR_CACHE.pop(("busy", ticker), None)
        threading.Thread(target=_work, daemon=True, name="overnight-bar").start()
    if len(_OVERNIGHT_BAR_CACHE) > 400:
        _OVERNIGHT_BAR_CACHE.clear()
    return hit[1] if hit else None


def _newer_overnight_print(ticker: str, quote: dict | None) -> dict | None:
    """The quote, or the overnight ATS print when that is newer (8 PM-4 AM).

    One rule for the chart header and the watchlist rows, so the two can't
    show different overnight prices for the same symbol.
    """
    bar = _terminal_overnight_bar(ticker)
    if bar and bar.get("close") and (quote is None or int(bar.get("time") or 0) > int(quote.get("epoch") or 0)):
        return dict(quote or {}, price=float(bar["close"]), epoch=int(bar["time"]),
                    ext="overnight", source="Alpaca overnight")
    return quote


@app.route("/api/terminal/live/<ticker>")
def api_terminal_live(ticker):
    """The charted symbol's latest print, for ticking the live candle.

    Polled every few seconds by the Terminal chart. Answers from a shared
    per-symbol cache refreshed in the background (Yahoo 1m incl. pre/post;
    Alpaca overnight 8 PM-4 AM), so a poll never waits on a provider.
    `quote` is null until the first fetch lands or when nothing is recent.
    """
    ticker = (ticker or "").upper().strip()
    if not ticker or len(ticker) > 12 or not all(c.isalnum() or c in ".-^=" for c in ticker):
        return jsonify({"ok": False, "error": "bad ticker"}), 400
    quote = None
    if _MKT_AVAILABLE:
        # The shared feed first (Schwab real-time, then fresh Alpaca prints);
        # a per-symbol Yahoo chart only when it has nothing for this symbol.
        try:
            q = (_mkt.live_quotes([ticker]) or {}).get(ticker)
            if q and q.get("price") is not None:
                base = q.get("prev_close")
                # After the bell the extended move is measured from today's
                # regular close, not yesterday's (that read NVDA -5.15% AH
                # when it was -8.88% from the close).
                reg = q.get("day_close") if q.get("ext") in ("post", "overnight") and q.get("day_close") else base
                quote = {"price": q["price"], "epoch": q.get("epoch"),
                         "prev_close": base, "regular_close": reg,
                         "ext": q.get("ext"), "source": q.get("source") or "",
                         "day_open": q.get("day_open"), "day_high": q.get("day_high"),
                         "day_low": q.get("day_low"), "day_volume": q.get("day_volume"),
                         "day_close": q.get("day_close"), "day_epoch": q.get("day_epoch"),
                         "bid": q.get("bid"), "ask": q.get("ask"),
                         "bid_size": q.get("bid_size"), "ask_size": q.get("ask_size")}
        except Exception as exc:
            logger.debug("terminal live (shared) %s: %s", ticker, exc)
        # 8 PM-4 AM: the after-hours print goes stale at 8 PM, so the chart
        # sat still all night. Use the genuine overnight print (Alpaca BOATS /
        # overnight feed, as on the Today pulse) when it is newer.
        try:
            if _mkt.overnight_window_start() is not None:
                newer = _newer_overnight_print(ticker, quote)
                if newer is not quote:
                    base = (quote or {}).get("prev_close")
                    quote = dict(newer, prev_close=base,
                                 regular_close=(quote or {}).get("regular_close") or base)
        except Exception as exc:
            logger.debug("terminal live (overnight) %s: %s", ticker, exc)
        if quote is None:
            try:
                quote = _mkt.live_ticker_quote(ticker)
            except Exception as exc:
                logger.debug("terminal live %s: %s", ticker, exc)
    resp = jsonify({"ok": True, "ticker": ticker, "quote": quote,
                    "server_epoch": int(_time.time())})
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _todays_session_quote(ticker: str) -> dict | None:
    """Today's regular-session open/high/low/close for one symbol, or None."""
    q = None
    if _MKT_AVAILABLE:
        try:
            q = (_mkt.live_quotes([ticker]) or {}).get(ticker)
        except Exception:
            q = None
    if not (q and q.get("day_close") and q.get("day_epoch")):
        try:
            import schwab as _schwab
            entry = (_schwab.fetch_quotes([ticker]) or {}).get(ticker)
            q = _schwab.parse_quote_entry(entry) if entry else None
        except Exception as exc:
            logger.debug("today's session quote %s: %s", ticker, exc)
            q = None
    if q and q.get("day_close") and q.get("day_epoch") and q.get("day_open"):
        return q
    return None


def _with_todays_daily_bar(ticker: str, bars: list, quote: dict | None = None) -> list:
    """Append today's daily candle when the provider's bars stop at the last session.

    Free daily bars often lag the session that just closed, so after 4 PM the
    chart showed Friday's candle as the latest while the header showed today's
    move. Today's candle is built from Schwab's official regular-session
    open / high / low / close — never from an extended-hours print.
    """
    from zoneinfo import ZoneInfo
    try:
        et = ZoneInfo("America/New_York")
        last = bars[-1]
        last_day = datetime.fromtimestamp(int(last["time"]), et).date()
        q = quote or _todays_session_quote(ticker)
        if not q:
            return bars
        day = datetime.fromtimestamp(int(q["day_epoch"]), et).date()
        if day <= last_day:
            return bars
        close = float(q["day_close"])
        open_ = float(q["day_open"])
        high = max(float(q.get("day_high") or close), open_, close)
        low = min(float(q.get("day_low") or close), open_, close)
        bar = {"time": int(last["time"]) + (day - last_day).days * 86400,
               "open": round(open_, 4), "high": round(high, 4), "low": round(low, 4),
               "close": round(close, 4), "volume": int(float(q.get("day_volume") or 0)),
               "session": "regular", "source": "schwab_session"}
        return list(bars) + [bar]
    except Exception as exc:
        logger.debug("today's daily bar %s: %s", ticker, exc)
        return bars


_CHART_TICKER_RE = re.compile(r"^[A-Z0-9][A-Z0-9.\-^=/]{0,14}$")
_CHART_DRAWINGS_MAX = 300
_CHART_DRAWINGS_BYTES = 256 * 1024
_CHART_PREFS_BYTES = 32 * 1024


@app.route("/api/chart/drawings/<ticker>", methods=["GET", "PUT"])
def api_chart_drawings(ticker):
    """Chart markups for one symbol, shared by every timeframe and device.

    Stored per user as one JSON blob: {"updated": ms, "drawings": [...]}.
    The browser keeps its own copy and the newer of the two wins.
    """
    sym = (ticker or "").strip().upper()
    if not _CHART_TICKER_RE.match(sym):
        return jsonify({"ok": False, "error": "bad ticker"}), 400
    uid = current_user_id()
    key = "chart_drawings:" + sym
    if request.method == "GET":
        raw = get_user_setting(uid, key)
        try:
            data = _json.loads(raw) if raw else {}
        except (TypeError, ValueError):
            data = {}
        return jsonify({"ok": True, "ticker": sym,
                        "updated": int(data.get("updated") or 0),
                        "drawings": data.get("drawings") or []})
    body = request.get_json(silent=True) or {}
    drawings = body.get("drawings")
    if not isinstance(drawings, list) or len(drawings) > _CHART_DRAWINGS_MAX:
        return jsonify({"ok": False, "error": "drawings must be a list of at most %d" % _CHART_DRAWINGS_MAX}), 400
    if not all(isinstance(d, dict) and isinstance(d.get("type"), str) and isinstance(d.get("points"), list)
               for d in drawings):
        return jsonify({"ok": False, "error": "malformed drawing"}), 400
    try:
        updated = int(body.get("updated") or 0)
    except (TypeError, ValueError):
        updated = 0
    if updated <= 0:
        updated = int(_time.time() * 1000)
    payload = _json.dumps({"updated": updated, "drawings": drawings}, separators=(",", ":"))
    if len(payload) > _CHART_DRAWINGS_BYTES:
        return jsonify({"ok": False, "error": "too many drawings to save"}), 413
    set_user_setting(uid, key, payload)
    return jsonify({"ok": True, "updated": updated, "count": len(drawings)})


@app.route("/api/chart/prefs", methods=["GET", "PUT"])
def api_chart_prefs():
    """Chart overlay settings and drawing-tool defaults, synced across devices."""
    uid = current_user_id()
    if request.method == "GET":
        raw = get_user_setting(uid, "chart_prefs")
        try:
            prefs = _json.loads(raw) if raw else None
        except (TypeError, ValueError):
            prefs = None
        return jsonify({"ok": True, "prefs": prefs if isinstance(prefs, dict) else None})
    body = request.get_json(silent=True) or {}
    prefs = body.get("prefs")
    if not isinstance(prefs, dict):
        return jsonify({"ok": False, "error": "prefs must be an object"}), 400
    payload = _json.dumps(prefs, separators=(",", ":"))
    if len(payload) > _CHART_PREFS_BYTES:
        return jsonify({"ok": False, "error": "prefs too large"}), 413
    set_user_setting(uid, "chart_prefs", payload)
    return jsonify({"ok": True})


@app.route("/api/chart/default", methods=["GET", "PUT", "DELETE"])
def api_chart_default():
    """The user's saved default chart setup (Save as my default): every chart
    setting, the indicator styles and the default timeframe. Reset to my
    default restores it."""
    uid = current_user_id()
    if request.method == "GET":
        raw = get_user_setting(uid, "chart_default")
        try:
            snap = _json.loads(raw) if raw else None
        except (TypeError, ValueError):
            snap = None
        return jsonify({"ok": True, "default": snap if isinstance(snap, dict) else None})
    if request.method == "DELETE":
        set_user_setting(uid, "chart_default", "")
        return jsonify({"ok": True})
    body = request.get_json(silent=True) or {}
    snap = body.get("default")
    if not isinstance(snap, dict):
        return jsonify({"ok": False, "error": "default must be an object"}), 400
    payload = _json.dumps(snap, separators=(",", ":"))
    if len(payload) > _CHART_PREFS_BYTES:
        return jsonify({"ok": False, "error": "default too large"}), 413
    set_user_setting(uid, "chart_default", payload)
    return jsonify({"ok": True})


@app.route("/terminal/grid")
def terminal_grid():
    """2 or 4 live charts side by side, each with its own symbol and timeframe."""
    wl_id = get_active_wl_id()
    try:
        watchlist = get_watchlist_stocks(wl_id) if wl_id else []
    except Exception:
        watchlist = []
    first = (request.args.get("ticker") or "").strip().upper()
    if not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,9}", first):
        first = ""
    return render_template("terminal_grid.html", watchlist=watchlist[:200], first_symbol=first)


@app.route("/api/chart/layouts", methods=["GET", "PUT"])
def api_chart_layouts():
    """Saved chart layouts (timeframe, range, type, indicators, overlays),
    synced across devices. PUT replaces the whole list."""
    uid = current_user_id()
    if request.method == "GET":
        raw = get_user_setting(uid, "chart_layouts")
        try:
            layouts = _json.loads(raw) if raw else []
        except (TypeError, ValueError):
            layouts = []
        return jsonify({"ok": True, "layouts": layouts if isinstance(layouts, list) else []})
    body = request.get_json(silent=True) or {}
    layouts = body.get("layouts")
    if not isinstance(layouts, list) or len(layouts) > 20 or \
            not all(isinstance(l, dict) and isinstance(l.get("name"), str) and 0 < len(l["name"]) <= 40
                    and isinstance(l.get("state"), dict) for l in layouts):
        return jsonify({"ok": False, "error": "layouts must be up to 20 {name, state} objects"}), 400
    payload = _json.dumps(layouts, separators=(",", ":"))
    if len(payload) > _CHART_PREFS_BYTES * 4:
        return jsonify({"ok": False, "error": "layouts too large"}), 413
    set_user_setting(uid, "chart_layouts", payload)
    return jsonify({"ok": True, "count": len(layouts)})


@app.route("/api/terminal/candles/<ticker>")
def api_terminal_candles(ticker):
    """Return OHLCV bars for the terminal chart from the existing data feed."""
    requested_interval = (request.args.get("interval") or "").lower()
    legacy_tf = (request.args.get("tf") or "").upper()
    session_mode = (request.args.get("session") or "regular").lower()
    if session_mode not in {"regular", "extended"}:
        return jsonify({"ok": False, "error": "unsupported market session"}), 400
    if requested_interval:
        config = _TERMINAL_INTERVALS.get(requested_interval)
        if not config:
            return jsonify({"ok": False, "error": "unsupported interval"}), 400
        range_str = (request.args.get("range") or config["default"]).lower()
        if range_str not in config["ranges"]:
            return jsonify({"ok": False, "error": "unsupported interval/range combination"}), 400
        interval = requested_interval
        fetch_interval = config["fetch"]
    else:
        legacy_tf = legacy_tf or "1D"
        if legacy_tf not in _TERMINAL_TF_MAP:
            return jsonify({"ok": False, "error": "unsupported timeframe"}), 400
        fetch_interval, range_str = _TERMINAL_TF_MAP[legacy_tf]
        interval = fetch_interval
    if session_mode == "extended" and interval not in {"1m", "5m", "15m", "1h", "4h"}:
        return jsonify({"ok": False,
                        "error": "extended hours require an intraday interval"}), 400
    ticker = (ticker or "").upper().strip()
    if not ticker or len(ticker) > 12:
        return jsonify({"ok": False, "error": "bad ticker"}), 400

    ttl = (15 if interval in {"1m", "5m", "15m"} else 60 if interval in {"1h", "4h"}
           else 3600 if range_str == "max" else 300)
    key = (ticker, interval, range_str, session_mode)
    # The chart's 30 s refresh sends ?since=<time of a recent bar> and gets
    # only the bars from there on, instead of the whole range again.
    try:
        since = int(request.args.get("since") or 0)
    except ValueError:
        since = 0
    cached = _candle_cache_get(key, ttl)
    if cached:
        market_data = dict(cached.get("market_data") or {})
        market_data["cache_age_seconds"] = max(0, int(_time.time() - cached["ts"]))
        return jsonify({"ok": True, "ticker": ticker, "tf": legacy_tf or None,
                        "interval": interval,
                        "source_interval": cached.get("source_interval", fetch_interval),
                        "session": session_mode, "adjustment": "split-adjusted",
                        "range": range_str,
                        "bars": _bars_since(cached["bars"], since), "partial": since > 0,
                        "cached": True,
                        "market_data": market_data,
                        "extended_summary": cached.get("extended_summary"),
                        "overnight_status": cached.get("overnight_status"),
                        "event_endpoint": f"/api/terminal/intelligence/{ticker}"})

    data = None
    market_data = {}
    try:
        from market_data import fetch_chart_bars
        data, market_data = fetch_chart_bars(
            ticker,
            interval=fetch_interval,
            range_str=range_str,
            include_extended=session_mode == "extended",
        )
    except Exception as _e:
        logger.debug("terminal candles %s %s/%s failed: %s", ticker, interval, range_str, _e)

    from terminal_intelligence import (
        annotate_market_sessions,
        normalize_ohlcv_data,
        summarize_extended_sessions,
    )
    bars = normalize_ohlcv_data(data)
    extended_summary = None
    overnight_status = None
    if session_mode == "extended":
        from overnight_data import fetch_overnight_bars, merge_session_bars
        overnight_result = fetch_overnight_bars(ticker, fetch_interval, range_str)
        bars = merge_session_bars(bars, overnight_result["bars"])
        overnight_status = overnight_result["status"]
        bars = annotate_market_sessions(
            bars, (data or {}).get("exchange_timezone") or "America/New_York"
        )
        # Thin pre/after-hours/overnight feeds carry stray prints (SPY wicks
        # to 715 at 756); filter them the way TradingView does.
        from terminal_intelligence import clean_extended_wicks
        bars = clean_extended_wicks(bars)
        extended_summary = summarize_extended_sessions(bars)

    source_interval = (data or {}).get("data_granularity") or fetch_interval
    # Do not label silently downsampled monthly or quarterly data as daily.
    if requested_interval and interval != "4h" and source_interval != fetch_interval:
        logger.warning(
            "terminal candles %s requested %s but provider returned %s",
            ticker, fetch_interval, source_interval,
        )
        # Not a server fault and not fixed by retrying: answer 200 with the
        # reason so the chart shows it instead of retrying forever behind a
        # generic "Service temporarily unavailable".
        return jsonify({"ok": False,
                        "error": "The data provider sent %s candles instead of %s for %s. Try a shorter range."
                                 % (source_interval, fetch_interval, range_str),
                        "requested_interval": interval,
                        "source_interval": source_interval})

    # The chart names candle sizes its own way (1w, not 1wk); report the size
    # it asked for once the provider has confirmed it.
    if requested_interval and interval != "4h" and source_interval == fetch_interval:
        source_interval = interval

    if interval == "4h" and bars:
        from terminal_intelligence import aggregate_extended_4h, aggregate_ohlcv_bars
        # Extended: 4-hour candles on the ET clock across pre/after-hours, as
        # TradingView draws them; regular: four session hours per candle.
        bars = aggregate_extended_4h(bars) if session_mode == "extended" else aggregate_ohlcv_bars(bars, 4)
    if interval in ("1d", "1w", "1mo") and bars:
        bars = _with_todays_daily_bar(ticker, bars)
    if interval in ("1w", "1mo") and bars:
        from terminal_intelligence import aggregate_calendar_bars
        bars = aggregate_calendar_bars(bars, "week" if interval == "1w" else "month")

    _candle_cache_put(key, {
        "ts": _time.time(), "ttl": ttl, "bars": bars, "source_interval": source_interval,
        "market_data": market_data,
        "extended_summary": extended_summary,
        "overnight_status": overnight_status,
    })
    return jsonify({"ok": True, "ticker": ticker, "tf": legacy_tf or None,
                    "interval": interval, "source_interval": source_interval,
                    "session": session_mode, "adjustment": "split-adjusted",
                    "range": range_str, "bars": _bars_since(bars, since), "partial": since > 0,
                    "market_data": {**market_data, "cache_age_seconds": 0},
                    "extended_summary": extended_summary,
                    "overnight_status": overnight_status,
                    "event_endpoint": f"/api/terminal/intelligence/{ticker}"})


def _bars_since(bars: list, since: int) -> list:
    """Bars at or after ``since`` (epoch seconds); all bars when since is 0."""
    if not since or not bars:
        return bars
    return [b for b in bars if int(b.get("time") or 0) >= since]


@app.route("/api/terminal/intelligence/<ticker>")
def api_terminal_intelligence(ticker):
    """Return fast, ticker-scoped context from data already owned by the app.

    SEC filings intentionally live behind a second endpoint so a slow public
    filing service can never delay price charts, news, earnings, or Schwab UI.
    """
    ticker = (ticker or "").upper().strip()
    if not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,11}", ticker):
        return jsonify({"ok": False, "error": "bad ticker"}), 400
    try:
        stock = get_stock_data(ticker) or {}
    except Exception as exc:
        logger.debug("terminal intelligence stock %s unavailable: %s", ticker, exc)
        stock = {}
    try:
        summary = _intel.get_intel_summary() or {}
    except Exception as exc:
        logger.debug("terminal intelligence intel %s unavailable: %s", ticker, exc)
        summary = {}

    from terminal_intelligence import build_terminal_intelligence
    # Cache-only. The Terminal must not block on a cold EDGAR call, so a
    # company that has never been analyzed shows a prompt rather than a spinner.
    _scored = _cached_scorecard(ticker)
    payload = build_terminal_intelligence(
        ticker,
        stock,
        summary,
        ai_configured=bool(os.environ.get("NEBIUS_API_KEY")),
        scored=_scored,
    )
    payload["links"] = {
        "stock": url_for("stock_detail", ticker=ticker),
        "fundamentals": url_for("fundamentals_page", ticker=ticker),
        "ai": url_for("tradestaar_ai", ticker=ticker),
        "smart_money": url_for("smart_money"),
    }
    return jsonify(payload)


_CHART_EVENTS: dict = {}          # ticker -> {"at", "events"}
_CHART_EVENTS_BUSY: set = set()
_CHART_EVENTS_LOCK = threading.Lock()
_CHART_EVENTS_TTL = 900


def _build_chart_events(ticker: str) -> list:
    """Past earnings (with EPS vs estimate), the next report date and timed
    headlines for the chart's time axis. Slow providers (SEC, Finnhub, FMP,
    news) — always run in a background thread, never in a request."""
    return _build_chart_earnings(ticker) + _build_chart_news(ticker)


_CHART_EARN: dict = {}            # ticker -> {"at", "events"}: earnings change rarely
_CHART_EARN_TTL = 6 * 3600


def _build_chart_earnings(ticker: str) -> list:
    """Earnings markers only (past reports with beat/miss, next report).
    Cached for hours: these move a few times a year."""
    hit = _CHART_EARN.get(ticker)
    if hit and _time.time() - hit["at"] < _CHART_EARN_TTL:
        return list(hit["events"])
    events: list = []
    try:
        import news_desk
        for r in (news_desk.earnings_dates(ticker) or [])[:40]:
            eps, est = r.get("eps"), r.get("eps_est")
            beat = None
            if eps is not None and est is not None:
                beat = "beat" if eps > est else ("miss" if eps < est else "inline")
            events.append({"type": "earnings", "date": r["date"], "time": r.get("hour") or "",
                           "eps": eps, "eps_est": est, "result": beat, "label": "Earnings",
                           "source": "SEC 8-K / Finnhub / FMP"})
    except Exception as exc:
        logger.debug("chart events: earnings history %s: %s", ticker, exc)
    try:
        stock = get_stock_data(ticker) or {}
        nxt = str(stock.get("earnings_date") or "")[:10]
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", nxt) and nxt >= _et_now().strftime("%Y-%m-%d"):
            events.append({"type": "earnings", "date": nxt, "time": str(stock.get("earnings_time") or ""),
                           "upcoming": True, "label": "Earnings", "source": "stock snapshot"})
    except Exception as exc:
        logger.debug("chart events: next earnings %s: %s", ticker, exc)
    # The snapshot only carries a date for some tickers. Ask the earnings
    # calendar for this one; failing that, project the date from last
    # year's report for the same quarter (marked as an estimate).
    if not any(e.get("upcoming") for e in events):
        try:
            nxt_ev = _next_earnings_for(ticker, [e["date"] for e in events if e.get("type") == "earnings"])
            if nxt_ev:
                events.append(nxt_ev)
        except Exception as exc:
            logger.debug("chart events: next earnings lookup %s: %s", ticker, exc)
    if len(_CHART_EARN) > 400:
        _CHART_EARN.clear()
    _CHART_EARN[ticker] = {"at": _time.time(), "events": list(events)}
    return events


def _build_chart_news(ticker: str) -> list:
    """Timed headlines for the chart (recent + a year of company news)."""
    events: list = []
    seen_heads: set = set()
    try:
        from terminal_intelligence import _epoch
        for n in (_intel.fetch_ticker_news(ticker, limit=25) or []):
            ts = _epoch(n.get("published_at"))
            if ts:
                head = str(n.get("headline") or "")[:200]
                seen_heads.add(head.lower())
                events.append({"type": "news", "ts": ts, "label": head,
                               "source": n.get("source") or "", "url": n.get("url") or ""})
    except Exception as exc:
        logger.debug("chart events: news %s: %s", ticker, exc)
    # The latest headlines all land on the last bar of a Daily, Weekly or
    # Monthly chart. A year of company news (thinned to the strongest two a
    # day) gives those charts their history.
    for row in _chart_news_history(ticker):
        if row["label"].lower() not in seen_heads:
            seen_heads.add(row["label"].lower())
            events.append(row)
    return events


_EARN_HOUR = {"bmo": "BMO", "amc": "AMC", "dmh": "During market"}


def project_next_earnings(past_dates: list, today) -> str | None:
    """Estimate the next report from history: companies report each quarter
    about a year after the same quarter last year (same weekday). Returns
    the earliest such date after today, else None."""
    from datetime import date as _date, timedelta as _td
    days = []
    for d in past_dates or []:
        try:
            days.append(_date.fromisoformat(str(d)[:10]))
        except ValueError:
            continue
    if not days:
        return None
    days = sorted(set(days))
    cands = [d + _td(days=364) for d in days if today < d + _td(days=364) <= today + _td(days=130)]
    # Without that quarter a year back, roll the last report forward by quarters.
    if not cands and (today - days[-1]).days < 200:
        nxt = days[-1] + _td(days=91)
        while nxt <= today:
            nxt += _td(days=91)
        cands = [nxt]
    return min(cands).isoformat() if cands else None


def _next_earnings_for(ticker: str, past_dates: list) -> dict | None:
    """The next report for one ticker: Finnhub's per-symbol calendar (120
    days out), else an estimate projected from past reports."""
    today = _et_now().date()
    try:
        from finnhub_ttm import _finnhub_get
        from datetime import timedelta as _td
        data = _finnhub_get("/calendar/earnings", {"symbol": ticker, "from": today.isoformat(),
                                                    "to": (today + _td(days=120)).isoformat()}) or {}
        rows = [r for r in (data.get("earningsCalendar") or []) if isinstance(data, dict)
                and str(r.get("symbol") or "").upper() == ticker
                and re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(r.get("date") or "")[:10])
                and str(r.get("date"))[:10] >= today.isoformat()]
        if rows:
            r = min(rows, key=lambda x: str(x.get("date")))
            return {"type": "earnings", "date": str(r["date"])[:10], "time": _EARN_HOUR.get(r.get("hour"), ""),
                    "upcoming": True, "label": "Earnings", "eps_est": r.get("epsEstimate"),
                    "source": "Finnhub earnings calendar"}
    except Exception as exc:
        logger.debug("next earnings calendar %s: %s", ticker, exc)
    est = project_next_earnings(past_dates, today)
    if est:
        return {"type": "earnings", "date": est, "time": "", "upcoming": True, "estimated": True,
                "label": "Earnings (estimated)", "source": "Estimated from past reports — not confirmed"}
    return None


_CHART_NEWS_PER_DAY = 2
_CHART_NEWS_MAX = 260


def _chart_news_history(ticker: str, days: int = 365) -> list:
    """A year of Finnhub company news for the chart's longer timeframes:
    at most two headlines per New York trading day (high-impact ones
    first), newest 260 kept. [] without FINNHUB_API_KEY or on any error."""
    key = os.environ.get("FINNHUB_API_KEY", "").strip()
    if not key:
        return []
    try:
        if _intel._fh_is_rate_limited():
            return []
        from datetime import timedelta as _td
        today = _et_now().date()
        url = ("https://finnhub.io/api/v1/company-news?symbol=" + ticker
               + "&from=" + (today - _td(days=days)).isoformat()
               + "&to=" + today.isoformat() + "&token=" + key)
        with _intel._fh_urlopen(url, timeout=10) as resp:
            rows = _json.loads(resp.read().decode() or "[]") or []
    except Exception as exc:
        logger.debug("chart events: news history %s: %s", ticker, exc)
        return []
    from zoneinfo import ZoneInfo
    _ny = ZoneInfo("America/New_York")
    rank = {"high": 0, "medium": 1, "low": 2}
    by_day: dict = {}
    for r in rows if isinstance(rows, list) else []:
        head = str(r.get("headline") or "").strip()
        ts = r.get("datetime")
        if not head or not isinstance(ts, (int, float)) or ts <= 0:
            continue
        try:
            impact = _intel.classify_news_impact(head, [])[0]
        except Exception:
            impact = "low"
        day = datetime.fromtimestamp(ts, _ny).strftime("%Y-%m-%d")
        by_day.setdefault(day, []).append((rank.get(str(impact).lower(), 2), -int(ts), {
            "type": "news", "ts": int(ts), "label": head[:200],
            "source": r.get("source") or "Finnhub", "url": r.get("url") or ""}))
    out = []
    for day in sorted(by_day, reverse=True):
        out.extend(x[2] for x in sorted(by_day[day], key=lambda x: (x[0], x[1]))[:_CHART_NEWS_PER_DAY])
        if len(out) >= _CHART_NEWS_MAX:
            break
    return out[:_CHART_NEWS_MAX]


@app.route("/api/terminal/events/<ticker>")
def api_terminal_events(ticker):
    """Earnings and news markers for the chart. Answers from a 15-minute cache;
    a miss starts one background fetch and returns pending:true (the chart
    asks again a few seconds later), so no request waits on SEC or a vendor."""
    ticker = (ticker or "").upper().strip()
    if not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,11}", ticker):
        return jsonify({"ok": False, "error": "bad ticker"}), 400
    now = _time.time()
    hit = _CHART_EVENTS.get(ticker)
    if hit and now - hit["at"] < _CHART_EVENTS_TTL:
        return jsonify({"ok": True, "ticker": ticker, "events": hit["events"]})
    with _CHART_EVENTS_LOCK:
        start = ticker not in _CHART_EVENTS_BUSY
        if start:
            _CHART_EVENTS_BUSY.add(ticker)
    if start:
        def _work():
            try:
                # Earnings first (fast, cached for hours) so the pins appear
                # while the year of headlines is still loading.
                earn = _build_chart_earnings(ticker)
                with _CHART_EVENTS_LOCK:
                    _CHART_EVENTS_PARTIAL[ticker] = earn
                ev = earn + _build_chart_news(ticker)
                with _CHART_EVENTS_LOCK:
                    if len(_CHART_EVENTS) > 300:
                        _CHART_EVENTS.clear()
                    _CHART_EVENTS[ticker] = {"at": _time.time(), "events": ev}
            finally:
                with _CHART_EVENTS_LOCK:
                    _CHART_EVENTS_BUSY.discard(ticker)
                    _CHART_EVENTS_PARTIAL.pop(ticker, None)
        threading.Thread(target=_work, daemon=True, name=f"chart-events-{ticker}").start()
    else:
        # Already building: hand back the earnings if they're ready.
        part = _CHART_EVENTS_PARTIAL.get(ticker)
        if part is not None and not hit:
            return jsonify({"ok": True, "ticker": ticker, "pending": True, "events": part})
    # Earnings cached from an earlier build answer straight away.
    cached = _CHART_EARN.get(ticker)
    quick = hit["events"] if hit else (list(cached["events"]) if cached and now - cached["at"] < _CHART_EARN_TTL else [])
    return jsonify({"ok": True, "ticker": ticker, "pending": True, "events": quick})


_CHART_EVENTS_PARTIAL: dict = {}
_PREWARM_Q: list = []
_PREWARM_LOCK = threading.Lock()
_PREWARM_RUNNING = [False]


def prewarm_chart_earnings(tickers) -> None:
    """Build earnings markers for a watchlist in the background, one ticker
    every couple of seconds (Finnhub's free plan allows ~60 calls a minute),
    so they're ready before the chart opens them."""
    with _PREWARM_LOCK:
        for t in tickers or []:
            t = str(t or "").upper().strip()
            hit = _CHART_EARN.get(t)
            if (re.fullmatch(r"[A-Z][A-Z0-9.-]{0,11}", t) and t not in _PREWARM_Q
                    and not (hit and _time.time() - hit["at"] < _CHART_EARN_TTL)):
                _PREWARM_Q.append(t)
        del _PREWARM_Q[60:]
        if _PREWARM_RUNNING[0] or not _PREWARM_Q:
            return
        _PREWARM_RUNNING[0] = True

    def _run():
        try:
            while True:
                with _PREWARM_LOCK:
                    if not _PREWARM_Q:
                        return
                    t = _PREWARM_Q.pop(0)
                # Stay well inside Finnhub's free 60 calls/min (about three
                # calls per ticker), and stand down while it's rate-limited.
                try:
                    while _intel._fh_is_rate_limited():
                        _time.sleep(30)
                except Exception:
                    pass
                try:
                    _build_chart_earnings(t)
                except Exception as exc:
                    logger.debug("prewarm earnings %s: %s", t, exc)
                _time.sleep(6)
        finally:
            with _PREWARM_LOCK:
                _PREWARM_RUNNING[0] = False
    threading.Thread(target=_run, daemon=True, name="chart-earnings-prewarm").start()


@app.route("/api/terminal/insiders/<ticker>")
def api_terminal_insiders(ticker):
    """Return verified corporate-insider transactions from SEC Form 4 filings."""
    ticker = (ticker or "").upper().strip()
    if not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,11}", ticker):
        return jsonify({"ok": False, "error": "bad ticker"}), 400
    from smart_money import fetch_sec_form4
    from terminal_intelligence import build_insider_payload
    try:
        rows, status = fetch_sec_form4([ticker], limit=20)
    except Exception as exc:
        logger.warning("terminal insiders %s unavailable: %s", ticker, exc)
        rows, status = [], {"available": False, "message": "The SEC filing service is temporarily unavailable."}
    return jsonify(build_insider_payload(ticker, rows, status))


@app.route("/api/quick")
def api_quick():
    """JSON for Execution Command Center live refresh — all ranked stocks + market context."""
    try:
        return jsonify(_overlay_live_prices(_build_quick_payload(get_active_wl_id())))
    except Exception as exc:
        logger.error("api_quick failed: %s", exc, exc_info=True)
        return jsonify({"error": "quick refresh failed"}), 500


# ---------------------------------------------------------------------------
# AI Morning Briefing — provider-backed with a live-data fallback
# ---------------------------------------------------------------------------

_NEBIUS_SYSTEM_PROMPT = """You are an elite institutional trading assistant providing a pre-market morning briefing.
Analyze the provided market data and return ONLY a valid JSON object with this exact schema:

{
  "macro_bias": "risk_on" | "risk_off" | "neutral",
  "vix_level": "<one short sentence describing VIX level and what it means for volatility today>",
  "briefing": "<2-4 sentence pre-market briefing: regime, key macro drivers, sector rotation, actionable context for the trading day>",
  "tickers_flagged": ["TICK1", "TICK2"]
}

Rules:
- macro_bias must be exactly one of: risk_on, risk_off, neutral
- vix_level: one sentence max, e.g. "VIX at 18 — low fear, options cheap, momentum trades favored"
- briefing: 2-4 sentences, concise and institutional. Cover: (1) overall regime, (2) key macro headwinds/tailwinds (DXY, yields, futures), (3) which sectors are leading/lagging, (4) what it means for your watchlist
- tickers_flagged: list only tickers from the provided watchlist that have a notable setup, catalyst, or risk today. Empty array [] if none stand out.
- Return ONLY the JSON object. No markdown, no explanation, no preamble."""


def _build_briefing_market_text() -> str:
    """
    Assemble a text snapshot of current market conditions to send to Nebius.
    Pulls from the same caches used by /api/market_context and the dashboard.
    Always includes VIX, SPY, QQQ, and DXY — falls back to data_fetcher when
    market_engine cache is cold.
    """
    lines = []

    # Collect live values from both sources so we can fill gaps
    vix_val   = None
    spy_price = None
    qqq_price = None
    dxy_val   = None
    dxy_chg   = None

    # ── Market regime (SPY/QQQ/VIX) — primary source: market_engine ────────
    try:
        mkt = _get_mkt_ctx()
        lines.append(f"MARKET REGIME: {mkt.get('regime', 'NEUTRAL')}")
        lines.append(f"SPY trend: {mkt.get('spy_trend', 'Unknown')}, 1d change: {mkt.get('spy_1d_pct', 'N/A')}%")
        lines.append(f"QQQ trend: {mkt.get('qqq_trend', 'Unknown')}, 1d change: {mkt.get('qqq_1d_pct', 'N/A')}%")
        vix_val   = mkt.get("vix_level")
        spy_price = mkt.get("spy_price")
        qqq_price = mkt.get("qqq_price")
        longs_ok  = mkt.get("longs_ok", True)
        shorts_ok = mkt.get("shorts_ok", True)
        lines.append(f"Trading signal: longs_ok={longs_ok}, shorts_ok={shorts_ok}, no_trade={mkt.get('no_trade', False)}")
        leading = mkt.get("leading_sectors") or []
        weak    = mkt.get("weak_sectors") or []
        if leading:
            lines.append(f"Leading sectors: {', '.join(leading[:4])}")
        if weak:
            lines.append(f"Weak sectors: {', '.join(weak[:4])}")
    except Exception as _e:
        logger.debug("briefing: mkt_ctx failed: %s", _e)

    # ── ES futures + macro (DXY, 10Y, sector ETFs) ───────────────────────────
    try:
        ctx = _get_market_context()
        es = ctx.get("es", {})
        if es and not es.get("error"):
            vwap_note = "above VWAP" if es.get("above_vwap") else "below VWAP" if es.get("above_vwap") is False else ""
            lines.append(f"ES futures: ${es.get('price', 'N/A')} ({es.get('change_pct', 'N/A'):+.2f}%) {vwap_note}".strip())

        # DXY — data_fetcher uses dxy_price / dxy_change_pct; market_engine uses dxy / dxy_1d_chg
        dxy_val = ctx.get("dxy_price") or ctx.get("dxy")
        dxy_chg = ctx.get("dxy_change_pct") or ctx.get("dxy_1d_chg")

        # Fill VIX/SPY/QQQ from data_fetcher if market_engine cache was cold
        if vix_val is None:
            vix_val = ctx.get("vix_level")
        if spy_price is None:
            spy_price = ctx.get("spy_price")
        if qqq_price is None:
            qqq_price = ctx.get("qqq_price")

        yield_10y = ctx.get("yield_10y")
        yield_chg = ctx.get("yield_change_bps")
        if yield_10y:
            lines.append(f"10Y Treasury yield: {yield_10y}% ({yield_chg:+.1f}bps), {ctx.get('yield_trend', 'flat')}")
            lines.append(f"Yield note: {ctx.get('yield_note', '')}")
        sectors = ctx.get("sectors") or {}
        if sectors:
            top3    = sorted(((k, v) for k, v in sectors.items() if v is not None), key=lambda x: x[1], reverse=True)[:3]
            bottom3 = sorted(((k, v) for k, v in sectors.items() if v is not None), key=lambda x: x[1])[:3]
            if top3:
                lines.append("Top sectors today: " + ", ".join(f"{k} {v:+.2f}%" for k, v in top3))
            if bottom3:
                lines.append("Weak sectors today: " + ", ".join(f"{k} {v:+.2f}%" for k, v in bottom3))
    except Exception as _e:
        logger.debug("briefing: market_context failed: %s", _e)

    # ── Always emit VIX / SPY / QQQ / DXY so Nebius is never told "not provided" ──
    lines.append(f"VIX: {vix_val if vix_val is not None else 'N/A'}")
    lines.append(f"SPY price: ${spy_price if spy_price is not None else 'N/A'}")
    lines.append(f"QQQ price: ${qqq_price if qqq_price is not None else 'N/A'}")
    if dxy_val is not None:
        try:
            lines.append(f"DXY: {dxy_val} ({float(dxy_chg):+.2f}%)" if dxy_chg is not None else f"DXY: {dxy_val}")
        except Exception:
            lines.append(f"DXY: {dxy_val}")

    # ── Watchlist stocks from DB ─────────────────────────────────────────────
    try:
        wl_id = get_active_wl_id()
        if wl_id:
            stocks = get_all_stock_data(wl_id)
            if stocks:
                lines.append(f"\nWATCHLIST ({len(stocks)} tickers):")
                for s in stocks[:20]:   # cap at 20 to stay within token budget
                    ticker  = s.get("ticker", "?")
                    price   = s.get("current_price")
                    chg     = s.get("day_change_pct")
                    score   = s.get("swing_score")
                    status  = s.get("swing_status") or ""
                    bias    = s.get("trade_bias") or ""
                    grade   = s.get("swing_grade") or ""
                    cat     = s.get("catalyst_score")
                    bucket  = s.get("auto_classify") or ""
                    price_s = f"${price:.2f}" if price else "N/A"
                    chg_s   = f"{chg:+.1f}%" if chg is not None else ""
                    lines.append(
                        f"  {ticker}: {price_s} {chg_s} | "
                        f"grade={grade} score={score}/10 | "
                        f"status={status} | bias={bias} | "
                        f"catalyst={cat}/10 | bucket={bucket}"
                    )
    except Exception as _e:
        logger.debug("briefing: watchlist fetch failed: %s", _e)

    return "\n".join(lines)


def _briefing_json(text: str) -> dict:
    """Parse a provider response without assuming JSON-mode support."""
    raw = str(text or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.IGNORECASE)
        raw = re.sub(r"\s*```$", "", raw)
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end < start:
        raise ValueError("Briefing provider did not return a JSON object")
    parsed = _json.loads(raw[start:end + 1])
    if not isinstance(parsed, dict):
        raise ValueError("Briefing provider returned the wrong JSON shape")
    return parsed


def _nebius_completion(client, model: str, market_data_text: str) -> dict:
    response = client.chat.completions.create(
        model=model,
        max_tokens=512,
        temperature=0.3,
        top_p=0.9,
        messages=[
            {"role": "system", "content": _NEBIUS_SYSTEM_PROMPT},
            {"role": "user",   "content": market_data_text},
        ],
    )
    result = _briefing_json(response.choices[0].message.content)
    result["provider"] = f"Nebius · {model.rsplit('/', 1)[-1]}"
    return result


def _accessible_nebius_model(client, excluded: str) -> str:
    """Choose a text/chat model the current Nebius project can actually list."""
    models = getattr(client.models.list(), "data", []) or []
    choices = []
    for item in models:
        model_id = str(getattr(item, "id", "") or "")
        lower = model_id.lower()
        if not model_id or model_id == excluded:
            continue
        if any(word in lower for word in (
                "embed", "rerank", "vision", "image", "audio", "whisper", "tts")):
            continue
        score = 0
        if "instruct" in lower or "chat" in lower:
            score += 8
        if any(word in lower for word in ("qwen", "llama", "gpt", "deepseek", "mistral")):
            score += 4
        if any(size in lower for size in ("70b", "32b", "20b", "14b", "8b")):
            score += 1
        choices.append((score, model_id))
    return max(choices, default=(0, ""))[1]


def _generate_nebius_briefing(market_data_text: str) -> dict:
    """
    Call Nebius (Llama-3.3-70B) with market data and return parsed JSON.
    Raises on any error so the caller can fall back to cache.
    """
    from openai import OpenAI
    client = OpenAI(
        base_url="https://api.tokenfactory.nebius.com/v1/",
        api_key=os.environ.get("NEBIUS_API_KEY"),
    )
    model = os.environ.get("NEBIUS_BRIEFING_MODEL", "meta-llama/Llama-3.3-70B-Instruct")
    try:
        return _nebius_completion(client, model, market_data_text)
    except Exception as first_error:
        replacement = _accessible_nebius_model(client, model)
        if not replacement:
            raise first_error
        logger.warning("briefing model %s unavailable; retrying with %s", model, replacement)
        return _nebius_completion(client, replacement, market_data_text)


def _generate_anthropic_briefing(market_data_text: str) -> dict:
    """Use the app's existing Anthropic connection when Nebius is unavailable."""
    import anthropic as _anthropic
    client = _anthropic.Anthropic(api_key=os.environ.get("ANTHROPIC_API_KEY", ""))
    model = os.environ.get("ANTHROPIC_BRIEFING_MODEL", "claude-sonnet-4-6")
    response = client.messages.create(
        model=model,
        max_tokens=512,
        temperature=0.3,
        system=_NEBIUS_SYSTEM_PROMPT,
        messages=[{"role": "user", "content": market_data_text}],
    )
    text = "\n".join(
        str(block.text) for block in response.content if hasattr(block, "text")
    )
    result = _briefing_json(text)
    result["provider"] = f"Anthropic · {model}"
    return result


def _generate_ai_briefing(market_data_text: str) -> dict:
    """Try configured AI providers without one vendor becoming a single point of failure."""
    errors = []
    if os.environ.get("NEBIUS_API_KEY"):
        try:
            return _generate_nebius_briefing(market_data_text)
        except Exception as exc:
            errors.append(f"Nebius: {type(exc).__name__}")
            logger.warning("Nebius morning briefing unavailable: %s", exc)
    if os.environ.get("ANTHROPIC_API_KEY"):
        try:
            return _generate_anthropic_briefing(market_data_text)
        except Exception as exc:
            errors.append(f"Anthropic: {type(exc).__name__}")
            logger.warning("Anthropic morning briefing unavailable: %s", exc)
    raise RuntimeError("; ".join(errors) or "No briefing AI provider is configured")


def _live_data_briefing() -> dict:
    """Build a useful, honest briefing when every AI provider is unavailable."""
    try:
        mkt = _get_mkt_ctx() or {}
    except Exception:
        mkt = {}
    regime = str(mkt.get("regime") or mkt.get("market_regime") or "Neutral").strip()
    raw_regime = regime.lower().replace("_", " ").replace("-", " ")
    if "risk" in raw_regime and "on" in raw_regime:
        bias = "risk_on"
    elif "risk" in raw_regime and "off" in raw_regime:
        bias = "risk_off"
    else:
        bias = "neutral"

    vix = mkt.get("vix_level")
    if vix is None:
        vix_line = "VIX is unavailable; use smaller size until volatility data refreshes."
    else:
        try:
            level = float(vix)
            tone = "elevated volatility" if level >= 25 else "moderate volatility" if level >= 18 else "relatively calm volatility"
            vix_line = f"VIX at {level:.1f} — {tone}; size positions accordingly."
        except (TypeError, ValueError):
            vix_line = f"VIX reads {vix}; confirm volatility before sizing trades."

    pieces = [f"The live market regime is {regime}."]
    spy, qqq = mkt.get("spy_1d_pct"), mkt.get("qqq_1d_pct")
    if spy is not None or qqq is not None:
        moves = []
        for ticker, value in (("SPY", spy), ("QQQ", qqq)):
            if value is not None:
                try:
                    moves.append(f"{ticker} {float(value):+.1f}%")
                except (TypeError, ValueError):
                    pass
        if moves:
            pieces.append("Broad-market tone: " + ", ".join(moves) + ".")
    leading = [str(x) for x in (mkt.get("leading_sectors") or [])[:2]]
    weak = [str(x) for x in (mkt.get("weak_sectors") or [])[:2]]
    if leading or weak:
        rotation = []
        if leading:
            rotation.append("leading: " + ", ".join(leading))
        if weak:
            rotation.append("lagging: " + ", ".join(weak))
        pieces.append("Sector rotation is " + "; ".join(rotation) + ".")

    flagged = []
    try:
        wl_id = get_active_wl_id()
        for stock in (get_all_stock_data(wl_id) if wl_id else [])[:30]:
            score = stock.get("swing_score") or 0
            catalyst = stock.get("catalyst_score") or 0
            if float(score) >= 70 or float(catalyst) >= 7:
                ticker = str(stock.get("ticker") or "").upper()
                if ticker and ticker not in flagged:
                    flagged.append(ticker)
            if len(flagged) == 3:
                break
    except Exception:
        pass
    return {
        "macro_bias": bias,
        "vix_level": vix_line,
        "briefing": " ".join(pieces) + " AI analysis is temporarily unavailable, so this read uses verified live market fields only.",
        "tickers_flagged": flagged,
        "provider": "Live market-data fallback",
        "degraded": True,
    }


# A briefing older than this is written before most of the session happened,
# so it is shown as a record of the morning rather than as a current read.
BRIEFING_STALE_MINUTES = 180
BRIEFING_VIX_REFRESH_POINTS = 1.0


def _briefing_market_snapshot() -> dict:
    """Return the live fields that can make a cached briefing misleading."""
    try:
        context = _get_mkt_ctx() or {}
    except Exception:
        return {}
    try:
        vix = float(context.get("vix_level"))
    except (TypeError, ValueError):
        vix = None
    return {
        "vix_level": vix,
        "regime": str(context.get("regime") or "").strip(),
        "vix_as_of": context.get("vix_as_of") or "",
    }


def _cached_briefing_matches_market(briefing: dict, snapshot: dict) -> bool:
    """Reject a briefing when its VIX premise has materially changed.

    Older cache rows did not store a structured snapshot, so recover the
    number from the displayed VIX sentence. This is deliberately a material
    threshold rather than every tick: it keeps model usage bounded without
    letting a pre-session close masquerade as the live volatility regime.
    """
    current = snapshot.get("vix_level")
    if current is None:
        return True

    saved = (briefing.get("market_snapshot") or {}).get("vix_level")
    if saved is None:
        match = re.search(r"\bVIX\s+(?:at\s+)?(\d+(?:\.\d+)?)",
                          str(briefing.get("vix_level") or ""), re.I)
        saved = match.group(1) if match else None
    try:
        return abs(float(current) - float(saved)) < BRIEFING_VIX_REFRESH_POINTS
    except (TypeError, ValueError):
        return True


def _age_briefing(briefing: dict) -> dict:
    """Tell the reader when the briefing was written and whether it still holds.

    The briefing is generated once per ET day, which is a sensible way to spend
    one model call. What was not sensible was rendering it with only a date, so
    a read written at 4am sat under a live market story all day — one saying
    RISK ON above the fold and the other RISK OFF below it, with different VIX
    values and opposite claims about the 20 EMA, and nothing on the page to say
    which was fresher.

    Nothing here regenerates it. It reports the age, and where the live regime
    now disagrees with what the briefing concluded, it says so plainly instead
    of leaving the reader to notice two contradictory panels.
    """
    written = briefing.get("generated_at") or ""
    age_minutes = None
    if written:
        try:
            stamp = datetime.fromisoformat(str(written))
            now = _et_now()
            # Stamps written before this change are naive; _et_now() may be
            # aware. Subtracting one from the other raises, and the age then
            # silently came back as unknown — which is the state this was
            # meant to fix.
            if stamp.tzinfo and not now.tzinfo:
                stamp = stamp.replace(tzinfo=None)
            elif now.tzinfo and not stamp.tzinfo:
                stamp = stamp.replace(tzinfo=now.tzinfo)
            age_minutes = max(0, int((now - stamp).total_seconds() // 60))
        except (TypeError, ValueError):
            age_minutes = None

    briefing["age_minutes"] = age_minutes
    briefing["stale"] = bool(age_minutes is not None
                             and age_minutes > BRIEFING_STALE_MINUTES)
    briefing["written_label"] = ""
    if written:
        try:
            briefing["written_label"] = datetime.fromisoformat(
                str(written)).strftime("%-I:%M %p ET")
        except (TypeError, ValueError):
            briefing["written_label"] = ""

    briefing["conflict"] = ""
    try:
        live, live_label = _live_regime()
        stated = str(briefing.get("macro_bias") or "").lower().replace("-", "_")
        if live and stated and live != stated and stated in ("risk_on", "risk_off"):
            # "Written at earlier today" is not a sentence. With a stamp the
            # note names the time; without one it says the day and stops.
            label = briefing["written_label"]
            opening = f"Written at {label}" if label else "Written earlier today"
            said = stated.replace("_", " ")
            # Risk-on against risk-off is a contradiction. Risk-off against a
            # cautious or neutral read is the same call having softened, and
            # saying "contradicts" of it would overstate the case.
            opposed = {"risk_on", "risk_off"} == {live, stated}
            moved = ("The live regime now reads the other way, "
                     f"{live_label}." if opposed else
                     f"The live regime has since moved to {live_label}.")
            briefing["conflict"] = f"{opening}, when the read was {said}. {moved}"
        if live:
            # The badge shows the live verdict; what the text was written
            # under is kept, and the note above explains any difference.
            briefing["written_bias"] = stated or ""
            briefing["macro_bias"] = live
    except Exception as exc:
        logger.debug("briefing conflict check failed: %s", exc)
    return briefing


def _live_regime() -> tuple[str, str]:
    """The current regime as (bucket, label).

    The bucket is for comparing; the label is what the reader is looking at.
    Printing the bucket put a fourth word on a page that already had one: the
    pulse strip said Caution, the market story said CAUTION, and the briefing
    note underneath announced that "the live regime is now neutral" — which is
    the internal bucket "Caution" falls into, and a word nothing else on the
    page uses.
    """
    try:
        context = _get_mkt_ctx() or {}
    except Exception:
        return "", ""
    label = str(context.get("regime") or context.get("market_regime") or "").strip()
    if not label:
        return "", ""
    raw = label.lower()
    if "no" in raw and "trade" in raw:
        bucket = "no_trade"
    elif "risk" in raw and "on" in raw:
        bucket = "risk_on"
    elif "risk" in raw and "off" in raw:
        bucket = "risk_off"
    else:
        bucket = "neutral"
    shown = str(context.get("regime_label") or "").strip() or label.replace("_", " ").replace("-", " ").title()
    return bucket, shown


def _live_regime_bias() -> str:
    """The regime bucket alone. Kept because the briefing check reads it."""
    return _live_regime()[0]


@app.route("/api/ai_briefing")
def api_ai_briefing():
    """
    Return today's AI morning briefing (macro_bias, vix_level, briefing, tickers_flagged).

    Caching: one call to Nebius per calendar day (ET). Returns the cached row
    immediately on subsequent requests. Pass ?refresh=true to force a fresh call.
    """
    force_refresh = request.args.get("refresh", "").lower() == "true"
    today_et = _et_now().strftime("%Y-%m-%d")
    _last_err = None
    cached = None
    snapshot = _briefing_market_snapshot()
    rejected_stale_cache = False

    if not force_refresh:
        cached = get_ai_briefing(today_et)
        if cached and _cached_briefing_matches_market(cached, snapshot):
            cached["cached"] = True
            cached["date"]   = today_et
            return jsonify({"ok": True, "briefing": _age_briefing(cached)})
        rejected_stale_cache = bool(cached)

    # Build market data snapshot and call Nebius
    try:
        market_text = _build_briefing_market_text()
        result      = _generate_ai_briefing(market_text)
        # Validate required fields; fill defaults if LLM omits them
        result.setdefault("macro_bias",      "neutral")
        result.setdefault("vix_level",       "VIX data unavailable")
        result.setdefault("briefing",        "Briefing unavailable — market data is loading.")
        result.setdefault("tickers_flagged", [])
        result["cached"] = False
        result["date"]   = today_et
        result["market_snapshot"] = snapshot
        # Stamp the moment, not just the day. One call per day is a reasonable
        # cost decision; presenting a 4am read at 8pm as though it were current
        # is not, and that is what a date-only stamp did.
        result["generated_at"] = _et_now().isoformat()
        save_ai_briefing(today_et, result)
        return jsonify({"ok": True, "briefing": _age_briefing(result)})
    except Exception as exc:
        logger.error("api_ai_briefing provider call failed: %s", exc, exc_info=True)
        _last_err = "Briefing refresh unavailable. Showing the dated cached briefing."

    # Fall back to today's cached briefing (if any) rather than returning an error
    fallback = get_ai_briefing(today_et)
    if fallback and not rejected_stale_cache:
        fallback["cached"] = True
        fallback["date"]   = today_et
        fallback["error"]  = _last_err
        return jsonify({"ok": True, "briefing": _age_briefing(fallback)})

    # Never make a vendor/model entitlement error the content of the product.
    fallback = _live_data_briefing()
    fallback["cached"] = False
    fallback["date"] = today_et
    fallback["generated_at"] = _et_now().isoformat()
    fallback["market_snapshot"] = snapshot
    save_ai_briefing(today_et, fallback)
    return jsonify({"ok": True, "briefing": _age_briefing(fallback)})


@app.route("/api/narrate_score")
def api_narrate_score():
    """
    Return a 2-3 sentence AI narration of why a ticker scored the way it did.
    Params: ticker, total, catalyst, setup, volume, macro_gate
    Cached per (ticker, today_ET, score_key) so Nebius is only called once per unique score.
    """
    import json as _j
    from openai import OpenAI

    ticker     = (request.args.get("ticker") or "").upper().strip()
    total      = request.args.get("total",     "N/A")
    catalyst   = request.args.get("catalyst",  "N/A")
    setup      = request.args.get("setup",     "N/A")
    volume     = request.args.get("volume",    "N/A")
    macro_gate = request.args.get("macro_gate","N/A")

    if not ticker:
        return jsonify({"ok": False, "error": "ticker required"}), 400

    today_et  = _et_now().strftime("%Y-%m-%d")
    score_key = f"{total}_C{catalyst}_S{setup}_V{volume}"

    cached = get_score_narration(ticker, today_et, score_key)
    if cached:
        return jsonify({"ok": True, "narration": cached, "cached": True})

    _NARRATE_SYSTEM = (
        'You are the score narrator for a swing trading engine. '
        'You receive a ticker and its scores. '
        'Explain in 2-3 sentences WHY it scored this way and what the trader should watch. '
        'Never predict price. Never change or recalculate the scores — narrate only. '
        'Respond in JSON: {"ticker": "", "narration": "", "watch_for": ""}'
    )
    user_msg = (
        f"Ticker: {ticker}\n"
        f"Total swing score: {total}/10\n"
        f"Catalyst score: {catalyst}/10\n"
        f"Setup score: {setup}/10\n"
        f"Volume score: {volume}/10\n"
        f"Macro gate: {macro_gate}"
    )
    if not os.environ.get("NEBIUS_API_KEY"):
        return jsonify({"ok": False, "error": "AI read is not configured"}), 503
    try:
        client = OpenAI(
            base_url="https://api.tokenfactory.nebius.com/v1/",
            api_key=os.environ.get("NEBIUS_API_KEY"),
        )
        response = client.chat.completions.create(
            model="meta-llama/Llama-3.3-70B-Instruct",
            max_tokens=256,
            temperature=0.3,
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": _NARRATE_SYSTEM},
                {"role": "user",   "content": user_msg},
            ],
        )
        result = _j.loads(response.choices[0].message.content)
        result.setdefault("ticker",    ticker)
        result.setdefault("narration", "")
        result.setdefault("watch_for", "")
        save_score_narration(ticker, today_et, score_key, result)
        return jsonify({"ok": True, "narration": result, "cached": False})
    except Exception as exc:
        # An AI-provider outage is not a server error, and its raw message
        # (URLs, request ids) is not for the page.
        logger.warning("api_narrate_score failed: %s", exc)
        return jsonify({"ok": False, "error": "AI read is unavailable right now"}), 503


@app.route("/api/journal_summary")
def api_journal_summary():
    """
    Return an AI weekly trading journal summary.
    Optional param: week (e.g. '2026-W27'). Defaults to current ISO week.
    Cached per week_key.
    """
    import json as _j
    from openai import OpenAI

    week_param = (request.args.get("week") or "").strip()
    if week_param:
        week_key = week_param
    else:
        now_et   = _et_now()
        iso_cal  = now_et.isocalendar()
        week_key = f"{iso_cal[0]}-W{iso_cal[1]:02d}"

    # Per user: the cache is keyed on the week alone in the table, so the key
    # itself has to carry the identity or one account's summary is served to
    # every other account asking for the same week.
    cache_key = f"u{current_user_id()}:{week_key}"
    cached = get_journal_summary(cache_key)
    if cached:
        return jsonify({"ok": True, "summary": cached, "week_key": week_key, "cached": True})

    # Pull trades for the week from the journal table
    try:
        # Derive Monday–Sunday date range from week_key
        import datetime as _dt
        year, wnum = int(week_key.split("-W")[0]), int(week_key.split("-W")[1])
        monday  = _dt.date.fromisocalendar(year, wnum, 1)
        sunday  = monday + _dt.timedelta(days=6)
        from database import get_db as _get_db
        conn = _get_db()
        # Scoped to the caller. Every other journal query in the app filters on
        # user_id; this one did not, so the summary it returned described every
        # account's trades for the week — tickers, prices, P&L and notes.
        rows = conn.execute(
            "SELECT * FROM journal WHERE user_id = ? AND trade_date >= ? "
            "AND trade_date <= ? ORDER BY trade_date ASC",
            (current_user_id(), str(monday), str(sunday)),
        ).fetchall()
        conn.close()
        trades = [dict(r) for r in rows]
    except Exception as exc:
        logger.error("api_journal_summary: failed to pull trades: %s", exc)
        trades = []

    if not trades:
        fallback = {
            "week_summary":    "No trades logged for this week.",
            "rule_adherence":  "N/A",
            "top_mistake":     "N/A",
            "one_improvement": "Log your trades consistently to unlock weekly AI reviews.",
        }
        return jsonify({"ok": True, "summary": fallback, "week_key": week_key, "cached": False})

    lines = [f"Week: {week_key}  ({len(trades)} trades)"]
    for t in trades:
        pnl  = t.get("pnl_pct")
        pnl_s = f"{pnl:+.1f}%" if pnl is not None else "N/A"
        lines.append(
            f"  {t.get('trade_date')} {t.get('ticker')} {t.get('direction','')} "
            f"entry={t.get('entry_price')} exit={t.get('exit_price')} "
            f"pnl={pnl_s} result={t.get('result','')} "
            f"setup={t.get('setup_type','')} notes={t.get('notes','')}"
        )
    trades_text = "\n".join(lines)

    _JOURNAL_SYSTEM = (
        "You are a trading journal coach reviewing a swing trader's week. "
        "Summarize: rule adherence, repeated mistakes, what worked, one specific improvement for next week. "
        "Honest, direct, no cheerleading. "
        'Respond in JSON: {"week_summary": "", "rule_adherence": "", "top_mistake": "", "one_improvement": ""}'
    )
    try:
        client = OpenAI(
            base_url="https://api.tokenfactory.nebius.com/v1/",
            api_key=os.environ.get("NEBIUS_API_KEY"),
        )
        response = client.chat.completions.create(
            model="meta-llama/Llama-3.3-70B-Instruct",
            max_tokens=512,
            temperature=0.3,
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": _JOURNAL_SYSTEM},
                {"role": "user",   "content": trades_text},
            ],
        )
        result = _j.loads(response.choices[0].message.content)
        result.setdefault("week_summary",    "")
        result.setdefault("rule_adherence",  "")
        result.setdefault("top_mistake",     "")
        result.setdefault("one_improvement", "")
        save_journal_summary(cache_key, result)
        return jsonify({"ok": True, "summary": result, "week_key": week_key, "cached": False})
    except Exception as exc:
        logger.error("api_journal_summary Nebius call failed: %s", exc, exc_info=True)
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.route("/api/earnings_digest")
def api_earnings_digest():
    """
    Return an AI earnings digest for swing-trading watch tickers.
    Cached per today's ET date.
    """
    import json as _j
    from openai import OpenAI

    today_et = _et_now().strftime("%Y-%m-%d")
    cached   = get_earnings_digest(today_et)
    if cached:
        return jsonify({"ok": True, "digest": cached, "cached": True})

    WATCH_TICKERS = ["AMD", "ANET", "FN", "TSM", "ISRG", "EME", "GOOG"]

    # Pull earnings dates from stock_data table
    earnings_info = []
    try:
        from database import get_db as _get_db
        conn = _get_db()
        rows = conn.execute(
            f"SELECT ticker, earnings_date, catalyst_summary, news_headlines "
            f"FROM stock_data WHERE ticker IN ({','.join('?' * len(WATCH_TICKERS))})",
            WATCH_TICKERS,
        ).fetchall()
        conn.close()
        from data_fetcher import headline_text as _headline_text
        for r in rows:
            row = dict(r)
            # Headlines are stored as JSON and may be bare strings or records.
            # The prompt wants the text either way, not a dict repr.
            try:
                import json as _json
                parsed = _json.loads(row.get("news_headlines") or "[]")
                row["news_headlines"] = [_headline_text(h) for h in parsed
                                         if _headline_text(h)]
            except Exception:
                row["news_headlines"] = []
            earnings_info.append(row)
    except Exception as exc:
        logger.debug("api_earnings_digest: db lookup failed: %s", exc)

    # Also pull from intel engine's earnings calendar
    try:
        intel_data = _intel.get_intel_summary()
        all_earn   = (
            intel_data.get("earnings", {}).get("today", []) +
            intel_data.get("earnings", {}).get("tomorrow", []) +
            intel_data.get("earnings", {}).get("this_week", [])
        )
        watch_set = set(WATCH_TICKERS)
        intel_earn = [e for e in all_earn if e.get("ticker", "").upper() in watch_set]
    except Exception:
        intel_earn = []

    lines = [f"Swing trader earnings watch  Date: {today_et}"]
    lines.append(f"Tickers: {', '.join(WATCH_TICKERS)}")
    lines.append("")

    for t in WATCH_TICKERS:
        db_row = next((r for r in earnings_info if r.get("ticker") == t), {})
        earn_date = db_row.get("earnings_date") or "unknown"
        summary   = db_row.get("catalyst_summary") or ""
        # Check intel calendar for precise date/time
        ie = next((e for e in intel_earn if e.get("ticker", "").upper() == t), {})
        if ie:
            earn_date = ie.get("date") or ie.get("date_label") or earn_date
        lines.append(f"{t}: earnings {earn_date}  catalyst_summary={summary[:120] if summary else 'N/A'}")

    digest_text = "\n".join(lines)

    _EARNINGS_SYSTEM = (
        "Summarize what matters for a swing trader holding none of these but watching all: "
        "which earnings this week could move these tickers, expected dates, and any pre-announcement sector reads. "
        "4 sentences max. "
        'JSON: {"digest": "", "key_dates": []}'
    )
    try:
        client = OpenAI(
            base_url="https://api.tokenfactory.nebius.com/v1/",
            api_key=os.environ.get("NEBIUS_API_KEY"),
        )
        response = client.chat.completions.create(
            model="meta-llama/Llama-3.3-70B-Instruct",
            max_tokens=384,
            temperature=0.3,
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": _EARNINGS_SYSTEM},
                {"role": "user",   "content": digest_text},
            ],
        )
        result = _j.loads(response.choices[0].message.content)
        result.setdefault("digest",    "")
        result.setdefault("key_dates", [])
        save_earnings_digest(today_et, result)
        return jsonify({"ok": True, "digest": result, "cached": False})
    except Exception as exc:
        logger.error("api_earnings_digest Nebius call failed: %s", exc, exc_info=True)
        return jsonify({"ok": False, "error": "The earnings digest isn't available right now."}), 503


_WL_TAPE_CACHE = {"at": 0.0, "user": None, "items": []}


# Banner tiers, by list name — the tape styles a stock by the most
# important list it sits on. A+ is the money signal and leads the tape;
# blocked names stay visible but dimmed, as a standing warning.
_TAPE_TIER_RANK = {"aplus": 0, "avoid": 1, "extended": 2, "forming": 3,
                   "standard": 4}


def _tape_tier(list_name: str) -> str:
    name = (list_name or "").upper()
    if "A+" in name:
        return "aplus"
    if "AVOID" in name or "BLOCKED" in name:
        return "avoid"
    if "EXTENDED" in name or "CHASE" in name:
        return "extended"
    if "FORMING" in name or "SETUPS" in name:
        return "forming"
    return "standard"


def _tape_watchlist_items():
    """Every stock on every one of the user's lists, as banner tape items.

    A new account has no lists and gets the index tape alone; the moment
    a list exists, its stocks join the banner. Each item carries the tier
    of the highest-signal list it belongs to, and items sort A+ first so
    the ready setups lead the rotation. Cached 60s per user so the tape's
    45s poll doesn't refetch quotes.
    """
    import time as _time
    try:
        uid = current_user_id()
    except Exception:
        return []
    now = _time.time()
    if _WL_TAPE_CACHE["user"] == uid and now - _WL_TAPE_CACHE["at"] < 60:
        return list(_WL_TAPE_CACHE["items"])
    # Stale or cold: never block the page on ~85 quote fetches. Serve what
    # we have (possibly nothing) and rebuild in the background — the tape's
    # 45s poll picks the stocks up, same as the index tape's cold start.
    if _WL_TAPE_CACHE.get("refreshing_for") != uid:
        _WL_TAPE_CACHE["refreshing_for"] = uid
        import threading as _th
        _th.Thread(target=_rebuild_tape_watchlist, args=(uid,),
                   daemon=True, name="wl_tape_refresh").start()
    return list(_WL_TAPE_CACHE["items"]
                if _WL_TAPE_CACHE["user"] == uid else [])


def _rebuild_tape_watchlist(uid):
    """Background rebuild of one user's banner watchlist items."""
    import time as _time
    items = []
    try:
        seen = {"SPY", "QQQ", "DIA", "IWM", "VIX", "ES", "NQ"}
        tier_of: dict[str, str] = {}
        order: list[str] = []
        for row in (get_all_watchlists(uid) or []):
            tier = _tape_tier(row["name"] or "")
            for t in (get_watchlist_stocks(row["id"]) or []):
                t = (t or "").upper()
                if not t or t in seen:
                    continue
                if t not in tier_of:
                    tier_of[t] = tier
                    order.append(t)
                elif _TAPE_TIER_RANK[tier] < _TAPE_TIER_RANK[tier_of[t]]:
                    tier_of[t] = tier
        tickers = sorted(order,
                         key=lambda t: (_TAPE_TIER_RANK[tier_of[t]],
                                        order.index(t)))
        if tickers and _MKT_AVAILABLE:
            try:
                from globe_sectors import resolve_unknown_async, sector_map
                sectors = sector_map(tickers)
                if _BACKGROUND_ENABLED:
                    resolve_unknown_async(tickers, known=sectors)
            except Exception:
                sectors = {}
            prices = _mkt._fetch_prices_chart(tickers, period="5d")
            for t in tickers:
                series = prices.get(t) or []
                px = round(series[-1], 2) if series else None
                pct = (round((series[-1] / series[-2] - 1) * 100, 2)
                       if len(series) >= 2 and series[-2] else None)
                items.append({"symbol": t, "logo": _mkt.logo_url(t),
                              "price": px, "change_pct": pct,
                              "watchlist": True, "tier": tier_of[t],
                              "sector": sectors.get(t)})
            # Pre-market / after-hours moves ride alongside the day's move
            # (PRE / AH on the tape and the globe chips), never replace it.
            _ext = _mkt.extended_quotes(tickers)
            _sess = _mkt.market_session() if _ext else None
            for _item in items:
                _q = _ext.get(_item["symbol"])
                if _q and _sess in ("pre", "post"):
                    _item["ext"] = _sess
                    _item["ext_price"] = _q["price"]
                    _item["ext_pct"] = _q["pct"]
    except Exception as exc:
        logger.debug("tape watchlist items unavailable: %s", exc)
    _WL_TAPE_CACHE.update(at=_time.time(), user=uid, items=items)
    _WL_TAPE_CACHE["refreshing_for"] = None


def _overlay_live_prices(payload):
    """Lay the shared live quotes over a payload's stock summaries.

    The dashboard and Quick mode poll a database that refreshes every ~45 s.
    Only the price and the day's change move here; scores and states stay
    as the scanner computed them.
    """
    stocks = (payload or {}).get("stocks") if isinstance(payload, dict) else None
    if not stocks or not _MKT_AVAILABLE:
        return payload
    try:
        live = _mkt.live_quotes([s.get("ticker") for s in stocks if isinstance(s, dict)])
    except Exception as exc:
        logger.debug("live price overlay: %s", exc)
        return payload
    for stock in stocks:
        q = live.get((stock or {}).get("ticker") or "")
        if not q or q.get("price") is None:
            continue
        stock["current_price"] = round(float(q["price"]), 2)
        if q.get("change_pct") is not None:
            stock["gap_pct"] = q["change_pct"]
            stock["gap_display"] = f"{q['change_pct']:+.2f}%"
            stock["gap_class"] = "positive" if q["change_pct"] >= 0 else "negative"
        stock["price_live"] = True
    return payload


@app.route("/api/market-tape")
def api_market_tape():
    """Market banner tape: indexes, futures, and the user's watchlist."""
    try:
        if _MKT_AVAILABLE:
            items = list(_mkt.get_market_tape())
        else:
            items = []
        # A watchlist ticker that is already an index item (SPY, QQQ…) shows once.
        have = {str(i.get("symbol") or "").upper() for i in items}
        items += [i for i in _tape_watchlist_items()
                  if str(i.get("symbol") or "").upper() not in have]
        # Every ticker on the tape gets the shared few-seconds-old quote
        # where one exists; the tape polls every 3 s.
        if _MKT_AVAILABLE:
            try:
                items = _mkt.overlay_live_tape(items)
            except Exception as exc:
                logger.debug("api_market_tape live overlay: %s", exc)
        # The Command Center's "Live market" badge follows this: live when
        # the shared feed is actually pricing the tape right now. It used to
        # be fixed when the page rendered, so a page opened while the feed
        # was warming up (just after a deploy) said "latest available" all day.
        live = False
        if _MKT_AVAILABLE and any(i.get("live") for i in items):
            try:
                live = _mkt.pulse_session() in ("pre", "regular", "post", "overnight")
            except Exception:
                live = False
        resp = jsonify({"ok": True, "items": items, "live": live})
        resp.headers["Cache-Control"] = "no-store"
        return resp
    except Exception as exc:
        logger.error("api_market_tape: %s", exc, exc_info=True)
        return jsonify({"ok": False, "items": []})


@app.route("/api/account/summary")
def api_account_summary():
    """Portfolio total as JSON.

    The Risk page's position sizer used to scrape the rendered /account
    HTML for the number — one markup change away from silently breaking.
    This is the stable contract instead.
    """
    try:
        combined = _get_portfolio_data(current_user_id()) or {}
        if not combined.get("connected"):
            return jsonify({"ok": False, "error": "No brokerage connected."})
        return jsonify({
            "ok": True,
            "total_value": combined.get("total_value"),
            "broker_count": combined.get("broker_count"),
        })
    except Exception as exc:
        logger.error("api_account_summary: %s", exc, exc_info=True)
        return jsonify({"ok": False, "error": "Portfolio unavailable right now."})


# ---------------------------------------------------------------------------
# WebSocket endpoints — real-time push updates
# ---------------------------------------------------------------------------

@sock.route("/ws/dashboard")
def ws_dashboard(ws):
    """
    WebSocket endpoint for live dashboard updates.
    Sends an immediate snapshot on connect, then pushes every 3 s.
    Payload includes ranked stocks, market_temp, scanner, and alert_count
    so the client never needs separate HTTP polls for any of those feeds.
    """
    wl_id = get_active_wl_id()
    try:
        ws.send(_json.dumps(_build_dashboard_payload(wl_id)))
        last_push = _time.monotonic()
        while True:
            try:
                msg = ws.receive(timeout=1.0)
                if msg is None:
                    break   # clean client close
            except Exception:
                break       # network error or close
            if _time.monotonic() - last_push >= 3.0:
                ws.send(_json.dumps(_build_dashboard_payload(wl_id)))
                last_push = _time.monotonic()
    except Exception as exc:
        logger.debug("ws_dashboard closed (wl_id=%s): %s", wl_id, exc)


@sock.route("/ws/quick")
def ws_quick(ws):
    """
    WebSocket endpoint for Quick Mode live updates.
    Sends an immediate snapshot on connect, then pushes fresh data every 15 s.
    """
    wl_id = get_active_wl_id()
    try:
        ws.send(_json.dumps(_build_quick_payload(wl_id)))
        last_push = _time.monotonic()
        while True:
            try:
                msg = ws.receive(timeout=1.0)
                if msg is None:
                    break
            except Exception:
                break
            if _time.monotonic() - last_push >= 5.0:
                ws.send(_json.dumps(_build_quick_payload(wl_id)))
                last_push = _time.monotonic()
    except Exception as exc:
        logger.debug("ws_quick closed (wl_id=%s): %s", wl_id, exc)


@app.route("/api/alerts")
def api_alerts():
    """Return the most recent swing alerts as JSON."""
    return jsonify(get_alerts())


@app.route("/alerts/clear", methods=["POST"])
def alerts_clear():
    """Dismiss all pending alerts."""
    _clear_alerts()
    return redirect(url_for("dashboard"))


@app.route("/api/watchlist")
def api_watchlist():
    """Return active watchlist as ranked JSON."""
    wl_id    = get_active_wl_id()
    watchlist = get_watchlist_stocks(wl_id) if wl_id else []
    data_map  = {s["ticker"]: s for s in get_all_stock_data()}
    stocks    = [data_map[t] for t in watchlist if t in data_map]
    return jsonify(rank_stocks(stocks))


def batch_refresh_exec_states(tickers: list[str], data_map: dict) -> dict:
    """
    Re-fetch live data and re-evaluate exec_state for all tickers in parallel.

    Uses a thread pool so yfinance calls run concurrently (one thread per ticker).
    If a ticker's exec_state or key live fields changed, persists the update via
    update_live_fields() so triggered_at timestamps stay accurate.

    Returns an updated data_map {ticker: refreshed_stock_dict}.
    """
    if not tickers:
        return data_map

    refreshed_map = dict(data_map)

    def _refresh_one(ticker):
        existing = data_map.get(ticker)
        if not existing:
            return ticker, None
        try:
            updated = live_refresh_stock(ticker, existing)
            return ticker, updated
        except Exception as exc:
            logger.warning("live_refresh_stock failed for %s: %s", ticker, exc)
            return ticker, None

    max_workers = min(len(tickers), 8)   # cap at 8 concurrent yfinance calls
    # Do NOT use 'with ThreadPoolExecutor' — its __exit__ calls shutdown(wait=True)
    # which blocks indefinitely when yfinance threads hang on cloud IPs.
    pool = ThreadPoolExecutor(max_workers=max_workers)
    try:
        futures = {pool.submit(_refresh_one, t): t for t in tickers}
        try:
            for future in as_completed(futures, timeout=25):
                try:
                    ticker, updated = future.result()
                except Exception as exc:
                    logger.warning("batch_refresh future result failed: %s", exc)
                    continue
                if updated is None:
                    continue
                refreshed_map[ticker] = updated
                # Persist if exec_state or any scored field changed
                old = data_map.get(ticker, {})
                _changed_fields = (
                    "exec_state", "momentum_score", "setup_score", "orb_status",
                    "orb_ready", "entry_quality", "order_block", "setup_type",
                )
                if any(updated.get(f) != old.get(f) for f in _changed_fields):
                    try:
                        update_live_fields(updated)
                    except Exception as exc:
                        logger.warning("update_live_fields failed for %s: %s", ticker, exc)
        except Exception:
            logger.warning("batch_refresh_exec_states: timed out — returning partial results")
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    return refreshed_map


def _stock_summary(s: dict) -> dict:
    """Return a JSON-safe subset of an annotated stock dict for live updates."""
    fields = [
        "ticker", "current_price", "gap_pct", "gap_display", "gap_class",
        "rel_volume", "avg_volume",
        "momentum_score", "momentum_reason", "momentum_confidence",
        "setup_score", "setup_reason", "setup_confidence", "setup_type",
        "catalyst_score", "catalyst_reason", "catalyst_confidence", "catalyst_summary",
        "catalyst_category", "headlines_fetched_at",
        "catalyst_tags", "headline_freshness",
        "exec_state", "display_exec_state", "exec_class",
        "final_action", "final_action_class", "final_action_reason",
        "combined_confidence", "combined_conf_class",
        "orb_ready", "orb_class", "orb_high", "orb_low", "orb_status",
        "orb_status_class", "orb_phase", "orb_phase_label", "orb_phase_class",
        "orb_action", "orb_action_class", "orb_action_sub", "orb_price_pct",
        "order_block", "ob_class",
        "entry_quality", "entry_class", "entry_note",
        "trade_bias", "bias_class",
        "score_class", "cat_score_class", "mom_score_class",
        "freshness", "freshness_class",
        "setup_type_class",
        "last_updated",
        "position_size",
        "prev_close", "premarket_high", "premarket_low",
        "prev_day_high", "prev_day_low",
        "secondary_tier", "secondary_tier_class",
        # Canonical classification (classifier.classify) — keep these in
        # sync with annotate()'s output so every live-polled/WebSocket
        # consumer can group/filter by the same bucket/avoid flag the
        # server-rendered page used.
        "bucket", "avoid_blocked", "classify_reason",
        "simplified_action", "simplified_action_class",
        # Swing fields (needed for live top-5 card patching)
        "swing_score", "swing_score_class", "swing_grade",
        "swing_status", "swing_status_class",
        "swing_setup_type", "swing_setup_type_class",
        "swing_confidence_label",
        "pullback_quality", "pullback_quality_class",
        "entry_zone_display",
        "entry_distance_display", "entry_distance_class",
        "resistance_distance_display",
        "risk_reward", "risk_reward_display", "risk_reward_class",
        "rr_quality_label", "rr_quality_class",
        "stop_level", "target_1", "target_2",
        "daily_trend", "h4_trend",
        "is_extended", "swing_data_available",
        # Needed for live badge patching on the detail page
        "trade_permission",
        # Relative Strength (needed by execution page)
        "rs_score_display", "rs_label", "rs_class", "rs_vs_qqq_display",
        # VWAP
        "vwap",
        # Sector
        "sector_etf", "sector_name", "sector_leading", "sector_class",
    ]
    return {f: s.get(f) for f in fields}


# ---------------------------------------------------------------------------
# Non-blocking background exec-state refresh
# ---------------------------------------------------------------------------
# Keeps yfinance calls entirely off the gunicorn request thread.
# Endpoints call _trigger_exec_state_refresh() and return stale DB data
# immediately; this background thread updates the DB asynchronously.

_bg_refresh_state: dict = {"active": False, "last_triggered": 0.0}
_bg_refresh_lock = threading.Lock()


def _trigger_exec_state_refresh(wl_id: int | None) -> None:
    """Fire-and-forget background refresh. No-op if one is already running or
    was triggered within the last 45 seconds."""
    with _bg_refresh_lock:
        now = _time.monotonic()
        if _bg_refresh_state["active"] or (now - _bg_refresh_state["last_triggered"]) < 45.0:
            return
        _bg_refresh_state["active"] = True
        _bg_refresh_state["last_triggered"] = now

    def _run():
        try:
            watchlist = get_watchlist_stocks(wl_id) if wl_id else []
            all_data  = get_all_stock_data()
            data_map  = {s["ticker"]: s for s in all_data}
            tickers   = [t for t in watchlist if t in data_map]
            if tickers:
                batch_refresh_exec_states(tickers, data_map)
        except Exception as exc:
            logger.warning("background exec-state refresh failed: %s", exc)
        finally:
            with _bg_refresh_lock:
                _bg_refresh_state["active"] = False

    threading.Thread(target=_run, daemon=True, name="exec-state-refresh").start()


# ---------------------------------------------------------------------------
# Shared payload builders (used by both REST endpoints and WebSocket handlers)
# ---------------------------------------------------------------------------

def _build_dashboard_payload(wl_id: int | None) -> dict:
    """Compute and return the full dashboard data dict (no request context needed)."""
    watchlist   = get_watchlist_stocks(wl_id) if wl_id else []
    _trade_mode = get_setting("trading_mode") or "SWING TRADE"
    all_data    = get_all_stock_data()
    data_map    = {s["ticker"]: s for s in all_data}
    _trigger_exec_state_refresh(wl_id)   # non-blocking; returns stale data this call
    stocks      = [annotate(data_map[t], trade_mode=_trade_mode) for t in watchlist if t in data_map]
    ranked    = rank_stocks(stocks)
    # Same compute_top5() used by the server-rendered dashboard — this used
    # to be a second, independently-tuned copy of the top5 rule, which is
    # exactly how the live-polled payload could disagree with what the page
    # showed on initial load for the same ticker a few seconds apart.
    top5      = compute_top5(ranked)
    no_trade     = compute_no_trade_assessment(ranked, top5)
    # Use display_exec_state (session-aware) so stale TRIGGERED stocks are not
    # shown in the live-alerts section outside regular market hours.
    triggered    = [] if no_trade["lock_signals"] else [s for s in ranked if s.get("display_exec_state") == "TRIGGERED"]
    top5_tickers = {s["ticker"] for s in top5}
    secondary    = compute_secondary_watchlist(ranked, top5_tickers)
    return {
        "type":           "dashboard",
        "server_time":    _et_now().strftime("%I:%M %p").lstrip("0") + " ET",
        "orb_session":    get_orb_session_banner(),
        "no_trade":       no_trade,
        "triggered":      [_stock_summary(s) for s in triggered],
        "top5":           [_stock_summary(s) for s in top5],
        "secondary":      [_stock_summary(s) for s in secondary],
        "ranked":         [_stock_summary(s) for s in ranked],
        # Bundled real-time feeds — served from cache, zero extra latency per push
        "market_temp":    _get_market_temperature(),
        "market_context": _get_market_context(),
        "scanner":        _scanner.get_scan_results(),
        "alert_count":    get_alert_count(),
        "scan_alert_count": get_unseen_scanner_alert_count(),
    }


def _smart_alerts() -> list:
    """Return recent alerts enriched with CRITICAL/HIGH/MEDIUM/WATCHLIST priority."""
    raw = get_alerts(limit=25)
    out = []
    for a in raw:
        atype    = a.get("alert_type", "")
        severity = a.get("severity", "medium")
        msg      = a.get("message", "")
        msg_up   = msg.upper()

        # Classify priority
        if atype in ("ready",) or "TRIGGERED" in msg_up or "BREAKOUT" in msg_up:
            priority = "CRITICAL"
        elif atype in ("aplus",) or severity == "high" or "A+" in msg or "READY" in msg_up:
            priority = "HIGH"
        elif atype in ("pre_confirm", "continuation") or severity == "medium":
            priority = "MEDIUM"
        else:
            priority = "WATCHLIST"

        out.append({**a, "priority": priority})
    return out


def _build_quick_payload(wl_id: int | None) -> dict:
    """Compute and return the quick-mode data dict (no request context needed)."""
    watchlist   = get_watchlist_stocks(wl_id) if wl_id else []
    _trade_mode = get_setting("trading_mode") or "SWING TRADE"
    all_data    = get_all_stock_data()
    data_map    = {s["ticker"]: s for s in all_data}
    _trigger_exec_state_refresh(wl_id)   # non-blocking; returns stale data this call
    stocks  = [annotate(data_map[t], trade_mode=_trade_mode) for t in watchlist if t in data_map]
    ranked  = rank_stocks(stocks)
    valid   = [s for s in ranked if not s.get("avoid_blocked") and s.get("trade_bias") != "Avoid"]
    return {
        "type":           "quick",
        "server_time":    _et_now().strftime("%I:%M %p").lstrip("0") + " ET",
        "orb_session":    get_orb_session_banner(),
        "stocks":         [_stock_summary(s) for s in valid],
        "mkt_ctx":        _get_mkt_ctx(),
        "smart_alerts":   _smart_alerts(),
    }


@app.route("/api/dashboard")
def api_dashboard():
    """JSON endpoint for live dashboard updates (price, state, ORB, scores)."""
    try:
        return jsonify(_overlay_live_prices(_build_dashboard_payload(get_active_wl_id())))
    except Exception as exc:
        logger.error("api_dashboard failed: %s", exc, exc_info=True)
        return jsonify({"error": "dashboard refresh failed"}), 500


@app.route("/api/market_context")
def api_market_context():
    """ES futures + sector ETF data for live gauge updates. Cached 30 s."""
    try:
        return jsonify(_get_market_context())
    except Exception as exc:
        logger.error("api_market_context failed: %s", exc, exc_info=True)
        return jsonify({"error": "market context unavailable"}), 500


@app.route("/api/scanner")
def api_scanner():
    """
    Live momentum scanner results — polled every 20 s by the dashboard.
    Returns current opportunities, last scan time, and market-hours flag.
    """
    try:
        return jsonify(_scanner.get_scan_results())
    except Exception as exc:
        logger.error("api_scanner failed: %s", exc, exc_info=True)
        return jsonify({"error": "scanner unavailable"}), 500


@app.route("/api/scanner/add", methods=["POST"])
def api_scanner_add():
    """
    Add a scanner-detected ticker to the active watchlist via AJAX.
    Body: {"ticker": "NVDA"}
    """
    data   = request.get_json(silent=True) or {}
    ticker = (data.get("ticker") or "").strip().upper()
    if not ticker or not ticker.isalpha() or len(ticker) > 6:
        return jsonify({"error": "invalid ticker"}), 400

    wl_id = get_active_wl_id()
    if not wl_id:
        return jsonify({"error": "no active watchlist"}), 400

    try:
        add_ticker_to_watchlist(wl_id, ticker)
        # Seed a loading placeholder so the row appears immediately
        upsert_loading_placeholder(ticker)
        logger.info("scanner_add  ticker=%s  wl=%s", ticker, wl_id)
        return jsonify({"ok": True, "ticker": ticker})
    except Exception as exc:
        logger.error("api_scanner_add failed: %s", exc, exc_info=True)
        return jsonify({"error": "could not add ticker"}), 500


@app.route("/api/scanner/alerts")
def api_scanner_alerts():
    """Return the most-recent scanner alerts (DB-persisted) as JSON."""
    try:
        return jsonify(get_scanner_alerts(limit=30))
    except Exception as exc:
        logger.error("api_scanner_alerts failed: %s", exc, exc_info=True)
        return jsonify([]), 500


@app.route("/api/scanner/alerts/seen", methods=["POST"])
def api_scanner_alerts_seen():
    """Mark all scanner alerts as seen (clears the unseen badge)."""
    try:
        mark_scanner_alerts_seen()
        return jsonify({"ok": True})
    except Exception as exc:
        logger.error("api_scanner_alerts_seen failed: %s", exc, exc_info=True)
        return jsonify({"error": str(exc)}), 500


@app.route("/api/scanner/alerts/clear", methods=["POST"])
def api_scanner_alerts_clear():
    """Delete all scanner alert rows."""
    try:
        clear_scanner_alerts()
        return jsonify({"ok": True})
    except Exception as exc:
        logger.error("api_scanner_alerts_clear failed: %s", exc, exc_info=True)
        return jsonify({"error": str(exc)}), 500


def _stock_live_refresh_now(ticker: str) -> None:
    stock = get_stock_data(ticker)
    if not stock:
        return
    stock = live_refresh_stock(ticker, stock)
    update_live_fields(stock)


def _kick_stock_live_refresh(ticker: str) -> None:
    """Re-run the per-stock refresh (headlines, Polygon/Yahoo price + volume,
    swing structure when stale) at most once per _STOCK_LIVE_MIN_S per ticker,
    in the background, one at a time.

    The detail page polls every 3 s. Doing this work inside the request meant
    several uncached vendor calls per poll per open tab; a slow vendor then
    held all of a worker's threads and the whole site timed out. The price
    on every poll comes from the shared live feed instead, which is real time.
    """
    import threading as _th
    now = _time.time()
    with _STOCK_LIVE_LOCK:
        st = _STOCK_LIVE_STATE.setdefault(ticker, {"at": 0.0, "running": False})
        if st["running"] or now - st["at"] < _STOCK_LIVE_MIN_S:
            return
        st["running"] = True
        st["at"] = now

    def _work():
        try:
            _stock_live_refresh_now(ticker)
        except Exception as exc:
            logger.warning("live_refresh_stock failed for %s: %s", ticker, exc)
        finally:
            with _STOCK_LIVE_LOCK:
                st["running"] = False
                st["at"] = _time.time()

    if os.environ.get("TRADESTAAR_NO_BACKGROUND", "").strip().lower() in ("1", "true", "yes"):
        _work()
    else:
        _th.Thread(target=_work, daemon=True, name=f"stock_live_{ticker}").start()


_STOCK_LIVE_STATE: dict = {}
_STOCK_LIVE_LOCK = __import__("threading").Lock()
_STOCK_LIVE_MIN_S = 20.0


# ── Live trading (Schwab) ────────────────────────────────────────────────────
# Preview → confirm with a signed, single-use token → place. Guardrails and
# the audit log live in live_trading.py; Schwab I/O in schwab_orders.py.

_LIVE_ACCT_CACHE: dict = {}
_LIVE_PLACE_LOCK = threading.Lock()


def _live_accounts(uid: int, force: bool = False) -> list:
    hit = _LIVE_ACCT_CACHE.get(uid)
    if hit and not force and _time.time() - hit[0] < 600:
        return hit[1]
    import schwab_orders
    accts = schwab_orders.account_numbers(uid)
    _LIVE_ACCT_CACHE[uid] = (_time.time(), accts)
    return accts


def _live_account(uid: int, cfg: dict) -> dict:
    accts = _live_accounts(uid)
    if not accts:
        raise PermissionError("No Schwab accounts found — reconnect Schwab in Account → Brokers")
    for a in accts:
        if a["hash"] == cfg.get("account") or a["last4"] == cfg.get("account"):
            return a
    return accts[0]


def _live_context(uid: int, t: dict, acct: dict) -> dict:
    """Fresh numbers the guardrails need: last price, position, buying power."""
    import schwab
    last = None
    try:
        q = schwab.fetch_quotes([t["symbol"]], user_id=uid).get(t["symbol"]) or {}
        last = q.get("price")
    except Exception as exc:
        logger.info("live quote %s: %s", t["symbol"], exc)
    if last is None and _MKT_AVAILABLE:
        # schwab.fetch_quotes returns {} for five minutes after any market
        # data error, so a market order was blocked with "No current price"
        # while the ticket itself showed bid/last/ask from the shared feed.
        # Use that same feed (only quotes younger than its max age).
        try:
            q = _mkt.live_quotes([t["symbol"]]).get(t["symbol"]) or {}
            if q.get("price"):
                last = float(q["price"])
        except Exception as exc:
            logger.info("live quote fallback %s: %s", t["symbol"], exc)
    pos_qty, bp = 0.0, None
    for a in schwab.fetch_accounts(user_id=uid):
        if str(a.get("account_number") or "") != acct["number"]:
            continue
        bp = a.get("buying_power")
        for p in a.get("positions") or []:
            if str(p.get("symbol") or "").upper() == t["symbol"]:
                pos_qty += float(p.get("quantity") or 0)
    today = _et_now().strftime("%Y-%m-%d")
    import live_trading
    opening = max(live_trading.opening_orders_today(uid, today),
                  len(get_journal_entries_for_date(today, uid) or []))
    locked = bool((get_daily_session(today, uid) or {}).get("locked"))
    return {"last": last, "position_qty": pos_qty, "buying_power": bp,
            "opening_today": opening, "session_locked": locked,
            "market_session": market_session_now(), "trade_date": today}


def _live_err(msg: str, code: int = 400):
    return jsonify({"ok": False, "error": msg}), code


# Schwab or an internal step failing is answered with 424, not 502: a 5xx
# body is rewritten to "Service temporarily unavailable" by
# _add_security_headers and can be swapped for an HTML page at Render's edge,
# so the ticket only ever showed "Server error (502)" and never the reason.
_LIVE_UPSTREAM = 424


def _live_upstream_err(where: str, exc: Exception):
    """A message the ticket can show: Schwab's own words, or a plain retry."""
    msg = str(exc)
    if isinstance(exc, RuntimeError) and msg.startswith("Schwab"):
        return _live_err(msg, _LIVE_UPSTREAM)
    logger.exception("live %s failed", where)
    if isinstance(exc, (TimeoutError, OSError)):
        return _live_err("Schwab didn't answer in time — try again in a moment", _LIVE_UPSTREAM)
    return _live_err(f"Couldn't {where} right now ({type(exc).__name__}) — try again in a moment",
                     _LIVE_UPSTREAM)


@app.route("/api/trade/status")
def api_trade_status():
    import live_trading
    uid = current_user_id()
    if not uid:
        return _live_err("Sign in first", 401)
    cfg = live_trading.settings(uid)
    out = {"ok": True, **cfg, "accounts": [], "connected": False}
    try:
        out["accounts"] = [{"last4": a["last4"], "hash": a["hash"]} for a in _live_accounts(uid)]
        out["connected"] = bool(out["accounts"])
        if out["accounts"]:
            out["account"] = _live_account(uid, cfg)["hash"]
    except Exception as exc:
        out["connect_error"] = str(exc)
    return jsonify(out)


@app.route("/api/trade/settings", methods=["POST"])
def api_trade_settings():
    import live_trading
    uid = current_user_id()
    if not uid:
        return _live_err("Sign in first", 401)
    d = request.get_json(silent=True) or {}
    enabled = d.get("enabled")
    if enabled is True and str(d.get("confirm") or "").strip().upper() != "LIVE":
        return _live_err('Type LIVE to turn on real-money trading')
    acct = d.get("account")
    if acct is not None and acct not in {a["hash"] for a in _live_accounts(uid)}:
        return _live_err("Unknown account")
    try:
        cfg = live_trading.save_settings(uid, enabled=enabled if isinstance(enabled, bool) else None,
                                         max_order_value=d.get("max_order_value"), account=acct)
    except (TypeError, ValueError) as exc:
        return _live_err(str(exc))
    logger.warning("live trading settings user=%s enabled=%s max=%s", uid, cfg["enabled"], cfg["max_order_value"])
    return jsonify({"ok": True, **cfg})


def _live_prepare(uid: int, raw: dict):
    """Validated ticket, payload, account, context and checks for a request."""
    import live_trading
    import schwab_orders
    t = schwab_orders.normalize_ticket(raw)
    cfg = live_trading.settings(uid)
    acct = _live_account(uid, cfg)
    payload = schwab_orders.build_payload(t)
    ctx = _live_context(uid, t, acct)
    blocks, warns, nums = live_trading.check(
        t, cfg=cfg, risk=get_risk_settings(uid), last=ctx["last"],
        position_qty=ctx["position_qty"], buying_power=ctx["buying_power"],
        opening_today=ctx["opening_today"], session_locked=ctx["session_locked"],
        market_session=ctx["market_session"])
    return t, cfg, acct, payload, ctx, blocks, warns, nums


@app.route("/api/trade/preview", methods=["POST"])
def api_trade_preview():
    import live_trading
    import schwab_orders
    uid = current_user_id()
    if not uid:
        return _live_err("Sign in first", 401)
    try:
        t, cfg, acct, payload, ctx, blocks, warns, nums = _live_prepare(uid, request.get_json(silent=True) or {})
    except schwab_orders.OrderError as exc:
        return _live_err(str(exc))
    except PermissionError as exc:
        return _live_err(str(exc), 403)
    except Exception as exc:
        return _live_upstream_err("check this order", exc)
    schwab_check = {}
    if not blocks:
        schwab_check = schwab_orders.preview(acct["hash"], payload, uid)
        blocks += [f"Schwab: {r}" for r in schwab_check.get("rejects") or []]
        warns += [f"Schwab: {w}" for w in schwab_check.get("warnings") or []]
    token = None if blocks else live_trading.make_token(app.secret_key, uid, acct["hash"], payload)
    return jsonify({"ok": True, "summary": schwab_orders.describe(t), "account_last4": acct["last4"],
                    "blocks": blocks, "warnings": warns, "est": nums, "token": token,
                    "ttl": live_trading.CONFIRM_TTL, "session": ctx["market_session"],
                    "commission": schwab_check.get("commission")})


@app.route("/api/trade/place", methods=["POST"])
def api_trade_place():
    import live_trading
    import schwab_orders
    uid = current_user_id()
    if not uid:
        return _live_err("Sign in first", 401)
    d = request.get_json(silent=True) or {}
    with _LIVE_PLACE_LOCK:
        try:
            t, cfg, acct, payload, ctx, blocks, warns, nums = _live_prepare(uid, d.get("ticket") or {})
        except schwab_orders.OrderError as exc:
            return _live_err(str(exc))
        except PermissionError as exc:
            return _live_err(str(exc), 403)
        except Exception as exc:
            return _live_upstream_err("check this order", exc)
        summary = schwab_orders.describe(t)
        try:
            nonce = live_trading.read_token(app.secret_key, d.get("token"), uid, acct["hash"], payload)
        except ValueError as exc:
            return _live_err(str(exc), 409)
        common = dict(account_last4=acct["last4"], summary=summary, payload=payload,
                      nonce=nonce, trade_date=ctx["trade_date"])
        if blocks:
            live_trading.log(uid, t, status="blocked", error="; ".join(blocks), **common)
            return jsonify({"ok": False, "error": blocks[0], "blocks": blocks}), 400
        try:
            order_id = schwab_orders.place(acct["hash"], payload, uid)
        except Exception as exc:
            live_trading.log(uid, t, status="failed", error=str(exc), **common)
            logger.error("LIVE ORDER FAILED user=%s %s: %s", uid, summary, exc)
            return _live_upstream_err("send this order", exc)
        live_trading.log(uid, t, status="placed", order_id=order_id, **common)
    logger.warning("LIVE ORDER PLACED user=%s acct=…%s %s id=%s", uid, acct["last4"], summary, order_id)
    return jsonify({"ok": True, "order_id": order_id, "summary": summary})


@app.route("/api/trade/orders")
def api_trade_orders():
    import live_trading
    import schwab_orders
    uid = current_user_id()
    if not uid:
        return _live_err("Sign in first", 401)
    try:
        acct = _live_account(uid, live_trading.settings(uid))
        orders = schwab_orders.todays_orders(acct["hash"], uid)
    except Exception as exc:
        logger.warning("live orders: %s", exc)
        return jsonify({"ok": False, "error": _live_plain(exc), "orders": [], "log": _live_log(uid)})
    return jsonify({"ok": True, "orders": orders, "log": _live_log(uid)})


def _live_plain(exc: Exception) -> str:
    msg = str(exc)
    if isinstance(exc, (RuntimeError, PermissionError)) and msg:
        return msg
    return "Couldn't load today's Schwab orders — try again in a moment"


def _live_log(uid: int) -> list:
    """Our own order log. Never lets a log problem hide Schwab's orders."""
    import live_trading
    try:
        return live_trading.recent(uid)
    except Exception as exc:
        logger.warning("live order log: %s", exc)
        return []


@app.route("/api/trade/cancel/<order_id>", methods=["POST"])
def api_trade_cancel(order_id):
    import live_trading
    import schwab_orders
    uid = current_user_id()
    if not uid:
        return _live_err("Sign in first", 401)
    try:
        acct = _live_account(uid, live_trading.settings(uid))
        schwab_orders.cancel(acct["hash"], order_id, uid)
    except schwab_orders.OrderError as exc:
        return _live_err(str(exc))
    except Exception as exc:
        return _live_upstream_err("cancel this order", exc)
    logger.warning("LIVE ORDER CANCEL user=%s id=%s", uid, order_id)
    return jsonify({"ok": True})


@app.route("/api/depth/<ticker>")
def api_depth(ticker):
    """Level 2 book and Time & Sales for one symbol (see market_depth.py).
    Asking keeps the symbol subscribed on the shared Schwab streamer."""
    import market_depth
    sym = market_depth.clean_symbol(ticker)
    if not sym:
        return jsonify({"ok": False, "error": "bad symbol"}), 400
    market_depth.request_symbol(sym)
    try:
        market_depth.ensure_started()
    except Exception as exc:
        logger.warning("depth streamer start: %s", exc)
    resp = jsonify({"ok": True, **market_depth.snapshot(sym)})
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/api/stock/<ticker>/live")
def api_stock_live(ticker):
    """JSON endpoint for live single-stock detail updates."""
    ticker = ticker.upper()
    stock  = get_stock_data(ticker)
    if not stock:
        return jsonify({"error": "not found"}), 404
    _kick_stock_live_refresh(ticker)
    if os.environ.get("TRADESTAAR_NO_BACKGROUND", "").strip().lower() in ("1", "true", "yes"):
        stock = get_stock_data(ticker) or stock
    # Overlay after the save above so the stored snapshot is untouched.
    try:
        import stock_page as _sp
        _sp.overlay_live(stock, _sp.live_quote(ticker))
    except Exception as exc:
        logger.debug("api_stock_live overlay %s: %s", ticker, exc)
    annotate(stock)
    result = _stock_summary(stock)
    result["server_time"] = _et_now().strftime("%I:%M %p").lstrip("0") + " ET"
    result["live_quote"] = stock.get("live_quote")
    result["session_label"] = _session_label(market_session_now())
    try:
        result["watch"] = _sp.watch_items(stock)
    except Exception:
        result["watch"] = []

    # Include coach so the detail page can patch the coach card on every poll
    try:
        _uid  = current_user_id()
        _plan = get_trade_plan(ticker, _uid)
        _mt   = _get_market_temperature()
        _rs   = get_risk_settings(_uid)
        result["coach"] = compute_trade_coach(stock, _plan, _mt, _rs)
        import trade_call as _tc
        result["call"] = _tc.build(stock, _mt, result.get("watch"), _rs)
    except Exception as _ce:
        logger.warning("api_stock_live coach failed for %s: %s", ticker, _ce)
    return jsonify(result)


@app.route("/api/stock/<ticker>/profile")
def api_stock_profile(ticker):
    """JSON endpoint: company name, sector, industry, description blurb.
    Cached in the DB for 30 days — first call per ticker hits Finnhub/yfinance,
    every call after that is instant."""
    ticker = ticker.upper()
    try:
        from intel_engine import fetch_company_profile
        profile = fetch_company_profile(ticker)
        return jsonify({"ok": True, "ticker": ticker, "profile": profile})
    except Exception as exc:
        logger.warning("api_stock_profile failed for %s: %s", ticker, exc)
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.route("/api/ticker-states")
def api_ticker_states():
    """
    Return the current ticker_state for every ticker in the active watchlist.

    Used by the dashboard JS to poll for state changes on loading/partial
    tickers and trigger a page reload when they transition to a stable state.

    Response:
        { "states": { "AMD": "partial", "LMT": "ready", ... } }
    """
    wl_id     = get_active_wl_id()
    watchlist = get_watchlist_stocks(wl_id) if wl_id else []
    all_data  = get_all_stock_data()
    data_map  = {s["ticker"]: s for s in all_data}
    states = {
        t: (data_map[t].get("ticker_state") or "loading") if t in data_map else "loading"
        for t in watchlist
    }
    return jsonify({"states": states})


# ---------------------------------------------------------------------------
# Template context — helpers available in every template
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Unified grade scale (DISPLAY ONLY — does not change how swing_score or the
# engine's swing_grade are computed). Normalises the engine's effective
# swing_grade (classifier._grade_for_bucket → A+/A/B+/B/B-/C/D/…) to the single
# scale used across every surface: A+, A, B+, B, and UNGRADED (everything else,
# ranked last / no letter shown).
# ---------------------------------------------------------------------------
_UGRADE_MAP = {
    "A+": ("A+", 4, "ugrade-aplus"),
    "A":  ("A",  3, "ugrade-a"),
    "B+": ("B+", 2, "ugrade-bplus"),
    "B":  ("B",  1, "ugrade-b"),
}

def _ugrade_info(swing_grade):
    """(label, rank, css) for a raw engine grade. UNGRADED → ('', 0, 'ugrade-none')."""
    return _UGRADE_MAP.get((swing_grade or "").strip().upper(), ("", 0, "ugrade-none"))

@app.template_filter("ugrade")
def _tf_ugrade(g):
    """Unified grade letter ('' when ungraded)."""
    return _ugrade_info(g)[0]

@app.template_filter("ugrank")
def _tf_ugrank(g):
    """Sort rank for a grade (A+=4 … B=1, ungraded=0)."""
    return _ugrade_info(g)[1]

@app.template_filter("ugcss")
def _tf_ugcss(g):
    """CSS class for the unified grade badge."""
    return _ugrade_info(g)[2]


# ── iPhone App Store build ────────────────────────────────────────────────
# The App Store app is a wrapper around this site that adds a marker to its
# user agent (default "TradestaarIOS"). Apple 3.2.1(viii): trading apps must
# come from the broker itself, so inside that app live order entry is off
# (paper trading, charts, alerts and research stay). The website, the Mac and
# the Android app are unchanged.
_IOS_TRADE_BLOCK = "Live trading isn't available in the iPhone app. Use Tradestaar in Safari or on your computer to place live orders."


def _is_ios_app() -> bool:
    marker = (os.environ.get("IOS_APP_UA_MARKER") or "TradestaarIOS").strip()
    try:
        return bool(marker) and marker.lower() in (request.headers.get("User-Agent") or "").lower()
    except RuntimeError:
        return False


@app.before_request
def _ios_app_no_live_trading():
    if request.path.startswith("/api/trade/") and _is_ios_app():
        if request.path == "/api/trade/status":
            return jsonify({"ok": True, "enabled": False, "available": False, "connected": False,
                            "accounts": [], "reason": _IOS_TRADE_BLOCK})
        return jsonify({"ok": False, "error": _IOS_TRADE_BLOCK}), 403


@app.context_processor
def inject_helpers():
    helpers = {
        "ios_app":              _is_ios_app(),
        "get_score_class":      get_score_class,
        "get_bias_class":       get_bias_class,
        "get_setup_type_class": get_setup_type_class,
        "get_confidence_class": get_confidence_class,
        "get_orb_class":        get_orb_class,
        "get_ob_class":         get_ob_class,
        "get_entry_class":      get_entry_class,
        "get_exec_class":       get_exec_class,
        "get_orb_status_class":  get_orb_status_class,
        "get_orb_phase_label":   get_orb_phase_label,
        "get_orb_action":        get_orb_action,
        "get_freshness_class":   get_freshness_class,
    }
    # Global market tape for the index banner (every page except Account).
    # Cached 60s in market_engine — cheap after the first render.
    try:
        _ep = (request.endpoint or "")
        if _ep != "account" and _MKT_AVAILABLE:
            helpers["market_tape"] = (list(_mkt.get_market_tape())
                                      + _tape_watchlist_items())
        else:
            helpers["market_tape"] = []
    except Exception:
        helpers["market_tape"] = []
    return helpers


# ---------------------------------------------------------------------------
# Deferred startup — seed demo data in a background thread so gunicorn can
# bind to its port immediately.  seed_demo_data() makes yfinance API calls
# which can take 30-120 s; running it synchronously at import time blocks
# gunicorn from ever opening a socket, causing Render to time-out the deploy.
# The demo_seeded flag inside the function prevents re-seeding on restart.
# ---------------------------------------------------------------------------
def _deferred_startup():
    from background_leader import is_leader as _is_leader
    if not _is_leader():
        return
    try:
        seed_demo_data()
    except Exception as _e:
        logger.error("deferred_startup seed error: %s", _e, exc_info=True)
    try:
        _startup_wls = get_all_watchlists(None)  # None = all users, background context
        for _wl in _startup_wls:
            _tickers = get_watchlist_stocks(_wl["id"])
            logger.info(
                "STARTUP watchlist '%s' (id=%s): %s",
                _wl["name"], _wl["id"], _tickers,
            )
    except Exception as _e:
        logger.error("deferred_startup watchlist log error: %s", _e, exc_info=True)

if _BACKGROUND_ENABLED:
    threading.Thread(target=_deferred_startup, daemon=True, name="startup-seed").start()


# ---------------------------------------------------------------------------
# Schwab Account Integration  (Phase 1 — read-only)
# ---------------------------------------------------------------------------
# Required env vars:  SCHWAB_CLIENT_ID  SCHWAB_CLIENT_SECRET  SCHWAB_REDIRECT_URI
# All routes guard against missing credentials gracefully.
# NO order-placement routes exist in this phase.
# ---------------------------------------------------------------------------

_schwab_account_cache: dict = {}  # keyed by user_id → {"data": ..., "ts": ...}
_SCHWAB_CACHE_TTL = 60   # refresh account data every 60 s


def _get_schwab_data(user_id: int = 1, force: bool = False) -> dict:
    """Return cached Schwab account summary for a user, refreshing when stale."""
    now   = _time.time()
    entry = _schwab_account_cache.get(user_id, {"data": None, "ts": 0.0})
    if not force and entry["ts"] and now - entry["ts"] < _SCHWAB_CACHE_TTL:
        return entry["data"]
    try:
        import schwab as _schwab
        data = _schwab.get_account_summary(user_id)
        _schwab_account_cache[user_id] = {"data": data, "ts": now}
        return data
    except Exception as _e:
        logger.warning("schwab cache refresh failed: %s", _e)
        return (entry["data"] or {
            "connected": False, "total_value": None, "buying_power": None,
            "daily_pnl": None, "total_unrealized": None,
            "open_positions": 0, "accounts": [], "error": str(_e),
        })


@app.post("/schwab/account/preferences")
def schwab_account_preferences_update():
    """Change local display preferences, never the actual brokerage account."""
    import schwab_account_preferences as prefs
    uid = current_user_id()
    data = request.form
    key = str(data.get("account_key") or "")
    if not uid:
        abort(401)
    if data.get("action") not in ("hide", "show", "wealth_on", "wealth_off"):
        abort(400)
    summary = _get_schwab_data(uid, force=True)
    if not summary.get("connected") or key not in {
        str(a.get("account_hash") or a.get("account_number") or "")
        for a in summary.get("accounts") or []
    }:
        abort(400, description="Account not available in the connected brokerage")
    existing = prefs.get_preferences(uid).get(key, {"visible": True, "include_wealth": True})
    visible, include = existing["visible"], existing["include_wealth"]
    action = data["action"]
    if action == "hide": visible = False
    if action == "show": visible = True
    if action == "wealth_on": include = True
    if action == "wealth_off": include = False
    prefs.update_preference(uid, key, visible=visible, include_wealth=include)
    flash("Account display preferences saved. Your Schwab account and transactions are unchanged.", "success")
    return redirect(url_for("schwab_account"))


@app.route("/schwab/account")
def schwab_account():
    """Schwab account overview page — read-only, Phase 1."""
    import schwab as _schwab
    from zoneinfo import ZoneInfo
    uid        = current_user_id()
    configured = _schwab.is_configured()
    tok_status = _schwab.token_status(uid)

    account_data = None
    balance_as_of = None
    orders_by_account = {}
    error_msg = None

    if tok_status["connected"]:
        try:
            account_data = _get_schwab_data(uid)
            stamp = (_schwab_account_cache.get(uid) or {}).get("ts")
            if stamp:
                balance_as_of = datetime.fromtimestamp(stamp, ZoneInfo("America/New_York"))
            if account_data.get("error"):
                error_msg = account_data["error"]
            else:
                for acct in account_data.get("accounts", []):
                    ah = acct.get("account_hash", "")
                    if ah:
                        try:
                            orders_by_account[ah] = _schwab.fetch_orders(ah, days_back=1, user_id=uid)
                        except Exception as _oe:
                            logger.warning("schwab orders fetch failed hash=%s: %s", ah, _oe)
                            orders_by_account[ah] = []
        except Exception as _e:
            error_msg = str(_e)
            logger.warning("schwab_account page error: %s", _e)

    import schwab_account_preferences as _prefs
    account_preferences = _prefs.get_preferences(uid)
    return render_template(
        "schwab_account.html",
        configured=configured,
        tok_status=tok_status,
        account_data=account_data,
        balance_as_of=balance_as_of,
        orders_by_account=orders_by_account,
        account_preferences=account_preferences,
        error_msg=error_msg,
    )


@app.route("/schwab/auth")
def schwab_auth():
    """Start the Schwab OAuth 2.0 PKCE flow."""
    import schwab as _schwab

    if not _schwab.is_configured():
        flash("Schwab API credentials not configured. Set SCHWAB_CLIENT_ID, "
              "SCHWAB_CLIENT_SECRET, and SCHWAB_REDIRECT_URI environment variables.", "warning")
        return redirect(url_for("schwab_account"))

    code_verifier, code_challenge = _schwab._pkce_pair()
    state = secrets.token_urlsafe(24)

    # Store PKCE verifier and state in Flask session (server-side, signed cookie)
    session["schwab_code_verifier"] = code_verifier
    session["schwab_state"]         = state

    auth_url = _schwab.build_auth_url(state, code_challenge)
    logger.info("schwab_auth  redirecting to Schwab  state=%s", state)
    return redirect(auth_url)


@app.route("/schwab/callback")
def schwab_callback():
    """OAuth callback — exchange code for tokens and store them."""
    import schwab as _schwab

    code      = request.args.get("code", "")
    state     = request.args.get("state", "")
    error     = request.args.get("error", "")
    error_desc= request.args.get("error_description", "")

    if error:
        flash(f"Schwab authorization denied: {error_desc or error}", "danger")
        return redirect(url_for("schwab_account"))

    # Validate state to prevent CSRF
    expected_state    = session.pop("schwab_state", None)
    code_verifier     = session.pop("schwab_code_verifier", None)

    if not state or state != expected_state:
        flash("OAuth state mismatch — possible CSRF. Please try again.", "danger")
        return redirect(url_for("schwab_account"))

    if not code:
        flash("No authorization code received from Schwab.", "danger")
        return redirect(url_for("schwab_account"))

    try:
        uid    = current_user_id()
        tokens = _schwab.exchange_code_for_tokens(code, code_verifier or "")
        _schwab.save_tokens(tokens, uid)
        _schwab_account_cache.pop(uid, None)  # invalidate cache for this user
        logger.info("schwab_callback  tokens saved successfully")
        flash("Schwab account connected successfully. Account data is loading.", "success")
    except Exception as e:
        logger.error("schwab_callback  token exchange failed: %s", e)
        flash(f"Failed to connect Schwab account: {e}", "danger")

    return redirect(url_for("schwab_account"))


@app.route("/schwab/disconnect", methods=["POST"])
def schwab_disconnect():
    """Clear stored Schwab tokens (read-only disconnect, no broker-side revocation)."""
    import schwab as _schwab
    uid = current_user_id()
    _schwab.clear_tokens(uid)
    _schwab_account_cache.pop(uid, None)
    flash("Schwab account disconnected. Your data has been cleared from this app.", "success")
    return redirect(url_for("schwab_account"))


@app.route("/schwab/sync-preview")
def schwab_sync_preview():
    """
    Return a JSON preview of Schwab filled trades that can be imported to the journal.
    Only returns completed round-trips (BUY → SELL pairs) from the last 30 days.
    Flags trades already imported so the UI can grey them out.
    """
    import schwab as _schwab
    uid = current_user_id()
    if not _schwab.is_connected(uid):
        return jsonify({"error": "Schwab not connected"}), 403
    try:
        trades = _schwab.match_schwab_trades(days_back=30, user_id=uid)
        return jsonify({"ok": True, "trades": trades, "count": len(trades)})
    except Exception as e:
        logger.error("schwab_sync_preview error: %s", e, exc_info=True)
        return jsonify({"error": str(e)}), 500


@app.route("/schwab/sync-import", methods=["POST"])
def schwab_sync_import():
    """
    Import confirmed Schwab trade pairs into the journal.
    Accepts JSON body: { "trades": [...] } where each trade has the same
    shape returned by /schwab/sync-preview.
    Skips trades already imported (by import_key).
    """
    import schwab as _schwab
    from database import schwab_import_exists, record_schwab_import
    uid = current_user_id()
    if not _schwab.is_connected(uid):
        return jsonify({"error": "Schwab not connected"}), 403
    try:
        body   = request.get_json(force=True) or {}
        trades = body.get("trades") or []
        imported = []
        skipped  = []
        for t in trades:
            key = t.get("import_key", "")
            if not key or schwab_import_exists(key, uid):
                skipped.append(t.get("ticker", "?"))
                continue
            try:
                pnl_pct = t.get("pnl_pct", 0.0)
                result  = t.get("result", "Break Even")
                journal_id = add_journal_entry(
                    ticker         = t["ticker"],
                    trade_date     = t["trade_date"],
                    direction      = t.get("direction", "Long"),
                    entry_price    = t["entry_price"],
                    exit_price     = t["exit_price"],
                    shares         = t.get("shares"),
                    setup_type     = t.get("setup_type"),
                    momentum_score = None,
                    pnl_pct        = pnl_pct,
                    result         = result,
                    notes          = f"[Schwab import] Buy #{t.get('buy_order_id','')} · Sell #{t.get('sell_order_id','')}",
                    trade_mode     = t.get("trade_mode", "SWING TRADE"),
                    user_id        = uid,
                )
                record_schwab_import(key, journal_id, t["ticker"], t["trade_date"], uid)
                imported.append(t["ticker"])
            except Exception as _e:
                logger.warning("schwab_sync_import: error importing %s: %s", t.get("ticker"), _e)
                skipped.append(t.get("ticker", "?"))
        return jsonify({
            "ok": True,
            "imported": imported,
            "skipped":  skipped,
            "count":    len(imported),
        })
    except Exception as e:
        logger.error("schwab_sync_import error: %s", e, exc_info=True)
        return jsonify({"error": str(e)}), 500


@app.route("/api/schwab/summary")
def api_schwab_summary():
    """
    JSON endpoint for account summary.
    Used by dashboard widgets to pull live account balance / buying power.
    Read-only Phase 1 — no mutations.
    """
    import schwab as _schwab
    uid = current_user_id()
    if not _schwab.token_status(uid)["connected"]:
        return jsonify({"connected": False, "error": "Not authenticated"})
    data = _get_schwab_data(uid)
    # Return only the safe summary fields (no token data)
    return jsonify({
        "connected":        data.get("connected", False),
        "total_value":      data.get("total_value"),
        "buying_power":     data.get("buying_power"),
        "daily_pnl":        data.get("daily_pnl"),
        "total_unrealized": data.get("total_unrealized"),
        "open_positions":   data.get("open_positions"),
        "error":            data.get("error"),
    })



# ---------------------------------------------------------------------------
# SnapTrade — Robinhood and the other aggregated brokerages (read-only)
# ---------------------------------------------------------------------------

_snaptrade_cache: dict = {}          # user_id → {"data": ..., "ts": ...}
_SNAPTRADE_CACHE_TTL = 90            # aggregated data is slower to move than
                                     # Schwab's direct feed; do not hammer it


def _get_snaptrade_data(user_id: int = 1, force: bool = False) -> dict:
    """Cached SnapTrade account summary, refreshed when stale."""
    now = _time.time()
    entry = _snaptrade_cache.get(user_id, {"data": None, "ts": 0.0})
    if not force and entry["ts"] and now - entry["ts"] < _SNAPTRADE_CACHE_TTL:
        return entry["data"]
    try:
        import snaptrade as _snaptrade
        data = _snaptrade.get_account_summary(user_id)
        _snaptrade_cache[user_id] = {"data": data, "ts": now}
        return data
    except Exception as exc:
        logger.warning("snaptrade cache refresh failed: %s", exc)
        return (entry["data"] or {
            "connected": False, "total_value": None, "buying_power": None,
            "daily_pnl": None, "total_unrealized": None,
            "open_positions": 0, "accounts": [], "error": str(exc),
        })


def _get_portfolio_data(user_id: int = 1, force: bool = False) -> dict:
    """Every connected brokerage added up, through the same caches.

    portfolio.combine() folds the two per-broker summaries, and those are
    already cached, so this costs nothing beyond the fold. The alternative —
    a third cache over the top — would be a third thing that can go stale
    against the two under it.
    """
    import portfolio as _portfolio
    return _portfolio.combine([
        ("schwab", "Charles Schwab", _get_schwab_data(user_id, force)),
        ("snaptrade", "Robinhood & others", _get_snaptrade_data(user_id, force)),
    ])


@app.route("/brokers")
def brokers_page():
    """One page for every brokerage connection, direct or aggregated."""
    import schwab as _schwab
    import snaptrade as _snaptrade

    uid = current_user_id()
    schwab_status = _schwab.token_status(uid)
    snap_status = _snaptrade.token_status(uid)

    schwab_data = _get_schwab_data(uid) if schwab_status["connected"] else None
    snap_data = _get_snaptrade_data(uid) if snap_status["connected"] else None

    return render_template(
        "brokers.html",
        schwab_status=schwab_status,
        schwab_data=schwab_data,
        snap_status=snap_status,
        snap_data=snap_data,
        combined=_get_portfolio_data(uid),
    )


@app.route("/brokers/snaptrade/connect")
def snaptrade_connect():
    """Send the user to SnapTrade's Connection Portal.

    The portal is where the brokerage login happens — on Robinhood's own page,
    against SnapTrade, never against this app. No credential passes through
    here, which is the whole reason this route exists instead of a login form.
    """
    import snaptrade as _snaptrade

    if not _snaptrade.is_configured():
        flash("SnapTrade is not configured. Set SNAPTRADE_CLIENT_ID and "
              "SNAPTRADE_CONSUMER_KEY, then try again.", "warning")
        return redirect(url_for("brokers_page"))

    broker = (request.args.get("broker") or "").strip().upper() or None
    if broker and not broker.replace("_", "").isalnum():
        broker = None                      # never forward junk into the portal

    uid = current_user_id()
    try:
        url = _snaptrade.build_portal_url(
            uid,
            redirect_to=url_for("snaptrade_callback", _external=True),
            broker=broker,
        )
        _snaptrade_cache.pop(uid, None)
        return redirect(url)
    except Exception as exc:
        logger.warning("snaptrade connect failed: %s", exc)
        flash(f"Could not open the brokerage connection page: {exc}", "danger")
        return redirect(url_for("brokers_page"))


@app.route("/brokers/snaptrade/callback")
def snaptrade_callback():
    """Where the Connection Portal returns the browser.

    Nothing is exchanged here. The link is made server-side between SnapTrade
    and the brokerage, so this only drops the cache and says what happened.
    """
    import snaptrade as _snaptrade

    uid = current_user_id()
    _snaptrade_cache.pop(uid, None)

    if request.args.get("error"):
        flash("Brokerage connection was cancelled or refused.", "warning")
        return redirect(url_for("brokers_page"))

    try:
        summary = _get_snaptrade_data(uid, force=True)
        count = len(summary.get("accounts") or [])
        if count:
            from database import set_user_setting
            set_user_setting(uid, "snaptrade_linked_at",
                             _et_now().isoformat())
            flash(f"Connected — {count} account{'s' if count != 1 else ''} linked.",
                  "success")
        else:
            # The portal can return before the first sync has finished.
            flash("Connection saved. Balances and positions appear once the "
                  "brokerage finishes its first sync — usually under a minute.",
                  "info")
    except Exception as exc:
        logger.warning("snaptrade callback summary failed: %s", exc)
        flash("Connected, but the first read failed. Refresh in a moment.", "warning")

    return redirect(url_for("brokers_page"))


@app.route("/brokers/snaptrade/disconnect", methods=["POST"])
def snaptrade_disconnect():
    """Revoke every brokerage linked through SnapTrade for this user."""
    import snaptrade as _snaptrade
    uid = current_user_id()
    _snaptrade.clear_tokens(uid)
    _snaptrade_cache.pop(uid, None)
    flash("Brokerage connections removed. Your data has been cleared from "
          "this app and the access has been revoked at SnapTrade.", "success")
    return redirect(url_for("brokers_page"))


@app.route("/api/snaptrade/summary")
def api_snaptrade_summary():
    """Summary fields only — never tokens, never the user secret."""
    import snaptrade as _snaptrade
    uid = current_user_id()
    if not _snaptrade.token_status(uid)["connected"]:
        return jsonify({"connected": False, "error": "Not connected"})
    data = _get_snaptrade_data(uid)
    return jsonify({
        "connected":        data.get("connected", False),
        "total_value":      data.get("total_value"),
        "buying_power":     data.get("buying_power"),
        "daily_pnl":        data.get("daily_pnl"),
        "total_unrealized": data.get("total_unrealized"),
        "open_positions":   data.get("open_positions"),
        "error":            data.get("error"),
    })


@app.route("/api/portfolio/summary")
def api_portfolio_summary():
    """Combined balance across every connected brokerage. Summary fields only."""
    uid = current_user_id()
    data = _get_portfolio_data(uid)
    return jsonify({
        "connected":         data.get("connected", False),
        "broker_count":      data.get("broker_count", 0),
        "total_value":       data.get("total_value"),
        "buying_power":      data.get("buying_power"),
        "daily_pnl":         data.get("daily_pnl"),
        "daily_pnl_partial": data.get("daily_pnl_partial", False),
        "daily_pnl_label":   data.get("daily_pnl_label"),
        "total_unrealized":  data.get("total_unrealized"),
        "open_positions":    data.get("open_positions"),
        # Per-broker totals, so a caller can show the split without a
        # second round trip. No account numbers, no tokens.
        "sources": [
            {"broker": s.get("broker"), "label": s.get("label"),
             "connected": s.get("connected"), "total_value": s.get("total_value")}
            for s in (data.get("sources") or [])
        ],
    })


def _intel_error_payload(msg: str) -> dict:
    """Standard JSON error payload for /api/intel."""
    return {
        "ok":              False,
        "errors":          [msg],
        "last_updated":    "—",
        "news":            [],
        "market_news":     [],
        "earnings":        {"today": [], "tomorrow": [], "this_week": []},
        "splits":          [],
        "dividends":       [],
        "economic_events": [],
        "alerts_sent":     [],
        "from_cache":      False,
        "refreshing":      False,
    }


@app.route("/api/intel")
def api_intel():
    """Returns all intel feeds as JSON — always returns JSON, never HTML."""
    try:
        if request.args.get("debug") == "1":
            return jsonify({
                "ok": True,
                "news": [{"ticker": "TEST", "headline": "Debug news item", "impact": "HIGH",
                          "time": "09:00", "reason": "Debug test payload", "source": "Debug",
                          "on_watchlist": False}],
                "market_news": [{"ticker": "TEST", "headline": "Debug news item", "impact": "HIGH",
                                 "time": "09:00", "reason": "Debug test payload", "source": "Debug",
                                 "on_watchlist": False}],
                "earnings": {
                    "today": [],
                    "tomorrow": [],
                    "this_week": [{"ticker": "TEST", "date": "2026-05-11", "date_label": "This Week",
                                   "time_label": "BMO", "days_away": 1, "on_watchlist": False}],
                },
                "splits": [{"ticker": "TEST", "ratio": "2:1", "effective_date": "2026-05-15",
                            "eff_date": "2026-05-15", "type": "Forward", "status": "Upcoming",
                            "is_new": False, "days_away": 5}],
                "dividends": [],
                "economic_events": [{"name": "Debug CPI Event", "date": "2026-05-12", "impact": "HIGH",
                                     "event": "Debug CPI Event", "date_label": "Mon May 12",
                                     "time": "8:30 AM", "reason": "Debug payload", "is_today": False}],
                "errors": [],
                "last_updated": "debug",
                "from_cache": False,
                "refreshing": False,
            })

        if request.args.get("refresh") == "1":
            namespace = {
                "news": "market_news",
                "earnings": "earnings",
            }.get(request.args.get("feed"))
            _intel.clear_intel_cache(namespace)

        data = _intel.get_intel_summary()
        return jsonify(data)

    except Exception as e:
        logger.error("api_intel error: %s", e, exc_info=True)
        return jsonify(_intel_error_payload(str(e))), 200


@app.route("/api/intel/news-refresh", methods=["POST"])
def api_intel_news_refresh():
    """Fetch news in the request and return rendered story cards.

    Unlike the general cache-first Intel endpoint, this request waits for the
    bounded provider fan-out. The browser can therefore display the result
    directly without relying on a background thread surviving a Gunicorn
    recycle or on a later page reload landing in the same process.
    """
    try:
        _intel.clear_intel_cache("market_news")
        _intel.clear_intel_cache("general_news")
        raw_news = _intel.fetch_market_news()

        try:
            watchlist = get_user_tracked_tickers(current_user_id())
        except Exception:
            watchlist = []

        from sentiment_engine import enrich_news_article
        enriched = [enrich_news_article(row, watchlist) for row in raw_news]
        enriched.sort(key=lambda row: (-row["importance"], row.get("time") or ""))
        enriched = enriched[:24]
        coverage = {}
        for item in enriched:
            ticker = str(item.get("ticker") or "").upper()
            if not ticker:
                continue
            score = {"CRITICAL": 4, "HIGH": 3, "MEDIUM": 2}.get(item.get("impact"), 1)
            entry = coverage.setdefault(ticker, {"ticker": ticker, "mentions": 0, "score": 0})
            entry["mentions"] += 1
            entry["score"] += score
        trending = sorted(
            coverage.values(),
            key=lambda row: (-row["score"], -row["mentions"], row["ticker"]),
        )[:6]

        if enriched:
            status = {
                "refreshing": False,
                "message": f"Loaded {len(enriched)} live stories.",
            }
        else:
            status = {
                "refreshing": False,
                "message": (
                    "No provider returned a usable story in this refresh. "
                    "The request completed; try again in about one minute."
                ),
            }

        return jsonify({
            "ok": bool(enriched),
            "count": len(enriched),
            "bullish_count": sum(row.get("label") == "BULLISH" for row in enriched),
            "bearish_count": sum(row.get("label") == "BEARISH" for row in enriched),
            "html": render_template(
                "_intel_news_items.html",
                news=enriched,
                intel_status=status,
            ),
            "trending_html": render_template(
                "_intel_trending.html",
                trending=trending,
            ),
        })
    except Exception as exc:
        logger.error("api_intel_news_refresh: %s", exc, exc_info=True)
        status = {
            "refreshing": False,
            "message": "The news refresh completed with a server error. Please try again.",
        }
        return jsonify({
            "ok": False,
            "count": 0,
            "bullish_count": 0,
            "bearish_count": 0,
            "html": render_template(
                "_intel_news_items.html",
                news=[],
                intel_status=status,
            ),
            "trending_html": render_template(
                "_intel_trending.html",
                trending=[],
            ),
        }), 200


def _news_provider_label(provider: str) -> str:
    names = {"finnhub": "Finnhub", "alpaca_benzinga": "Benzinga", "newsapi": "NewsAPI",
             "polygon": "Polygon", "yahoo_search": "Yahoo", "rss": "RSS", "yfinance": "Yahoo"}
    parts = [p for p in str(provider or "").split("+") if p]
    return " + ".join(names.get(p, p.replace("_", " ").title()) for p in parts)


@app.route("/api/intel/news/<ticker>")
def api_intel_ticker_news(ticker):
    """The latest headlines for any ticker, for the news scanner's search.

    The scanner only fetches a capped universe, so searching a company
    outside it (CEG, say) found nothing. This fetches that one company on
    demand (Finnhub first, then the other configured sources) and returns
    the same story cards the scanner uses. Cached 5 minutes per ticker.
    """
    ticker = (ticker or "").strip().upper()
    if not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,9}", ticker):
        return jsonify({"ok": False, "error": "bad ticker"}), 400
    try:
        raw = _intel.fetch_ticker_news(ticker)
        try:
            watchlist = get_user_tracked_tickers(current_user_id())
        except Exception:
            watchlist = []
        from sentiment_engine import enrich_news_article
        enriched = [enrich_news_article(row, watchlist) for row in raw]
        status = {"refreshing": False,
                  "message": f"No provider returned recent news for {ticker}. Try again shortly."}
        from news_fetcher import news_source_status
        resp = jsonify({
            "ok": bool(enriched),
            "ticker": ticker,
            "count": len(enriched),
            "provider": _news_provider_label(raw[0].get("provider") if raw else ""),
            "sources": news_source_status().get("configured_sources", []),
            "html": render_template("_intel_news_items.html", news=enriched, intel_status=status)
                    if enriched else "",
        })
        resp.headers["Cache-Control"] = "no-store"
        return resp
    except Exception as exc:
        logger.error("api_intel_ticker_news %s: %s", ticker, exc, exc_info=True)
        return jsonify({"ok": False, "ticker": ticker, "count": 0, "html": ""}), 200


@app.route("/api/intel/earnings-radar")
def api_intel_earnings_radar():
    """Refresh the compact earnings slate synchronously and return its HTML."""
    try:
        earnings = _intel.fetch_earnings_radar(limit=6)
        message = (
            ""
            if earnings else
            "The calendar request completed, but no upcoming large-, mid-cap, or watchlist reports were returned."
        )
        return jsonify({
            "ok": bool(earnings),
            "count": len(earnings),
            "html": render_template(
                "_intel_earnings_items.html",
                earnings=earnings,
                earnings_message=message,
            ),
        })
    except Exception as exc:
        logger.error("api_intel_earnings_radar: %s", exc, exc_info=True)
        return jsonify({
            "ok": False,
            "count": 0,
            "html": render_template(
                "_intel_earnings_items.html",
                earnings=[],
                earnings_message="The earnings calendar is temporarily unavailable. Please try again.",
            ),
        }), 200


@app.route("/api/ndx_watch")
def api_ndx_watch():
    """Return Nasdaq-100 constituent watch data (recent changes + top holdings)."""
    try:
        refresh = request.args.get("refresh") == "1"
        if refresh:
            with _intel._cache_lock:
                _intel._cache.pop("ndx", None)
            _intel.run_ndx_constituent_check()
        return jsonify(_intel.get_ndx_watch_data())
    except Exception as exc:
        logger.error("api_ndx_watch: %s", exc, exc_info=True)
        return jsonify({"error": str(exc), "recent_changes": [], "top_holdings": [], "total_members": 0}), 200


@app.route("/api/intel/debug")
@require_admin
def api_intel_debug():
    """Debug endpoint — shows data source health for the intel engine. No API keys exposed."""
    try:
        summary    = _intel.get_intel_summary()
        earn_dbg   = summary.get("earnings_debug", {})
        news_dbg   = summary.get("news_status", {})
        macro      = summary.get("market_environment", {})
        sector_ht  = summary.get("sector_heat", [])

        cache_ages: dict = {}
        with _intel._cache_lock:
            for key, entry in list(_intel._cache.items()):
                age_s = int(_time.monotonic() - entry["ts"])
                cache_ages[key] = f"{age_s}s ago"

        fh_limited = _intel._fh_is_rate_limited()
        fh_secs    = max(0, int(_intel._fh_rl_until - _time.monotonic())) if fh_limited else 0
        earn       = summary.get("earnings", {})

        return jsonify({
            "ok":                   summary.get("ok"),
            "finnhub_rate_limited": fh_limited,
            "finnhub_rl_remaining": f"{fh_secs}s" if fh_limited else "not limited",
            "errors":               summary.get("errors", []),
            "cache_ages":           cache_ages,
            "news_count":           len(summary.get("news", [])),
            "news_configured":      news_dbg.get("configured"),
            "news_sources":         news_dbg.get("configured_sources", []),
            "news_message":         news_dbg.get("message"),
            "earnings_today":       len(earn.get("today", [])),
            "earnings_tomorrow":    len(earn.get("tomorrow", [])),
            "earnings_this_week":   len(earn.get("this_week", [])),
            "earnings_tickers_checked": earn_dbg.get("tickers_checked", 0),
            "earnings_source":      earn_dbg.get("earnings_source_used", "—"),
            "earnings_yfinance":    earn_dbg.get("yfinance_found", 0),
            "earnings_finnhub":     earn_dbg.get("finnhub_found", 0),
            "earnings_nasdaq":      earn_dbg.get("nasdaq_found", 0),
            "earnings_overrides":   earn_dbg.get("overrides_injected", 0),
            "splits_count":         len(summary.get("splits", [])),
            "dividends_count":      len(summary.get("dividends", [])),
            "sector_heat_count":    len(sector_ht),
            "yield_10y":            macro.get("yield_10y"),
            "yield_change_bps":     macro.get("yield_change_bps"),
            "yield_trend":          macro.get("yield_trend"),
            "dxy_price":            macro.get("dxy_price"),
            "vix_level":            macro.get("vix_level"),
            "regime":               macro.get("regime"),
        })
    except Exception as exc:
        logger.error("api_intel_debug: %s", exc, exc_info=True)
        return jsonify({"error": str(exc)}), 500


@app.route("/api/institutional/market-internals")
def api_market_internals():
    """Market internals: breadth, ADD proxy, sector participation, breakout conditions."""
    try:
        import institutional_engine as _inst
        ctx = _mkt.get_market_context() if _MKT_AVAILABLE else {}
        internals = _inst.get_market_internals(ctx)
        macro     = _inst.get_macro_context(ctx)
        return jsonify({
            "ok": True,
            "internals": internals,
            "macro": macro,
            "regime": ctx.get("regime"),
            "regime_label": ctx.get("regime_label"),
            "vix": ctx.get("vix_level"),
            "qqq_1d": ctx.get("qqq_1d_pct"),
            "spy_1d": ctx.get("spy_1d_pct"),
        })
    except Exception as exc:
        logger.error("api_market_internals: %s", exc, exc_info=True)
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.route("/api/institutional/<ticker>")
def api_institutional_ticker(ticker: str):
    """
    Full institutional analysis for a single ticker.
    Returns all 15 engine outputs: volatility compression, liquidity map,
    patterns, probability score, continuation, risk levels, discipline AI.
    """
    try:
        import institutional_engine as _inst
        ticker = ticker.upper().strip()
        ctx = _mkt.get_market_context() if _MKT_AVAILABLE else {}

        # Try to get existing stock data from DB
        stock = get_stock_data(ticker) or {"ticker": ticker}

        result = _inst.analyze_institutional(stock, ctx)
        # Append market internals and macro for completeness
        result["internals"] = _inst.get_market_internals(ctx)
        result["macro"]     = _inst.get_macro_context(ctx)
        result["ticker"]    = ticker
        result["ok"]        = True
        return jsonify(result)
    except Exception as exc:
        logger.error("api_institutional_ticker %s: %s", ticker, exc, exc_info=True)
        return jsonify({"ok": False, "ticker": ticker, "error": str(exc)}), 500


@app.route("/api/institutional/smart-watchlist")
def api_smart_watchlist():
    """
    AI-ranked smart watchlist: A+/A/B tiers, earnings plays,
    ORB candidates, continuation setups, squeeze plays.
    """
    try:
        import institutional_engine as _inst
        ctx    = _mkt.get_market_context() if _MKT_AVAILABLE else {}
        stocks = get_all_stock_data()   # list of dicts from DB

        # Ensure each stock has a prob_score (may already be set from analysis)
        scored = []
        for s in stocks:
            if not s.get("prob_score"):
                s["prob_score"] = _inst.compute_probability_score(s, ctx)["prob_score"]
            scored.append(s)

        watchlists = _inst.build_smart_watchlist(scored, ctx)
        return jsonify({"ok": True, **watchlists})
    except Exception as exc:
        logger.error("api_smart_watchlist: %s", exc, exc_info=True)
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.route("/api/institutional/adaptive-insights")
def api_adaptive_insights():
    """Adaptive learning: setup win rates, best regimes, AI recommendations."""
    try:
        import institutional_engine as _inst
        insights    = _inst.get_adaptive_insights()
        db_stats    = get_setup_outcome_stats(current_user_id())
        return jsonify({"ok": True, **insights, "db_stats": db_stats})
    except Exception as exc:
        logger.error("api_adaptive_insights: %s", exc, exc_info=True)
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.route("/api/institutional/record-outcome", methods=["POST"])
def api_record_outcome():
    """
    Record a trade outcome for adaptive learning.
    POST JSON: {"ticker": "NVDA", "setup_type": "Bull Flag", "outcome": "win", "regime": "RISK_ON"}
    """
    try:
        import institutional_engine as _inst
        body       = request.get_json(force=True) or {}
        setup_type = body.get("setup_type", "")
        outcome    = body.get("outcome", "")     # "win" | "loss" | "breakeven"
        regime     = body.get("regime", "")
        pattern    = body.get("pattern", "")

        if outcome not in ("win", "loss", "breakeven"):
            return jsonify({"ok": False, "error": "outcome must be win|loss|breakeven"}), 400

        ticker     = body.get("ticker", "")
        prob_score = int(body.get("prob_score", 0))
        notes      = body.get("notes", "")

        _inst.record_setup_outcome(setup_type, outcome, regime, pattern)
        save_setup_outcome(ticker, setup_type, outcome, regime, pattern, prob_score, notes,
                           current_user_id())
        return jsonify({"ok": True, "recorded": {"ticker": ticker, "setup_type": setup_type, "outcome": outcome}})
    except Exception as exc:
        logger.error("api_record_outcome: %s", exc, exc_info=True)
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.route("/api/institutional/daily-review")
def api_daily_review():
    """End-of-day performance review across all scanned setups."""
    try:
        import institutional_engine as _inst
        ctx    = _mkt.get_market_context() if _MKT_AVAILABLE else {}
        stocks = get_all_stock_data()

        # Build analysis dicts for all stocks (fast — uses cached data)
        analyzed = []
        for s in stocks:
            try:
                result = _inst.analyze_institutional(s, ctx)
                analyzed.append({**s, **result})
            except Exception:
                analyzed.append(s)

        review = _inst.generate_daily_review(analyzed)
        return jsonify({"ok": True, **review})
    except Exception as exc:
        logger.error("api_daily_review: %s", exc, exc_info=True)
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.route("/intel")
def intel():
    """Tradestaar market-news and smart-money hub.

    All cards are built from the existing cache-first engines.  Derived values
    (headline sentiment and coverage momentum) are explicitly labelled so they
    cannot be mistaken for exchange volume or a third-party sentiment feed.
    """
    if request.args.get("refresh") == "earnings":
        _intel.clear_intel_cache("earnings")
    mkt = _get_mkt_ctx()

    # Sector money flow lives on /macro now (it was a copy here), so the
    # Discover page no longer fetches it.
    liq, money_flow = {}, []
    try:
        import liquidity_engine as _liq
        liq = _liq.get_liquidity_status() or {}
    except Exception as _e:
        logger.debug("intel: liquidity fetch failed: %s", _e)

    events, news, earnings = [], [], []
    earnings_status = {"refreshing": False, "message": "Upcoming reports unavailable."}
    intel_status = {"refreshing": False, "message": "News status unavailable.", "configured": False}
    try:
        summ = _intel.get_intel_summary() or {}
        intel_status = summ.get("news_status") or intel_status
        events = summ.get("economic_events") or []
        news = summ.get("market_news") or summ.get("news") or []
        earn = summ.get("earnings") or {}
        earnings = (
            list(earn.get("today") or [])
            + list(earn.get("tomorrow") or [])
            + list(earn.get("this_week") or [])
            + list(earn.get("coming_up") or [])
        )
        try:
            earnings = _intel.select_radar_rows(earnings, 6)
        except Exception as _e:
            logger.debug("intel: radar selection unavailable: %s", _e)
            earnings = earnings[:6]
        earnings_status = {
            "refreshing": bool(summ.get("refreshing") and not earnings),
            "message": (
                "Refreshing upcoming reports…" if summ.get("refreshing") and not earnings
                else "No upcoming reports were returned. The feed will retry automatically."
            ),
        }
    except Exception as _e:
        logger.debug("intel: intel_summary failed: %s", _e)

    try:
        watchlist = get_user_tracked_tickers(current_user_id())
    except Exception:
        watchlist = []

    # Elite News Scanner values are deterministic and auditable. They describe
    # headline tone and catalyst importance, not analyst consensus or advice.
    from sentiment_engine import enrich_news_article
    enriched_news = []
    coverage = {}
    for raw in news:
        item = enrich_news_article(raw, watchlist)
        ticker = str(item.get("ticker") or "").upper()
        if ticker:
            score = {"CRITICAL": 4, "HIGH": 3, "MEDIUM": 2}.get(item.get("impact"), 1)
            entry = coverage.setdefault(ticker, {"ticker": ticker, "mentions": 0, "score": 0})
            entry["mentions"] += 1
            entry["score"] += score
        enriched_news.append(item)
    # Sort: importance first, then recency. "time" is a display string
    # ("2h ago") — lexicographic sort on it is wrong ("10m ago" > "2h ago"),
    # so sort on published_at (ISO-8601, chronological as strings).
    # Python's sort is stable: recency first, then importance keeps the
    # recency order within each importance band.
    enriched_news.sort(key=lambda row: row.get("published_at") or "", reverse=True)
    enriched_news.sort(key=lambda row: -row["importance"])
    trending = sorted(coverage.values(), key=lambda row: (-row["score"], -row["mentions"], row["ticker"]))[:6]

    briefing = None
    try:
        briefing = get_ai_briefing(_et_now().strftime("%Y-%m-%d"))
    except Exception:
        pass
    story = {}
    if not briefing and _MKT_AVAILABLE:
        try:
            story = _mkt.generate_market_story(mkt, (liq.get("score") if liq else None))
        except Exception as _e:
            logger.debug("intel: story failed: %s", _e)

    # Command Center alert feed. Earnings alerts are derived from the slate this
    # page already loaded; insider alerts are written by /smart-money when it
    # fetches Form 4 data. Never fatal - the page renders without the card.
    command_alerts, unseen_alerts = [], 0
    try:
        import command_center_alerts as _cca
        from database import add_scanner_alert, get_scanner_alerts, get_unseen_scanner_alert_count
        existing = get_scanner_alerts(limit=120)
        _cca.sync_alerts(_cca.build_earnings_alerts(earnings), existing, add_scanner_alert)
        command_alerts = get_scanner_alerts(limit=12)
        unseen_alerts = get_unseen_scanner_alert_count()
    except Exception as _e:
        logger.debug("intel: alert feed unavailable: %s", _e)

    return render_template(
        "intel.html",
        mkt=mkt, liq=liq, money_flow=money_flow[:8],
        events=events[:8], news=enriched_news[:24], earnings=earnings,
        trending=trending, briefing=briefing, story=story, intel_status=intel_status,
        earnings_status=earnings_status,
        command_alerts=command_alerts, unseen_alerts=unseen_alerts,
    )


@app.route("/api/fundamentals/debug/<ticker>")
@require_admin
def api_fundamentals_debug(ticker):
    """What EDGAR and Finnhub actually return for one ticker.

    Neither the laptop nor the cloud sandbox can reach data.sec.gov, so the
    running app is the only place this question can be answered. Read-only:
    no cache write, no scoring.
    """
    clean = (ticker or "").strip().upper()[:12]
    if not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,11}", clean):
        return jsonify({"ok": False, "error": "invalid ticker"}), 400
    try:
        from fundamentals_debug import inspect
        return jsonify({"ok": True, **inspect(clean)})
    except Exception as exc:
        logger.exception("fundamentals debug failed for %s", clean)
        return jsonify({"ok": False, "error": f"{type(exc).__name__}: {exc}"}), 200


@app.route("/api/intel/alerts/seen", methods=["POST"])
def api_intel_alerts_seen():
    """Clear the Command Center unseen-alert badge."""
    try:
        from database import mark_scanner_alerts_seen
        mark_scanner_alerts_seen()
        return jsonify({"ok": True})
    except Exception as exc:
        logger.error("api_intel_alerts_seen: %s", exc, exc_info=True)
        return jsonify({"ok": False}), 200


@app.route("/sentiment")
def sentiment():
    """Transparent news tone with an explicit social-data availability state."""
    news = []
    try:
        summary = _intel.get_intel_summary() or {}
        news = summary.get("market_news") or summary.get("news") or []
    except Exception as exc:
        logger.debug("sentiment: news summary unavailable: %s", exc)

    try:
        watchlist = get_user_tracked_tickers(current_user_id())
    except Exception:
        watchlist = []

    from sentiment_engine import build_sentiment_snapshot
    snapshot = build_sentiment_snapshot(news, watchlist)
    return render_template("sentiment.html", snapshot=snapshot)


@app.route("/smart-money")
def smart_money():
    """Verified SEC insider filings and congressional trade disclosures."""
    try:
        tickers = get_user_tracked_tickers(current_user_id())
    except Exception:
        tickers = []

    from smart_money import build_insider_dashboard, clear_sec_form4_cache, fetch_congress_trades, fetch_sec_form4
    if request.args.get("refresh") == "1":
        clear_sec_form4_cache()
    filters = {
        "ticker": str(request.args.get("ticker") or "").strip().upper()[:12],
        "role": str(request.args.get("role") or "").strip()[:80],
        # Default to open-market buys and sales: gifts, tax withholding, awards
        # and option exercises are not trading decisions and buried the signal.
        "transaction_type": str(request.args.get("transaction_type") or "market").strip(),
        "minimum_value": str(request.args.get("minimum_value") or "0").strip(),
        "cluster": request.args.get("cluster") == "1",
        "days": 7 if request.args.get("days") == "7" else 30,
    }
    if filters["ticker"] and not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,11}", filters["ticker"]):
        filters["ticker"] = ""
    if filters["transaction_type"] not in {"all", "market", "buy", "sell", "non_market", "P", "S", "F", "G", "A", "M"}:
        filters["transaction_type"] = "market"
    # Filing-level detail is a live SEC read, so it covers one chosen ticker
    # (every code) or the first ten tracked names. The market-wide feed below
    # covers everything else from stored data.
    detail_tickers = [filters["ticker"]] if filters["ticker"] else tickers
    insiders, insider_status = fetch_sec_form4(detail_tickers, limit=None, history_days=30)
    from smart_money import resolve_alert_rules
    alert_rules = resolve_alert_rules(get_insider_alert_rules(current_user_id()))
    dashboard = build_insider_dashboard(insiders, filters=filters, alert_rules=alert_rules)
    try:
        import command_center_alerts as _cca
        from database import add_scanner_alert, get_scanner_alerts
        _cca.sync_alerts(
            _cca.build_insider_alerts(dashboard.get("events")),
            get_scanner_alerts(limit=120),
            add_scanner_alert,
        )
    except Exception as _e:
        logger.debug("smart_money: alert sync skipped: %s", _e)

    congress, congress_status = fetch_congress_trades()
    # Market-wide open-market buys (stored by the cron's SEC feed) and the
    # whole watchlist's buys/sells — no ten-ticker cap, no SEC call here.
    import insider_feed as _ifeed
    buy_days = 30 if request.args.get("buy_days") == "30" else 7
    try:
        buy_min = max(0.0, float(request.args.get("buy_min") or 100000))
    except ValueError:
        buy_min = 100000.0
    buy_cluster = request.args.get("buy_cluster") == "1"
    try:
        top_buys = _ifeed.top_buys(days=buy_days, min_value=buy_min, cluster_only=buy_cluster, limit=40)
        watch_rows = _ifeed.watchlist_trades(tickers, days=30)
        feed = _ifeed.feed_status()
    except Exception as exc:
        logger.warning("smart_money: insider feed unavailable: %s", exc)
        top_buys, watch_rows, feed = [], [], {"rows": 0, "last_stored": "", "backfill_days_done": 0}
    watch_summary = {}
    for r in watch_rows:
        w = watch_summary.setdefault(r["ticker"], {"ticker": r["ticker"], "buy_value": 0.0, "sell_value": 0.0,
                                                   "buyers": set(), "sellers": set(), "latest": r["trade_date"], "rows": []})
        (w["buyers"] if r["side"] == "P" else w["sellers"]).add(r["owner"])
        w["buy_value" if r["side"] == "P" else "sell_value"] += r.get("value") or 0
        w["latest"] = max(w["latest"] or "", r.get("trade_date") or "")
        w["rows"].append(r)
    # Newest activity first — the order a reader scans a feed in. Within a
    # ticker, the six most recent trades, newest first.
    for w in watch_summary.values():
        w["rows"] = sorted(w["rows"], key=lambda r: r.get("trade_date") or "", reverse=True)[:6]
    watch_list = sorted(watch_summary.values(),
                        key=lambda w: (w["latest"] or "", w["buy_value"] + w["sell_value"]),
                        reverse=True)
    for w in watch_list:
        w["net"] = w["buy_value"] - w["sell_value"]
        total = w["buy_value"] + w["sell_value"]
        w["buy_share"] = (w["buy_value"] / total * 100) if total else 0
        w["planned"] = sum(1 for r in w["rows"] if r.get("planned_10b5_1"))
    # One line across the whole watchlist: who is buying, who is selling,
    # and the biggest of each.
    watch_totals = {
        "buy_value": sum(w["buy_value"] for w in watch_list),
        "sell_value": sum(w["sell_value"] for w in watch_list),
        "buying": sum(1 for w in watch_list if w["buy_value"] > 0),
        "selling": sum(1 for w in watch_list if w["sell_value"] > 0),
        "top_buy": max((w for w in watch_list if w["buy_value"] > 0), key=lambda w: w["buy_value"], default=None),
        "top_sell": max((w for w in watch_list if w["sell_value"] > 0), key=lambda w: w["sell_value"], default=None),
    }
    watch_totals["net"] = watch_totals["buy_value"] - watch_totals["sell_value"]
    return render_template(
        "smart_money.html",
        insiders=insiders,
        dashboard=dashboard,
        congress=congress,
        insider_status=insider_status,
        congress_status=congress_status,
        watched_tickers=tickers,
        top_buys=top_buys,
        buy_filters={"days": buy_days, "min": int(buy_min), "cluster": buy_cluster},
        watch_list=watch_list,
        watch_totals=watch_totals,
        feed=feed,
    )


@app.route("/api/insider/track/<owner_cik>")
def api_insider_track(owner_cik):
    """One insider's stored buys and how they've done since."""
    if not re.fullmatch(r"\d{1,10}", owner_cik or ""):
        return jsonify({"ok": False}), 400
    import insider_feed as _ifeed
    return jsonify({"ok": True, **_ifeed.owner_track_record(owner_cik)})


@app.route("/smart-money/alert-rules", methods=["POST"])
def smart_money_alert_rules():
    """Persist dashboard-only Form 4 match rules; no push delivery is implied."""
    from smart_money import INSIDER_ALERT_RULES
    rules = {key: request.form.get(key) == "1" for key in INSIDER_ALERT_RULES}
    set_insider_alert_rules(current_user_id(), rules)
    flash("Insider dashboard match rules updated.", "success")
    return redirect(url_for("smart_money"))


# Times were sorted as strings, so "2:00 PM ET" sorted before "8:30 AM ET" —
# the character "2" comes before "8". September 16 listed the Fed decision and
# the press conference above a retail sales print that lands six hours before
# either of them.
_TIME_RE = re.compile(r"(\d{1,2}):(\d{2})\s*([AaPp])[Mm]")
_UNKNOWN_TIME = 24 * 60 + 1   # sorts after every real clock time


def _minutes_of_day(label) -> int:
    """A sortable minute-of-day from a calendar time label."""
    text = str(label or "").strip().lower()
    if not text:
        return _UNKNOWN_TIME
    match = _TIME_RE.search(text)
    if match:
        hour, minute, half = int(match.group(1)), int(match.group(2)), match.group(3)
        hour = hour % 12
        if half == "p":
            hour += 12
        return hour * 60 + minute
    # Earnings carry a session rather than a clock time.
    if any(word in text for word in ("before open", "bmo", "pre-market", "premarket")):
        return 8 * 60
    if any(word in text for word in ("after close", "amc", "post-market", "postmarket")):
        return 16 * 60 + 30
    return _UNKNOWN_TIME


def _build_catalyst_calendar(summary, watchlist_tickers=None):
    """Normalize cached earnings and macro events for the calendar UI.

    The intelligence engine intentionally has different schemas for company
    earnings and economic releases.  Keeping the normalization here gives the
    template one stable contract and makes the filters deterministic/offline.
    """
    watchlist = {str(t).upper() for t in (watchlist_tickers or [])}
    rows = []
    earnings = (summary or {}).get("earnings") or {}
    seen_earnings = set()
    for bucket in ("today", "tomorrow", "this_week", "coming_up"):
        for raw in earnings.get(bucket) or []:
            ticker = str(raw.get("ticker") or "").upper()
            date = str(raw.get("date") or "")[:10]
            key = (ticker, date)
            if not ticker or key in seen_earnings:
                continue
            seen_earnings.add(key)
            days = raw.get("days_away")
            try:
                days = int(days)
            except (TypeError, ValueError):
                days = 99
            import earnings_timing
            _timing = earnings_timing.describe(
                raw.get("time_text") or raw.get("time_label"))
            rows.append({
                "kind": "EARNINGS", "date": date,
                "date_label": raw.get("date_label") or date or "Date TBD",
                "time": _timing["short"],
                "time_code": _timing["code"],
                "time_text": _timing["text"],
                "time_known": _timing["known"],
                "date_provisional": _timing["provisional"],
                "provisional_note": _timing["note"],
                "fiscal_quarter": raw.get("fiscal_quarter"),
                "fiscal_year": raw.get("fiscal_year"),
                "title": f"{ticker} Earnings",
                "ticker": ticker,
                "company_name": raw.get("company_name") or ticker,
                "impact": "HIGH" if ticker in watchlist else "MEDIUM",
                "reason": "Quarterly earnings can create price gaps and volatility.",
                "days_away": days,
                "on_watchlist": ticker in watchlist,
                "eps_est": raw.get("eps_est"),
                "eps_actual": raw.get("eps_actual"),
                "eps_provider_pair": bool(raw.get("eps_provider_pair")),
                "rev_est": raw.get("rev_est"),
                "market_cap": raw.get("market_cap"),
                "cap_tier": raw.get("cap_tier") or ("Watchlist" if ticker in watchlist else ""),
            })

    for raw in (summary or {}).get("economic_events") or []:
        days = raw.get("days_away")
        try:
            days = int(days)
        except (TypeError, ValueError):
            days = 99
        rows.append({
            "kind": "ECONOMIC", "date": str(raw.get("date") or "")[:10],
            "date_label": raw.get("date_label") or raw.get("date") or "Date TBD",
            "time": raw.get("time") or "TBD",
            "title": raw.get("event") or "Economic Event",
            "ticker": "", "company_name": "US Macro",
            "impact": str(raw.get("impact") or "MEDIUM").upper(),
            "reason": raw.get("reason") or "Macro releases can affect rates, sectors, and broad market risk.",
            "days_away": days, "on_watchlist": False,
            "eps_est": None, "rev_est": None,
            "market_cap": None, "cap_tier": "",
        })

    return sorted(rows, key=lambda row: (
        row["days_away"], row["date"], _minutes_of_day(row["time"]), row["title"]
    ))


def _add_watchlist_earnings(rows: list, tickers) -> list:
    """Watchlist names the market-wide slate missed, from the per-ticker
    next-earnings dates the chart looks up (cached; nothing fetched here —
    a background job fills the rest for next time)."""
    have = {r.get("ticker") for r in rows if r.get("kind") == "EARNINGS"}
    want = [str(t).upper() for t in (tickers or []) if str(t).upper() not in have]
    try:
        prewarm_chart_earnings(want)
    except Exception:
        pass
    today = _et_now().date()
    added = []
    for t in want:
        hit = _CHART_EARN.get(t)
        ev = next((e for e in (hit or {}).get("events", []) if e.get("upcoming")), None)
        if not ev:
            continue
        try:
            from datetime import date as _date
            d = _date.fromisoformat(str(ev["date"])[:10])
        except Exception:
            continue
        days = (d - today).days
        if days < 0 or days > 120:
            continue
        est = bool(ev.get("estimated"))
        added.append({
            "kind": "EARNINGS", "date": d.isoformat(), "date_label": d.strftime("%b %d").replace(" 0", " "),
            "time": ev.get("time") or "TBD", "time_text": ev.get("time") or "Time TBD", "time_known": bool(ev.get("time")),
            "date_provisional": est,
            "provisional_note": "Estimated from past reports — the company hasn't announced it yet." if est else "",
            "fiscal_quarter": None, "fiscal_year": None,
            "title": f"{t} Earnings", "ticker": t, "company_name": t,
            "impact": "HIGH", "reason": "Quarterly earnings can create price gaps and volatility.",
            "days_away": days, "on_watchlist": True, "eps_est": ev.get("eps_est"), "rev_est": None,
            "market_cap": None, "cap_tier": "Watchlist",
        })
    if not added:
        return rows
    return sorted(rows + added, key=lambda row: (
        row["days_away"], row["date"], _minutes_of_day(row["time"]), row["title"]))


@app.route("/earnings")
def earnings_center():
    tracked = _all_watch_tickers()
    watchlist_name = "All lists" if tracked else ""
    if not tracked:
        tracked, watchlist_name = _command_watchlist()
    scope = "all" if request.args.get("scope") == "all" else "watchlist"
    try:
        summary = _intel.get_intel_summary() or {}
    except Exception:
        summary = {}
    rows = _add_watchlist_earnings(_build_catalyst_calendar(summary, tracked), tracked)
    import earnings_strip
    import earnings_scanner
    results = earnings_scanner.recent_results(None if scope == "all" else tracked, days=14)
    rows = earnings_scanner.overlay_calendar_rows(rows, results)
    if scope == "all":
        rows = [{**row, "on_watchlist": True} for row in rows]
    events = earnings_strip.build_strip(rows, _et_now(), window=14, limit=200, one_per_symbol=False)
    scanner = earnings_scanner.Health.load().data
    scanner_ago = None
    try:
        secs = (datetime.now(timezone.utc) - datetime.fromisoformat(scanner.get("last_tick_ok"))).total_seconds()
        scanner_ago = "just now" if secs < 90 else (f"{int(secs // 60)} min ago" if secs < 7200 else f"{int(secs // 3600)} h ago")
    except (TypeError, ValueError):
        pass
    return render_template("earnings_center.html", events=events, scope=scope, watchlist_name=watchlist_name,
                           saved_on=(summary.get("earnings_debug") or {}).get("stale_fallback"),
                           results=results, focus=(request.args.get("focus") or "").upper()[:10],
                           scanner_ago=scanner_ago, scanner_hot=scanner.get("hot") or [],
                           dossier=(request.args.get("dossier") or "").upper()[:10],
                           big_money=earnings_scanner._money)


@app.route("/industry-map")
def industry_map():
    from globe_sectors import classifications_for, resolve_unknown_async
    from industry_map import build_map

    tracked = get_user_tracked_tickers(current_user_id()) or []
    classifications = classifications_for(tracked)
    if _BACKGROUND_ENABLED:
        resolve_unknown_async(tracked, known={ticker for ticker, row in classifications.items() if row["code"]})
    explorer = build_map(
        classifications, view=request.args.get("view", ""),
        sector=request.args.get("sector", ""), industry=request.args.get("industry", ""),
        query=request.args.get("q", "").strip()[:80], page=request.args.get("page", 1, type=int),
    )
    return render_template("industry_map.html", explorer=explorer)



@app.route("/trading-lab", methods=["GET", "POST"])
def trading_lab_page():
    import trading_lab

    inputs = dict(ticker="SPY", strategy="trend", sessions="252", capital="10000", cost_bps="10")
    result, error, provider = None, None, None
    if request.method == "POST":
        inputs = {key: request.form.get(key, default).strip()[:24] for key, default in inputs.items()}
        inputs["ticker"] = inputs["ticker"].upper()
        try:
            ticker, strategy = inputs["ticker"], inputs["strategy"]
            if not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,9}", ticker) or strategy not in trading_lab.STRATEGIES:
                raise ValueError("Enter a valid symbol and strategy.")
            capital, cost = float(inputs["capital"]), float(inputs["cost_bps"])
            sessions = int(inputs["sessions"])
            if not 100 <= capital <= 10_000_000 or not 0 <= cost <= 500 or sessions not in (63, 126, 252, 504):
                raise ValueError("Use a supported period, $100 to $10 million of capital, and 0–500 bps per fill.")
            from market_data import fetch_chart_bars
            period = "1y" if sessions <= 126 else "2y" if sessions == 252 else "5y"
            bars, meta = fetch_chart_bars(ticker, "1d", period)
            provider = meta.get("provider")
            result = trading_lab.simulate(bars or {}, strategy, capital, cost, _et_now().date(), sessions)
        except (ValueError, OverflowError) as exc:
            error = str(exc)
        except Exception:
            logger.exception("Trading Lab data unavailable")
            error = "Daily bars are unavailable for this symbol right now."
    return render_template("trading_lab.html", inputs=inputs, strategies=trading_lab.STRATEGIES,
                           result=result, error=error, provider=provider)


@app.route("/calendar")
def catalyst_calendar():
    """Mobile-first earnings and economic catalyst calendar."""
    try:
        summary = _intel.get_intel_summary() or {}
    except Exception as exc:
        logger.debug("catalyst_calendar: intel summary failed: %s", exc)
        summary = {}

    active_id = get_active_wl_id()
    try:
        active_tickers = get_watchlist_stocks(active_id) if active_id else []
    except Exception:
        active_tickers = []
    rows = _build_catalyst_calendar(summary, active_tickers)
    rows = _add_watchlist_earnings(rows, active_tickers)
    # If the earnings cache is empty, kick off a background refresh so the
    # next load populates (same pattern as the command centre's news refill).
    earnings_count = sum(row["kind"] == "EARNINGS" for row in rows)
    if earnings_count == 0:
        try:
            _intel.trigger_background_refresh()
        except Exception as exc:
            logger.debug("catalyst_calendar: could not request earnings refill: %s", exc)
    # The macro schedule is a list in the source, so it has an end date. Tell
    # the page how far it reaches: an exhausted calendar reads exactly like a
    # quiet fortnight otherwise.
    try:
        econ_coverage = _intel.static_econ_coverage()
    except Exception as exc:
        logger.debug("catalyst_calendar: econ coverage failed: %s", exc)
        econ_coverage = None
    return render_template(
        "catalyst_calendar.html", events=rows,
        earnings_count=earnings_count,
        economic_count=sum(row["kind"] == "ECONOMIC" for row in rows),
        watchlist_count=sum(row["on_watchlist"] for row in rows),
        econ_coverage=econ_coverage,
        earnings_saved_on=(summary.get("earnings_debug") or {}).get("stale_fallback") if isinstance(summary, dict) else None,
    )


# ---------------------------------------------------------------------------
# Liquidity & Opportunity Research Engine
# ---------------------------------------------------------------------------

# How many rows each command-centre section shows. A landing page is a read,
# not an archive — anything longer belongs on the page that owns it.
COMMAND_NEWS = 6
COMMAND_WEEK = 8
# A quiet week is padded up to this many rows so the card is not almost empty.
COMMAND_WEEK_MIN = 4


def _calendar_days(row, default=99) -> int:
    """Return days-away without turning today's zero into a missing value."""
    value = row.get("days_away")
    try:
        return int(value) if value is not None else default
    except (TypeError, ValueError):
        return default


def _calendar_event_is_upcoming(row, now=None) -> bool:
    """Keep future events and today's events that have not happened yet."""
    days = _calendar_days(row)
    if days < 0 or days > 7:
        return False
    if days > 0:
        return True
    event_minute = _minutes_of_day(row.get("time"))
    if event_minute == _UNKNOWN_TIME:
        return True
    now = now or _et_now()
    return event_minute >= now.hour * 60 + now.minute
COMMAND_SETUPS = 5
COMMAND_WATCHLIST = 8


def _personal_research_digest(user_id: int, watchlist_tickers: list) -> dict:
    """Join watchlist research to this user's saved theses and read state."""
    import research_digest as _digest
    import research_feed_phase2 as _research_feed
    import research_memory as _research_memory

    reviewed_at = get_user_setting(user_id, "research_digest_reviewed_at", "") or ""
    cards = _research_memory.list_cards(user_id, limit=500)
    tickers = list(dict.fromkeys(
        [str(t).upper() for t in (watchlist_tickers or [])]
        + [str(card.get("ticker") or "").upper() for card in cards if card.get("ticker")]
    ))
    if not tickers:
        return _digest.build_digest([], cards, reviewed_at=reviewed_at)
    posts = _research_feed.list_published(
        watchlist_tickers=tickers, watchlist_rank_tickers=tickers,
        user_id=user_id, sort="priority", limit=100,
    )
    result = _digest.build_digest(posts, cards, reviewed_at=reviewed_at)
    for item in result["items"]:
        url = str(item.get("source_url") or "").strip()
        item["source_url"] = url if url.startswith(("https://", "http://")) else ""
    result["tracked_tickers"] = len(tickers)
    return result


def _command_watchlist() -> tuple[list, str]:
    """The watchlist worth showing on the landing page, and its name.

    get_active_wl_id() falls back to the first list when the session names
    none, and several of these lists are automatic buckets that are routinely
    empty — A+ Ready holds nothing most days. The landing page therefore
    reported "no tickers on the active watchlist" to a reader with twenty-two
    names in Buy & Hold and thirty in Trend Watch.

    The active list still wins whenever it has something in it. Only when it is
    empty does this fall through to the first list that is not, and the page
    names whichever it settled on so the reader is never guessing which of nine
    lists they are looking at.
    """
    active = get_active_wl_id()
    tickers = get_watchlist_stocks(active) if active else []
    lists = get_all_watchlists(current_user_id()) or []
    names = {row["id"]: row["name"] for row in lists}
    if tickers:
        return tickers, names.get(active, "")
    for row in lists:
        if row["id"] == active:
            continue
        try:
            found = get_watchlist_stocks(row["id"])
        except Exception:
            continue
        if found:
            return found, row["name"]
    return [], names.get(active, "")


def _all_watch_tickers() -> list:
    """Every ticker on any of this reader's watchlists, in list order.

    Earnings alerts follow every list a company is on, so the earnings strip
    and the Earnings Center do too. They used to read only the one list the
    landing page settles on (often "A+ Ready"), which left MRVL — notified,
    but on another list — off both on December 1, 2026."""
    out, seen = [], set()
    for row in get_all_watchlists(current_user_id()) or []:
        try:
            for t in get_watchlist_stocks(row["id"]) or []:
                t = str(t).upper()
                if t not in seen:
                    seen.add(t)
                    out.append(t)
        except Exception:
            continue
    return out


def _build_today_pulse(mkt: dict) -> dict:
    """The Today pulse strip, built from one market snapshot.

    Shared by the server render and /api/today/pulse so the strip a reader
    loads and the strip that keeps itself live afterwards can never apply
    different rules (session labels, `known`, staleness).
    """
    pulse = {
        "regime": mkt.get("regime") or mkt.get("market_regime") or "",
        # The trend engine's own reading, in trend words (Uptrend / Choppy /
        # Downtrend): an input to the verdict, never a second verdict.
        "trend": mkt.get("trend_regime") or mkt.get("regime") or "",
        "trend_label": __import__("market_verdict").trend_word(mkt.get("trend_regime") or mkt.get("regime")),
        "vix": mkt.get("vix_level"),
        "vix_as_of": mkt.get("vix_as_of_label") or "",
        "vix_source": mkt.get("vix_source") or "",
        "spy": mkt.get("spy_1d_pct"),
        "qqq": mkt.get("qqq_1d_pct"),
        "spy_trend": mkt.get("spy_trend") or "",
        "qqq_trend": mkt.get("qqq_trend") or "",
        "leading": (mkt.get("leading_sectors") or [])[:2],
        "lagging": (mkt.get("weak_sectors") or [])[:2],
        "spy_label": "SPY",
        "qqq_label": "QQQ",
        "es": mkt.get("es_1d_chg"),
        "nq": mkt.get("nq_1d_chg"),
        "session": "",
    }
    # Which session these percentages belong to.
    #
    # The ETF tiles are day-changes off daily candles. Only the pre-open
    # case was labelled, so from 4 PM until the next open — and all
    # weekend — the strip showed a closed session's move under a bare
    # "SPY", reading as though it were happening now. _day_label names
    # the session the candle belongs to; the tile carries that name
    # whenever it is not the one currently trading.
    try:
        session = _mkt.market_session() if _MKT_AVAILABLE else ""
    except Exception:
        session = ""
    # 8 PM-4 AM on a trading night is the 24-hour-market overnight session.
    try:
        if session == "closed" and _MKT_AVAILABLE and _mkt.overnight_window_start() is not None:
            session = "overnight"
    except Exception:
        pass
    pulse["session"] = session
    try:
        day = _mkt._day_label() if _MKT_AVAILABLE else "today"
    except Exception:
        day = "today"
    pulse["day_label"] = day
    # Only when the session is actually known. An unknown session is not
    # evidence that the market is shut, so it keeps the bare label.
    if session and session != "regular":
        # "SPY FRI" on a Sunday, "SPY CLOSE" after today's close.
        suffix = "CLOSE" if day == "today" else day[:3].upper()
        pulse["spy_label"] = f"SPY {suffix}"
        pulse["qqq_label"] = f"QQQ {suffix}"

    # Premarket and after hours: the ETFs trade, so the strip shows the
    # extended-hours move rather than a closed session's. The tape already
    # fetches those prints (non-blocking, cached ~60s); an item only carries
    # `ext_session` when it is a genuine pre/post print from today, so a
    # symbol with no extended trade yet keeps the session-close label above.
    pulse["spy_ext"] = pulse["qqq_ext"] = False
    # Fast feed first: a few seconds old, shared by every open page. Anything
    # it lacks keeps the slower snapshot value (and the tape fallback below).
    fast = {}
    if _MKT_AVAILABLE:
        try:
            fast = _mkt.fast_pulse_quotes() or {}
        except Exception:
            fast = {}
        # SPY/QQQ from the shared live feed (Schwab real-time first) when it
        # has a print for this session. After hours stays on the fast feed,
        # whose AH move is measured from today's close.
        if session in ("pre", "regular"):
            try:
                live = _mkt.live_quotes(["SPY", "QQQ"]) or {}
            except Exception:
                live = {}
            for sym in ("SPY", "QQQ"):
                q = live.get(sym)
                if q and q.get("change_pct") is not None and (q.get("ext") or "regular") == (
                        "regular" if session == "regular" else "pre"):
                    fast = dict(fast)
                    fast[sym] = {"price": q["price"], "pct": q["change_pct"],
                                 "ext": q.get("ext"), "at": ""}
    # Whether these numbers are live prints. The page keeps its last live
    # reading over a poll that only has the slow snapshot, so a missed fetch
    # can't flip the tiles back to older numbers.
    pulse["fast_live"] = bool(any(fast.get(k) for k in ("SPY", "QQQ", "ES", "NQ")))
    tag = {"pre": "PRE", "post": "AH", "overnight": "24H"}.get(session, "")
    for sym, key in (("SPY", "spy"), ("QQQ", "qqq")):
        q = fast.get(sym)
        if not q:
            continue
        pulse[key] = q["pct"]
        if q.get("ext") and q["ext"] == session:
            pulse[f"{key}_label"] = f"{sym} {tag}"
            pulse[f"{key}_ext"] = True
            # Overnight prints can lag (Alpaca Basic is derived, not tick-by-
            # tick), so the tile says when its print is from.
            if session == "overnight":
                pulse[f"{key}_at"] = q.get("at") or ""
        elif session == "regular":
            pulse[f"{key}_label"] = sym
    for sym, key in (("ES", "es"), ("NQ", "nq")):
        if fast.get(sym):
            pulse[key] = fast[sym]["pct"]
    if fast.get("VIX"):
        pulse["vix"] = fast["VIX"]["price"]
        if fast["VIX"].get("at"):
            pulse["vix_as_of"] = fast["VIX"]["at"]
    if session in ("pre", "post") and _MKT_AVAILABLE and not (pulse["spy_ext"] and pulse["qqq_ext"]):
        try:
            tape = {i.get("symbol"): i for i in (_mkt.get_market_tape() or [])}
        except Exception:
            tape = {}
        for sym, key in (("SPY", "spy"), ("QQQ", "qqq")):
            if pulse[f"{key}_ext"]:
                continue
            item = tape.get(sym) or {}
            pct = item.get("change_pct")
            if item.get("ext_session") == session and isinstance(pct, (int, float)):
                pulse[key] = pct
                pulse[f"{key}_label"] = f"{sym} {tag}"
                pulse[f"{key}_ext"] = True

    # Whether any of this is a reading at all. An empty or cold market
    # cache hands back regime "NEUTRAL" with longs_ok True, which the
    # strip printed as a finding; `known` is what lets the page show a
    # dash instead of a conclusion it does not have.
    try:
        pulse["known"] = _mkt.context_is_real(mkt) if _MKT_AVAILABLE else False
    except Exception:
        pulse["known"] = False
    # And how old the snapshot is. get_market_context returns a stale
    # cache immediately and refreshes behind the request, so an hours-old
    # regime used to render identically to a seconds-old one.
    try:
        age = _mkt.snapshot_age_minutes(mkt) if _MKT_AVAILABLE else None
    except Exception:
        age = None
    pulse["age_minutes"] = age
    pulse["snapshot_stale"] = bool(age is not None and age > 30)
    # The liquidity score is the one number worth keeping from the Fed
    # panel now that the panel itself lives on /macro.
    try:
        import liquidity_engine as _liq
        status = _liq.get_liquidity_status() or {}
        pulse["liquidity"] = status.get("score")
        pulse["liquidity_label"] = status.get("status_label") or ""
    except Exception as exc:
        logger.debug("command centre: liquidity score unavailable: %s", exc)
    return pulse


def _setup_card(data):
    """The setup card (plan, 30-point score, decision, age) for one row."""
    try:
        import setup_cards
        return setup_cards.build_card(data or {})
    except Exception as exc:
        logger.debug("setup card: %s", exc)
        return {}


def _command_center_context() -> dict:
    """The four things the command centre used to link to instead of showing.

    The header advertised Elite News, Earnings, Watchlist and Trade Setup and
    then sent the reader to four other pages for all four — a menu wearing the
    name of a command centre. These are assembled here from data the app has
    already cached, so the page gains four sections and no new round trips.

    Every block is guarded on its own. A landing page that fails because one
    feed is cold is worse than one that renders with a gap in it.
    """
    context = {"week": [], "news": [], "setups": [], "watchlist": [], "earn_strip": [],
               "watchlist_name": "", "pulse": {}, "next_up": None, "next_macro": None, "sector_map": {},
               "globe_markets": {}, "globe_scores": {},
               "story": None, "story_note": "",
               "news_refreshing": False, "news_note": "", "research_digest": {
                   "items": [], "material_count": 0, "alert_count": 0,
                   "reviewed_at": "", "tracked_theses": 0, "tracked_tickers": 0,
               }}

    # The pulse strip: the four numbers that set the tone for everything under
    # them, rendered server-side so the top of the page is never a row of
    # spinners.
    #
    # The market story is written from this exact snapshot — never from a
    # later fetch. The story used to load 800ms after the page from its own
    # API call, and a background cache refresh landing in between meant the
    # strip and the read could describe two different markets (VIX 18.6 up
    # top, a different sector read below). One snapshot per render, always.
    liq_score = None
    try:
        mkt = _get_mkt_ctx() or {}
        context["pulse"] = _build_today_pulse(mkt)
        liq_score = context["pulse"].get("liquidity")
        try:
            if _MKT_AVAILABLE:
                context["story"] = _mkt.generate_market_story(mkt, liq_score)
            else:
                context["story"] = None
        except Exception as exc:
            logger.debug("command centre: market story unavailable: %s", exc)
            context["story"] = None
        # generate_market_story now declines rather than composing a read out
        # of an empty context, so the page needs to be able to say why the
        # card is blank. "Still loading" is true on a cold start and a lie
        # after a failed refresh, and the two look identical to a reader.
        if context["story"] is None:
            context["story_note"] = (
                "Market data is not loaded yet — the read appears once the "
                "index and sector snapshot arrives."
                if not context["pulse"].get("known")
                else "The market read could not be composed from this snapshot."
            )
    except Exception as exc:
        logger.debug("command centre: market context unavailable: %s", exc)
        context["story_note"] = (
            "Market data is unavailable right now, so there is no read to show."
        )

    summary = {}
    try:
        summary = _intel.get_intel_summary() or {}
    except Exception as exc:
        logger.debug("command centre: intel summary unavailable: %s", exc)

    try:
        tickers, context["watchlist_name"] = _command_watchlist()
    except Exception as exc:
        logger.debug("command centre: watchlist unavailable: %s", exc)
        tickers = []

    # Personalized "What changed?" — only published, timestamped research
    # that crosses a deterministic materiality threshold. Its own guard means
    # a cold research database cannot take down the morning page.
    try:
        context["research_digest"] = _personal_research_digest(current_user_id(), tickers)
    except Exception as exc:
        logger.debug("command centre: personal research digest unavailable: %s", exc)

    # This week — the macro releases and earnings the reader asked to see,
    # already merged and sorted by the calendar builder.
    try:
        rows = _build_catalyst_calendar(summary, tickers)
        upcoming = [r for r in rows if _calendar_event_is_upcoming(r)]
        context["next_macro"] = next((r for r in upcoming if r["kind"] == "ECONOMIC"
                                      and r["impact"] == "HIGH"), None)
        # The earnings strip: your reports in the next few days, including
        # today's once they're out (upcoming drops those), with the result.
        try:
            import earnings_strip
            import earnings_scanner
            every = _all_watch_tickers() or tickers
            strip_rows = earnings_scanner.overlay_calendar_rows(
                _build_catalyst_calendar(summary, every) if set(every) - set(tickers) else rows,
                earnings_scanner.recent_results(every, days=3))
            context["earn_strip"] = earnings_strip.build_strip(strip_rows, _et_now())
        except Exception as exc:
            logger.debug("command centre: earnings strip unavailable: %s", exc)

        # Chronological order alone fills this section with whatever reports
        # soonest. The moment the earnings feed warmed, eight medium-impact
        # reports for companies the reader does not hold pushed CPI and PPI
        # off the list — the two things they opened the page to see.
        #
        # Filter rather than reorder: a week is a timeline and shuffling it by
        # importance makes it unreadable. Keep the rows that will move the
        # market or move something owned, in date order, and only backfill
        # with the rest if that leaves the section thin.
        def _matters(row):
            return (str(row.get("impact", "")).upper() == "HIGH"
                    or row.get("on_watchlist"))

        signal = [r for r in upcoming if _matters(r)][:COMMAND_WEEK]
        if len(signal) < COMMAND_WEEK_MIN:
            # Pad a quiet week up to a card's worth, and no further — the point
            # is to avoid an almost-empty section, not to let the filler back
            # in around the rows that matter.
            rest = [r for r in upcoming if not _matters(r)]
            signal = signal + rest[:COMMAND_WEEK_MIN - len(signal)]
        signal.sort(key=lambda r: (
            _calendar_days(r), _minutes_of_day(r.get("time")), r.get("title") or ""
        ))
        context["week"] = signal
        # The nearest high-impact event, so the strip can count down to the
        # thing that will actually move the tape rather than to the next row.
        context["next_up"] = next(
            (r for r in upcoming if str(r.get("impact", "")).upper() == "HIGH"),
            (context["week"] or upcoming or [None])[0])
    except Exception as exc:
        logger.debug("command centre: calendar unavailable: %s", exc)

    # Elite news — the same feed the Intel page ranks, trimmed to a read.
    try:
        watch = {str(t).upper() for t in tickers}
        stories = (summary.get("market_news") or summary.get("news") or [])
        context["news"] = [{
            "ticker": str(n.get("ticker") or "").upper(),
            "headline": n.get("headline") or "",
            "source": n.get("source") or "",
            "time": n.get("time_ago") or n.get("published_at") or "",
            "url": n.get("url") or "",
            "impact": str(n.get("impact") or "").upper(),
            "why": n.get("why_it_matters") or n.get("reason") or "",
            "on_watchlist": str(n.get("ticker") or "").upper() in watch,
        } for n in stories[:COMMAND_NEWS]]
    except Exception as exc:
        logger.debug("command centre: news unavailable: %s", exc)

    # The intel caches live in memory, so every deploy empties them and the
    # news section renders "nothing cached yet" until something asks for a
    # refill. Only startup ever did. The command centre reads that cache on
    # every load, so it is the natural place to notice it is empty and say so
    # — the call is debounced and returns immediately, and the section fills
    # on the next load rather than blocking this one.
    if not context["news"]:
        try:
            _intel.trigger_background_refresh()
            context["news_refreshing"] = True
        except Exception as exc:
            logger.debug("command centre: could not request a news refill: %s", exc)
        # The engine already knows why the feed is empty — mid-refresh, no
        # providers configured, or a provider error it has recorded. Its answer
        # is better than a guess made from the fact that a list is empty.
        try:
            status = summary.get("news_status") or {}
            context["news_note"] = (
                status.get("last_error")
                or status.get("message")
                or ("Fetching catalysts now — they appear on your next load."
                    if context["news_refreshing"] else
                    "No catalysts available from the connected news feeds.")
            )
            if not status.get("configured", True):
                context["news_note"] = (
                    "No news provider is configured. Set FINNHUB_API_KEY, "
                    "NEWS_API_KEY or POLYGON_API_KEY to fill this section.")
        except Exception as exc:
            logger.debug("command centre: news status unavailable: %s", exc)

    # Watchlist and setups, both from the scanner's own cached view. Day change
    # is not stored, and eight quote calls on a landing page is the wrong
    # trade, so these show what the scanner concluded rather than a price move.
    rows = []
    for ticker in tickers[:COMMAND_WATCHLIST]:
        # Per ticker, not per section. One row that cannot be read should cost
        # that row, not the whole watchlist and the setups built from it.
        try:
            data = get_stock_data(ticker) or {}
        except Exception as exc:
            logger.debug("command centre: %s unavailable: %s", ticker, exc)
            data = {}
        setup = data.get("swing_setup_type") or data.get("setup_type") or ""
        # The stored setup label was written at the last analysis, against
        # that moment's price ("Near 61.8%" after price moved to the 50%).
        # Re-read it against the live print; the levels themselves don't move.
        try:
            import stock_page as _sp
            _sp.overlay_live(data, _sp.live_quote(ticker))
            if data.get("swing_setup_type") and data.get("current_price"):
                from scoring import compute_swing_setup_type as _cst
                setup = _cst(data) or setup
        except Exception as exc:
            logger.debug("command centre: live setup %s: %s", ticker, exc)
        rows.append({
            "ticker": ticker,
            "name": data.get("company_name") or "",
            "price": data.get("current_price"),
            "score": data.get("swing_score") or data.get("setup_score"),
            "setup": setup,
            "grade": data.get("swing_confidence") or "",
            "card": _setup_card(data),
        })
    try:
        context["watchlist"] = rows
        context["setups"] = sorted(
            [r for r in rows if (r.get("score") or 0) > 0],
            key=lambda r: -(r.get("score") or 0))[:COMMAND_SETUPS]
    except Exception as exc:
        logger.debug("command centre: watchlist rows unavailable: %s", exc)

    # The globe and Industry Map use the same classifications for watchlist symbols.
    try:
        import globe_sectors as _gs
        tracked = list(get_user_tracked_tickers(current_user_id()) or []) + list(tickers or [])
        context["sector_map"] = _gs.builtin_map()
        sectors = _gs.sector_map(tracked)
        context["sector_map"].update(sectors)
        if _BACKGROUND_ENABLED:
            _gs.resolve_unknown_async(tracked, known=sectors)
    except Exception as exc:
        logger.debug("command centre: sector map unavailable: %s", exc)

    # World exchanges (sessions, holidays, index pulse) and the scanner's
    # setup scores for the globe's pins. Both are cache/DB reads; neither
    # waits on the network.
    try:
        import globe_markets as _gm
        context["globe_markets"] = _gm.payload()
    except Exception as exc:
        logger.debug("command centre: globe markets unavailable: %s", exc)
        context["globe_markets"] = {}
    try:
        import globe_markets as _gm
        syms = list(tickers or [])
        if _WL_TAPE_CACHE.get("user") == current_user_id():
            syms += [it.get("symbol") for it in (_WL_TAPE_CACHE.get("items") or []) if isinstance(it, dict)]
        context["globe_scores"] = _gm.score_map(syms)
    except Exception as exc:
        logger.debug("command centre: globe scores unavailable: %s", exc)
        context["globe_scores"] = {}

    return context


@app.route("/")
@app.route("/opportunity")
def liquidity_page():
    """Command Center — the market read, in one screen."""
    from globe_sectors import SECTOR_NAMES

    return render_template("liquidity.html", sector_names=SECTOR_NAMES, **_command_center_context())


_MOOD_CACHE: dict = {"at": 0.0, "value": None}


def _mood_inputs():
    """Pulse + sector breadth + news tone, all from caches (never blocks). 10 s memo."""
    if _MOOD_CACHE["value"] is not None and _time.time() - _MOOD_CACHE["at"] < 10:
        return _MOOD_CACHE["value"]
    value = _mood_inputs_now()
    _MOOD_CACHE.update(at=_time.time(), value=value)
    return value


def _mood_inputs_now():
    import command_center as _cc
    import market_verdict as _mv
    pulse = {}
    try:
        # The trend engine's raw reading: it is an input to the verdict, so it
        # must not already be the verdict.
        raw = _mkt.get_market_context(raw=True) if _MKT_AVAILABLE else _get_mkt_ctx()
        pulse = _build_today_pulse(raw or {}) or {}
    except Exception as exc:
        logger.debug("mood pulse: %s", exc)
    breadth = None
    try:
        from market_engine import SECTOR_ETFS as _SE, live_quotes as _lq
        breadth = _cc.sector_breadth(_lq(list(_SE)) or {})
    except Exception:
        pass
    tone = None
    try:
        from sentiment_engine import build_sentiment_snapshot
        news = (_intel.get_intel_summary() or {}).get("market_news") or []
        if news:
            tone = build_sentiment_snapshot(news).get("overall_score")
    except Exception:
        pass
    reading = _cc.mood(vix=pulse.get("vix"), spy=pulse.get("spy"), qqq=pulse.get("qqq"),
                       es=pulse.get("es"), nq=pulse.get("nq"), breadth=breadth, news_tone=tone,
                       regime=pulse.get("trend") if pulse.get("known") else None)
    reading = _mv.finalize(reading, pulse.get("trend") if pulse.get("known") else None)
    return pulse, reading


def market_verdict_now() -> dict:
    """The app's one market verdict (see market_verdict.py)."""
    return _mood_inputs()[1]


if _MKT_AVAILABLE:
    _mkt.set_verdict_provider(market_verdict_now)


@app.route("/api/mood")
def api_mood():
    _pulse, reading = _mood_inputs()
    resp = jsonify({"ok": reading.get("known", False), **reading, "session": _pulse.get("session") or ""})
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/api/market-mood")
def api_market_mood():
    """Fear & Greed (market_mood.py): multi-week sentiment, 0-100."""
    import market_mood as _mm
    resp = jsonify(_mm.current())
    resp.headers["Cache-Control"] = "no-store"
    return resp


_GAMEPLAN_CACHE: dict = {"at": 0.0, "data": None}


@app.route("/api/command/gameplan")
def api_command_gameplan():
    """The Rockkstaar market-environment check on daily closes (5-min cache):
    SPY/QQQ structure, VIX zone, DXY direction → RISK-ON / CAUTION / RISK-OFF."""
    import command_gameplan as _gp
    now = _time.time()
    data = _GAMEPLAN_CACHE["data"]
    if not data or now - _GAMEPLAN_CACHE["at"] > 300:
        closes = {}
        if _MKT_AVAILABLE:
            try:
                closes = _mkt._fetch_prices_chart(["SPY", "QQQ", "^VIX", "DX-Y.NYB"], period="90d") or {}
            except Exception as exc:
                logger.debug("gameplan closes: %s", exc)
        data = _gp.build_game_plan(closes.get("SPY") or [], closes.get("QQQ") or [],
                                   closes.get("^VIX") or [], closes.get("DX-Y.NYB") or [])
        if data.get("ok"):
            _GAMEPLAN_CACHE.update(at=now, data=data)
    resp = jsonify(data)
    resp.headers["Cache-Control"] = "no-store"
    return resp


_ORBIT_MAX = 12
_ORBIT_SYM = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,9}$")


# ── Right-click menus ────────────────────────────────────────────────
# The app-wide ticker menu (static/js/context_menu.js) asks once, when it
# opens, which of the user's lists hold the ticker, whether it is in the
# globe orbit, and the latest shared quote (for the "alert at" box).
_MENU_SYM = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")


_BOARD_EXT: dict = {}     # ticker → (time, session, last extended-hours print)


@app.route("/api/board-quotes")
def api_board_quotes():
    """Live quotes for a board of tickers (the Watchlists page).

    The stored price and day move, with the shared live overlay laid over
    them: the latest price, and any pre-market / after-hours / overnight
    move as ext_* beside the day's move (never in its place).
    """
    raw = (request.args.get("tickers") or "").upper().split(",")
    ts = []
    for t in raw:
        t = t.strip()
        if _MENU_SYM.match(t) and t not in ts:
            ts.append(t)
    ts = ts[:300]
    if not ts:
        return jsonify({"ok": True, "quotes": {}})
    rows = {}
    for t in ts:
        try:
            rows[t] = get_stock_data(t) or {}
        except Exception:
            rows[t] = {}
    items = []
    for t in ts:
        row = rows.get(t) or {}
        price, prev = row.get("current_price"), row.get("prev_close")
        try:
            chg = (float(price) / float(prev) - 1) * 100 if price is not None and prev else None
        except (TypeError, ValueError, ZeroDivisionError):
            chg = None
        items.append({"symbol": t, "price": float(price) if price is not None else None,
                      "change_pct": round(chg, 2) if chg is not None else None})
    if _MKT_AVAILABLE:
        try:
            items = _mkt.overlay_live_tape(items)
        except Exception as exc:
            logger.debug("board quotes overlay: %s", exc)
    # Outside regular hours an extended-hours quote can drop out of one
    # refresh (a ticker's live quote is between refreshes or rate-limited);
    # without this the row flips back to the regular session and then
    # forward again. Keep each ticker's last extended print for this session
    # (up to 20 minutes) and mark it held.
    try:
        session = _mkt.pulse_session() if _MKT_AVAILABLE else "regular"
    except Exception:
        session = "regular"
    now = _time.time()
    out = {}
    for i in items:
        sym = i["symbol"]
        q = {k: i.get(k) for k in ("price", "change_pct", "ext", "ext_pct", "ext_price", "live")}
        if session != "regular":
            memo = _BOARD_EXT.get(sym)
            if q.get("ext") and q.get("ext_price") is not None:
                _BOARD_EXT[sym] = (now, session, {k: q[k] for k in ("ext", "ext_pct", "ext_price")})
            elif memo and memo[1] == session and now - memo[0] < 1200:
                q.update(memo[2], ext_held=True)
        out[sym] = q
    if session == "regular":
        _BOARD_EXT.clear()
    resp = jsonify({"ok": True, "quotes": out, "session": session})
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/api/ticker-menu/<ticker>", methods=["GET"])
def api_ticker_menu(ticker):
    import json as _json
    t = (ticker or "").strip().upper()
    if not _MENU_SYM.match(t):
        return jsonify({"ok": False, "error": "Invalid ticker"}), 400
    uid = current_user_id()
    lists = []
    for wl in get_all_watchlists(uid):
        try:
            has = t in set(get_watchlist_stocks(wl["id"]))
        except Exception:
            has = False
        lists.append({"id": wl["id"], "name": wl["name"], "has": has,
                      "auto": wl["name"] in DEFAULT_WATCHLISTS})
    try:
        orbit = _json.loads(get_user_setting(uid, "cc_orbit", "[]") or "[]")
    except Exception:
        orbit = []
    price = change_pct = None
    if _MKT_AVAILABLE:
        try:
            q = _mkt.live_quotes([t]).get(t) or {}
            price = float(q.get("price")) if q.get("price") else None
            change_pct = float(q["change_pct"]) if q.get("change_pct") is not None else None
        except Exception:
            price = change_pct = None
    resp = jsonify({"ok": True, "ticker": t, "lists": lists, "in_orbit": t in orbit,
                    "orbit_full": len(orbit) >= _ORBIT_MAX, "price": price, "change_pct": change_pct})
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/api/ticker-menu/<ticker>/watchlist", methods=["POST"])
def api_ticker_menu_watchlist(ticker):
    """Add the ticker to one of the user's lists, or take it out of one."""
    t = (ticker or "").strip().upper()
    if not _MENU_SYM.match(t):
        return jsonify({"ok": False, "error": "Invalid ticker"}), 400
    uid = current_user_id()
    body = request.get_json(silent=True) or {}
    try:
        wl_id = int(body.get("watchlist_id"))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Pick a list"}), 400
    owned = {w["id"]: w for w in get_all_watchlists(uid)}
    if wl_id not in owned:
        return jsonify({"ok": False, "error": "List not found"}), 404
    name = owned[wl_id]["name"]
    action = body.get("action")
    if action == "remove":
        remove_ticker_from_watchlist(wl_id, t)
        # Same rule as the Remove button: an automatic list must not put it back.
        if name in DEFAULT_WATCHLISTS:
            remove_ticker_from_defaults(t, uid)
        return jsonify({"ok": True, "ticker": t, "list": name, "has": False})
    if action != "add":
        return jsonify({"ok": False, "error": "Unknown action"}), 400
    if t not in set(get_watchlist_stocks(wl_id)):
        add_ticker_to_watchlist(wl_id, t)
        if t not in set(get_watchlist_stocks(wl_id)):
            return jsonify({"ok": False, "error": f"Could not add {t} to {name}"}), 400
        upsert_loading_placeholder(t)
        threading.Thread(target=_onboard_ticker_bg, args=(t, uid), daemon=True, name=f"onboard-{t}").start()
    return jsonify({"ok": True, "ticker": t, "list": name, "has": True})


# ── Display preferences (avatar menu) ──────────────────────────────────
# show_24h: on the globe chips, show the pre-market / after-hours / 24H move
# while those sessions trade, instead of the last regular-session move.
# flash_ticks: prices and % changes flash green / red when they tick (on by default).
_PREF_KEYS = {"show_24h": "pref_show_24h", "flash_ticks": "pref_flash_ticks",
              "earnings_strip": "pref_earnings_strip"}
_PREF_DEFAULTS = {"show_24h": False, "flash_ticks": True, "earnings_strip": True}


def _user_prefs(uid) -> dict:
    out = {}
    for name, key in _PREF_KEYS.items():
        dflt = "1" if _PREF_DEFAULTS.get(name) else "0"
        try:
            out[name] = (get_user_setting(uid, key, dflt) or dflt) == "1"
        except Exception:
            out[name] = _PREF_DEFAULTS.get(name, False)
    return out


@app.context_processor
def _inject_prefs():
    try:
        uid = current_user_id()
    except Exception:
        uid = None
    return {"user_prefs": _user_prefs(uid) if uid else dict(_PREF_DEFAULTS)}


@app.route("/api/account/prefs", methods=["GET", "POST"])
def api_account_prefs():
    uid = current_user_id()
    if not uid:
        return jsonify({"ok": False, "error": "Sign in first."}), 401
    if request.method == "POST":
        body = request.get_json(silent=True) or {}
        for name, key in _PREF_KEYS.items():
            if name in body:
                set_user_setting(uid, key, "1" if body.get(name) is True else "0")
    resp = jsonify({"ok": True, "prefs": _user_prefs(uid)})
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/api/command/orbit", methods=["GET", "POST"])
def api_command_orbit():
    """The tickers the user keeps in orbit around the Command Center globe.

    GET returns the saved list (empty = show the day's top movers). POST
    {"tickers": [...]} replaces it; symbols are upper-cased, de-duplicated,
    validated and capped at 12. Saved per account so phone and desktop match.
    """
    import json as _json
    uid = current_user_id()
    if not uid:
        return jsonify({"ok": False, "error": "Sign in first."}), 401
    if request.method == "POST":
        body = request.get_json(silent=True) or {}
        raw = body.get("tickers")
        if not isinstance(raw, list):
            return jsonify({"ok": False, "error": "tickers must be a list"}), 400
        out = []
        for t in raw:
            u = str(t or "").strip().upper()
            if _ORBIT_SYM.match(u) and u not in out:
                out.append(u)
        out = out[:_ORBIT_MAX]
        try:
            set_user_setting(uid, "cc_orbit", _json.dumps(out))
        except Exception as exc:
            logger.warning("orbit save failed: %s", exc)
            return jsonify({"ok": False, "error": "Could not save."}), 500
        return jsonify({"ok": True, "tickers": out})
    try:
        saved = _json.loads(get_user_setting(uid, "cc_orbit", "[]") or "[]")
        saved = [t for t in saved if isinstance(t, str) and _ORBIT_SYM.match(t)][:_ORBIT_MAX]
    except Exception:
        saved = []
    payload = {"ok": True, "tickers": saved, "max": _ORBIT_MAX}
    if request.args.get("quotes") and saved:
        payload["quotes"] = _orbit_quotes(saved)
    resp = jsonify(payload)
    resp.headers["Cache-Control"] = "no-store"
    return resp


# Orbit chips take their numbers from the market tape, which carries the
# indexes and the user's watchlists. A ticker that is only in the orbit (an
# ETF like VOO, say) is on neither, so its chip had no price. These quotes
# fill that gap: same 5-day closes and live overlay as the tape, cached a
# minute per symbol so the globe's poll doesn't refetch.
_ORBIT_Q_CACHE: dict = {}
_ORBIT_Q_TTL_S = 60


def _orbit_quotes(tickers):
    import time as _time
    if not _MKT_AVAILABLE or not tickers:
        return []
    now = _time.time()
    stale = [t for t in tickers
             if now - (_ORBIT_Q_CACHE.get(t) or (0, None))[0] >= _ORBIT_Q_TTL_S]
    if stale:
        try:
            prices = _mkt._fetch_prices_chart(stale, period="5d")
        except Exception as exc:
            logger.debug("orbit quotes: %s", exc)
            prices = {}
        for t in stale:
            series = [x for x in (prices.get(t) or []) if x]
            if not series and t in _ORBIT_Q_CACHE:
                continue          # keep the last good quote rather than blank it
            px = round(series[-1], 2) if series else None
            pct = (round((series[-1] / series[-2] - 1) * 100, 2)
                   if len(series) >= 2 else None)
            _ORBIT_Q_CACHE[t] = (now, {"symbol": t, "price": px, "change_pct": pct, "orbit": True})
    items = [dict(_ORBIT_Q_CACHE[t][1]) for t in tickers if t in _ORBIT_Q_CACHE]
    try:
        items = _mkt.overlay_live_tape(items)
    except Exception as exc:
        logger.debug("orbit quotes live overlay: %s", exc)
    return [i for i in items if i.get("price") is not None or i.get("change_pct") is not None]


@app.route("/api/today/breadth")
def api_today_breadth():
    """How many sector funds are up, down and flat on the day.

    The app does not price all 500 S&P members, so the Command Center's
    breadth ring counts the sector funds it already quotes (the same input
    the market verdict uses) and says so. Flat = within ±0.05%.
    """
    try:
        from market_engine import SECTOR_ETFS as _SE, live_quotes as _lq
        quotes = _lq([s for s in _SE if s != "IWM"]) or {}
    except Exception as exc:
        logger.debug("breadth: %s", exc)
        quotes = {}
    rows = []
    for sym, name in __import__("market_engine").SECTOR_ETFS.items():
        if sym == "IWM":
            continue
        chg = (quotes.get(sym) or {}).get("change_pct")
        try:
            chg = float(chg) if chg is not None else None
        except (TypeError, ValueError):
            chg = None
        rows.append({"symbol": sym, "name": name, "change_pct": chg})
    known = [r for r in rows if r["change_pct"] is not None]
    up = sum(1 for r in known if r["change_pct"] > 0.05)
    down = sum(1 for r in known if r["change_pct"] < -0.05)
    flat = len(known) - up - down
    ok = len(known) >= 5
    resp = jsonify({"ok": ok, "total": len(known), "advancing": up, "declining": down, "unchanged": flat,
                    "pct_advancing": round(up / len(known) * 100) if known else None,
                    "rows": sorted(rows, key=lambda r: -(r["change_pct"] if r["change_pct"] is not None else -99)),
                    "basis": "sector funds"})
    resp.headers["Cache-Control"] = "no-store"
    return resp


_MACRO_BOARD: dict = {"at": 0.0, "data": None}
_MACRO_SYMS = (("^TNX", "10Y yield", "yield"), ("DX-Y.NYB", "Dollar", "index"), ("CL=F", "Oil", "usd"),
               ("GC=F", "Gold", "usd"), ("BTC-USD", "Bitcoin", "usd"))


@app.route("/api/command/macro")
def api_command_macro():
    """The markets economic data moves: 10Y yield, dollar, oil, gold, bitcoin.
    Last price, 1-day and 5-day change and a month of closes for a trend
    line. Daily closes, refreshed every 5 minutes."""
    now = _time.time()
    if _MACRO_BOARD["data"] is None or now - _MACRO_BOARD["at"] > 300:
        try:
            from market_engine import _fetch_prices_chart
            closes = _fetch_prices_chart([s for s, _l, _k in _MACRO_SYMS], period="1mo") or {}
        except Exception as exc:
            logger.debug("macro board: %s", exc)
            closes = {}
        rows = []
        for sym, label, kind in _MACRO_SYMS:
            c = [float(x) for x in (closes.get(sym) or []) if x]
            if len(c) < 2:
                rows.append({"symbol": sym, "label": label, "kind": kind, "price": None})
                continue
            # ^TNX is the yield x10 on some feeds (42.1 = 4.21%).
            scale = 0.1 if sym == "^TNX" and c[-1] > 20 else 1.0
            c = [x * scale for x in c]
            d5 = c[-6] if len(c) >= 6 else c[0]
            rows.append({"symbol": sym, "label": label, "kind": kind, "price": round(c[-1], 4),
                         "chg_1d": c[-1] - c[-2], "pct_1d": (c[-1] / c[-2] - 1) * 100,
                         "chg_5d": c[-1] - d5, "pct_5d": (c[-1] / d5 - 1) * 100, "spark": [round(x, 4) for x in c[-22:]]})
        _MACRO_BOARD.update(at=now if any(r["price"] for r in rows) else now - 240,
                            data={"ok": any(r["price"] for r in rows), "rows": rows})
    resp = jsonify(_MACRO_BOARD["data"])
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/api/command/movers")
def api_command_movers():
    """Biggest movers today across all of this user's watchlists."""
    uid = current_user_id()
    try:
        tickers = list(get_user_tracked_tickers(uid) or [])[:80]
    except Exception:
        tickers = []
    try:
        from market_engine import live_quotes as _lq
        q = _lq(tickers) or {}
    except Exception:
        q = {}
    rows = []
    for t in tickers:
        chg = (q.get(t) or {}).get("change_pct")
        try:
            chg = float(chg)
        except (TypeError, ValueError):
            continue
        rows.append({"ticker": t, "change_pct": round(chg, 2), "price": (q.get(t) or {}).get("price")})
    rows.sort(key=lambda r: -r["change_pct"])
    up = [r for r in rows if r["change_pct"] > 0][:4]
    down = [r for r in reversed(rows) if r["change_pct"] < 0][:4]
    resp = jsonify({"ok": bool(rows), "up": up, "down": down, "count": len(rows), "tracked": len(tickers)})
    resp.headers["Cache-Control"] = "no-store"
    return resp


_SEMIS = {"NVDA", "AMD", "AVGO", "TSM", "MU", "INTC", "QCOM", "TXN", "ASML", "AMAT", "LRCX", "KLAC", "MRVL",
          "ARM", "ON", "ADI", "NXPI", "MCHP", "SKHY", "SMCI", "CRDO", "ALAB", "MPWR", "TER", "ENTG", "SNPS", "CDNS"}


@app.route("/api/command/holding-sectors")
def api_command_holding_sectors():
    """Benchmark a holding against its sector or semiconductor industry."""
    from globe_sectors import classifications_for
    tickers = [ticker.strip() for ticker in (request.args.get("tickers") or "").upper().split(",")[:40]]
    classifications = classifications_for(ticker for ticker in tickers if 0 < len(ticker) <= 10)
    out = {}
    for ticker, row in classifications.items():
        etf = row["code"] if row["code"].startswith("XL") else None
        if etf == "XLK" and (ticker in _SEMIS or row["industry"] == "Semiconductors"):
            etf = "SMH"
        out[ticker] = {"etf": etf, "name": row["sector"] or None}
    return jsonify({"ok": True, "sectors": out})


@app.route("/api/briefing/voice")
def api_briefing_voice():
    """A ~60-second script for the phone to read aloud (Web Speech, no audio files)."""
    import command_center as _cc
    pulse, reading = _mood_inputs()
    uid = current_user_id()
    try:
        tickers = list(get_user_tracked_tickers(uid) or [])[:25]
    except Exception:
        tickers = []
    movers = []
    try:
        from market_engine import live_quotes as _lq
        q = _lq(tickers) or {}
    except Exception:
        q = {}
    for t in tickers:
        chg = (q.get(t) or {}).get("change_pct")
        if chg is None:
            try:
                chg = (get_stock_data(t) or {}).get("gap_pct")
            except Exception:
                chg = None
        movers.append({"ticker": t, "change_pct": chg})
    movers.sort(key=lambda m: -abs(m["change_pct"] or 0))
    summary = {}
    try:
        summary = _intel.get_intel_summary() or {}
    except Exception:
        pass
    wl = set(tickers)
    earn = []
    for bucket, when in (("today", "today"), ("tomorrow", "tomorrow")):
        for row in (summary.get("earnings") or {}).get(bucket) or []:
            if row.get("ticker") in wl:
                earn.append({"ticker": row["ticker"], "when": when})
    events = [e for e in (summary.get("economic_events") or []) if e.get("is_today") and e.get("impact") == "HIGH"]
    user = current_user() or {}
    script = _cc.briefing_script(now=_et_now(), pulse=pulse, mood_reading=reading, movers=movers,
                                 earnings=earn, events=events, name="")
    resp = jsonify({"ok": True, "script": script, "mood": reading,
                    "words": len(script.split()), "user": user.get("username") or ""})
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/live-board")
def live_board():
    """A glanceable live mini-board, installable as its own home-screen icon."""
    return render_template("live_board.html")


@app.route("/api/live-board")
def api_live_board():
    uid = current_user_id()
    try:
        tickers = list(get_user_tracked_tickers(uid) or [])
    except Exception:
        tickers = []
    syms = ["SPY", "QQQ"] + [t for t in tickers if t not in ("SPY", "QQQ")][:6]
    try:
        from market_engine import live_quotes as _lq
        q = _lq(syms) or {}
    except Exception:
        q = {}
    rows = []
    for s in syms:
        live = q.get(s) or {}
        price, chg = live.get("price"), live.get("change_pct")
        if price is None:
            try:
                snap = get_stock_data(s) or {}
                price, chg = snap.get("current_price"), snap.get("gap_pct")
            except Exception:
                pass
        rows.append({"ticker": s, "price": price, "change_pct": chg, "live": bool(live)})
    _p, reading = _mood_inputs()
    resp = jsonify({"ok": True, "rows": rows, "mood": reading, "as_of": _et_now().isoformat()})
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _globe_quotes(tickers):
    """Keep fund membership and watchlists usable during quote outages."""
    from market_engine import live_quotes
    try:
        return live_quotes(tickers) or {}
    except Exception as exc:
        logger.warning("Globe prices unavailable: %s", type(exc).__name__)
        return {}


@app.get("/api/globe/etfs")
def api_globe_etfs():
    import globe_intelligence as gi
    query = re.sub(r"[^A-Za-z0-9 .&'-]", "", request.args.get("q") or "").strip()[:40]
    extra = []
    if len(query) >= 2:
        extra = [{"symbol": row["symbol"], "name": row["name"], "group": "ETF / ETP search", "sector": "INDEX"}
                 for row in _symbol_search_results(query)
                 if row["type"] == "ETF" and row["symbol"] not in gi.SYMBOLS][:10]
    quotes = _globe_quotes([*gi.SYMBOLS, *(row["symbol"] for row in extra)])
    return jsonify(rows=gi.quote_rows(quotes), matches=gi.quote_rows(quotes, extra),
                   search_configured=bool(os.getenv("FINNHUB_API_KEY", "").strip()))


@app.get("/api/globe/members")
def api_globe_members():
    """One dated fund or one owned watchlist. Only request quotes for visible pins."""
    import globe_intelligence as gi
    import globe_sectors
    from wealth_etf_lookthrough import load_snapshots
    from wealth_etf_refresh import refresh

    uid = current_user_id()
    if not uid:
        return jsonify(error="Sign in to browse holdings."), 401
    fund = request.args.get("fund", "").strip().upper()
    list_id = request.args.get("list", type=int)
    page = request.args.get("page", 0, type=int)
    if page is None or page < 0 or (fund and "list" in request.args):
        return jsonify(error="Choose one fund or watchlist."), 400
    info = {}
    if "list" in request.args:
        owned = _owned_watchlist(list_id) if list_id else None
        if not owned:
            return jsonify(error="Watchlist unavailable."), 404
        info["name"] = owned["name"]
        members = [{"ticker": sym} for sym in get_watchlist_stocks(list_id)]
    elif fund:
        if not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,9}", fund):
            return jsonify(error="Invalid ETF symbol."), 400
        snap = load_snapshots([fund]).get(fund)
        failed = False
        if not snap:
            fetched, errs, _ = refresh([fund], include_public=True)
            snap = fetched.get(fund)
            failed = fund in errs
            if failed:
                logger.warning("Globe holdings feed for %s failed: %s", fund, errs.get(fund))
        if not snap:
            from wealth_etf_ingestion import configured_feeds
            reason = gi.no_holdings_reason(fund, fund in configured_feeds(include_public=True), failed)
            return jsonify(error=f"{reason} Choose another fund or a watchlist."), 404
        info = {k: snap[k] for k in ("source", "as_of", "coverage_pct")}
        info["name"] = fund
        members = sorted(snap["constituents"], key=lambda m: -m["weight_pct"])
    else:
        lists = [{"id": w["id"], "name": w["name"]} for w in get_all_watchlists(uid)]
        return jsonify(lists=lists), 200, {"Cache-Control": "private, no-store"}

    size = 40
    chunk = members[page * size:(page + 1) * size]
    tickers = [m["ticker"] for m in chunk]
    sectors = globe_sectors.sector_map(tickers) if tickers and fund not in gi.SECTORS else {}
    catalog = [{"symbol": m["ticker"], "weight_pct": m.get("weight_pct"),
                "sector": fund if fund in gi.SECTORS else
                globe_sectors.etf_for(m.get("sector")) or sectors.get(m["ticker"])} for m in chunk]
    return jsonify(**info, page=page, page_size=size, total=len(members),
                   rows=gi.quote_rows(_globe_quotes(tickers), catalog)), 200, {"Cache-Control": "private, no-store"}


@app.get("/api/globe/replay")
def api_globe_replay():
    import globe_intelligence as gi
    series, loading = gi.history(refresh=_BACKGROUND_ENABLED)
    try:
        payload = gi.replay(series, start=request.args.get("start"), window=request.args.get("window", "1m"))
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    markers = []
    if payload["frames"] and not loading:
        try:
            import earnings_scanner
            watched = get_user_tracked_tickers(current_user_id()) if current_user_id() else []
            if watched:
                for result in earnings_scanner.recent_results(watched, days=45):
                    day = result.get("event_date") or result.get("filed")
                    if result["verified"] and day and payload["earliest"] <= day <= payload["end"]:
                        markers.append({"date": day, "ticker": result["ticker"], "label": result.get("fiscal_label")})
        except Exception as exc:
            logger.debug("Replay earnings markers unavailable: %s", type(exc).__name__)
    return jsonify(**payload, loading=loading, markers=markers[:16]), 200, {"Cache-Control": "no-store"}


@app.get("/api/watchlists/analyst-actions")
def api_watchlist_analyst_actions():
    import analyst_actions
    import notify_inbox
    uid = current_user_id()
    if not uid:
        return jsonify(error="Sign in to see watchlist alerts."), 401
    rows = notify_inbox.items(uid, kind="analyst", limit=20)["items"]
    return jsonify(items=rows, configured=analyst_actions.configured(),
                   status=get_setting("analyst_actions_status")), 200, {"Cache-Control": "no-store"}


@app.route("/api/globe/markets")
def api_globe_markets():
    """World exchanges for the Command Center globe, polled every minute.

    Session states come from the published calendars in globe_markets.py;
    index quotes from its background cache, so this never waits on Yahoo.
    """
    try:
        import globe_markets as _gm
        resp = jsonify(_gm.payload())
    except Exception as exc:
        logger.warning("globe markets payload failed: %s", exc)
        resp = jsonify({"exchanges": [], "indices": {}, "relay": [], "error": "unavailable"})
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/api/today/pulse")
def api_today_pulse():
    """The Today pulse strip as JSON, polled by the page to stay live.

    Read-only and cheap: get_market_context answers from its cache and starts
    one background refresh when the snapshot is past its TTL, so a poll never
    waits on an upstream API and the next poll picks up the new numbers. The
    refresh POST is still the way to force a full re-read.
    """
    try:
        pulse = _build_today_pulse(_get_mkt_ctx() or {})
    except Exception as exc:
        logger.debug("api_today_pulse: %s", exc)
        return jsonify({"ok": False, "pulse": {"known": False}}), 200
    known = bool(pulse.get("known"))
    # Never hand the client a regime for a snapshot that is not a reading.
    if not known:
        pulse["regime"] = None
        pulse["trend_label"] = None
    resp = jsonify({
        "ok": known,
        "pulse": {k: pulse.get(k) for k in (
            "known", "regime", "trend", "trend_label", "vix", "vix_as_of", "spy", "qqq",
            "spy_label", "qqq_label", "spy_ext", "qqq_ext", "spy_at", "qqq_at",
            "es", "nq", "liquidity", "fast_live",
            "session", "age_minutes", "snapshot_stale",
        )},
        "server_time": _et_now().isoformat(),
    })
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/research-digest/reviewed", methods=["POST"])
def research_digest_reviewed():
    """Advance the user's global material-research checkpoint."""
    set_user_setting(current_user_id(), "research_digest_reviewed_at", _et_now().isoformat())
    flash("Research briefing reviewed. Only newer material changes will appear here.", "success")
    return redirect(url_for("liquidity_page", _anchor="what-changed"))


@app.route("/macro")
def macro_page():
    """Fed liquidity, the risk meter, sector money flow and the scanner.

    All of this used to sit under the command centre, which is why the landing
    page ran to several screens. It is worth having and it is not worth
    scrolling past every morning, so it has its own page and the command
    centre carries the headline.
    """
    try:
        summary = _intel.get_intel_summary() or {}
        upcoming = [row for row in _build_catalyst_calendar(summary)
                    if row["kind"] == "ECONOMIC" and row["impact"] == "HIGH"
                    and _calendar_event_is_upcoming(row)][:4]
    except Exception:
        upcoming = []
    return render_template("macro.html", upcoming_releases=upcoming)


@app.route("/api/liquidity/status")
def api_liquidity_status():
    """Fed liquidity monitor: FRED data, yield curve, liquidity score."""
    try:
        import liquidity_engine as _liq
        ctx = _liq.get_liquidity_status()
        return jsonify({"ok": True, **ctx})
    except Exception as exc:
        logger.error("api_liquidity_status: %s", exc, exc_info=True)
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.route("/api/liquidity/money-flow")
def api_money_flow():
    """Sector ETF money flow rankings."""
    try:
        import liquidity_engine as _liq
        mflow = _liq.get_money_flow()
        ctx   = _liq.get_liquidity_status()
        return jsonify({
            "ok":        True,
            "money_flow":mflow,
            "liq_status":ctx.get("status"),
            "liq_score": ctx.get("score"),
        })
    except Exception as exc:
        logger.error("api_money_flow: %s", exc, exc_info=True)
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.route("/api/opportunity/scan")
def api_opportunity_scan():
    """
    Run the full hidden opportunity scan.
    Query params:
      mode=both|trade|invest   (default: both)
      tickers=NVDA,CRWD,...    (extra tickers to include)
    """
    try:
        import opportunity_engine as _opp
        import liquidity_engine   as _liq
        mode          = request.args.get("mode", "both")
        extra_raw     = request.args.get("tickers", "")
        extra_tickers = [t.strip().upper() for t in extra_raw.split(",") if t.strip()]
        mkt_ctx = _mkt.get_market_context() if _MKT_AVAILABLE else {}
        liq_ctx = _liq.get_liquidity_status()
        results = _opp.run_opportunity_scan(extra_tickers, mkt_ctx, liq_ctx, mode)
        return jsonify({"ok": True, **results})
    except Exception as exc:
        logger.error("api_opportunity_scan: %s", exc, exc_info=True)
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.route("/api/opportunity/ticker/<ticker>")
def api_opportunity_ticker(ticker: str):
    """Full opportunity analysis + research report for a single ticker."""
    try:
        import opportunity_engine as _opp
        import liquidity_engine   as _liq
        ticker  = ticker.upper().strip()
        mkt_ctx = _mkt.get_market_context() if _MKT_AVAILABLE else {}
        liq_ctx = _liq.get_liquidity_status()
        _opp.get_fundamentals_sync(ticker)   # ensure data is ready before building report
        result  = _opp.scan_ticker(ticker, mkt_ctx, liq_ctx)
        return jsonify({"ok": True, **result})
    except Exception as exc:
        logger.error("api_opportunity_ticker %s: %s", ticker, exc, exc_info=True)
        return jsonify({"ok": False, "ticker": ticker, "error": str(exc)}), 500


@app.route("/api/opportunity/alerts")
def api_opportunity_alerts():
    """Combined opportunity + liquidity alerts."""
    try:
        import opportunity_engine as _opp
        import liquidity_engine   as _liq
        mkt_ctx = _mkt.get_market_context() if _MKT_AVAILABLE else {}
        liq_ctx = _liq.get_liquidity_status()
        # Quick scan of top tickers only for speed
        fast_universe = ["NVDA","CRWD","AMD","META","PLTR","MRVL","DDOG","NET","AMZN","COIN"]
        results = []
        for t in fast_universe:
            try:
                results.append(_opp.scan_ticker(t, mkt_ctx, liq_ctx))
            except Exception:
                pass
        alerts = _opp.generate_opportunity_alerts(results, mkt_ctx, liq_ctx)
        return jsonify({"ok": True, "alerts": alerts, "count": len(alerts)})
    except Exception as exc:
        logger.error("api_opportunity_alerts: %s", exc, exc_info=True)
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.route("/api/opportunity/refresh", methods=["POST"])
def api_opportunity_refresh():
    """Refresh both the live market pulse and slower liquidity inputs."""
    errors = []
    market = {}
    try:
        import liquidity_engine as _liq
        _liq.refresh_liquidity_bg()
    except Exception as exc:
        logger.error("api_opportunity_refresh liquidity: %s", exc, exc_info=True)
        errors.append("Liquidity refresh could not start.")

    try:
        if _MKT_AVAILABLE:
            market = _mkt.refresh_market_context()
        else:
            errors.append("Market feed is unavailable.")
    except Exception as exc:
        logger.error("api_opportunity_refresh market: %s", exc, exc_info=True)
        errors.append("Market pulse could not refresh.")

    # The story is written from this same fresh snapshot, so a refresh can
    # never leave the strip and the read describing different markets.
    story = None
    try:
        if _MKT_AVAILABLE and market:
            liq_score = _liq.get_liquidity_status().get("score")
            story = _mkt.generate_market_story(market, liq_score)
    except Exception as exc:
        logger.debug("api_opportunity_refresh story: %s", exc)

    # `bool(market)` was the success test, and an empty context is a populated
    # dict — so a refresh that read nothing still reported "Market pulse
    # refreshed" and handed the strip a regime of NEUTRAL to display.
    known = False
    try:
        known = _mkt.context_is_real(market) if _MKT_AVAILABLE else False
    except Exception:
        known = False

    return jsonify({
        "ok": known,
        "errors": errors,
        "msg": ("Market pulse refreshed." if known else
                "Refresh is still pending — no market snapshot yet."),
        "story": story,
        "market": {
            # The client must not paint a regime over a dash unless this is
            # True; see _renderLivePulse.
            "known": known,
            "regime": market.get("regime") if known else None,
            "vix": market.get("vix_level"),
            "vix_as_of": market.get("vix_as_of_label") or "",
            "vix_source": market.get("vix_source") or "",
            "spy": market.get("spy_1d_pct"),
            "qqq": market.get("qqq_1d_pct"),
            "day_label": _mkt._day_label() if _MKT_AVAILABLE else "",
            "fetched_at": market.get("fetched_at"),
        },
    }), 200


# ---------------------------------------------------------------------------
# Authentication routes
# ---------------------------------------------------------------------------

@app.route("/login", methods=["GET", "POST"])
def login_page():
    """Multi-user login page."""
    if session.get("user_id"):
        return redirect(url_for("liquidity_page"))
    error = None
    next_url = _safe_login_next(request.form.get("next") or request.args.get("next") or url_for("liquidity_page"))
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        if not username or not password:
            return render_template("login.html", next=next_url, error="Enter your username and password.",
                                   registration_enabled=_registration_enabled()), 400

        # Throttle before checking the password. Nothing counted attempts, so
        # a known username could be guessed against as fast as the network
        # allowed. The scope pairs address with username: keying on the
        # username alone would let anyone lock a real user out on purpose, and
        # keying on the address alone would lock out a whole office behind one
        # NAT.
        import login_throttle as _throttle
        from database import close_request_db, get_db as _tdb, transient_signin_error
        _scope = _throttle.scope_key(_login_client_address(), username)
        # Replay only the read phase on a fresh connection. Always recheck
        # the throttle first. Never replay failure writes, MFA or sign-in.
        started = _time.monotonic()
        for attempt in range(2):
            stage = "connection"
            try:
                _conn = _tdb()
                stage = "rate-limit lookup"
                _wait = _throttle.lockout_seconds(
                    _throttle.recent_failures(_conn, _scope, strict=_is_production))
                if _wait > 0:
                    break
                stage = "credential check"
                user = check_user_password(username, password)
                break
            except Exception as exc:
                close_request_db(exc)
                elapsed = _time.monotonic() - started
                retry = attempt == 0 and elapsed < 5 and transient_signin_error(exc)
                logger.warning("Sign-in temporarily unavailable during %s "
                               "(error=%s sqlstate=%s elapsed=%.2fs retry=%s)",
                               stage, type(exc).__name__, getattr(exc, "pgcode", None), elapsed, retry)
                if not retry:
                    return render_template("login.html", next=next_url, registration_enabled=_registration_enabled(),
                                           error="Sign-in is temporarily unavailable. Please try again shortly."), 503
                _time.sleep(0.15)
        if _wait > 0:
            if _conn is not None:
                _conn.close()
            return render_template(
                "login.html", next=next_url,
                error=_throttle.describe(_wait),
                registration_enabled=_registration_enabled()), 429

        try:
            if _conn is not None:
                if user:
                    _throttle.clear(_conn, _scope)
                else:
                    _throttle.record_failure(_conn, _scope)
                _conn.close()
        except Exception:
            pass

        if user:
            remember = request.form.get("remember_me") == "1"
            import security_center as _sec
            try:
                _needs_code = _sec.mfa_enabled(user["id"])
            except Exception:
                # Can't read whether two-factor is on: fail closed, never skip the code.
                logger.exception("two-factor state unreadable for user %s", user["id"])
                return render_template("login.html", next=next_url, registration_enabled=_registration_enabled(),
                                       error="Sign-in is unavailable for a moment. Try again shortly."), 503
            if _needs_code:
                # Password was right; the session stays signed out until the
                # authenticator code (or a backup code) checks out too.
                session.clear()
                session["mfa_pending"] = {"uid": user["id"], "remember": remember,
                                          "next": next_url, "at": _time.time()}
                return redirect(url_for("login_verify"))
            return _complete_signin(user, remember, next_url)
        try:
            _known = get_user_by_username(username)
            if _known:
                import security_center as _sec
                _sec.audit(_known["id"], "signin_failed", ip=_login_client_address(),
                           user_agent=request.headers.get("User-Agent", ""))
        except Exception:
            pass
        error = "Invalid username or password."
    if error is None and request.args.get("expired"):
        error = "You were signed out, so that action did not go through. Sign in and try it again."
    return render_template("login.html",
                           next=next_url,
                           error=error,
                           registration_enabled=_registration_enabled())


def _complete_signin(user, remember, next_url, how=""):
    """Start the signed-in session (after the password, and the code when two-factor is on)."""
    import security_center as _sec
    session.clear()
    session.permanent = remember
    session["user_id"]   = user["id"]
    session["username"]  = user["username"]
    session["is_admin"]  = user["is_admin"]
    session["credential_stamp"] = _credential_stamp(user)
    _sec.audit(user["id"], "mfa_backup_used" if how == "backup" else "signin",
               detail="with two-factor" if how else "", ip=_login_client_address(),
               user_agent=request.headers.get("User-Agent", ""))
    _refresh_on_signin(user["id"])
    return redirect(next_url)


MFA_PENDING_SECONDS = 300


@app.route("/login/verify", methods=["GET", "POST"])
def login_verify():
    """Second step of sign-in when two-factor is on: the authenticator code."""
    import security_center as _sec
    import login_throttle as _throttle
    from database import get_db as _tdb
    pending = session.get("mfa_pending") or {}
    if not pending or _time.time() - float(pending.get("at") or 0) > MFA_PENDING_SECONDS:
        session.pop("mfa_pending", None)
        return redirect(url_for("login_page", expired=1) if pending else url_for("login_page"))
    uid = int(pending["uid"])
    error = None
    if request.method == "POST":
        scope = "mfa|" + str(uid)
        conn = None
        try:
            conn = _tdb()
            wait = _throttle.lockout_seconds(_throttle.recent_failures(conn, scope, strict=_is_production))
        except Exception:
            logger.exception("Sign-in temporarily unavailable during two-factor rate-limit lookup")
            return render_template("login_verify.html",
                                   error="Verification is temporarily unavailable. Please try again shortly."), 503
        if wait > 0:
            if conn is not None:
                conn.close()
            return render_template("login_verify.html", error=_throttle.describe(wait)), 429
        how = _sec.verify(uid, request.form.get("code", ""))
        try:
            if conn is not None:
                (_throttle.clear if how else _throttle.record_failure)(conn, scope)
                conn.close()
        except Exception:
            pass
        user = get_user_by_id(uid) if how else None
        if user:
            return _complete_signin(user, bool(pending.get("remember")), pending.get("next") or url_for("liquidity_page"), how)
        _sec.audit(uid, "mfa_challenge_failed", ip=_login_client_address(),
                   user_agent=request.headers.get("User-Agent", ""))
        error = "That code didn't match. Use the current 6-digit code from your app, or a backup code."
    return render_template("login_verify.html", error=error)


@app.route("/account/security", methods=["GET", "POST"])
def account_security():
    """Two-factor sign-in, backup codes, recent security activity and the data export."""
    import security_center as _sec
    uid = current_user_id()
    user = get_user_by_id(uid) if uid else None
    if not user:
        return redirect(url_for("login_page"))
    ip, ua = _login_client_address(), request.headers.get("User-Agent", "")
    message = error = None
    setup_secret = setup_uri = None
    new_codes = None
    if request.method == "POST":
        action = request.form.get("action")
        if action == "start":
            try:
                setup_secret = _sec.begin_setup(uid)
                setup_uri = _sec.provisioning_uri(setup_secret, user["username"])
            except ValueError as exc:
                error = str(exc)
        elif action == "confirm":
            new_codes = _sec.confirm_setup(uid, request.form.get("code", ""))
            if new_codes:
                _sec.audit(uid, "mfa_enabled", ip=ip, user_agent=ua)
                message = "Two-factor sign-in is on. Save your backup codes now — they won't be shown again."
            else:
                error = "That code didn't match. Check the time on your phone and try the newest code."
                setup_secret = _sec.pending_secret(uid)
                setup_uri = _sec.provisioning_uri(setup_secret, user["username"]) if setup_secret else None
        elif action in ("disable", "regenerate"):
            if not check_user_password(user["username"], request.form.get("password") or ""):
                error = "That password isn't right."
            elif _sec.verify(uid, request.form.get("code", "")) is None:
                error = "That code didn't match."
            elif action == "disable":
                _sec.disable(uid)
                _sec.audit(uid, "mfa_disabled", ip=ip, user_agent=ua)
                message = "Two-factor sign-in is off."
            else:
                new_codes = _sec.regenerate_backup(uid)
                _sec.audit(uid, "mfa_backup_regenerated", ip=ip, user_agent=ua)
                message = "New backup codes created. The old ones no longer work."
    return render_template("account_security.html", user=user, enabled=_sec.mfa_enabled(uid),
                           backup_left=_sec.backup_left(uid), activity=_sec.audit_log(uid, 60),
                           setup_secret=setup_secret, setup_uri=setup_uri, new_codes=new_codes,
                           message=message, error=error)


@app.route("/account/export")
def account_export():
    """Download everything stored for your account, as JSON (secrets left out)."""
    import security_center as _sec
    uid = current_user_id()
    if not uid or not get_user_by_id(uid):
        return redirect(url_for("login_page"))
    data = _sec.export_data(uid)
    _sec.audit(uid, "data_export", ip=_login_client_address(), user_agent=request.headers.get("User-Agent", ""))
    body = _json.dumps(data, indent=2, default=str)
    resp = app.response_class(body, mimetype="application/json")
    resp.headers["Content-Disposition"] = f'attachment; filename="tradestaar-export-{_et_now().strftime("%Y-%m-%d")}.json"'
    resp.headers["Cache-Control"] = "private, no-store"
    return resp


@app.route("/logout", methods=["POST"])
def logout():
    """Clear session and redirect to login."""
    if session.get("user_id"):
        try:
            import security_center as _sec
            _sec.audit(session.get("user_id"), "signout", ip=_login_client_address())
        except Exception:
            pass
    session.clear()
    return redirect(url_for("login_page"))


# ---------------------------------------------------------------------------
# Store requirements: public legal/support pages, self-service account
# deletion (Apple 5.1.1(v), Google Play), Android app-link verification.
# ---------------------------------------------------------------------------

def _support_email() -> str:
    return (os.environ.get("SUPPORT_EMAIL") or "").strip() or "tradestaarelite@gmail.com"


@app.route("/privacy")
def privacy_page():
    return render_template("legal.html", page="privacy", support_email=_support_email(),
                           updated="November 12, 2026")


@app.route("/terms")
def terms_page():
    return render_template("legal.html", page="terms", support_email=_support_email(),
                           updated="November 12, 2026")


@app.route("/support")
def support_page():
    return render_template("legal.html", page="support", support_email=_support_email(),
                           updated="November 12, 2026")


@app.route("/.well-known/assetlinks.json")
def android_assetlinks():
    """Digital Asset Links for the Google Play (TWA) build.

    Set ANDROID_PACKAGE (e.g. com.rockkstaar.tradestaar) and
    ANDROID_SHA256_FINGERPRINTS (comma-separated, from Play Console → App
    integrity → App signing key certificate). Empty list until they're set.
    """
    pkg = (os.environ.get("ANDROID_PACKAGE") or "").strip()
    prints = [p.strip().upper() for p in (os.environ.get("ANDROID_SHA256_FINGERPRINTS") or "").split(",") if p.strip()]
    body = [] if not (pkg and prints) else [{
        "relation": ["delegate_permission/common.handle_all_urls"],
        "target": {"namespace": "android_app", "package_name": pkg, "sha256_cert_fingerprints": prints},
    }]
    resp = jsonify(body)
    resp.headers["Cache-Control"] = "public, max-age=3600"
    return resp


@app.route("/account/delete", methods=["GET", "POST"])
def account_delete():
    """Delete your own account and everything stored for it.

    Asks for the password and the word DELETE. The primary admin (id 1) can't
    delete itself here — that account owns the app's settings.
    """
    uid = current_user_id()
    user = get_user_by_id(uid) if uid else None
    if not user:
        return redirect(url_for("login_page"))
    error = None
    if request.method == "POST":
        if uid == 1:
            error = "This is the owner account that runs the app, so it can't be deleted here."
        elif (request.form.get("confirm") or "").strip().upper() != "DELETE":
            error = "Type DELETE to confirm."
        elif not check_user_password(user["username"], request.form.get("password") or ""):
            error = "That password isn't right."
        else:
            try:
                delete_user(uid)
            except Exception as exc:
                logger.exception("account delete failed for user %s", uid)
                error = "Couldn't delete the account right now — try again, or email " + _support_email()
            else:
                session.clear()
                flash("Your account and its data were deleted.", "info")
                return redirect(url_for("login_page"))
    return render_template("account_delete.html", error=error, username=user["username"],
                           is_owner=(uid == 1), support_email=_support_email())


@app.route("/register", methods=["GET", "POST"])
def register_page():
    """Self-registration page. Creates a regular (non-admin) user account."""
    if not _registration_enabled():
        return render_template("login.html", next="", error="Registration is disabled.",
                               registration_enabled=False), 403
    if session.get("user_id"):
        return redirect(url_for("liquidity_page"))
    error = None
    entered_username = ""
    if request.method == "POST":
        entered_username = request.form.get("username", "").strip()
        password         = request.form.get("password", "")
        confirm          = request.form.get("confirm_password", "")

        if not entered_username:
            error = "Username is required."
        elif len(entered_username) < 3:
            error = "Username must be at least 3 characters."
        elif len(entered_username) > 50:
            error = "Username must be 50 characters or fewer."
        elif not entered_username.replace("_", "").replace("-", "").isalnum():
            error = "Username may only contain letters, numbers, hyphens, and underscores."
        elif len(password) < 12:
            error = "Password must be at least 12 characters."
        elif password != confirm:
            error = "Passwords do not match."
        elif get_user_by_username(entered_username):
            error = "That username is already taken."
        else:
            try:
                uid = create_user(entered_username, password, is_admin=False)
                user = get_user_by_id(uid)
                session.clear()
                session.permanent = False
                session["user_id"]  = uid
                session["username"] = entered_username.lower()
                session["is_admin"] = 0
                session["credential_stamp"] = _credential_stamp(user)
                return redirect(url_for("liquidity_page"))
            except Exception:
                error = "Could not create account — please try again."

    return render_template("register.html", error=error, username=entered_username)


# ---------------------------------------------------------------------------
# Admin — user management
# ---------------------------------------------------------------------------

@app.route("/admin/users")
@require_admin
def admin_users():
    """Admin page: list all users."""
    users = get_all_users()
    return render_template("admin_users.html", users=users,
                           current_uid=current_user_id())


@app.route("/admin/users/create", methods=["POST"])
@require_admin
def admin_user_create():
    """Admin: create a new user."""
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    is_admin = bool(request.form.get("is_admin"))
    if not username or len(password) < 12:
        flash("Username and a password of at least 12 characters are required.", "error")
        return redirect(url_for("admin_users"))
    try:
        create_user(username, password, is_admin=is_admin)
        flash(f"User '{username}' created.", "success")
    except Exception as exc:
        flash(f"Could not create user: {exc}", "error")
    return redirect(url_for("admin_users"))


@app.route("/admin/users/<int:uid>/delete", methods=["POST"])
@require_admin
def admin_user_delete(uid):
    """Admin: delete a user (cannot delete admin, id=1)."""
    try:
        delete_user(uid)
        flash("User deleted.", "info")
    except ValueError as exc:
        flash(str(exc), "error")
    except Exception as exc:
        flash(f"Error deleting user: {exc}", "error")
    return redirect(url_for("admin_users"))


@app.route("/admin/users/<int:uid>/password", methods=["POST"])
@require_admin
def admin_user_password(uid):
    """Admin: change a user's password."""
    new_password = request.form.get("password", "")
    if len(new_password) < 12:
        flash("Password must be at least 12 characters.", "error")
        return redirect(url_for("admin_users"))
    update_user_password(uid, new_password)
    try:
        import security_center as _sec
        _sec.audit(uid, "password_changed", detail="reset by an admin", ip=_login_client_address())
    except Exception:
        pass
    flash("Password updated.", "success")
    return redirect(url_for("admin_users"))


# ---------------------------------------------------------------------------
# Research Desk
# ---------------------------------------------------------------------------

def _research_url(value: str) -> str:
    """Keep only links that are safe to render in the company workspace."""
    value = str(value or "").strip()
    return value if value.startswith(("https://", "http://", "/")) else ""


def _research_sort_time(value) -> float:
    try:
        parsed = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
        return parsed.timestamp()
    except (TypeError, ValueError):
        return 0.0


def _company_research_context(user_id: int, ticker: str, data: dict | None, stock: dict,
                              snapshot: dict | None = None) -> dict:
    """Join the company's evidence into one read model without copying it."""
    import research_feed_phase2 as _research_feed
    import research_memory as _research_memory
    snapshot = snapshot or {}

    try:
        published = _research_feed.list_published(ticker=ticker, user_id=user_id, limit=12)
    except Exception as exc:
        logger.debug("company research feed unavailable for %s: %s", ticker, exc)
        published = []
    try:
        memory_cards = _research_memory.list_cards(user_id, ticker=ticker, limit=50)
    except Exception as exc:
        logger.debug("company research memory unavailable for %s: %s", ticker, exc)
        memory_cards = []

    try:
        intel = _intel.get_intel_summary() or {}
    except Exception as exc:
        logger.debug("company research intel unavailable for %s: %s", ticker, exc)
        intel = {}

    headlines = []
    news_rows = [dict(item, ticker=ticker) for item in snapshot.get("news", [])]
    news_rows += (intel.get("market_news") or intel.get("news") or [])
    for item in news_rows:
        if str(item.get("ticker") or "").upper() != ticker:
            continue
        headlines.append({
            "kind": "Related news", "headline": item.get("headline"),
            "summary": item.get("summary") or item.get("reason") or "",
            "source": item.get("source") or "Connected news source",
            "url": _research_url(item.get("url")),
            "published_at": item.get("published_at") or item.get("published") or item.get("time") or "",
            "sentiment": item.get("impact") or "",
        })
        if len(headlines) == 12:
            break

    reviewed_at = get_user_setting(user_id, f"company_research_reviewed:{ticker}", "") or ""
    changes = []
    for post in published:
        timestamp = post.get("source_published_at") or post.get("published_at") or post.get("updated_at") or ""
        changes.append({
            "kind": post.get("catalyst_type") or post.get("category") or "Research",
            "headline": post.get("headline"), "summary": post.get("tradestaar_take") or post.get("research_notes") or "",
            "source": post.get("source_name") or "Tradestaar Live Research",
            "url": _research_url(post.get("source_url")), "published_at": timestamp,
            "sentiment": post.get("sentiment") or "", "priority": post.get("priority") or "",
            "memory_url": f"/research-memory?post_id={post.get('id')}",
            "is_new": bool(reviewed_at and _research_sort_time(timestamp) > _research_sort_time(reviewed_at)),
            "sort_time": _research_sort_time(timestamp),
        })
    for item in headlines:
        timestamp = item.get("published_at") or ""
        changes.append(dict(item, is_new=bool(reviewed_at and _research_sort_time(timestamp) > _research_sort_time(reviewed_at)),
                            sort_time=_research_sort_time(timestamp), memory_url=""))
    filing_data = snapshot.get("filing_signals") or (data or {}).get("filing_signals") or {}
    for filing in filing_data.get("recent_filings", []):
        stamp = filing.get("filed") or ""
        changes.append({"kind": "SEC filing", "headline": f"{ticker} filed {filing['form']}",
                        "summary": f"Report period: {filing['period_end']}" if filing.get("period_end") else "Open the filing for the disclosure details.",
                        "source": "SEC EDGAR", "url": _research_url(filing.get("url")),
                        "published_at": stamp, "sort_time": _research_sort_time(stamp), "memory_url": "",
                        "is_new": bool(reviewed_at and _research_sort_time(stamp) > _research_sort_time(reviewed_at))})
    changes.sort(key=lambda item: item.get("sort_time") or 0, reverse=True)
    deduped, seen = [], set()
    for item in changes:
        key = item.get("url") or (item.get("headline"), item.get("published_at"))
        if key not in seen:
            seen.add(key)
            deduped.append(item)
    changes = deduped

    earnings = None
    candidates = list(snapshot.get("earnings") or [])
    earnings_data = intel.get("earnings") or {}
    for bucket in ("today", "tomorrow", "this_week", "coming_up"):
        for event in earnings_data.get(bucket, []) or []:
            if str(event.get("ticker") or "").upper() == ticker:
                candidates.append(event)
    if stock.get("earnings_date"):
        candidates.append({"date": stock.get("earnings_date"), "time_label": stock.get("earnings_time") or "TBD",
                           "source": stock.get("earnings_source") or "Cached company snapshot", "estimated": True})
    future = []
    for event in candidates:
        try:
            day = datetime.strptime(str(event.get("date") or "")[:10], "%Y-%m-%d").date()
            if _et_now().date() <= day <= _et_now().date() + timedelta(days=120):
                future.append(dict(event, date=day.isoformat()))
        except (TypeError, ValueError):
            continue
    if future:
        earnings = min(future, key=lambda row: row["date"])

    latest = ((data or {}).get("history") or [{}])[0]
    fundamentals_as_of = str(latest.get("period_end") or "")[:10]
    valuation = (data or {}).get("valuation") or snapshot.get("valuation") or {}
    # All price displays use the same quote, including its original timestamp.
    price = valuation.get("price")
    change_pct = valuation.get("change_pct")
    market_as_of = valuation.get("quote_as_of") or ""
    market_source = valuation.get("source") or ""
    if price is None:
        price = stock.get("current_price") or stock.get("price") or stock.get("close")
        change_pct = stock.get("change_pct") if stock.get("change_pct") is not None else stock.get("daily_change_pct")
        market_as_of = stock.get("live_updated_at") or ""
        market_source = "Saved market quote" if price else ""
    profile = snapshot.get("profile") or {}
    return {
        "published": published, "memory_cards": memory_cards, "headlines": headlines,
        "changes": changes[:12], "new_count": sum(1 for item in changes if item.get("is_new")),
        "reviewed_at": reviewed_at, "earnings": earnings,
        "fundamentals_as_of": fundamentals_as_of, "latest_financials": latest,
        "price": price, "change_pct": change_pct,
        "market_as_of": market_as_of, "market_source": market_source,
        "description": (profile.get("description") or "") if "profile" in snapshot else (stock.get("company_description") or ""),
        "latest_filing": filing_data.get("latest_financial_report"),
        "source_count": len(changes) + (1 if data and not data.get("error") else 0),
    }

@app.route("/research")
def research_page():
    """Render immediately; independently polled sections load public data."""
    ticker = (request.args.get("ticker") or "").strip().upper()[:12]
    if ticker and not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,11}", ticker):
        ticker = ""
    moved = _redirect_name_ticker("research_page", ticker)
    if moved:
        return moved
    return render_template("research_workbench.html", ticker=ticker)


@app.route("/research/detail")
def research_detail():
    """One company workspace across fundamentals, changes, filings, and memory."""
    ticker = (request.args.get("ticker") or "").strip().upper()[:12]
    if ticker and not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,11}", ticker):
        ticker = ""
    financial_period = "annual" if request.args.get("period") == "annual" else "quarterly"
    quarter = None
    data, error, stock = None, None, {}
    if ticker:
        try:
            from fundamentals_engine import get_fundamentals
            data = get_fundamentals(ticker, force_refresh=request.args.get("refresh") == "1")
            if data.get("error"):
                error = data["error"]
        except Exception as exc:
            logger.exception("research_page fundamentals failed for %s", ticker)
            error = str(exc)
        try:
            stock = get_stock_data(ticker) or {}
        except Exception as exc:
            logger.debug("research_page price lookup failed: %s", exc)
    research = None
    if ticker:
        from company_research_data import fetch_company_snapshot
        snapshot = fetch_company_snapshot(ticker, (data or {}).get("currency_symbol") or "$",
                                          force=request.args.get("refresh") == "1")
        if data:
            # Do not mutate the shared scorecard cache when refreshing market data.
            data = dict(data)
            if "filing_signals" in snapshot:
                data["filing_signals"] = snapshot["filing_signals"]
            current_valuation = snapshot.get("valuation") or {}
            if current_valuation.get("price") is not None or not (data.get("valuation") or {}).get("price"):
                data["valuation"] = current_valuation
            profile = snapshot.get("profile") or {}
            for field in ("sector", "industry"):
                data[field] = data.get(field) or profile.get(field)
        research = _company_research_context(current_user_id(), ticker, data, stock, snapshot)
    if ticker and financial_period == "quarterly":
        from research_financials import get_quarter
        quarter = get_quarter(ticker, force=request.args.get("refresh") == "1")
        try:
            import earnings_release
            rel = earnings_release.latest(ticker)
            if rel and quarter is not None and rel["filed"] > (quarter.get("filed") or ""):
                quarter["release"] = rel
        except Exception:
            pass
    try:
        suggestions = get_user_tracked_tickers(current_user_id())[:12]
    except Exception:
        suggestions = []
    return render_template("research.html", ticker=ticker, data=data, error=error, stock=stock,
                           research=research, suggestions=suggestions,
                           financial_period=financial_period, quarter=quarter)


_THESIS_BARS: dict = {}
_THESIS_BARS_TTL = 30 * 60


_THESIS_ATH: dict = {}


def _thesis_ath_bars(ticker: str) -> dict | None:
    """Monthly bars over the full history, for the true all-time high.
    Cached 6 h; None when unavailable (the 5-year daily high is used)."""
    hit = _THESIS_ATH.get(ticker)
    if hit and _time.time() - hit[0] < 6 * 3600:
        return hit[1]
    try:
        from market_data import fetch_chart_bars
        bars, _ = fetch_chart_bars(ticker, "1mo", "max")
    except Exception as exc:
        logger.debug("thesis ATH bars unavailable for %s: %s", ticker, exc)
        bars = None
    if len(_THESIS_ATH) > 200:
        _THESIS_ATH.clear()
    _THESIS_ATH[ticker] = (_time.time(), bars)
    return bars


def _thesis_daily_bars(ticker: str) -> dict | None:
    """Five years of daily bars for the valuation history and trend check.
    Cached 30 min; None when unavailable (those panels then stay hidden)."""
    hit = _THESIS_BARS.get(ticker)
    if hit and _time.time() - hit[0] < _THESIS_BARS_TTL:
        return hit[1]
    try:
        from market_data import fetch_chart_bars
        bars, _ = fetch_chart_bars(ticker, "1d", "5y")
    except Exception as exc:
        logger.debug("thesis bars unavailable for %s: %s", ticker, exc)
        bars = None
    if len(_THESIS_BARS) > 200:
        _THESIS_BARS.clear()
    _THESIS_BARS[ticker] = (_time.time(), bars)
    return bars


def _thesis_live_price(ticker: str, wait_s: float = 2.5) -> dict | None:
    """The same print the Terminal chart and header show: this calls the
    Terminal's own live endpoint (shared Schwab -> Alpaca feed, overnight
    print 8 PM-4 AM, Yahoo fallback), so every page agrees to the cent.
    Waits up to `wait_s` for the first fetch of a cold ticker."""
    deadline = _time.time() + wait_s
    while True:
        try:
            resp = api_terminal_live(ticker)
            q = (resp.get_json(silent=True) or {}).get("quote") if hasattr(resp, "get_json") else None
        except Exception as exc:
            logger.debug("thesis live price %s: %s", ticker, exc)
            q = None
        if q and isinstance(q.get("price"), (int, float)) and q["price"] > 0:
            return {"price": float(q["price"]), "epoch": q.get("epoch"), "prev_close": q.get("prev_close"),
                    "source": q.get("source") or "Live feed", "session": q.get("ext") or ""}
        if _time.time() >= deadline:
            return None
        _time.sleep(0.25)


def _with_live_price(data: dict, live: dict | None) -> dict:
    """Fundamentals with today's price (and the trailing multiples) moved to
    the live print. The cached price can be up to a day old."""
    from thesis import apply_sec_ttm
    val = dict(data.get("valuation") or {})
    old = val.get("price")
    if not live or not isinstance(old, (int, float)) or old <= 0:
        val["price_source"] = {"live": False, "source": "Finnhub", "note": "From the last data load"}
        return dict(data, valuation=apply_sec_ttm(val, data))
    k = live["price"] / old
    for key in ("pe", "pfcf", "ps"):
        if isinstance(val.get(key), (int, float)) and val[key] > 0:
            val[key] = val[key] * k
    pc = live.get("prev_close")
    if isinstance(pc, (int, float)) and pc > 0:
        val["change_pct"] = (live["price"] / pc - 1) * 100
    val["price"] = live["price"]
    when = ""
    if live.get("epoch"):
        try:
            from zoneinfo import ZoneInfo as _ZI
            when = datetime.fromtimestamp(int(live["epoch"]), _ZI("America/New_York")).strftime("%-I:%M %p ET")
        except Exception:
            when = ""
    val["price_source"] = {"live": True, "source": live.get("source") or "Live feed", "as_of": when,
                           "session": live.get("session") or ""}
    return dict(data, valuation=apply_sec_ttm(val, data))


# Value zones for the chart, watchlist badges and the daily scan. Built in the
# background (fundamentals can take seconds on a cold ticker) and cached.
_VALUE_ZONES: dict = {}
_VALUE_ZONES_TTL = 6 * 3600
_VALUE_ZONES_BUILDING: set = set()
_VALUE_ZONES_LOCK = threading.Lock()
# A watchlist of 40 names would otherwise start 40 fundamentals builds at once.
_VALUE_ZONES_SLOTS = threading.BoundedSemaphore(3)


def _store_value_zones(ticker: str, out: dict) -> None:
    """Keep a built zone in memory and in the database, so a deploy or a
    worker restart doesn't send every ticker back to a cold build."""
    now = _time.time()
    _VALUE_ZONES[ticker] = (now, out)
    try:
        from database import save_value_zones_cache
        save_value_zones_cache(ticker, out, now)
    except Exception as exc:
        logger.debug("value zones not saved for %s: %s", ticker, exc)


def build_value_zones(ticker: str) -> dict:
    from fundamentals_engine import get_fundamentals
    from thesis import zone_summary
    data = _with_live_price(get_fundamentals(ticker), _thesis_live_price(ticker))
    out = zone_summary(data, ticker, _thesis_daily_bars(ticker))
    _store_value_zones(ticker, out)
    return out


def _load_value_zones(tickers) -> None:
    """Fill memory from the database for tickers this worker hasn't seen."""
    now = _time.time()
    want = [t for t in tickers if not (_VALUE_ZONES.get(t) and now - _VALUE_ZONES[t][0] < _VALUE_ZONES_TTL)]
    if not want:
        return
    try:
        from database import get_value_zones_cache_many
        rows = get_value_zones_cache_many(want)
    except Exception as exc:
        logger.debug("value zones cache read failed: %s", exc)
        return
    for t, (built, z) in rows.items():
        if not isinstance(z, dict):
            continue
        mine = _VALUE_ZONES.get(t)
        if not mine or mine[0] < built:
            _VALUE_ZONES[t] = (built, z)


def _value_zones_cached(ticker: str, start: bool = True) -> dict | None:
    """The ticker's zones, without waiting on a build.

    Fresh: returned. Older than the TTL: still returned straight away (the
    dollar levels move slowly, and which zone the price sits in is restated
    from the live price anyway) while a rebuild runs behind it. Never built:
    None, and a build starts.
    """
    hit = _VALUE_ZONES.get(ticker)
    if hit is None:
        _load_value_zones([ticker])
        hit = _VALUE_ZONES.get(ticker)
    if hit and _time.time() - hit[0] < _VALUE_ZONES_TTL:
        return hit[1]
    stale = hit[1] if hit else None
    if start:
        with _VALUE_ZONES_LOCK:
            if ticker in _VALUE_ZONES_BUILDING:
                return stale
            _VALUE_ZONES_BUILDING.add(ticker)

        def _run():
            try:
                with _VALUE_ZONES_SLOTS:
                    build_value_zones(ticker)
            except Exception as exc:
                logger.debug("value zones failed for %s: %s", ticker, exc)
                prev = _VALUE_ZONES.get(ticker)
                if prev and (prev[1] or {}).get("available"):
                    # Keep showing the last good badge; try again in 30 minutes.
                    _VALUE_ZONES[ticker] = (_time.time() - _VALUE_ZONES_TTL + 1800, prev[1])
                else:
                    _VALUE_ZONES[ticker] = (_time.time(), {"available": False, "ticker": ticker})
            finally:
                _VALUE_ZONES_BUILDING.discard(ticker)
        threading.Thread(target=_run, daemon=True, name=f"zones-{ticker}").start()
    return stale


_THESIS_PEERS: dict = {}
_THESIS_PEERS_TTL = 24 * 3600
_BP_PEERS: dict = {}            # finished peer comparisons, so a late answer serves the next visit
_BP_PEERS_TTL = 6 * 3600
_BP_WAIT_S = 6.0                # the card answers within this; the rest fills in on the next poll
from concurrent.futures import ThreadPoolExecutor as _BPExecutor
_BP_POOL = _BPExecutor(max_workers=8, thread_name_prefix="buy-price")
_BP_INFLIGHT: dict = {}


@app.route("/api/thesis/peers/<ticker>")
def api_thesis_peers(ticker):
    """Industry peers' P/E vs this company. Loaded after the Thesis page
    paints (eight cached metric lookups). ?price=&pe=&growth= come from the
    page, so the comparison uses the same live price it shows."""
    ticker = (ticker or "").strip().upper()[:12]
    if not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,11}", ticker):
        return jsonify({"ok": False, "error": "Enter a valid ticker"}), 400

    def num(k):
        try:
            v = float(request.args.get(k, ""))
            return v if v == v and abs(v) < 1e7 else None
        except (TypeError, ValueError):
            return None
    from thesis import fetch_peers, peer_comparison
    hit = _THESIS_PEERS.get(ticker)
    if hit and _time.time() - hit[0] < _THESIS_PEERS_TTL:
        peers = hit[1]
    else:
        peers = fetch_peers(ticker)
        if len(_THESIS_PEERS) > 300:
            _THESIS_PEERS.clear()
        _THESIS_PEERS[ticker] = (_time.time(), peers)
    out = peer_comparison(ticker, num("price"), num("pe"), num("growth"), peers=peers)
    return jsonify(dict(out, ok=True, ticker=ticker))


_SYMBOL_SEARCH: dict = {}
_SYMBOL_SEARCH_TTL = 24 * 3600


@app.route("/api/symbols/search")
def api_symbol_search():
    """Ticker / company lookup for the chart's ticker search (US listings).

    Finnhub symbol search, cached a day per query. An exact ticker is always
    returned first so a symbol Finnhub doesn't list can still be opened.
    """
    q = re.sub(r"[^A-Za-z0-9 .&'-]", "", request.args.get("q") or "").strip()[:40]
    if not q:
        return jsonify({"ok": True, "query": "", "results": []})
    return jsonify({"ok": True, "query": q, "results": _symbol_search_results(q)})


def _resolve_name_ticker(ticker: str) -> str | None:
    """'TESLA' typed as a ticker: the real symbol (TSLA) when the lookup finds
    the company by name and not by that symbol, else None. Only for 5+
    letters, where a company name is far likelier than a real ticker."""
    if not ticker or len(ticker) < 5 or not ticker.isalpha():
        return None
    try:
        rows = _symbol_search_results(ticker)
    except Exception:
        return None
    if not rows or any(r.get("symbol") == ticker for r in rows):
        return None
    best = rows[0]
    return best["symbol"] if best.get("name") and best.get("symbol") else None


def _redirect_name_ticker(endpoint: str, ticker: str):
    real = _resolve_name_ticker(ticker)
    if not real:
        return None
    args = request.args.to_dict()
    args["ticker"] = real
    return redirect(url_for(endpoint, **args))


def _symbol_search_results(q: str) -> list:
    key = q.lower()
    hit = _SYMBOL_SEARCH.get(key)
    if hit and _time.time() - hit[0] < _SYMBOL_SEARCH_TTL:
        return hit[1]
    results = []
    token = os.environ.get("FINNHUB_API_KEY", "").strip()
    if token:
        try:
            if not _intel._fh_is_rate_limited():
                from urllib.parse import quote as _q
                url = f"https://finnhub.io/api/v1/search?q={_q(q)}&exchange=US&token={token}"
                with _intel._fh_urlopen(url, timeout=6) as resp:
                    rows = (_json.loads(resp.read().decode() or "{}") or {}).get("result") or []
                seen = set()
                for r in rows:
                    sym = str(r.get("symbol") or r.get("displaySymbol") or "").upper().strip()
                    typ = str(r.get("type") or "").strip()
                    if not re.fullmatch(r"[A-Z][A-Z0-9]{0,5}(\.[A-Z])?", sym) or sym in seen:
                        continue
                    if typ and typ not in ("Common Stock", "ETP", "ETF", "ADR", "REIT"):
                        continue
                    seen.add(sym)
                    results.append({"symbol": sym, "name": str(r.get("description") or "").title()[:60],
                                    "type": "ETF" if typ in ("ETP", "ETF") else ("ADR" if typ == "ADR" else "Stock")})
                    if len(results) >= 12:
                        break
        except Exception as exc:
            logger.debug("symbol search %r failed: %s", q, exc)
    # Merge in the SEC directory (no key, no cost): it finds a short ticker like DE that the outside service ranks low or
    # misses, and every company by name when that service is down or unconfigured.
    try:
        import company_directory
        local = company_directory.search(q)
        local_ready = company_directory.ready()
    except Exception as exc:
        logger.debug("company directory %r failed: %s", q, exc)
        local, local_ready = [], False
    if local:
        have = {r["symbol"] for r in results}
        by_sym = {r["symbol"]: r for r in local}
        for r in results:                       # fill a missing name from the SEC list
            if not r.get("name") and by_sym.get(r["symbol"]):
                r["name"] = by_sym[r["symbol"]]["name"]
        up_q = q.upper().replace(" ", "")
        front = [r for r in local if r["symbol"] == up_q or r["symbol"].startswith(up_q)] if " " not in q else []
        tail = [r for r in local if r not in front]
        results = ([r for r in front if r["symbol"] not in {x["symbol"] for x in results}] + results
                   + [r for r in tail if r["symbol"] not in have])[:12]
        results.sort(key=lambda r: r["symbol"] != up_q)           # exact ticker stays first
    # An exact ticker ranks first. When nothing matched at all, offer the
    # typed text as a ticker so an unlisted symbol can still be opened (a
    # company word like "apple" with real matches doesn't get a fake one).
    up = q.upper().replace(" ", "")
    if re.fullmatch(r"[A-Z][A-Z0-9]{0,5}(\.[A-Z])?", up):
        exact = [r for r in results if r["symbol"] == up]
        rest = [r for r in results if r["symbol"] != up]
        results = exact + rest if (exact or rest) else [{"symbol": up, "name": "", "type": ""}]
    if len(_SYMBOL_SEARCH) > 2000:
        _SYMBOL_SEARCH.clear()
    if local_ready:                     # do not cache an answer made before the directory finished loading
        _SYMBOL_SEARCH[key] = (_time.time(), results)
    return results


@app.route("/api/thesis/zones")
def api_value_zones():
    """Value zones for up to 40 tickers: {"zones": {T: {...}}, "pending": [..]}."""
    raw = (request.args.get("tickers") or request.args.get("ticker") or "").upper()
    tickers = [t for t in dict.fromkeys(x.strip() for x in raw.split(","))
               if re.fullmatch(r"[A-Z][A-Z0-9.-]{0,11}", t)][:40]
    zones, pending = {}, []
    live = {}
    if _MKT_AVAILABLE and tickers:
        try:
            live = _mkt.live_quotes(tickers) or {}
        except Exception:
            live = {}
    _load_value_zones(tickers)            # one query for the whole batch
    # One valuation answer: a current intrinsic-value model (or the saved
    # Valuation Intelligence zone) decides the badge; the P/E-band value zone
    # is the fallback for companies with neither.
    try:
        import valuation_view
        answers = valuation_view.resolve(current_user_id(), tickers,
                                         quotes={t: q for t, q in live.items() if q})
    except Exception as exc:
        logger.debug("valuation answers: %s", exc)
        answers = {}
    for t in tickers:
        z = _value_zones_cached(t)
        if t in answers and answers[t].get("badge"):
            zones[t] = valuation_view.as_badge_zone(answers[t], z if (z or {}).get("available") else None)
            continue
        if z is None:
            pending.append(t)
            continue
        # Zones (the dollar levels) are cached; which zone the stock is in
        # follows the same live price every other page shows.
        px = (live.get(t) or {}).get("price")
        if z.get("available") and isinstance(px, (int, float)) and px > 0:
            from thesis import restate_zone
            z = restate_zone(z, float(px))
        if z.get("available"):
            z = valuation_view.research_zone(z)
        zones[t] = z
    return jsonify({"ok": True, "zones": zones, "pending": pending})


@app.route("/valuation/ranking")
def valuation_ranking_view():
    """Watchlist ranked by expected 5-year return against the user's hurdle."""
    import buy_decision
    import intrinsic_research
    import wealth_service
    from database import get_db as _get_db
    user = current_user_id()
    tickers = _all_watch_tickers()[:150]
    quotes = wealth_service.default_price_lookup(tickers) if tickers else {}
    points = intrinsic_research.portfolio_view(tickers, user, quotes=quotes) if tickers else {}
    conn = _get_db()
    try:
        fulls = {t: intrinsic_research.latest(conn, t) for t in tickers}
    finally:
        conn.close()
    fulls = {t: f for t, f in fulls.items() if f}
    for t in tickers:
        points.setdefault(t, {})
    ranking = buy_decision.rank(points, fulls, hurdle_rate=_buy_hurdle(user))
    return render_template("valuation_ranking.html", r=ranking)


@app.route("/api/valuation/value-all", methods=["GET", "POST"])
def api_value_all():
    """Build or refresh saved valuations for every watchlist company, paced."""
    import value_all
    from flask import current_app
    from database import get_db as _get_db
    user = current_user_id()
    if request.method == "GET":
        return jsonify({"ok": True, **value_all.status(user)})
    bp = current_app.blueprints.get("wealth")
    ensure = getattr(bp, "intrinsic_ensure_model", None) if bp else None
    if not ensure:
        return jsonify({"ok": False, "error": "Valuation engine unavailable."}), 503
    state = value_all.start(user, _all_watch_tickers()[:150], ensure, get_db=_get_db)
    return jsonify({"ok": True, **state})


@app.route("/valuation/confidence")
def valuation_confidence_view():
    """Why each watchlist company's saved valuation is (or is not) confident."""
    import confidence_audit
    import intrinsic_research
    from database import get_db as _get_db
    tickers = _all_watch_tickers()[:150]
    conn = _get_db()
    try:
        points = {t: intrinsic_research.latest(conn, t) for t in tickers}
    finally:
        conn.close()
    return render_template("valuation_confidence.html", audit=confidence_audit.audit(points))


@app.route("/thesis")
def thesis_view():
    """Thesis view: bear/base/bull targets, est. upside, and factor flags.

    One screen answering "should I own this" — built from the same
    filing-based fundamentals as Company Research, repackaged for an
    investing decision. The valuation model lives in thesis.py and shows
    its assumptions on screen.
    """
    ticker = (request.args.get("ticker") or "").strip().upper()[:12]
    if ticker and not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,11}", ticker):
        ticker = ""
    moved = _redirect_name_ticker("thesis_view", ticker)
    if moved:
        return moved
    thesis, error, bp, basis = None, None, None, "auto"
    if ticker:
        try:
            from fundamentals_engine import get_fundamentals
            from thesis import build_thesis
            data = get_fundamentals(ticker, force_refresh=request.args.get("refresh") == "1")
            if data.get("error"):
                error = data["error"]
            basis = request.args.get("basis") or "auto"
            if basis not in ("auto", "earnings", "fcf"):
                basis = "auto"
            bars = _thesis_daily_bars(ticker)
            data = _with_live_price(data, _thesis_live_price(ticker))
            ath = _thesis_ath_bars(ticker)
            thesis = build_thesis(data, ticker, basis=basis, bars=bars, ath_bars=ath)
            try:
                import buy_price
                bp = buy_price.build(thesis, data, bars, ath)
            except Exception:
                logger.exception("buy price failed for %s", ticker)
            if basis == "auto" and not data.get("error"):
                # Opening the page refreshes the chart/watchlist zones too.
                try:
                    from thesis import zone_summary
                    _store_value_zones(ticker, zone_summary(data, ticker, bars))
                except Exception:
                    pass
        except Exception as exc:
            logger.exception("thesis view failed for %s", ticker)
            error = str(exc)
    try:
        suggestions = get_user_tracked_tickers(current_user_id())[:12]
    except Exception:
        suggestions = []
    return render_template("thesis.html", ticker=ticker, thesis=thesis,
                           error=error, suggestions=suggestions, bp=bp, bp_basis=basis)


def _thesis_methods_context(ticker):
    """Everything the method table and the buy decision read for one company."""
    import historical_multiples
    import industry_models
    import intrinsic_research
    import valuation_router
    from fundamentals_engine import get_fundamentals
    data = get_fundamentals(ticker)
    live = _thesis_live_price(ticker)
    price = (live or {}).get("price") or (data.get("valuation") or {}).get("price")
    ath = _thesis_ath_bars(ticker)
    try:
        hm = historical_multiples.build(data, ath, price)
    except (TypeError, ValueError, KeyError, ArithmeticError, AttributeError, OSError):
        logger.warning("Relative valuation history unavailable for %s", ticker, exc_info=True)
        hm = {"available": False, "rows": []}
    im = industry_models.build(data, ticker, price, ath)
    user = current_user_id()
    # The terminal supplies epoch seconds. Keep the timestamp paired with
    # the same price when checking freshness and rendering the decision.
    if live:
        live = intrinsic_research.market(live, datetime.now(timezone.utc).date())
    point, full = {}, None
    try:
        from database import get_db as _get_db
        conn = _get_db()
        try:
            full = intrinsic_research.latest(conn, ticker)
            if full:
                # Thesis shows the header price. A different saved quote must
                # not lend its timestamp to a stale or undated header price.
                snapshot = dict(full, quote=live or {"price": price}) if price else full
                snapshots = {ticker: snapshot}
                points = intrinsic_research.cached(conn, [ticker], snapshots=snapshots,
                                                   zone_settings=intrinsic_research.zone_settings(user))
                intrinsic_research.apply_quality(conn, user, points, snapshots=snapshots)
                point = points[ticker]
        finally:
            conn.close()
    except Exception:
        logger.debug("methods: latest model %s", ticker, exc_info=True)
    # Keep the SEC payload separate from the quote provider's cache.
    import valuation_evidence
    inputs = (full or {}).get("inputs") or {}
    forward = data.get("eps_forward_basis")
    if inputs and not forward:
        try:
            from opportunity_engine import get_fundamentals as market_fundamentals
            forward = (market_fundamentals(ticker) or {}).get("eps_forward_basis")
        except Exception:
            logger.debug("forward earnings unavailable for %s", ticker, exc_info=True)
    data = dict(data, eps_forward_basis=valuation_evidence.verified_forward(ticker, inputs, forward))
    segments, parts = 0, None
    try:
        import intel_hub
        import json as _json
        import sotp
        seg = intel_hub.segments(ticker, background=True) or {}
        _, segment_year = sotp._segment_axis(seg)
        segments = len((segment_year or {}).get("members") or [])
        if segments >= 2 and user and inputs.get("share_basis_verified") and not inputs.get("missing"):
            settings = get_user_setting(user, "sotp:" + ticker)
            if settings:
                parts = sotp.build(ticker=ticker, segments=seg, price=price,
                                   **sotp.capital_basis(inputs, data), settings=_json.loads(settings))
    except Exception:
        logger.debug("segment comparison unavailable for %s", ticker, exc_info=True)
    etf_snapshot, holdings = None, None
    if valuation_router.is_etf(ticker, data):
        try:
            import wealth_etf_lookthrough
            import wealth_etf_refresh
            etf_snapshot = (wealth_etf_lookthrough.load_snapshots([ticker]) or {}).get(ticker)
            if not etf_snapshot:
                fetched, _, _ = wealth_etf_refresh.refresh([ticker], include_public=True)
                etf_snapshot = fetched.get(ticker)
            if etf_snapshot:
                members = [c["ticker"] for c in etf_snapshot.get("constituents") or []][:100]
                import wealth_service
                holdings = intrinsic_research.portfolio_view(members, user,
                                                             quotes=wealth_service.default_price_lookup(members))
        except Exception:
            logger.debug("methods: ETF holdings %s", ticker, exc_info=True)
    out = valuation_router.build(ticker, data, price=price, point=point, point_full=full, hm=hm, im=im,
                                 segments=segments, etf_snapshot=etf_snapshot, holdings_points=holdings, parts=parts)
    return {"data": data, "price": price, "live": live, "point": point, "full": full, "methods": out, "user": user,
            "bars": ath}


def _thesis_ticker(ticker):
    ticker = (ticker or "").strip().upper()[:12]
    return ticker if re.fullmatch(r"[A-Z][A-Z0-9.-]{0,11}", ticker) else None


@app.route("/api/thesis/methods/<ticker>")
def api_thesis_methods(ticker):
    """Which valuation methods fit this business, with values (valuation_router)."""
    ticker = _thesis_ticker(ticker)
    if not ticker:
        return jsonify({"ok": False, "error": "Invalid ticker"}), 400
    try:
        ctx = _thesis_methods_context(ticker)
        return jsonify({"ok": True, "html": render_template("_valuation_methods.html", vm=ctx["methods"], ticker=ticker,
                                                     decision=(ctx.get("point") or {}).get("decision"))})
    except Exception as exc:
        logger.exception("valuation methods failed for %s", ticker)
        return jsonify({"ok": False, "error": str(exc)[:200]}), 500


def _ensure_thesis_model(ticker):
    """Build or refresh the saved valuation when it is missing or out of date.
    Fast: SEC quarters load in the background and refresh the model when they land."""
    from flask import current_app
    bp = current_app.blueprints.get("wealth")
    fn = getattr(bp, "intrinsic_ensure_model", None) if bp else None
    if not fn:
        return
    try:
        from database import get_db as _get_db
        conn = _get_db()
        try:
            return fn(conn, ticker)
        finally:
            conn.close()
    except Exception:
        logger.debug("thesis model build %s", ticker, exc_info=True)


def _refresh_thesis_mcff(user, ticker):
    """Keep the saved M.C.F.F. verdict in step with the current gate rules and filings."""
    from flask import current_app
    bp = current_app.blueprints.get("wealth")
    fn = getattr(bp, "mcff_refresh", None) if bp else None
    if fn and user:
        return fn(user, ticker)


def _buy_hurdle(user):
    import buy_decision
    try:
        return buy_decision.hurdle(get_user_setting(user, buy_decision.HURDLE_SETTING, None))
    except (ValueError, TypeError):
        return buy_decision.HURDLE_DEFAULT


@app.route("/api/thesis/decision/<ticker>/rebuild", methods=["POST"])
def api_thesis_decision_rebuild(ticker):
    """Re-read this company's SEC filings now and rebuild its valuation."""
    ticker = _thesis_ticker(ticker)
    if not ticker:
        return jsonify({"ok": False, "error": "Invalid ticker"}), 400
    if ticker == "TSM":
        import adr_earnings
        adr_earnings.lookup(retry=True)
        return jsonify({"ok": True, "queued": True})
    from flask import current_app
    bp = current_app.blueprints.get("wealth")
    fn = getattr(bp, "intrinsic_rebuild", None) if bp else None
    if not fn:
        return jsonify({"ok": False, "error": "Rebuild unavailable"}), 503
    try:
        from database import get_db as _get_db
        conn = _get_db()
        try:
            out = fn(conn, ticker)
        finally:
            conn.close()
    except Exception as exc:
        logger.warning("thesis rebuild %s: %s", ticker, exc)
        return jsonify({"ok": False, "error": "Couldn't read the SEC filings right now — try again in a minute."}), 502
    return jsonify({"ok": True, **out})


@app.route("/api/thesis/decision/<ticker>", methods=["GET", "POST"])
def api_thesis_decision(ticker):
    """Long-term buy decision: value range, cents per $1, 5-year return vs hurdle."""
    import buy_decision
    ticker = _thesis_ticker(ticker)
    if not ticker:
        return jsonify({"ok": False, "error": "Invalid ticker"}), 400
    user = current_user_id()
    refreshing = _ensure_thesis_model(ticker) if ticker != "TSM" else False
    evaluation = _refresh_thesis_mcff(user, ticker)
    if request.method == "POST":
        try:
            h = buy_decision.hurdle((request.get_json(silent=True) or {}).get("hurdle"))
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        set_user_setting(user, buy_decision.HURDLE_SETTING, str(h))
    try:
        ctx = _thesis_methods_context(ticker)
        import price_alert_engine as pae
        h = _buy_hurdle(user)
        point = dict(ctx["point"] or {})
        if ctx.get("price"):
            # One price on the page: the live quote shown in the header, not the saved model's.
            point["price"] = ctx["price"]
            point["price_as_of"] = (ctx.get("live") or {}).get("as_of") or point.get("price_as_of")
        import valuation_review
        review = valuation_review.quality(evaluation)
        if review:
            point["quality"] = review["quality"]
        d = buy_decision.decide(point=point, full=ctx["full"], methods=ctx["methods"], hurdle_rate=h)
        d["audit"] = valuation_review.audit(ctx["full"], point.get("price"))
        d["snapshot_id"] = point.get("model_id")
        try:
            attempt = int(request.args.get("attempt", "0"))
        except ValueError:
            attempt = 0
        missing = ((ctx["full"] or {}).get("inputs") or {}).get("missing") or []
        if d["verdict"] == "nodata":
            d["missing"] = list(d.get("missing") or []) + [m for m in missing if m not in (d.get("missing") or [])]
            # A first visit builds the model while SEC filings load in the background.
            # Only data that is still loading is worth waiting for; a structural gap
            # (no applicable model, share basis, currency) is shown at once.
            loading = ("Four consecutive comparable reported quarters", "Recent filed financials")
            d["building"] = attempt < 8 and (refreshing is True or (
                refreshing is None and (not ctx["full"] or any(m in loading for m in missing))))
            if ticker == "TSM":
                import adr_earnings
                adr, pending = adr_earnings.lookup(ctx.get("bars"))
                if adr:
                    import valuation_blend
                    adr = dict(adr, illustration=valuation_blend.adr_examples(adr))
                d.update(adr=adr, building=not adr and pending and attempt < 8,
                         verdict_label="ADR earnings scenarios" if adr else "ADR earnings unavailable",
                         verdict_text=("TSMC reports in Taiwan dollars. These scenarios use the USD earnings per ADR "
                                       "reported in four consecutive SEC 6-K releases." if adr else
                                       "Four recent quarterly reports with comparable USD earnings per ADR are required."),
                         missing=[] if adr else ["Four comparable USD ADR earnings releases"])
            elif not d["building"] and point.get("price"):
                d["verdict_text"] = "The market price is available. The valuation still needs verified inputs."
            if ticker != "TSM":
                try:
                    import filing_summary
                    filing_summary.overview(d, ticker, ctx)
                except Exception:
                    logger.warning("Filing coverage %s", ticker, exc_info=True)
        if ctx["full"] and (ticker in ("DE", "V") or (ctx["full"].get("inputs") or {}).get("class_evidence")):
            basis = ctx["full"].get("inputs") or {}
            d["share_note"] = {"source": basis.get("share_source"), "count": basis.get("shares"),
                               "reported": basis.get("reported_current_shares"),
                               "date": basis.get("share_as_of"), "aged": basis.get("aged_share_count"),
                               "method": basis.get("method_label")}
        alert_price = pae.hurdle_target(point, ctx["full"], h) if d.get("live") else None
        try:
            import verdict_watch
            from database import get_db as _get_db
            _c = _get_db()
            try:
                verdict_watch.evaluate(_c, user, ticker, d, ctx["point"])
            finally:
                _c.close()
        except Exception:
            logger.debug("verdict watch %s", ticker, exc_info=True)
        try:
            import intrinsic_research as _ir
            from database import get_db as _get_db
            _c = _get_db()
            try:
                d["gates"] = _ir.saved_gates(_c, user, ticker)
            finally:
                _c.close()
        except Exception:
            logger.debug("mcff gates %s", ticker, exc_info=True)
            d["gates"] = []
        if review:
            d["gates"] = review["gates"]
            d["financial_review"] = review["financial"]
        if d.get("thesis_compromised") and any(
                g.get("key") == "financials" and g.get("passed") is False for g in d["gates"]):
            d["verdict_label"] = "Financial review required"
            d["verdict_text"] = "Financials failed your M.C.F.F. rules. Review the evidence before setting an entry price."
        try:
            import thesis_change
            from database import get_db as _get_db
            _c = _get_db()
            try:
                d["valuation_history"] = thesis_change.view(_c, ticker, d.get("price"), d.get("gates"))
            finally:
                _c.close()
        except Exception:
            logger.debug("valuation history %s", ticker, exc_info=True)
            d["valuation_history"] = None
        try:
            import history_check
            d["history"] = history_check.check(ctx.get("data") or {}, ctx.get("bars"), d.get("price"), h)
        except Exception:
            logger.debug("history check %s", ticker, exc_info=True)
            d["history"] = None
        try:
            import thesis_view
            d.update(thesis_view.extras(d, full=ctx["full"], bars=ctx.get("bars"), data=ctx.get("data"),
                                        price=d.get("price")))
        except Exception:
            logger.debug("thesis extras %s", ticker, exc_info=True)
        import valuation_evidence
        d["drivers"] = valuation_evidence.drivers(point, ctx["full"])
        if not d.get("live"):
            # Keep the separate what-if simulator available for research.
            for field in ("buy_below", "discounted_buy", "entry_20", "load_boat_price", "reach"):
                d[field] = None
            if d.get("young"):
                d["young"].pop("buy_below_plain", None)
        proj = d.get("projection")
        public = {k: v for k, v in d.items() if k not in ("owner", "projection")}
        if proj:        # the year-by-year model is served by /api/thesis/projection, not repeated here
            public["projection"] = {k: v for k, v in proj.items() if k != "model"}
        return jsonify({"ok": True, "decision": public,
                        "methods_html": render_template("_valuation_methods.html", vm=ctx["methods"], ticker=ticker, decision=d),
                        "html": render_template("_buy_decision.html", d=d, ticker=ticker, alert_price=alert_price)})
    except Exception as exc:
        logger.exception("buy decision failed for %s", ticker)
        return jsonify({"ok": False, "error": str(exc)[:200]}), 500


@app.route("/api/thesis/projection/<ticker>", methods=["GET", "POST"])
def api_thesis_projection(ticker):
    """Ten-year projection of the saved model, with the user's own growth, margin, terminal multiple,
    required return and margin of safety. Nothing is saved; fair value is never changed by the required return."""
    import thesis_view
    ticker = _thesis_ticker(ticker)
    if not ticker:
        return jsonify({"ok": False, "error": "Invalid ticker"}), 400
    user = current_user_id()
    from database import get_db as _get_db
    import intrinsic_research
    conn = _get_db()
    try:
        full = intrinsic_research.latest(conn, ticker)
    finally:
        conn.close()
    live = _thesis_live_price(ticker) or {}
    price = live.get("price") or ((full or {}).get("price"))
    body = (request.get_json(silent=True) or {}) if request.method == "POST" else {}
    try:
        out = thesis_view.projection_payload(full, price, body, hurdle=_buy_hurdle(user))
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    out["price_as_of"] = live.get("as_of")
    return jsonify({"ok": True, **out})


@app.route("/api/thesis/decision/<ticker>/case", methods=["POST"])
def api_thesis_own_case(ticker):
    """'Make your own case': the buy decision under the user's growth, margin and discount."""
    import buy_decision
    ticker = _thesis_ticker(ticker)
    if not ticker:
        return jsonify({"ok": False, "error": "Invalid ticker"}), 400
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or set(body) - set(buy_decision.CASE_LIMITS):
        return jsonify({"ok": False, "error": "Send growth, margin and discount only."}), 400
    ctx = _thesis_methods_context(ticker)
    point = dict(ctx["point"] or {})
    if ctx.get("price"):
        point["price"] = ctx["price"]
        point["price_as_of"] = (ctx.get("live") or {}).get("as_of") or point.get("price_as_of")
    try:
        out = buy_decision.own_case(point=point, full=ctx["full"], hurdle_rate=_buy_hurdle(current_user_id()),
                                    overrides=body)
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True, **out})


@app.route("/api/thesis/decision/<ticker>/peers")
def api_thesis_decision_peers(ticker):
    """The buy decision next to industry peers (saved models only)."""
    import buy_decision
    import intrinsic_research
    import wealth_service
    from thesis import fetch_peers
    from database import get_db as _get_db
    ticker = _thesis_ticker(ticker)
    if not ticker:
        return jsonify({"ok": False, "error": "Invalid ticker"}), 400
    user = current_user_id()
    try:
        hit = _THESIS_PEERS.get(ticker)
        if hit and _time.time() - hit[0] < _THESIS_PEERS_TTL:
            peers = hit[1]
        else:
            peers = fetch_peers(ticker)
            _THESIS_PEERS[ticker] = (_time.time(), peers)
        peers = [p for p in (peers or []) if p and p != ticker][:8]
        names = [ticker] + peers
        quotes = wealth_service.default_price_lookup(names)
        points = intrinsic_research.portfolio_view(names, user, quotes=quotes) or {}
        conn = _get_db()
        try:
            fulls = {t: intrinsic_research.latest(conn, t) for t in names}
        finally:
            conn.close()
        h = _buy_hurdle(user)
        subject = buy_decision.decide(point=points.get(ticker), full=fulls.get(ticker), hurdle_rate=h)
        table = buy_decision.peer_table(ticker, subject, peers, points, fulls, hurdle_rate=h)
        return jsonify({"ok": True, "html": render_template("_buy_peers.html", t=table, ticker=ticker)})
    except Exception as exc:
        logger.exception("peer decision failed for %s", ticker)
        return jsonify({"ok": False, "error": str(exc)[:200]}), 500


@app.route("/api/thesis/decision/<ticker>/alert", methods=["POST"])
def api_thesis_decision_alert(ticker):
    """Alert when a qualifying company trades below its hurdle-clearing price."""
    import buy_decision
    import price_alert_engine as pae
    from dollar_value import target_revision
    from database import get_db as _get_db
    ticker = _thesis_ticker(ticker)
    if not ticker:
        return jsonify({"ok": False, "error": "Invalid ticker"}), 400
    user = current_user_id()
    hurdle = _buy_hurdle(user)
    ctx = _thesis_methods_context(ticker)
    point, full = ctx["point"], ctx["full"]
    price = pae.hurdle_target(point, full, hurdle)
    revision = target_revision(point or {})
    if price is None or not revision:
        return jsonify({"ok": False, "error": "Alerts need a passing M.C.F.F. check and Moderate or High "
                                              "valuation confidence."}), 409
    body = request.get_json(silent=True) or {}
    if body.get("expected_price") != price:
        return jsonify({"ok": False, "error": "The buy price changed. Refresh before setting an alert."}), 409
    conn = _get_db()
    try:
        rows = conn.execute("SELECT direction FROM price_alerts WHERE user_id = ? AND ticker = ? AND enabled = 1",
                            (user, ticker)).fetchall()
        if any(str(r["direction"]).startswith(pae.HURDLE_PREFIX) for r in rows):
            return jsonify({"ok": False, "error": "A 5-year buy-price alert already exists for this company."}), 409
        n = conn.execute("SELECT COUNT(*) AS n FROM price_alerts WHERE user_id = ? AND enabled = 1",
                         (user,)).fetchone()["n"]
        if n >= pae.MAX_PER_USER:
            return jsonify({"ok": False, "error": "Active alert limit reached."}), 400
        conn.execute(
            "INSERT INTO price_alerts (user_id,ticker,direction,target_price,valuation_target,enabled,created_at,"
            "note,source,valuation_evidence) VALUES (?,?,?,?,?,1,?,?,'hurdle',?)",
            (user, ticker, f"{pae.HURDLE_PREFIX}{round(hurdle * 10000)}", price, price,
             datetime.now(timezone.utc).isoformat(), f"Clears your {hurdle:.0%} 5-year hurdle", revision))
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True, "price": price}), 201


@app.route("/api/thesis/buy-price/<ticker>")
def api_thesis_buy_price(ticker):
    """The buy-price card, complete: forward estimates (FMP, cached 12 h),
    industry peers (Finnhub, cached) and the SPY/QQQ/VIX/DXY market gate
    (cached 15 min), fetched in parallel after the Thesis page paints.
    Returns the rendered card so page and API share one template."""
    ticker = (ticker or "").strip().upper()[:12]
    if not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,11}", ticker):
        return jsonify({"ok": False, "error": "Enter a valid ticker"}), 400
    basis = request.args.get("basis") or "auto"
    if basis not in ("auto", "earnings", "fcf"):
        basis = "auto"
    try:
        import buy_price
        from fundamentals_engine import get_fundamentals
        from thesis import build_thesis, fetch_peers, peer_comparison
        data = get_fundamentals(ticker)
        bars = _thesis_daily_bars(ticker)
        data = _with_live_price(data, _thesis_live_price(ticker))
        ath = _thesis_ath_bars(ticker)
        th_out = build_thesis(data, ticker, basis=basis, bars=bars, ath_bars=ath)
        t = th_out.get("targets") or {}
        price = th_out.get("price")
        pe = ((data.get("valuation") or {}).get("pe"))

        def peers_job():
            done = _BP_PEERS.get(ticker)
            if done and _time.time() - done[0] < (_BP_PEERS_TTL if done[1].get("available") else 300):
                return done[1]
            hit = _THESIS_PEERS.get(ticker)
            if hit and _time.time() - hit[0] < _THESIS_PEERS_TTL:
                plist = hit[1]
            else:
                plist = fetch_peers(ticker) or []
                if len(_THESIS_PEERS) > 300:
                    _THESIS_PEERS.clear()
                # An empty list is usually a Finnhub rate limit; caching it hid
                # "Vs. peers" for the whole TTL.
                if plist:
                    _THESIS_PEERS[ticker] = (_time.time(), plist)
            out = peer_comparison(ticker, price, pe if isinstance(pe, (int, float)) else None,
                                  t.get("growth"), peers=plist)
            if len(_BP_PEERS) > 300:
                _BP_PEERS.clear()
            _BP_PEERS[ticker] = (_time.time(), out)
            return out

        _fy_end = next((h.get("period_end") for h in (data.get("history") or []) if h.get("period_end")), None)
        # Answer with whatever is ready inside a few seconds. The slower inputs
        # keep running and land in their caches; the page asks again and
        # fills in. Waiting on every provider left the card on "Loading" for
        # as long as the slowest one took (and the pool's exit waited too).
        def job(key, fn, *args):
            # One fetch per input at a time: the page's follow-up polls join
            # the run already under way instead of starting another.
            # A run that finished in the last minute is the answer itself.
            k = (key, ticker)
            hit = _BP_INFLIGHT.get(k)
            if hit and (not hit[1].done() or _time.time() - hit[0] < 60):
                return hit[1]
            f = _BP_POOL.submit(fn, *args)
            _BP_INFLIGHT[k] = (_time.time(), f)
            if len(_BP_INFLIGHT) > 500:
                for kk in [kk for kk, v in _BP_INFLIGHT.items() if v[1].done()]:
                    _BP_INFLIGHT.pop(kk, None)
            return f
        jobs = {"est": job("est", buy_price.fetch_estimates, ticker, _fy_end),
                "peers": job("peers", peers_job), "gate": job("gate", buy_price.current_gate)}
        from concurrent.futures import wait as _wait
        _wait(list(jobs.values()), timeout=_BP_WAIT_S)

        def ready(key, default):
            f = jobs[key]
            if not f.done():
                return None
            try:
                return f.result()
            except Exception as exc:
                logger.info("buy price input %s unavailable: %s", key, exc)
                return default
        est = ready("est", {"reason": "estimates unavailable"})
        peers = ready("peers", {"available": False})
        gate = ready("gate", {"available": False, "env": None, "text": "Market data unavailable right now."})
        bp = buy_price.build(th_out, data, bars, ath, estimates=est, peers=peers, gate=gate)
        if not bp.get("available"):
            return jsonify({"ok": False, "error": bp.get("reason") or "unavailable"})
        bp = dict(bp, research_only=True, answer="Historical and relative valuation")
        html = render_template("_buy_price.html", bp=bp, bp_basis=basis)
        return jsonify({"ok": True, "ticker": ticker, "html": html,
                        "answer": bp["answer"], "met": bp["met"],
                        "partial": any(x is None for x in (est, peers, gate))})
    except Exception as exc:
        logger.exception("buy price api failed for %s", ticker)
        return jsonify({"ok": False, "error": str(exc)}), 500


def _safe_result(future, default, timeout=20):
    try:
        return future.result(timeout=timeout)
    except Exception as exc:
        logger.info("buy price input unavailable: %s", exc)
        return default


@app.route("/research/<ticker>/reviewed", methods=["POST"])
def company_research_reviewed(ticker):
    """Advance the explicit 'what changed' checkpoint for one user and ticker."""
    ticker = (ticker or "").strip().upper()[:12]
    if not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,11}", ticker):
        return redirect(url_for("research_page"))
    set_user_setting(current_user_id(), f"company_research_reviewed:{ticker}", _et_now().isoformat())
    flash(f"{ticker} research marked reviewed. New changes will stand out next time.", "success")
    return redirect(url_for("research_page", ticker=ticker, section="changes"))


# ---------------------------------------------------------------------------
# The concept library
#
# The scorecard has always taught by showing its arithmetic, but the teaching
# lived inside one page and stopped at a definition and a formula. These two
# routes give it somewhere to live: a browsable library, and a page per idea
# that every "?" on the scorecard links into.
# ---------------------------------------------------------------------------

@app.route("/learn")
def learn_index():
    """Browse or search the concept library."""
    import concepts as _concepts
    query = (request.args.get("q") or "").strip()[:80]
    results = _concepts.search(query) if query else None
    import learning as _learning
    slugs = [c["slug"] for c in _concepts.CONCEPTS]
    return render_template(
        "learn.html",
        query=query,
        results=results,
        topics=_concepts.by_topic(),
        total=len(_concepts.CONCEPTS),
        levels=_concepts.LEVELS,
        progress=_learning.progress(slugs, get_concept_reviews(current_user_id())),
        paths=__import__("paths").ALL[:4],
    )


def _learning_ticker(uid: int) -> str:
    """A company to build live questions from — the first on the active watchlist.

    Nothing here fetches. A learner should be asked about a company they
    actually follow, but a review page that stalls for eight seconds on a cold
    EDGAR call teaches nothing, so this only names the ticker and the caller
    only reads what is already cached.
    """
    try:
        active = get_active_wl_id()
        tickers = get_watchlist_stocks(active) if active else []
        return str(tickers[0]).upper() if tickers else ""
    except Exception:
        return ""


def _cached_scorecard(ticker: str):
    """A scorecard only if it is already in the cache and still current."""
    if not ticker:
        return None
    try:
        from fundamentals_engine import SCORECARD_VERSION
        cached = get_fundamentals_cache(ticker)
        if cached and cached.get("scorecard_version") == SCORECARD_VERSION:
            return cached
    except Exception as exc:
        logger.debug("learning: no cached scorecard for %s: %s", ticker, exc)
    return None


@app.route("/learn/paths")
def learn_paths():
    """The reading paths, with how far this learner has come on each."""
    import paths as _paths
    return render_template(
        "learn_paths.html",
        paths=_paths.all_with_progress(get_concept_reviews(current_user_id())),
    )


@app.route("/learn/path/<slug>")
def learn_path(slug):
    """One path: the order, why each step follows the last, and where you are."""
    import paths as _paths
    path = _paths.get(slug)
    if path is None:
        return render_template(
            "learn_paths.html",
            paths=_paths.all_with_progress(get_concept_reviews(current_user_id())),
            not_found=slug), 404
    return render_template(
        "learn_path.html",
        path=_paths.with_progress(path, get_concept_reviews(current_user_id())),
    )


@app.route("/learn/review", methods=["GET", "POST"])
def learn_review():
    """Ask one question, mark it, and schedule when to ask it again.

    Reading a definition and agreeing with it is not learning it. This is the
    other half: recall on a first meeting, judgement once a concept has been
    answered correctly a few times, and the ones that were got wrong coming
    back sooner than the ones that were not.
    """
    import concepts as _concepts
    import learning as _learning
    import questions as _questions
    import live_questions as _live

    uid = current_user_id()
    slugs = [c["slug"] for c in _concepts.CONCEPTS]
    records = get_concept_reviews(uid)
    result = None
    just_answered = None

    if request.method == "POST":
        slug = (request.form.get("slug") or "").strip()
        kind = (request.form.get("kind") or "").strip()
        chosen = request.form.get("choice") or ""
        if kind.startswith("live-"):
            ticker = (request.form.get("ticker") or "").strip().upper()[:12]
            result = _live.grade(_cached_scorecard(ticker), ticker, kind, slug, chosen)
        else:
            result = _questions.grade(slug, kind, chosen)
        if result is not None:
            # An unanswered submission is not a wrong answer — it means the
            # form came back without a selection, so nothing is recorded and
            # the question is simply asked again.
            if not result["unanswered"]:
                state = _learning.schedule(records.get(slug), result["correct"])
                save_concept_review(uid, slug, state)
                records[slug] = {**(records.get(slug) or {}), "slug": slug, **state}
            just_answered = slug
            return render_template(
                "learn_review.html",
                concept=_concepts.get(slug),
                result=result,
                question=result["question"],
                progress=_learning.progress(slugs, records),
            )

    # Do not re-ask the concept just answered as the very next card.
    slug = _learning.pick_next(slugs, records,
                               exclude={just_answered} if just_answered else None)
    if slug is None:
        return render_template(
            "learn_review.html", finished=True,
            progress=_learning.progress(slugs, records))

    box = int((records.get(slug) or {}).get("box") or 0)
    # Recall first, then apply it to a real company. A live question on a first
    # meeting asks someone to use an idea they have not met yet; once they have
    # answered it correctly once, the actual filings are the better teacher.
    question = None
    if box >= 1:
        ticker = _learning_ticker(uid)
        scorecard = _cached_scorecard(ticker)
        live = _live.for_concept(scorecard, ticker, slug) if scorecard else []
        if live:
            question = live[box % len(live)]
    if question is None:
        question = _questions.pick(slug, box)
    if question is None:
        return render_template(
            "learn_review.html", finished=True,
            progress=_learning.progress(slugs, records))
    return render_template(
        "learn_review.html",
        concept=_concepts.get(slug),
        question=question,
        first_time=not (records.get(slug) or {}).get("seen"),
        progress=_learning.progress(slugs, records),
    )


@app.route("/learn/reset", methods=["POST"])
def learn_reset():
    """Forget everything this user's review history knows."""
    reset_concept_reviews(current_user_id())
    flash("Review history cleared. Every concept starts fresh.", "info")
    return redirect(url_for("learn_index"))


@app.route("/learn/<slug>")
def learn_concept(slug):
    """One concept, with what it is, how to read it, and where it misleads."""
    import concepts as _concepts
    concept = _concepts.get(slug)
    if concept is None:
        # A dead link should offer the library rather than a bare 404 page.
        return render_template(
            "learn.html", query=slug, results=[],
            topics=_concepts.by_topic(), total=len(_concepts.CONCEPTS),
            levels=_concepts.LEVELS, not_found=slug), 404
    import paths as _paths
    return render_template(
        "learn_concept.html",
        concept=concept,
        topic=_concepts.TOPICS.get(concept["topic"], {}),
        level_label=_concepts.LEVELS.get(concept["level"], ""),
        related=_concepts.related_to(slug),
        on_paths=_paths.paths_containing(slug),
    )


@app.route("/fundamentals")
def fundamentals_page():
    """Fundamentals Analyzer + Education Module."""
    ticker = (request.args.get("ticker") or "").strip().upper()
    moved = _redirect_name_ticker("fundamentals_page", ticker)
    if moved:
        return moved
    data   = None
    error  = None

    if ticker:
        force = request.args.get("refresh") == "1"
        try:
            from fundamentals_engine import get_fundamentals
            data = get_fundamentals(ticker, force_refresh=force)
            if data.get("error"):
                error = data["error"]
        except Exception as exc:
            logger.exception("fundamentals_page error for %s", ticker)
            error = str(exc)

    # The ratios on their own say very little — the comparison is the
    # argument. Built from a named peer group rather than an unnamed
    # "industry average", so the reader can see which companies the median
    # came from and discount it themselves when the grouping looks wrong.
    peers = None
    if ticker and data and not error:
        try:
            import peer_comparison
            peers = peer_comparison.build(ticker, data)
        except Exception as exc:
            logger.warning("fundamentals peers failed for %s: %s", ticker, exc)

    import quarter_facts
    return render_template("fundamentals.html", ticker=ticker, data=data,
                           error=error, peers=peers,
                           qd_shapes=quarter_facts.all_contexts())


@app.route("/api/quarter/check", methods=["POST"])
def api_quarter_check():
    """Grade one quarter from figures the reader typed out of a 10-Q.

    Nothing is fetched here. The whole point of the drill is that the reader
    pulls the lines themselves; the separate answer-key endpoint is what
    checks their extraction.
    """
    import quarter_checks, quarter_facts

    payload = request.get_json(silent=True) or request.form.to_dict() or {}
    # The client passes back the shape the walkthrough already told it, so
    # grading stays a pure local computation instead of a second EDGAR fetch
    # on every keystroke. context_for validates it against the known shapes.
    context = quarter_facts.context_for(payload.get("shape"))
    try:
        return jsonify(quarter_checks.run(payload, context))
    except Exception as exc:
        logger.exception("quarter check failed")
        return jsonify({"error": str(exc)}), 500


@app.route("/api/quarter/walkthrough/<ticker>")
def api_quarter_walkthrough(ticker):
    """Fill the drill from the filing, and say where each number came from.

    Studying a worked example beats solving a blank one while you are new to
    something — the search burns the attention the understanding needs. What
    makes it teach rather than just answer is that the statement comes with
    it, so this returns the rebuilt statements alongside the figures and every
    check names the rows it read.
    """
    import quarter_facts

    ticker = (ticker or "").strip().upper()
    if not ticker or not ticker.replace(".", "").replace("-", "").isalnum():
        return jsonify({"available": False, "error": "Invalid ticker"}), 400
    if ticker == "TSM" and not request.args.get("end"):
        try:
            import tsm_statements
            report = tsm_statements.walkthrough()
            if report:
                return jsonify(dict(report, available=True))
        except Exception as exc:
            logger.warning("TSM consolidated statement unavailable: %s", type(exc).__name__)
    try:
        facts, cik = quarter_facts.fetch_facts(ticker)
        end = (request.args.get("end") or "").strip()
        if end and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", end):
            end = ""
        found = quarter_facts.walkthrough(ticker, facts=facts, cik=cik, end=end or None) if facts else None
    except Exception as exc:
        logger.warning("quarter walkthrough failed for %s: %s", ticker, exc)
        return jsonify({"available": False,
                        "error": "Could not read the filing right now."})
    if not found:
        # Foreign issuers (TSMC, ASML, SK hynix) file no 10-Q. FMP publishes
        # their quarterly statements; use them, and say where they came from.
        try:
            import quarter_fmp
            via_fmp = quarter_fmp.walkthrough(ticker)
        except Exception as exc:
            logger.warning("FMP quarter fallback errored for %s: %s", ticker, exc)
            via_fmp = None
        # Compare complete reports, never splice amounts from different providers.
        def coverage(report):
            data = report.get("figures") or {}
            return sum(all(data.get(k) is not None for k in group) for group in (
                ("cfo", "niy"), ("rev", "cogs"), ("rev", "revP", "opex", "opexP"),
                ("ca", "cl"), ("ar", "rev"), ("sh", "shP"), ("cfo", "capex")))
        if via_fmp and coverage(via_fmp) == 7 and via_fmp.get("basis") != "annual":
            return jsonify(dict(via_fmp, available=True))
        # FMP's free plan leaves out some of them (SK hynix). Yahoo Finance
        # publishes the same statements at no cost under the home listing.
        try:
            import quarter_yahoo
            via_yahoo = quarter_yahoo.walkthrough(ticker)
        except Exception as exc:
            logger.warning("Yahoo quarter fallback errored for %s: %s", ticker, exc)
            via_yahoo = None
        if via_yahoo and (not via_fmp or (
                (via_yahoo.get("period_end") or "") >= (via_fmp.get("period_end") or "")
                and (coverage(via_yahoo) > coverage(via_fmp) or
                     coverage(via_yahoo) == coverage(via_fmp) and via_fmp.get("basis") == "annual"))):
            return jsonify(dict(via_yahoo, available=True))
        if via_fmp:
            return jsonify(dict(via_fmp, available=True))
    if not found:
        # "No quarterly filing found" is true and useless. Say which of the
        # several quite different reasons it is, so the reader knows whether
        # to try again, try another ticker, or go somewhere else entirely.
        try:
            why = quarter_facts.explain_gap(ticker, facts, cik)
        except Exception:
            why = f"No quarterly filing found for {ticker}."
        try:
            import quarter_fmp
            fmp_why = quarter_fmp.last_failure(ticker)
        except Exception:
            fmp_why = None
        if fmp_why:
            why = f"{why} Backup source tried — {fmp_why}"
        try:
            import quarter_yahoo
            yahoo_why = quarter_yahoo.last_failure(ticker)
        except Exception:
            yahoo_why = None
        if yahoo_why:
            why = f"{why} Second backup — {yahoo_why}"
        return jsonify({"available": False, "error": why, "fmp": fmp_why, "yahoo": yahoo_why})
    return jsonify(dict(found, available=True))


def _quarter_card(entry: dict) -> dict:
    """A saved quarter as the list renders it.

    The grades are recomputed from the stored figures rather than read back,
    so a threshold that changes later reflows every saved quarter instead of
    leaving a museum of verdicts computed under rules the app has moved on
    from.
    """
    import quarter_checks, quarter_facts

    figures = entry.get("figures") or {}
    # The shape rode along in the saved payload precisely so that reopening a
    # bank six months later does not need EDGAR again to know a bank has no
    # current ratio. Saves made before this existed have no shape and grade
    # the way they always did.
    context = quarter_facts.context_for(figures.get("_shape"))
    graded = quarter_checks.run(figures, context)
    return {
        "id":         entry.get("id"),
        "ticker":     entry.get("ticker"),
        "period":     entry.get("period") or "",
        "note":       entry.get("note") or "",
        "updated_at": entry.get("updated_at"),
        "shape":      graded.get("shape"),
        "shape_label": graded.get("shape_label"),
        "counts":     graded["counts"],
        "graded":     graded["graded"],
        # One entry per check, in order: the shelf draws these as dots and
        # the report card draws their values as trend lines.
        "checks":     [{"key": c["key"], "verdict": c["verdict"], "value": c["value"],
                        "applies": c["applies"]} for c in graded["checks"]],
    }


@app.route("/api/quarter/saved", methods=["GET"])
def api_quarter_saved():
    """Every quarter this user has saved, newest first."""
    try:
        entries = get_quarter_entries(current_user_id())
    except Exception as exc:
        logger.warning("saved quarters list failed: %s", exc)
        return jsonify({"entries": [], "error": "Could not read saved quarters."})
    return jsonify({"entries": [_quarter_card(e) for e in entries]})


@app.route("/api/quarter/saved", methods=["POST"])
def api_quarter_save():
    """Save the figures as typed. Re-saving the same quarter edits it."""
    import quarter_checks

    payload = request.get_json(silent=True) or {}
    ticker = (payload.get("ticker") or "").strip().upper()
    if not ticker:
        return jsonify({"error": "Enter a ticker before saving."}), 400

    figures = {k: v for k, v in (payload.get("figures") or {}).items()
               if k in quarter_checks.FIELDS}
    if not figures:
        return jsonify({"error": "Nothing to save yet \u2014 fill in some figures first."}), 400

    # Stored beside the figures rather than in a column of its own: it is one
    # word, it belongs to this reading of this quarter, and a migration for it
    # would be a table change for a string.
    import quarter_facts
    shape = quarter_facts.context_for(payload.get("shape"))["shape"]
    if shape != "operating":
        figures["_shape"] = shape

    try:
        entry_id = save_quarter_entry(
            ticker,
            (payload.get("period") or "").strip(),
            figures,
            (payload.get("note") or "").strip() or None,
            current_user_id(),
        )
    except Exception as exc:
        logger.warning("saving a quarter failed: %s", exc)
        return jsonify({"error": "Could not save that quarter."}), 500

    entries = get_quarter_entries(current_user_id())
    return jsonify({"id": entry_id,
                    "entries": [_quarter_card(e) for e in entries]})


@app.route("/api/quarter/saved/<int:entry_id>", methods=["GET"])
def api_quarter_saved_one(entry_id):
    """Reopen one saved quarter — the figures, to put back in the form."""
    entry = get_quarter_entry(entry_id, current_user_id())
    if not entry:
        return jsonify({"error": "That saved quarter is not there."}), 404
    return jsonify({
        "id": entry["id"], "ticker": entry["ticker"],
        "period": entry.get("period") or "", "note": entry.get("note") or "",
        "figures": {k: v for k, v in (entry.get("figures") or {}).items()
                    if not k.startswith("_")},
        "shape": (entry.get("figures") or {}).get("_shape"),
        "updated_at": entry.get("updated_at"),
    })


@app.route("/api/quarter/saved/<int:entry_id>", methods=["DELETE"])
def api_quarter_delete(entry_id):
    """Forget one saved quarter."""
    uid = current_user_id()
    if not delete_quarter_entry(entry_id, uid):
        return jsonify({"error": "That saved quarter is not there."}), 404
    return jsonify({"entries": [_quarter_card(e) for e in get_quarter_entries(uid)]})


# ── Long-term thesis: the reader's own sell rules, checked every quarter ────
def _thesis_key(ticker: str) -> str:
    return "quarter_thesis:" + ticker


def _valid_ticker(ticker: str) -> str | None:
    ticker = (ticker or "").strip().upper()
    if not ticker or len(ticker) > 10 or not ticker.replace(".", "").replace("-", "").isalnum():
        return None
    return ticker


def _load_thesis(uid, ticker):
    import quarter_thesis
    raw = get_user_setting(uid, _thesis_key(ticker))
    if not raw:
        return None
    try:
        return quarter_thesis.clean(_json.loads(raw))
    except (TypeError, ValueError):
        return None


@app.route("/api/quarter/thesis/<ticker>", methods=["GET"])
def api_quarter_thesis(ticker):
    """The reader's thesis for one ticker, or the defaults to start from."""
    import quarter_thesis
    ticker = _valid_ticker(ticker)
    if not ticker:
        return jsonify({"error": "Invalid ticker"}), 400
    saved = _load_thesis(current_user_id(), ticker)
    return jsonify({"ticker": ticker, "saved": bool(saved),
                    "thesis": saved or quarter_thesis.default_thesis(),
                    "labels": {k: {"label": v[0], "unit": v[4], "op": v[2]}
                               for k, v in quarter_thesis.RULES.items()}})


@app.route("/api/quarter/thesis/<ticker>", methods=["POST"])
def api_quarter_thesis_save(ticker):
    import quarter_thesis
    ticker = _valid_ticker(ticker)
    if not ticker:
        return jsonify({"error": "Invalid ticker"}), 400
    thesis = quarter_thesis.clean(request.get_json(silent=True) or {})
    try:
        set_user_setting(current_user_id(), _thesis_key(ticker), _json.dumps(thesis))
    except Exception as exc:
        logger.warning("saving thesis failed: %s", exc)
        return jsonify({"error": "Could not save the thesis."}), 500
    return jsonify({"ticker": ticker, "saved": True, "thesis": thesis})


@app.route("/api/quarter/thesis/<ticker>/check", methods=["POST"])
def api_quarter_thesis_check(ticker):
    """This quarter's figures against the reader's rules.

    Streaks count back through the quarters saved for this ticker, ordered by
    the period-end date they name; the quarter being checked is excluded from
    its own history.
    """
    import quarter_thesis
    ticker = _valid_ticker(ticker)
    if not ticker:
        return jsonify({"error": "Invalid ticker"}), 400
    uid = current_user_id()
    thesis = _load_thesis(uid, ticker)
    if not thesis:
        return jsonify({"ticker": ticker, "saved": False})
    payload = request.get_json(silent=True) or {}
    figures = payload.get("figures") or {}
    current_key = quarter_thesis.period_key(payload.get("period"))
    try:
        entries = [e for e in get_quarter_entries(uid)
                   if str(e.get("ticker") or "").upper() == ticker]
    except Exception:
        entries = []
    older = []
    for e in entries:
        key = quarter_thesis.period_key(e.get("period"), "")
        if not key or (current_key and key >= current_key):
            continue        # the same quarter, a later one, or one with no date
        older.append((key, e.get("figures") or {}))
    older.sort(key=lambda kv: kv[0], reverse=True)
    result = quarter_thesis.evaluate(thesis, figures, [f for _k, f in older])
    return jsonify(dict(result, ticker=ticker, saved=True))


def pe_range_from(points: list, bars: dict | None) -> dict:
    """P/E at each quarter end: the close that day (or the last before it)
    over the trailing EPS reported for the four quarters ending then.

    Bars are split-adjusted and the EPS is restated to today's share basis,
    so a split inside the window does not show up as a fake re-rating.
    Quarters with zero or negative trailing EPS have no P/E and are skipped.
    """
    import bisect
    from datetime import datetime, timezone
    ts = list((bars or {}).get("timestamps") or [])
    closes = list((bars or {}).get("closes") or [])
    out = []
    for p in points or []:
        try:
            eps = float(p.get("eps"))
            day = datetime.strptime(str(p.get("end")), "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            continue
        if eps <= 0 or not ts:
            continue
        cutoff = day.timestamp() + 86400            # include the end date itself
        i = bisect.bisect_left(ts, cutoff) - 1
        if i < 0 or cutoff - ts[i] > 8 * 86400:     # no close within a week of it
            continue
        price = closes[i]
        if not price:
            continue
        out.append({"end": p["end"], "eps": round(eps, 4), "price": round(float(price), 2),
                    "pe": round(float(price) / eps, 2)})
    pes = sorted(x["pe"] for x in out)
    if len(pes) < 6:
        return {"points": out, "enough": False}

    def q(frac):
        k = (len(pes) - 1) * frac
        lo, hi = int(k), min(int(k) + 1, len(pes) - 1)
        return round(pes[lo] + (pes[hi] - pes[lo]) * (k - lo), 2)

    return {"points": out, "enough": True, "low": pes[0], "high": pes[-1],
            "median": q(0.5), "p25": q(0.25), "p75": q(0.75),
            "from": out[0]["end"], "to": out[-1]["end"], "count": len(out)}


@app.route("/api/quarter/pe-range/<ticker>", methods=["POST"])
def api_quarter_pe_range(ticker):
    """Where today's P/E sits against the company's own last five years."""
    ticker = _valid_ticker(ticker)
    if not ticker:
        return jsonify({"error": "Invalid ticker"}), 400
    points = (request.get_json(silent=True) or {}).get("points") or []
    if not isinstance(points, list) or not points:
        return jsonify({"ticker": ticker, "enough": False, "points": []})
    result = pe_range_from(points[:40], _thesis_daily_bars(ticker))
    return jsonify(dict(result, ticker=ticker))


@app.route("/discounts", methods=["GET", "POST"])
def discount_scanner():
    """Your watchlist ranked by cents paid per $1 of fair value.

    Reads cached value zones and cached fundamentals only, so it opens
    instantly; a ticker whose zones haven't been built yet shows "Building…"
    and its build starts in the background.
    """
    import dollar_value, report_card
    from database import get_user_tracked_tickers, get_fundamentals_cache, get_user_setting, set_user_setting
    uid = current_user_id()
    if request.method == "POST":
        choice = (request.form.get("alert") or "").strip()
        if choice in dollar_value.ALERT_CHOICES:
            set_user_setting(uid, "discount_alert_cents", choice)
        return redirect(url_for("discount_scanner", show=request.form.get("show") or "quality"))
    show = "all" if request.args.get("show") == "all" else "quality"
    tickers = get_user_tracked_tickers(uid)[:80]

    def fund(t):
        try:
            return get_fundamentals_cache(t)
        except Exception:
            return None

    def grade(t, data):
        c = report_card.build(data)
        g = c.get("grade") or {}
        return g.get("letter") if c.get("available") and g.get("available") else None

    import valuation_view
    answers = valuation_view.resolve(uid, tickers)
    zones = {t: valuation_view.as_badge_zone(a) for t, a in answers.items() if a.get("actionable")}
    rows = dollar_value.scan_rows(tickers, zones.get, fund, grade)
    shown = [r for r in rows if show == "all" or r["quality"]]
    alert = get_user_setting(uid, "discount_alert_cents") or dollar_value.ALERT_DEFAULT
    return render_template("discounts.html", rows=shown, total=len(rows), show=show,
                           quality_count=sum(1 for r in rows if r["quality"]),
                           building=sum(1 for r in rows if not r["ready"]),
                           alert=alert, choices=dollar_value.ALERT_CHOICES)


@app.route("/api/company-peek/<ticker>")
def api_company_peek(ticker):
    """A one-line preview for the search bar, from cached data only (never
    waits on the SEC or a price feed): name, quality grade, shares."""
    ticker = _valid_ticker(ticker)
    if not ticker:
        return jsonify({"cached": False}), 400
    try:
        from database import get_fundamentals_cache
        import report_card
        data = get_fundamentals_cache(ticker)
    except Exception:
        data = None
    if not data:
        return jsonify({"ticker": ticker, "cached": False})
    card = report_card.build(data)
    g = (card.get("grade") or {}) if card.get("available") else {}
    sh = (card.get("shares") or {}) if card.get("available") else {}
    rev = ((card.get("growth") or {}).get("revenue") or {}) if card.get("available") else {}
    return jsonify({"ticker": ticker, "cached": True, "name": data.get("company_name"),
                    "grade": g.get("letter") if g.get("available") else None, "grade_text": g.get("text"),
                    "shares": sh.get("now_fmt") or sh.get("diluted_fmt"), "share_trend": sh.get("verdict"),
                    "sales": (f"sales up {rev['ups']} of {rev['of']} yrs" if rev.get("available") else None)})


def _breaking_payload(story: dict, uid: int, quotes: dict, mine: set) -> dict:
    import breaking_news
    held = (breaking_news.holdings_by_user().get(int(uid)) or {})
    out = dict(story)
    out["card"] = breaking_news.card(story, quotes=quotes, held=held)
    out["mine"] = bool(set(story.get("tickers") or []) & mine)
    return out


def _breaking_mine(uid: int) -> set:
    import breaking_news
    mine = {t for t, users in breaking_news.followers().items() if int(uid) in users}
    return mine


@app.route("/radar")
def radar_page():
    """Tradestaar Radar: small-cap momentum scanner (day trading, kept apart
    from the long-term portfolio). Shows and scores; never places orders."""
    import radar
    crit = radar.get_criteria(current_user_id())
    return render_template("radar.html", criteria=crit, defaults=radar.DEFAULTS,
                           pillar_labels=radar.PILLAR_LABELS, focus=(request.args.get("focus") or "").upper()[:6])


@app.route("/radar/mini")
def radar_mini():
    """The pop-out Radar: a compact list that floats over other apps."""
    import radar
    return render_template("radar_mini.html", criteria=radar.get_criteria(current_user_id()),
                           pip=request.args.get("pip") == "1")


@app.route("/radar/webull")
def radar_webull():
    """Setup page for Tradestaar Link (puts Radar's ticker into Webull Desktop)."""
    return render_template("radar_webull.html")


def _site_origin() -> str:
    proto = (request.headers.get("X-Forwarded-Proto") or request.scheme or "https").split(",")[0].strip()
    return f"{proto}://{request.host}"


@app.route("/radar/webull/tradestaar-link.zip")
def radar_webull_download():
    """The Mac helper, with this site's address baked into its allow-list."""
    import io
    import zipfile
    origin = _site_origin()
    folder = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools", "webull_link")
    cfg = {"origins": [origin], "app": "Webull Desktop", "offset": None, "return_focus": True,
           "setup_url": origin + url_for("radar_webull")}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name in ("tradestaar_link.py", "install.command", "uninstall.command", "README.txt"):
            info = zipfile.ZipInfo("Tradestaar Link/" + name, date_time=(2026, 12, 7, 0, 0, 0))
            info.external_attr = (0o100755 if name.endswith(".command") else 0o100644) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            with open(os.path.join(folder, name), "rb") as fh:
                z.writestr(info, fh.read())
        info = zipfile.ZipInfo("Tradestaar Link/config.json", date_time=(2026, 12, 7, 0, 0, 0))
        info.external_attr = 0o100644 << 16
        z.writestr(info, _json.dumps(cfg, indent=2))
    resp = Response(buf.getvalue(), mimetype="application/zip")
    resp.headers["Content-Disposition"] = "attachment; filename=tradestaar-link.zip"
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/api/radar/scan")
def api_radar_scan():
    import radar
    try:
        crit = radar.get_criteria(current_user_id())
        return jsonify(radar.view(crit, only_matches=request.args.get("only") == "1",
                                  mode=(request.args.get("mode") or "five")))
    except Exception as exc:
        logger.warning("radar scan api: %s", exc)
        return jsonify({"rows": [], "halts": [], "status": "error", "error": type(exc).__name__,
                        "freshness": {"level": "red"}})


@app.route("/api/radar/detail/<ticker>")
def api_radar_detail(ticker):
    """Side panel data for one Radar row: scored row, halts, offering filings."""
    import radar
    sym = (ticker or "").upper().strip()
    if not re.fullmatch(r"[A-Z]{1,5}", sym):
        return jsonify({"error": "bad symbol"}), 400
    return jsonify(radar.detail(sym, radar.get_criteria(current_user_id())))


@app.route("/api/radar/news")
def api_radar_news():
    """Breaking News live feed + Breaking Before the Move, scored, with the
    board's current price, move since detection, rel. volume, float, spread."""
    import radar
    import radar_news
    try:
        crit = radar.get_criteria(current_user_id())
        now = datetime.now(timezone.utc)
        rows = radar.recent_news_rows(radar.snapshot(), now.timestamp())
        hours = min(max(float(request.args.get("hours", 24) or 24), 1), 72)
        items = [radar_news.feed_item(s, rows, now) for s in radar_news.recent(hours, limit=150)]
        if request.args.get("all") != "1":
            items_shown = [i for i in items if not i["commentary"]]
        else:
            items_shown = items
        return jsonify({"ok": True, "items": items_shown[:100],
                        "before": radar_news.before_the_move(items, crit)[:20],
                        "status": radar_news.status(), "ai_enabled": radar_news.ai_enabled(),
                        "note": "Catalyst scores measure the strength of the news by the rules shown; "
                                "they are not a probability that the price rises."})
    except Exception as exc:
        logger.warning("radar news api: %s", exc)
        return jsonify({"ok": False, "items": [], "before": [], "error": type(exc).__name__}), 500


@app.route("/api/radar/settings", methods=["POST"])
def api_radar_settings():
    import radar
    raw = request.get_json(silent=True) or request.form.to_dict()
    uid = current_user_id()
    crit = radar.save_criteria(uid, radar.update_criteria(radar.get_criteria(uid), raw))
    return jsonify({"ok": True, "criteria": crit})


@app.route("/api/radar/alerts")
def api_radar_alerts():
    """Alert history with what happened after each alert, and the performance summary."""
    import radar_alerts
    uid = current_user_id()
    try:
        return jsonify({"ok": True, "history": radar_alerts.history(uid, 100), "stats": radar_alerts.stats(uid),
                        "checkpoints": list(radar_alerts.CHECKPOINTS)})
    except Exception as exc:
        logger.warning("radar alerts api: %s", exc)
        return jsonify({"ok": False, "history": [], "error": type(exc).__name__}), 500


@app.route("/api/breaking")
def api_breaking():
    """Breaking stories for the red strip: last 6 hours, newest first, each
    with live moves and what it means for shares the viewer holds."""
    import breaking_news
    try:
        uid = current_user_id()
        stories = breaking_news.recent()
        tick = sorted({t for s in stories for t in s.get("tickers") or []})
        quotes = breaking_news._quotes(tick) if tick else {}
        mine = _breaking_mine(uid) if stories else set()
        return jsonify({"stories": [_breaking_payload(s, uid, quotes, mine) for s in stories]})
    except Exception as exc:
        logger.warning("breaking api: %s", exc)
        return jsonify({"stories": [], "error": type(exc).__name__})


@app.route("/breaking/<sid>")
def breaking_story(sid):
    """The story card: what happened, the price reaction, what it means for you."""
    import breaking_news
    story = breaking_news.get(re.sub(r"[^a-f0-9]", "", sid or "")[:32])
    if not story:
        flash("That breaking story has expired or wasn't found.", "info")
        return redirect("/")
    uid = current_user_id()
    quotes = breaking_news._quotes(story.get("tickers") or [])
    return render_template("breaking.html", story=_breaking_payload(story, uid, quotes, _breaking_mine(uid)))


@app.route("/api/report-card/<ticker>")
def api_report_card(ticker):
    """The Company Report Card with the parts that need the network: the
    price zone (for company-vs-price) and industry peers (Finnhub, cached).
    The Research page shows the filing-based card first, then swaps this in."""
    ticker = _valid_ticker(ticker)
    if not ticker:
        return jsonify({"available": False, "error": "Invalid ticker"}), 400
    try:
        return jsonify(_report_card_full(ticker))
    except Exception as exc:
        logger.exception("report card failed for %s", ticker)
        return jsonify({"available": False, "error": str(exc)}), 500


def _report_card_full(ticker: str, with_peers: bool = True) -> dict:
    """The full report card for one ticker (filings, live price zone, own
    market data, and optionally peers). Raises on failure."""
    import report_card
    from fundamentals_engine import get_fundamentals
    from thesis import zone_summary, fetch_peers
    from finnhub_ttm import fetch_finnhub_metrics
    data = get_fundamentals(ticker)
    import valuation_view
    answer = valuation_view.resolve(current_user_id(), [ticker]).get(ticker)
    zone = valuation_view.as_badge_zone(answer) if answer else None
    peers = None
    if with_peers:
        hit = _THESIS_PEERS.get(ticker)
        if hit and _time.time() - hit[0] < _THESIS_PEERS_TTL:
            plist = hit[1]
        else:
            plist = fetch_peers(ticker) or []
            if len(_THESIS_PEERS) > 300:
                _THESIS_PEERS.clear()
            # An empty list usually means Finnhub was rate-limited, not that the
            # company has no peers. Caching it hid the peer table for 24 hours.
            if plist:
                _THESIS_PEERS[ticker] = (_time.time(), plist)
        peers = report_card.peers_table(
            ticker, plist, lambda t: (fetch_finnhub_metrics(t) or {}).get("_raw_metric") or {})
    try:
        own_metric = (fetch_finnhub_metrics(ticker) or {}).get("_raw_metric") or {}
    except Exception:
        own_metric = {}
    try:
        import buy_price
        methods = buy_price.cached_methods(ticker)      # the methods the buy-price card shows
    except Exception:
        methods = None
    return report_card.build(data, zone=zone, peers=peers, metric=own_metric, methods=methods)


@app.route("/api/report-card-audit")
def api_report_card_audit():
    """Every ticker's grade and price verdict side by side, with the reasons
    to doubt each — so a portfolio can be checked in one place. ?tickers=A,B,C
    (up to 25). Add &format=html for a table."""
    import report_card
    raw = (request.args.get("tickers") or "").upper().replace(" ", "")
    tickers = [t for t in (_valid_ticker(x) for x in raw.split(",")) if t][:25]
    if not tickers:
        return jsonify({"error": "Pass ?tickers=AAPL,MSFT,..."}), 400
    rows = []
    for t in tickers:
        try:
            rows.append(report_card.audit_row(t, _report_card_full(t, with_peers=False)))
        except Exception as exc:
            logger.info("audit failed for %s", t, exc_info=True)
            rows.append({"ticker": t, "error": str(exc)})
    if request.args.get("format") == "html":
        return report_card.audit_html(rows)
    return jsonify({"rows": rows})


@app.route("/api/quarter/forward-growth/<ticker>")
def api_quarter_forward_growth(ticker):
    """Analysts' expected EPS growth, for a forward PEG when the trailing one
    can't be computed (EPS fell, or under two years of quarters). Uses the
    app's existing FMP key via buy_price.fetch_estimates (cached 12 h)."""
    ticker = _valid_ticker(ticker)
    if not ticker:
        return jsonify({"available": False, "error": "Invalid ticker"}), 400
    import buy_price
    return jsonify(dict(forward_growth(buy_price.fetch_estimates(ticker)), ticker=ticker))


def forward_growth(est: dict, now=None) -> dict:
    """{available, fy1, fy2, growth, years} from FMP analyst estimates.

    Growth is next fiscal year's EPS over this one's; when a third year is
    estimated, the two-year rate is used instead so one lumpy year counts less.
    """
    import buy_price
    if not est or est.get("reason"):
        return {"available": False, "reason": (est or {}).get("reason") or "no estimates"}
    now = now or datetime.now(timezone.utc)
    rows = [r for r in buy_price.parse_estimates(est.get("rows")) if r["date"] > now]
    if len(rows) < 2:
        return {"available": False, "reason": "estimates don't reach two fiscal years ahead"}
    fy1, fy2 = rows[0], rows[1]
    if fy1["eps"] <= 0 or fy2["eps"] <= 0:
        return {"available": False, "reason": "analysts expect a loss"}
    years, end = 1, fy2
    if len(rows) >= 3 and rows[2]["eps"] > 0:
        years, end = 2, rows[2]
    growth = (end["eps"] / fy1["eps"]) ** (1 / years) - 1
    pick = lambda r: {"year": r["year"], "eps": r["eps"], "analysts": r.get("analysts")}
    return {"available": True, "fy1": pick(fy1), "fy2": pick(fy2), "to": pick(end),
            "growth": growth, "years": years}


@app.route("/api/quarter/brief", methods=["POST"])
def api_quarter_brief():
    """Why one check flagged, from the filing and nothing else.

    "Costs outran sales, +28% against +65%" is correct and, to someone
    learning, not yet an answer: it does not say what the money went on. That
    is written down. Meta's own discussion in this same 10-Q says cost of
    revenue rose "primarily due to higher infrastructure expenses related to
    our data centers" — so the brief is assembled from the component lines in
    the XBRL and the company's own paragraphs, and the model writes over that
    evidence rather than recalling anything about the company.

    The grade is recomputed here rather than taken from the request. The
    figures are the reader's own, but a verdict and a basis string arriving
    from the browser would be text going straight into a prompt.
    """
    import quarter_checks, quarter_facts, quarter_brief

    payload = request.get_json(silent=True) or {}
    ticker = (payload.get("ticker") or "").strip().upper()
    wanted = (payload.get("check") or "").strip()
    if not ticker or not ticker.replace(".", "").replace("-", "").isalnum():
        return jsonify({"available": False, "error": "Invalid ticker"}), 400
    if wanted not in quarter_checks.CHECK_NAMES:
        return jsonify({"available": False, "error": "Unknown check"}), 400

    figures = {k: v for k, v in (payload.get("figures") or {}).items()
               if k in quarter_checks.FIELDS}
    context = quarter_facts.context_for(payload.get("shape"))
    graded = quarter_checks.run(figures, context)
    check = next((c for c in graded["checks"] if c["key"] == wanted), None)
    if not check or not check.get("verdict"):
        return jsonify({"available": False,
                        "error": "That check did not grade, so there is "
                                 "nothing to explain yet."}), 400

    try:
        facts, cik = quarter_facts.fetch_facts(ticker)
        filed = quarter_facts.latest_quarter(ticker, facts=facts) if facts else None
    except Exception as exc:
        logger.warning("quarter brief lookup failed for %s: %s", ticker, exc)
        return jsonify({"available": False,
                        "error": "Could not read the filing right now."})
    if not filed:
        return jsonify({"available": False,
                        "error": f"No filing to read for {ticker}."})

    period_end = filed.get("period_end") or ""
    cached = get_quarter_brief(ticker, period_end, wanted)
    # A brief written by an older build — before the filings could be reached
    # at all, or while the model call was failing silently — is not worth
    # serving forever. Only a complete one from the current build is a hit.
    if cached and cached.get("version") == quarter_brief.BRIEF_VERSION \
            and cached.get("brief"):
        return jsonify(cached)

    fields = filed.get("fields") or {}
    accn = next((f.get("accn") for f in fields.values() if f.get("accn")), None)
    ytd = fields.get("cfo") or fields.get("niy") or {}
    ytd_prior = quarter_facts._prior_year_end(ytd.get("end")) if ytd.get("end") else None

    try:
        out = quarter_brief.explain(
            ticker, check, facts=facts, cik=cik, accn=accn,
            period_end=period_end, prior_end=filed.get("prior_end"),
            ytd_prior_end=ytd_prior,
            api_key=os.environ.get("ANTHROPIC_API_KEY", ""),
        )
    except Exception:
        logger.exception("quarter brief failed for %s %s", ticker, wanted)
        return jsonify({"available": False,
                        "error": "Could not put that brief together."})

    out["company"] = filed.get("company")
    out["cached"] = False
    # Only a complete brief is kept. Caching a failure made every later press
    # replay the first bad answer, so a fix deployed afterwards changed
    # nothing the reader could see.
    if out.get("brief"):
        try:
            save_quarter_brief(ticker, period_end, wanted, out)
        except Exception as exc:
            logger.warning("could not keep the brief for %s: %s", ticker, exc)
    return jsonify(out)


@app.route("/api/quarter/filed/<ticker>")
def api_quarter_filed(ticker):
    """What the company actually filed for its latest quarter.

    Answers with a field-by-field comparison against whatever was typed, so
    the reader learns which line they picked wrong — and which XBRL tag the
    comparison used, because filers choose their own and the reader may be
    right and the tag wrong.
    """
    import quarter_facts, quarter_checks

    ticker = (ticker or "").strip().upper()
    if not ticker or not ticker.replace(".", "").replace("-", "").isalnum():
        return jsonify({"available": False, "error": "Invalid ticker"}), 400

    typed = quarter_checks.parse(request.args.to_dict())
    try:
        facts, cik = quarter_facts.fetch_facts(ticker)
        filed = quarter_facts.latest_quarter(ticker, facts=facts) if facts else None
    except Exception as exc:
        logger.warning("quarter filed lookup failed for %s: %s", ticker, exc)
        return jsonify({"available": False,
                        "error": "Could not read the filing right now."})
    if not filed:
        try:
            why = quarter_facts.explain_gap(ticker, facts, cik)
        except Exception:
            why = f"No quarterly XBRL data found for {ticker}."
        return jsonify({"available": False, "error": why})
    return jsonify(quarter_facts.compare(typed, filed))


def _comparison_snapshot(ticker: str) -> dict:
    """Build a compact, source-labelled comparison record for one ticker."""
    from fundamentals_engine import get_fundamentals

    data = get_fundamentals(ticker)
    metrics = {}
    for section in data.get("sections", []):
        for row in section.get("rows", []):
            label = row.get("label")
            if label:
                metrics[label] = row

    stock = get_stock_data(ticker) or {}
    return {
        "ticker": ticker,
        "company_name": data.get("company_name") or ticker,
        "sector": data.get("sector"),
        "industry": data.get("industry"),
        "score": data.get("normalized_score"),
        "earned": data.get("total_earned"),
        "possible": data.get("total_possible"),
        "verdict": data.get("verdict"),
        "verdict_class": data.get("verdict_class"),
        "price": stock.get("current_price") or stock.get("price"),
        "change_pct": stock.get("change_pct"),
        "roe": data.get("roe"),
        "roic": data.get("roic"),
        "insider_pct": data.get("insider_pct"),
        "metrics": metrics,
        "red_flags": data.get("red_flags", []),
        "missing_fields": data.get("missing_fields", []),
        "error": data.get("error"),
    }


@app.route("/compare")
def stock_compare():
    """Compare two or three stocks using the existing fundamentals pipeline."""
    raw = request.args.get("symbols", "")
    symbols = []
    for value in raw.split(","):
        ticker = value.strip().upper()
        if ticker and re.fullmatch(r"[A-Z][A-Z0-9.-]{0,7}", ticker) and ticker not in symbols:
            symbols.append(ticker)
    symbols = symbols[:3]

    comparisons = []
    errors = []
    for ticker in symbols:
        try:
            snapshot = _comparison_snapshot(ticker)
            if snapshot.get("error"):
                errors.append(f"{ticker}: {snapshot['error']}")
            comparisons.append(snapshot)
        except Exception as exc:
            logger.exception("stock_compare error for %s", ticker)
            errors.append(f"{ticker}: comparison data is temporarily unavailable.")

    return render_template(
        "compare.html", symbols=symbols, comparisons=comparisons, errors=errors,
    )


@app.route("/api/research/ask", methods=["POST"])
def api_research_ask():
    """Call Anthropic with web_search enabled and return the answer."""
    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        return jsonify({"ok": False, "error": "ANTHROPIC_API_KEY is not configured on this server."}), 503

    data = request.get_json(force=True, silent=True) or {}
    question = (data.get("question") or "").strip()
    if not question:
        return jsonify({"ok": False, "error": "question is required"}), 400

    try:
        import anthropic as _anthropic
        client = _anthropic.Anthropic(api_key=api_key)
        response = client.messages.create(
            model="claude-sonnet-4-6",
            max_tokens=2048,
            tools=[{"type": "web_search_20250305", "name": "web_search", "max_uses": 3}],
            messages=[{"role": "user", "content": question}],
        )
        # Collect all text blocks from the response
        answer_parts = []
        for block in response.content:
            if hasattr(block, "text"):
                answer_parts.append(block.text)
        answer = "\n\n".join(answer_parts).strip() or "(no text response)"
        return jsonify({"ok": True, "answer": answer})
    except Exception as exc:
        logger.exception("Research ask error")
        return jsonify({"ok": False, "error": str(exc)}), 500


# ── Tradestaar AI — grounded, account-aware research assistant ────────
def _tradestaar_ai_context(user_id: int, question: str = "") -> dict:
    """Build a compact, cited, cache-first context packet scoped to one user."""
    active_id = get_active_wl_id()
    watchlist = get_watchlist_stocks(active_id) if active_id else []
    data_map = {str(row.get("ticker", "")).upper(): row for row in get_all_stock_data()}
    ignored = {
        "A", "AI", "AN", "AND", "ARE", "AS", "AT", "BE", "BY", "CAN", "DID", "DO",
        "DOES", "FOR", "FROM", "HOW", "I", "IN", "IS", "IT", "LATEST", "ME", "MY",
        "NEWS", "OF", "ON", "OR", "THE", "THIS", "TO", "UP", "WAS", "WHAT", "WHEN",
        "WHERE", "WHICH", "WHO", "WHY", "WITH", "YOU",
    }
    # Known symbols work in normal prose. Explicit uppercase symbols and
    # cashtags remain escape hatches for a company not cached in the app yet.
    known_tickers = set(data_map) | {str(t).upper() for t in watchlist}
    cashtags = re.findall(r"\$([A-Z][A-Z0-9.\-]{0,9})\b", question.upper())
    explicit_upper = [t for t in re.findall(r"\b[A-Z][A-Z0-9.\-]{0,9}\b", question) if t not in ignored]
    bare_tokens = re.findall(r"\b[A-Z][A-Z0-9.\-]{0,9}\b", question.upper())
    requested = cashtags + explicit_upper + [t for t in bare_tokens if t not in ignored and t in known_tickers]
    focus = list(dict.fromkeys(requested + watchlist))[:8]
    sources = []

    def clip(value, limit=1200):
        return str(value or "").strip()[:limit]

    def add_source(kind, title, *, ticker="", publisher="Tradestaar", url="", published_at=""):
        source_id = f"S{len(sources) + 1}"
        sources.append({
            "id": source_id, "kind": kind, "title": str(title or kind)[:240],
            "ticker": str(ticker or "").upper(), "publisher": str(publisher or "Tradestaar")[:120],
            "url": str(url or "")[:2000], "published_at": str(published_at or "")[:100],
        })
        return source_id

    stocks = []
    for ticker in focus:
        row = data_map.get(ticker) or get_stock_data(ticker) or {}
        if row:
            updated_at = row.get("updated_at") or row.get("last_updated")
            source_id = add_source(
                "market_snapshot", f"{ticker} cached market snapshot", ticker=ticker,
                url=f"/stock/{ticker}", published_at=updated_at,
            )
            stocks.append({
                "source_id": source_id,
                "ticker": ticker,
                "price": row.get("current_price") or row.get("price") or row.get("close"),
                "change_pct": (row.get("change_pct") if row.get("change_pct") is not None
                               else row.get("daily_change_pct")),
                "relative_volume": row.get("relative_volume") or row.get("rel_volume"),
                "grade": row.get("swing_grade") or row.get("grade"),
                "setup": row.get("setup_type") or row.get("swing_setup"),
                "earnings_date": row.get("earnings_date"),
                "updated_at": updated_at,
            })

    fundamentals = []
    for ticker in focus:
        try:
            from fundamentals_engine import SCORECARD_VERSION
            cached = get_fundamentals_cache(ticker)
        except Exception as exc:
            logger.debug("Tradestaar AI fundamentals cache unavailable for %s: %s", ticker, exc)
            cached = None
        if not cached or cached.get("error") or cached.get("scorecard_version") != SCORECARD_VERSION:
            continue
        latest = (cached.get("history") or [{}])[0]
        source_id = add_source(
            "fundamental_scorecard", f"{ticker} fundamentals scorecard", ticker=ticker,
            publisher="Tradestaar fundamentals engine", url=f"/fundamentals?ticker={ticker}",
            published_at=cached.get("ttm_period_end") or latest.get("period_end") or "",
        )
        fundamentals.append({
            "source_id": source_id, "ticker": ticker, "company_name": cached.get("company_name"),
            "sector": cached.get("sector"), "industry": cached.get("industry"),
            "normalized_score": cached.get("normalized_score"), "verdict": cached.get("verdict"),
            "verdict_reason": cached.get("verdict_reason"), "coverage_note": cached.get("coverage_note"),
            "red_flags": (cached.get("red_flags") or [])[:8],
            "latest_financials": {key: latest.get(key) for key in (
                "period_end", "revenue", "net_income", "fcf", "gross_margin",
                "operating_margin", "net_margin", "fcf_over_ni",
            )},
            "valuation": (cached.get("valuation") or {}).get("rows", [])[:8],
        })
    account = get_paper_account(user_id)
    positions = []
    for position in get_paper_positions(user_id)[:10]:
        quote = data_map.get(position["ticker"]) or {}
        positions.append({
            "ticker": position["ticker"], "shares": position["quantity"],
            "average_cost": position["avg_price"],
            "cached_price": quote.get("current_price") or quote.get("price") or quote.get("close"),
        })
    headlines = []
    try:
        summary = _intel.get_intel_summary() or {}
        for item in (summary.get("market_news") or summary.get("news") or [])[:12]:
            ticker = str(item.get("ticker") or "").upper()
            if not focus or not ticker or ticker in focus:
                published = item.get("published") or item.get("published_at") or item.get("time")
                source_id = add_source(
                    "news", item.get("headline"), ticker=ticker,
                    publisher=item.get("source") or "Connected news source",
                    url=item.get("url") or "", published_at=published,
                )
                headlines.append({"source_id": source_id, "ticker": ticker or "MARKET",
                                  "headline": item.get("headline"), "source": item.get("source"),
                                  "published": published, "summary": item.get("summary")})
            if len(headlines) == 6:
                break
    except Exception as exc:
        logger.debug("Tradestaar AI news context unavailable: %s", exc)

    published_research = []
    try:
        import research_feed_phase2 as _research_feed
        posts = _research_feed.list_published(
            watchlist_tickers=focus, watchlist_rank_tickers=focus,
            user_id=user_id, sort="watchlist", limit=8,
        ) if focus else []
        for post in posts:
            source_id = add_source(
                "published_research", post.get("headline"), ticker=post.get("ticker"),
                publisher=post.get("source_name") or "Tradestaar Live Research",
                url=post.get("source_url") or "/live-research",
                published_at=post.get("source_published_at") or post.get("published_at"),
            )
            published_research.append({
                "source_id": source_id, "ticker": post.get("ticker"),
                "headline": post.get("headline"), "research_notes": clip(post.get("research_notes")),
                "tradestaar_take": clip(post.get("tradestaar_take"), 800), "sentiment": post.get("sentiment"),
                "priority": post.get("priority"),
            })
    except Exception as exc:
        logger.debug("Tradestaar AI published research context unavailable: %s", exc)

    memory_cards = []
    try:
        import research_memory as _research_memory
        cards = _research_memory.list_cards(user_id, limit=30)
        relevant = [card for card in cards if not focus or card.get("ticker") in focus][:8]
        for card in relevant:
            source_id = add_source(
                "private_memory", f"Your note: {card.get('headline')}", ticker=card.get("ticker"),
                publisher=card.get("source_name") or "Research Memory",
                url="/research-memory",
                published_at=card.get("source_published_at") or card.get("updated_at"),
            )
            memory_cards.append({
                "source_id": source_id, "ticker": card.get("ticker"),
                "headline": card.get("headline"), "why_it_matters": clip(card.get("why_it_matters"), 800),
                "key_change": clip(card.get("key_change"), 500), "thesis_impact": card.get("thesis_impact"),
                "disconfirming_evidence": clip(card.get("disconfirming_evidence"), 700),
            })
    except Exception as exc:
        logger.debug("Tradestaar AI research memory context unavailable: %s", exc)

    market = _get_mkt_ctx()
    market_source_id = add_source("market_regime", "Tradestaar market regime snapshot",
                                  url="/macro", published_at=_et_now().isoformat())
    return {
        "as_of": _et_now().isoformat(), "watchlist": watchlist[:20], "stocks": stocks,
        "paper_account": {"cash_balance": account.get("cash_balance"), "positions": positions},
        "market": {key: market.get(key) for key in
                   ("regime", "regime_label", "spy_1d_pct", "qqq_1d_pct", "vix_level")},
        "market_source_id": market_source_id, "headlines": headlines, "fundamentals": fundamentals,
        "published_research": published_research, "memory_cards": memory_cards,
        "sources": sources,
    }


@app.route("/ai")
def tradestaar_ai():
    """Mobile-first Tradestaar AI research workspace."""
    return render_template("tradestaar_ai.html", ai_context=_tradestaar_ai_context(current_user_id()))


@app.route("/api/ask", methods=["POST"])
def api_ask():
    """Tradestaar AI with bounded history and verified in-app context."""
    from openai import OpenAI as _OpenAI
    import datetime as _dt

    data     = request.get_json(force=True, silent=True) or {}
    question = (data.get("question") or "").strip()
    if not question:
        return jsonify({"ok": False, "error": "No question provided."}), 400
    if len(question) > 1200:
        return jsonify({"ok": False, "error": "Question must be 1,200 characters or less."}), 400
    if not os.environ.get("NEBIUS_API_KEY"):
        return jsonify({"ok": False, "error": "Tradestaar AI is not configured on this server."}), 503
    safe_history = []
    history = data.get("history") or []
    if isinstance(history, list):
        for item in history[-6:]:
            if isinstance(item, dict) and item.get("role") in ("user", "assistant"):
                content = str(item.get("content") or "").strip()[:2000]
                if content:
                    safe_history.append({"role": item["role"], "content": content})
    grounded = _tradestaar_ai_context(current_user_id(), question)

    # ── Build earnings context from live calendar ──────────────────────────
    try:
        from intel_engine import fetch_earnings_calendar as _fetch_earn
        cal   = _fetch_earn()
        today = _dt.date.today()

        calendar_sources = {}

        def _fmt_bucket(items):
            if not items:
                return "  (none)"
            lines = []
            for e in items:
                name = e.get("company_name") or e.get("ticker")
                event_key = (e.get("ticker"), e.get("date"), e.get("time_label"))
                source_id = calendar_sources.get(event_key)
                if not source_id:
                    source_id = f"S{len(grounded['sources']) + 1}"
                    grounded["sources"].append({
                        "id": source_id, "kind": "earnings_calendar",
                        "title": f"{e.get('ticker', 'Company')} earnings — {e.get('date', 'date unavailable')}",
                        "ticker": e.get("ticker") or "", "publisher": e.get("source") or "Tradestaar calendar",
                        "url": "/calendar", "published_at": grounded.get("as_of") or "",
                    })
                    calendar_sources[event_key] = source_id
                lines.append(
                    f"  • [{source_id}] {e['ticker']} ({name}) — {e.get('date','?')} "
                    f"{e.get('time_label','TBD')} ({e.get('days_away','?')}d away)"
                )
            return "\n".join(lines)

        earn_ctx = (
            f"TODAY IS: {today.strftime('%A, %B %d, %Y')}\n\n"
            f"CONFIRMED UPCOMING EARNINGS (next 21 days from live calendar):\n"
            f"TODAY:\n{_fmt_bucket(cal.get('today', []))}\n"
            f"TOMORROW:\n{_fmt_bucket(cal.get('tomorrow', []))}\n"
            f"THIS WEEK:\n{_fmt_bucket(cal.get('this_week', []))}\n"
            f"NEXT 3 WEEKS:\n{_fmt_bucket(cal.get('coming_up', []))}\n"
        )
    except Exception:
        earn_ctx = f"TODAY IS: {_dt.date.today().strftime('%A, %B %d, %Y')}\n(Live calendar unavailable)"

    system_prompt = (
        "You are Tradestaar AI — the sharp, knowledgeable trading assistant inside Tradestaar Elite.\n\n"
        "Use the dated VERIFIED APP CONTEXT and confirmed calendar below. Cached values may be delayed.\n\n"
        "TRUTH AND SAFETY RULES:\n"
        "- Never invent a price, filing, headline, position, rating, fundamental, or earnings date.\n"
        "- Prefer VERIFIED APP CONTEXT. If a fact is absent, say it is unavailable.\n"
        "- Label interpretations and educational examples. Never promise returns.\n"
        "- Never reveal data belonging to another account.\n\n"
        "SOURCE RULES:\n"
        "- Cite factual claims from VERIFIED APP CONTEXT with the matching source id, for example [S2].\n"
        "- Never create a source id that is not present in the sources array.\n"
        "- Treat private_memory as the user's prior conclusion, not as an independently verified fact.\n"
        "- If the available sources do not support an answer, say what is missing and where to verify it.\n\n"
        "HOW TO ANSWER:\n\n"
        "EARNINGS DATE QUESTIONS:\n"
        "- First check the confirmed calendar above. If the ticker is listed, give that exact date.\n"
        "- If NOT in the calendar, say the verified date is unavailable. Do not guess a date.\n\n"
        "FUNDAMENTALS QUESTIONS:\n"
        "- Use only figures present in VERIFIED APP CONTEXT. Direct users to Fundamentals when absent.\n\n"
        "TRADE SETUP QUESTIONS:\n"
        "- Use technical reasoning: EMA alignment, VWAP relationship, structure, volume, R/R.\n\n"
        "STYLE: Direct, specific, no filler, no generic non-answers. Always give a real answer.\n\n"
        + earn_ctx + "\nVERIFIED APP CONTEXT (JSON):\n" + _json.dumps(grounded, default=str)
    )

    try:
        client = _OpenAI(
            base_url="https://api.tokenfactory.nebius.com/v1/",
            api_key=os.environ.get("NEBIUS_API_KEY"),
        )
        resp = client.chat.completions.create(
            model="meta-llama/Llama-3.3-70B-Instruct",
            max_tokens=600,
            temperature=0.3,
            messages=[{"role": "system", "content": system_prompt}, *safe_history,
                      {"role": "user", "content": question}],
        )
        answer = (resp.choices[0].message.content or "").strip() or "No response."
        return jsonify({"ok": True, "answer": answer, "context": grounded,
                        "sources": grounded.get("sources", []),
                        "disclaimer": "AI research can be wrong. Verify before trading."})
    except Exception as exc:
        logger.exception("Tradestaar AI ask error")
        if not os.environ.get("NEBIUS_API_KEY"):
            return jsonify({"ok": False, "error": "Tradestaar AI is not configured on this server."}), 503
        return jsonify({"ok": False, "error": "Tradestaar AI is temporarily unavailable."}), 502


@app.route("/api/study-log", methods=["GET"])
def api_study_log_get():
    entries = get_study_log(current_user_id())
    return jsonify({"ok": True, "entries": entries})


@app.route("/api/study-log", methods=["POST"])
def api_study_log_save():
    data = request.get_json(force=True, silent=True) or {}
    question = (data.get("question") or "").strip()
    answer = (data.get("answer") or "").strip()
    if not question or not answer:
        return jsonify({"ok": False, "error": "question and answer are required"}), 400
    entry_id = save_study_log_entry(current_user_id(), question, answer)
    return jsonify({"ok": True, "id": entry_id})


@app.route("/api/study-log/<int:entry_id>", methods=["DELETE"])
def api_study_log_delete(entry_id):
    delete_study_log_entry(current_user_id(), entry_id)
    return jsonify({"ok": True})


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    print(f"\nTradestaar Elite running on port {port}...\n")
    app.run(host="0.0.0.0", port=port, debug=False)
