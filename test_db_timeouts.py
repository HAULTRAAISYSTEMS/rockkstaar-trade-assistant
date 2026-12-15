"""One stuck database session must not be able to freeze the app."""
import json
import time

import database
import live_research_runner


def test_postgres_sessions_carry_lock_and_idle_limits(monkeypatch):
    seen = {}

    class FakePg:
        @staticmethod
        def connect(url, **kw):
            seen.update(kw)
            raise RuntimeError("stop here")
    monkeypatch.setattr(database, "_USE_POSTGRES", True)
    monkeypatch.setattr(database, "psycopg2", FakePg)
    try:
        database._new_conn()
    except RuntimeError:
        pass
    opts = seen["options"]
    assert "lock_timeout=" in opts and "statement_timeout=" in opts
    assert "idle_in_transaction_session_timeout=" in opts and seen["connect_timeout"] == 10


def test_cron_run_is_cut_off_at_its_deadline(monkeypatch, capsys):
    monkeypatch.setattr(live_research_runner, "main", lambda: time.sleep(5))
    t0 = time.time()
    assert live_research_runner._run_with_deadline(1) == 1
    assert time.time() - t0 < 3
    assert "run_timeout" in json.loads(capsys.readouterr().out.strip().splitlines()[-1])


def test_postgres_signin_uses_shorter_connect_and_statement_limits(monkeypatch):
    from flask import Flask

    app = Flask(__name__)
    seen = {}

    class FakePg:
        @staticmethod
        def connect(url, **kw):
            seen.update(kw)
            return object()

    monkeypatch.setattr(database, "_USE_POSTGRES", True)
    monkeypatch.setattr(database, "psycopg2", FakePg)
    with app.test_request_context("/login", method="POST"):
        database._new_conn()
    assert seen["connect_timeout"] == 4
    assert seen["options"].endswith("-c lock_timeout=1500 -c statement_timeout=4000")
    with app.test_request_context("/login", method="GET"):
        database._new_conn()
    assert seen["connect_timeout"] == 10


def test_first_signin_uses_existing_schema_despite_busy_worker(monkeypatch):
    from unittest.mock import Mock
    import login_throttle

    monkeypatch.setattr(database, "_USE_POSTGRES", True)
    monkeypatch.setattr(database, "_is_signin_request", lambda: True)
    monkeypatch.setattr(database, "_SCHEMA_READY", set())
    lock = Mock()
    lock.acquire.return_value = False
    monkeypatch.setattr(database, "_SCHEMA_LOCK", lock)
    extra = Mock(side_effect=AssertionError("unexpected second connection"))
    monkeypatch.setattr(database, "_new_conn", extra)
    conn = Mock()
    conn.execute.return_value.fetchone.return_value = {"r": "existing"}
    conn.execute.return_value.fetchall.return_value = [{"failed_at": 98.0}]
    assert login_throttle.recent_failures(conn, "scope", now=100, strict=True) == [98.0]
    lock.acquire.assert_not_called()
    extra.assert_not_called()
    assert "login_throttle" in database._SCHEMA_READY


def test_signin_does_not_mark_a_missing_schema_ready(monkeypatch):
    from unittest.mock import Mock
    import pytest
    import login_throttle

    monkeypatch.setattr(database, "_USE_POSTGRES", True)
    monkeypatch.setattr(database, "_is_signin_request", lambda: True)
    monkeypatch.setattr(database, "_SCHEMA_READY", set())
    lock = Mock()
    lock.acquire.return_value = False
    monkeypatch.setattr(database, "_SCHEMA_LOCK", lock)
    conn = Mock()
    conn.execute.return_value.fetchone.return_value = {"r": None}
    with pytest.raises(TimeoutError):
        login_throttle.recent_failures(conn, "scope", strict=True)
    assert "login_throttle" not in database._SCHEMA_READY
    lock.acquire.assert_called_once_with(timeout=1.5)


def test_postgres_signin_retry_classification(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(database, "_USE_POSTGRES", True)
    monkeypatch.setattr(database, "psycopg2", SimpleNamespace(
        OperationalError=OSError, InterfaceError=ConnectionError))
    error = OSError()
    assert database.transient_signin_error(error)
    error.pgcode = "55P03"
    assert database.transient_signin_error(error)
    error.pgcode = "42P01"
    assert not database.transient_signin_error(error)
    assert not database.transient_signin_error(ValueError())
