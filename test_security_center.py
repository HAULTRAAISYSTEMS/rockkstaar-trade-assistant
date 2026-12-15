"""Phase 1 security: two-factor sign-in, audit log, data export, data health."""
import base64
import json
import os
import tempfile
import time

import pytest

import security_center as sec
import data_health as dh

RFC_SECRET = base64.b32encode(b"12345678901234567890").decode()


# ── TOTP math ───────────────────────────────────────────────────────────────
def test_totp_matches_the_rfc_6238_vector():
    # RFC 6238 appendix B, SHA-1, T = 59 s → 94287082 (8 digits) → last 6 = 287082
    assert sec.code_at(RFC_SECRET, 59 // 30) == "287082"
    assert sec.match_step(RFC_SECRET, "287 082", now=59) == 1


def test_codes_accept_one_step_of_clock_drift_only():
    now = 1_700_000_000
    step = int(now // 30)
    assert sec.match_step(RFC_SECRET, sec.code_at(RFC_SECRET, step - 1), now=now) == step - 1
    assert sec.match_step(RFC_SECRET, sec.code_at(RFC_SECRET, step + 1), now=now) == step + 1
    assert sec.match_step(RFC_SECRET, sec.code_at(RFC_SECRET, step - 3), now=now) is None
    assert sec.match_step(RFC_SECRET, "12345", now=now) is None


def test_provisioning_uri_and_secret_shape():
    s = sec.new_secret()
    assert len(s) == 32 and s.isalnum()
    uri = sec.provisioning_uri(s, "tim")
    assert uri.startswith("otpauth://totp/Tradestaar%20Elite%3Atim?secret=" + s)


# ── stored state, with a temporary database ─────────────────────────────────
@pytest.fixture
def db(monkeypatch):
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    import database
    monkeypatch.setattr(database, "DB_PATH", path, raising=False)
    if hasattr(database, "_DB_PATH"):
        monkeypatch.setattr(database, "_DB_PATH", path)
    monkeypatch.setenv("SECRET_KEY", "abcdefabcdefabcdefabcdef123456")
    database.init_db()
    uid = database.create_user("mfauser", "Testpass123!")
    yield database, uid
    os.unlink(path)


def _enable(uid, now=1_700_000_000):
    secret = sec.begin_setup(uid)
    codes = sec.confirm_setup(uid, sec.code_at(secret, int(now // 30)), now=now)
    return secret, codes


def test_setup_needs_a_valid_code_and_stores_the_secret_encrypted(db):
    database, uid = db
    secret = sec.begin_setup(uid)
    assert sec.confirm_setup(uid, "000000") is None and not sec.mfa_enabled(uid)
    codes = sec.confirm_setup(uid, sec.code_at(secret, sec.current_step()))
    assert sec.mfa_enabled(uid) and len(codes) == 10 and len(set(codes)) == 10
    raw = database.get_user_setting(uid, sec.MFA_KEY)
    assert secret not in raw and all(c not in raw for c in codes)      # encrypted secret, hashed codes


def test_a_code_cannot_be_replayed(db):
    _, uid = db
    now = 1_700_000_000
    secret, _ = _enable(uid, now)
    later = now + 60
    code = sec.code_at(secret, int(later // 30))
    assert sec.verify(uid, code, now=later) == "totp"
    assert sec.verify(uid, code, now=later) is None                     # same code again
    assert sec.verify(uid, sec.code_at(secret, int(now // 30)), now=later + 1) is None  # an older one


def test_backup_codes_work_once(db):
    _, uid = db
    _, codes = _enable(uid)
    assert sec.verify(uid, codes[0].upper().replace("-", " ")) == "backup"
    assert sec.verify(uid, codes[0]) is None and sec.backup_left(uid) == 9
    fresh = sec.regenerate_backup(uid)
    assert sec.verify(uid, codes[1]) is None and sec.verify(uid, fresh[0]) == "backup"


def test_disable_clears_the_secret(db):
    database, uid = db
    _enable(uid)
    sec.disable(uid)
    assert not sec.mfa_enabled(uid) and "secret" not in json.loads(database.get_user_setting(uid, sec.MFA_KEY))


def test_audit_log_is_per_user_and_removed_with_the_account(db):
    database, uid = db
    other = database.create_user("someoneelse", "Testpass123!")
    sec.audit(uid, "signin", ip="1.2.3.4")
    sec.audit(other, "signin_failed")
    log = sec.audit_log(uid)
    assert [e["event"] for e in log] == ["signin"] and log[0]["label"] == "Signed in"
    database.delete_user(uid)
    assert sec.audit_log(uid) == [] and len(sec.audit_log(other)) == 1


def test_export_has_the_users_data_and_no_secrets(db):
    database, uid = db
    other = database.create_user("someoneelse", "Testpass123!")
    database.set_user_setting(uid, "pref_show_24h", "1")
    database.set_user_setting(uid, "schwab_refresh_token", "SHOULD-NOT-LEAK")
    database.set_user_setting(other, "pref_show_24h", "0")
    _enable(uid)
    data = sec.export_data(uid)
    blob = json.dumps(data, default=str)
    assert data["account"]["username"] == "mfauser"
    assert "SHOULD-NOT-LEAK" not in blob and "password_hash" not in blob and sec.MFA_KEY not in blob
    keys = [r["key"] for r in data["tables"]["user_settings"]]
    assert "pref_show_24h" in keys and "schwab_refresh_token" not in keys
    assert all(r.get("user_id") == uid for rows in data["tables"].values() for r in rows if "user_id" in r)


# ── sign-in flow through the real app ───────────────────────────────────────
@pytest.fixture
def app_client(db, monkeypatch):
    import app as server
    import web_app  # noqa: F401
    monkeypatch.setitem(server.app.config, "WTF_CSRF_ENABLED", False)
    monkeypatch.setattr(server, "_refresh_on_signin", lambda _: None)
    return server.app.test_client(), db[1]


def test_password_alone_does_not_sign_in_when_two_factor_is_on(app_client):
    c, uid = app_client
    secret, codes = _enable(uid)
    r = c.post("/login", data={"username": "mfauser", "password": "Testpass123!"})
    assert r.status_code == 302 and r.headers["Location"].endswith("/login/verify")
    with c.session_transaction() as s:
        assert "user_id" not in s and s["mfa_pending"]["uid"] == uid
    bad = c.post("/login/verify", data={"code": "000000"})
    assert bad.status_code == 200 and b"match. Use the current" in bad.data
    ok = c.post("/login/verify", data={"code": sec.code_at(secret, sec.current_step())})
    assert ok.status_code == 302
    with c.session_transaction() as s:
        assert s["user_id"] == uid and "mfa_pending" not in s
    events = [e["event"] for e in sec.audit_log(uid)]
    assert "signin" in events and "mfa_challenge_failed" in events


def test_without_two_factor_sign_in_is_unchanged_and_logged(app_client):
    c, uid = app_client
    assert c.post("/login", data={"username": "mfauser", "password": "wrong"}).status_code == 200
    r = c.post("/login", data={"username": "mfauser", "password": "Testpass123!"})
    assert r.status_code == 302 and "/login/verify" not in r.headers["Location"]
    assert [e["event"] for e in sec.audit_log(uid)][:2] == ["signin", "signin_failed"]


def test_verify_step_expires(app_client):
    c, uid = app_client
    _enable(uid)
    with c.session_transaction() as s:
        s["mfa_pending"] = {"uid": uid, "remember": False, "next": "/", "at": time.time() - 600}
    r = c.post("/login/verify", data={"code": "123456"})
    assert r.status_code == 302 and "/login" in r.headers["Location"]


def test_security_page_setup_and_export(app_client):
    c, uid = app_client
    with c.session_transaction() as s:
        s["user_id"] = uid
        s["username"] = "mfauser"
    import app as server
    with c.session_transaction() as s:
        s["credential_stamp"] = server._credential_stamp(server.get_user_by_id(uid))
    page = c.post("/account/security", data={"action": "start"}).get_data(as_text=True)
    assert "otpauth://totp/" in page and "Turn on" in page
    secret = sec.pending_secret(uid)
    done = c.post("/account/security", data={"action": "confirm", "code": sec.code_at(secret, sec.current_step())})
    assert b"backup codes" in done.data and sec.mfa_enabled(uid)
    exp = c.get("/account/export")
    assert exp.status_code == 200 and "attachment" in exp.headers["Content-Disposition"]
    assert json.loads(exp.data)["account"]["username"] == "mfauser"
    assert "data_export" in [e["event"] for e in sec.audit_log(uid)]


# ── data health ─────────────────────────────────────────────────────────────
def test_provider_mapping_and_states():
    assert dh.provider_for("https://api.schwabapi.com/marketdata/v1/quotes") == "schwab"
    assert dh.provider_for("https://financialmodelingprep.com/api/v3/profile/AAPL") == "fmp"
    assert dh.provider_for("https://data.sec.gov/api/xbrl/companyfacts/x.json") == "sec"
    assert dh.provider_for("https://evil-sec.gov.example.com/") is None
    now = 1_000_000
    assert dh.classify(None, None, now) == "unused"
    assert dh.classify(now - 60, None, now) == "ok"
    assert dh.classify(now - 120, now - 60, now) == "degraded"
    assert dh.classify(None, now - 60, now) == "down"
    assert dh.classify(now - 7 * 3600, None, now) == "stale"


def test_http_hook_records_outcomes(db, monkeypatch):
    import requests
    dh.install()

    class FakeResp:
        status_code = 429
    monkeypatch.setattr(dh, "FLUSH_EVERY", 0)
    dh._state.clear()
    dh._observe("https://financialmodelingprep.com/api/v3/quote/AAPL", 429)
    dh._observe("https://financialmodelingprep.com/api/v3/quote/AAPL", 200)
    rows = {r["key"]: r for r in dh.status()}
    assert rows["fmp"]["rate_limited"] >= 1 and rows["fmp"]["state"] == "ok"
    assert rows["fred"]["state"] == "unused"
    assert getattr(requests.Session.send, "__name__", "") == "send"


def test_unreadable_two_factor_state_fails_closed(app_client, monkeypatch):
    c, uid = app_client
    def boom(_):
        raise RuntimeError("db down")
    monkeypatch.setattr(sec, "mfa_enabled", boom)
    r = c.post("/login", data={"username": "mfauser", "password": "Testpass123!"})
    assert r.status_code == 503
    with c.session_transaction() as s:
        assert "user_id" not in s


def test_signin_reconnects_after_timeout_and_still_requires_mfa(app_client, monkeypatch):
    import app as server
    import login_throttle

    c, uid = app_client
    _enable(uid)
    monkeypatch.setattr(server, "_is_production", True)
    connections = []
    read = login_throttle.recent_failures

    def interrupted(conn, scope, **kwargs):
        connections.append(conn)
        assert kwargs["strict"]
        if len(connections) == 1:
            raise TimeoutError("interrupted read")
        return read(conn, scope, **kwargs)

    monkeypatch.setattr(login_throttle, "recent_failures", interrupted)
    r = c.post("/login", data={"username": "mfauser", "password": "Testpass123!", "next": "/wealth"})
    assert len(connections) == 2 and connections[0] is not connections[1]
    assert r.status_code == 302 and r.location.endswith("/login/verify")
    with c.session_transaction() as session:
        assert "user_id" not in session
        assert session["mfa_pending"]["uid"] == uid
        assert session["mfa_pending"]["next"] == "/wealth"


def test_signin_rechecks_throttle_after_credential_read_error(app_client, monkeypatch):
    from unittest.mock import Mock
    import app as server
    import login_throttle

    c, _ = app_client
    attempts = Mock(side_effect=[[], [time.time()] * (login_throttle.FREE_ATTEMPTS + 1)])
    check = Mock(side_effect=ConnectionError("connection lost"))
    monkeypatch.setattr(login_throttle, "recent_failures", attempts)
    monkeypatch.setattr(server, "check_user_password", check)
    r = c.post("/login", data={"username": "mfauser", "password": "Testpass123!"})
    assert r.status_code == 429
    assert attempts.call_count == 2 and check.call_count == 1
    with c.session_transaction() as session:
        assert "user_id" not in session


@pytest.mark.parametrize("error,tries", [(TimeoutError(), 2), (ValueError(), 1)])
def test_signin_unavailable_stays_signed_out(app_client, monkeypatch, error, tries):
    from unittest.mock import Mock
    import app as server
    import login_throttle

    c, _ = app_client
    monkeypatch.setattr(server, "_is_production", True)
    attempts = Mock(side_effect=error)
    check = Mock()
    monkeypatch.setattr(login_throttle, "recent_failures", attempts)
    monkeypatch.setattr(server, "check_user_password", check)
    r = c.post("/login", data={"username": "mfauser", "password": "Testpass123!"})
    assert r.status_code == 503 and attempts.call_count == tries
    check.assert_not_called()
    with c.session_transaction() as session:
        assert "user_id" not in session
