"""Account security: two-factor sign-in, the audit log and the personal data export.

Two-factor sign-in uses time-based one-time codes (RFC 6238, the 6-digit codes
any authenticator app shows: Google Authenticator, Microsoft Authenticator,
1Password, Authy). It is built on the standard library — no new dependency —
and stores the shared secret encrypted (secret_box, the same key that
encrypts broker tokens). Each user also gets ten single-use backup codes,
stored only as salted hashes.

The audit log records security-relevant events per user (sign-ins and
failures, two-factor changes, password changes, exports, deletions). It is
private to the user it concerns and is removed with the account.

The export gives a user everything stored for them, as JSON, with secrets left
out: password hashes, broker tokens, the two-factor secret and backup codes.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import struct
import time
from datetime import datetime, timezone
from urllib.parse import quote

MFA_KEY = "security.mfa"
STEP = 30
DIGITS = 6
BACKUP_COUNT = 10
ISSUER = "Tradestaar Elite"

# ── TOTP (RFC 6238 / RFC 4226) ────────────────────────────────────────────


def new_secret() -> str:
    """A 160-bit base32 secret, the size authenticator apps expect."""
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _b32(secret: str) -> bytes:
    s = secret.strip().replace(" ", "").upper()
    return base64.b32decode(s + "=" * (-len(s) % 8))


def code_at(secret: str, step: int) -> str:
    mac = hmac.new(_b32(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    off = mac[-1] & 0x0F
    num = struct.unpack(">I", mac[off:off + 4])[0] & 0x7FFFFFFF
    return str(num % 10 ** DIGITS).zfill(DIGITS)


def current_step(now: float | None = None) -> int:
    return int((time.time() if now is None else now) // STEP)


def match_step(secret: str, code: str, now: float | None = None, window: int = 1) -> int | None:
    """The time step a code belongs to (±1 step for clock drift), or None."""
    code = "".join(ch for ch in str(code or "") if ch.isdigit())
    if len(code) != DIGITS:
        return None
    base = current_step(now)
    for step in range(base - window, base + window + 1):
        if hmac.compare_digest(code_at(secret, step), code):
            return step
    return None


def provisioning_uri(secret: str, username: str) -> str:
    """otpauth:// link — opens straight in an authenticator app on a phone."""
    label = quote(f"{ISSUER}:{username}")
    return (f"otpauth://totp/{label}?secret={secret}&issuer={quote(ISSUER)}"
            f"&algorithm=SHA1&digits={DIGITS}&period={STEP}")


# ── Backup codes ───────────────────────────────────────────────────────────


def new_backup_codes(n: int = BACKUP_COUNT) -> list[str]:
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"   # no 0/o, 1/l/i
    return ["".join(secrets.choice(alphabet) for _ in range(4)) + "-" +
            "".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(n)]


def _hash_code(code: str, salt: str) -> str:
    norm = "".join(ch for ch in code.lower() if ch.isalnum())
    return hashlib.sha256((salt + ":" + norm).encode()).hexdigest()


# ── Stored state (user_settings, one JSON value per user) ─────────────────


def _db():
    import database
    return database


def mfa_state(user_id: int) -> dict:
    raw = _db().get_user_setting(user_id, MFA_KEY)
    try:
        data = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        data = {}
    return data if isinstance(data, dict) else {}


def _save(user_id: int, data: dict) -> None:
    _db().set_user_setting(user_id, MFA_KEY, json.dumps(data))


def mfa_enabled(user_id: int) -> bool:
    return bool(mfa_state(user_id).get("enabled"))


def begin_setup(user_id: int) -> str:
    """Start (or restart) setup: a fresh secret, not yet active."""
    import secret_box
    secret = new_secret()
    state = mfa_state(user_id)
    if state.get("enabled"):
        raise ValueError("Two-factor sign-in is already on. Turn it off first to set up a new device.")
    _save(user_id, {"enabled": False, "pending": secret_box.encrypt(secret), "started": _now()})
    return secret


def pending_secret(user_id: int) -> str | None:
    import secret_box
    enc = mfa_state(user_id).get("pending")
    return secret_box.decrypt(enc) or None if enc else None


def confirm_setup(user_id: int, code: str, now: float | None = None) -> list[str] | None:
    """Turn two-factor on once the app shows a matching code. Returns backup codes."""
    import secret_box
    secret = pending_secret(user_id)
    if not secret:
        return None
    step = match_step(secret, code, now)
    if step is None:
        return None
    salt = secrets.token_hex(8)
    codes = new_backup_codes()
    _save(user_id, {"enabled": True, "secret": secret_box.encrypt(secret), "last_step": step,
                    "salt": salt, "backup": [_hash_code(c, salt) for c in codes], "enabled_at": _now()})
    return codes


def verify(user_id: int, code: str, now: float | None = None) -> str | None:
    """Check a sign-in code: 'totp', 'backup' or None.

    An authenticator code can't be used twice (replay): only a step after the
    last one accepted counts. A backup code works once and is then removed.
    """
    import secret_box
    state = mfa_state(user_id)
    if not state.get("enabled"):
        return None
    secret = secret_box.decrypt(state.get("secret"))
    raw = str(code or "").strip()
    if secret and sum(ch.isdigit() for ch in raw) == DIGITS and len(raw.replace(" ", "")) == DIGITS:
        step = match_step(secret, raw, now)
        if step is not None and step > int(state.get("last_step") or -1):
            state["last_step"] = step
            _save(user_id, state)
            return "totp"
        return None
    salt, hashes = state.get("salt") or "", list(state.get("backup") or [])
    h = _hash_code(raw, salt)
    for i, stored in enumerate(hashes):
        if hmac.compare_digest(stored, h):
            hashes.pop(i)
            state["backup"] = hashes
            _save(user_id, state)
            return "backup"
    return None


def backup_left(user_id: int) -> int:
    return len(mfa_state(user_id).get("backup") or [])


def regenerate_backup(user_id: int) -> list[str]:
    state = mfa_state(user_id)
    if not state.get("enabled"):
        raise ValueError("Two-factor sign-in is off.")
    salt = secrets.token_hex(8)
    codes = new_backup_codes()
    state.update(salt=salt, backup=[_hash_code(c, salt) for c in codes])
    _save(user_id, state)
    return codes


def disable(user_id: int) -> None:
    _save(user_id, {"enabled": False, "disabled_at": _now()})


# ── Audit log ──────────────────────────────────────────────────────────────

AUDIT_EVENTS = {
    "signin": "Signed in", "signin_failed": "Sign-in failed (wrong password)",
    "mfa_challenge_failed": "Two-factor code rejected", "mfa_backup_used": "Signed in with a backup code",
    "mfa_enabled": "Two-factor sign-in turned on", "mfa_disabled": "Two-factor sign-in turned off",
    "mfa_backup_regenerated": "New backup codes created", "signout": "Signed out",
    "password_changed": "Password changed", "data_export": "Data exported",
}

_AUDIT_DDL = """
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    event TEXT NOT NULL,
    detail TEXT,
    ip TEXT,
    user_agent TEXT,
    created_at TEXT NOT NULL
)
"""
_AUDIT_INDEX = "CREATE INDEX IF NOT EXISTS idx_audit_log_user ON audit_log(user_id, created_at)"


def _ensure_audit(conn) -> None:
    from database import ensure_schema

    def create(c):
        from database import _adapt_ddl
        c.execute(_adapt_ddl(_AUDIT_DDL))
        c.execute(_AUDIT_INDEX)
    ensure_schema(conn, "audit_log", ["audit_log", "idx_audit_log_user"], create)


def audit(user_id: int | None, event: str, detail: str = "", ip: str = "", user_agent: str = "") -> None:
    """Record an event. Never raises: a log that fails must not block a sign-in."""
    if not user_id:
        return
    try:
        conn = _db().get_db()
        try:
            _ensure_audit(conn)
            conn.execute("INSERT INTO audit_log (user_id, event, detail, ip, user_agent, created_at) "
                         "VALUES (?, ?, ?, ?, ?, ?)",
                         (int(user_id), event[:40], (detail or "")[:200], (ip or "")[:64],
                          (user_agent or "")[:160], _now()))
            conn.commit()
        finally:
            conn.close()
    except Exception:
        pass


def audit_log(user_id: int, limit: int = 100) -> list[dict]:
    conn = _db().get_db()
    try:
        _ensure_audit(conn)
        rows = conn.execute("SELECT event, detail, ip, user_agent, created_at FROM audit_log "
                            "WHERE user_id = ? ORDER BY created_at DESC, id DESC LIMIT ?",
                            (int(user_id), int(limit))).fetchall()
    finally:
        conn.close()
    out = []
    for r in rows:
        d = dict(r)
        d["label"] = AUDIT_EVENTS.get(d["event"], d["event"].replace("_", " ").capitalize())
        out.append(d)
    return out


# ── Personal data export ──────────────────────────────────────────────────

# Never exported, whatever table they sit in.
_SECRET_COLUMNS = {"password_hash", "access_token", "refresh_token", "token", "secret", "api_key",
                   "credential_stamp", "id_token", "client_secret"}
_SECRET_SETTING = ("token", "secret", "password", "oauth", "schwab_auth", "snaptrade", "security.mfa",
                   "api_key", "credential")
_SKIP_TABLES = {"login_failures"}


def _secret_setting(key: str) -> bool:
    k = (key or "").lower()
    return any(part in k for part in _SECRET_SETTING)


def export_data(user_id: int) -> dict:
    """Everything stored for this user, as plain JSON, secrets left out."""
    db = _db()
    conn = db.get_db()
    out: dict = {"exported_at": _now(), "user_id": int(user_id), "tables": {},
                 "omitted": "Password hash, broker tokens, two-factor secret and backup codes are never exported."}
    try:
        user = conn.execute("SELECT id, username, is_admin FROM users WHERE id = ?", (user_id,)).fetchone()
        out["account"] = dict(user) if user else None
        tables = sorted(db._tables_with_user_id(conn))
        for tbl in tables:
            if tbl in ("users",) or tbl in _SKIP_TABLES:
                continue
            rows = [dict(r) for r in conn.execute(f'SELECT * FROM "{tbl}" WHERE user_id = ?', (user_id,)).fetchall()]
            clean = []
            for row in rows:
                if tbl == "user_settings" and _secret_setting(row.get("key")):
                    continue
                clean.append({k: v for k, v in row.items() if k.lower() not in _SECRET_COLUMNS})
            if clean:
                out["tables"][tbl] = clean
        # Watchlist entries live in child tables keyed by watchlist.
        wl_ids = [r["id"] for r in out["tables"].get("watchlists", [])]
        for child in ("watchlist_stocks", "watchlist_sections"):
            if wl_ids and db._table_exists(conn, child):
                marks = ",".join("?" for _ in wl_ids)
                rows = conn.execute(f"SELECT * FROM {child} WHERE watchlist_id IN ({marks})", wl_ids).fetchall()
                if rows:
                    out["tables"][child] = [dict(r) for r in rows]
    finally:
        conn.close()
    return out


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
