from contextlib import closing
import sqlite3
import pytest
import sqlcipher3
from app import db, protect

PASS = "test only ' hëllo world"


def ledger(path):
    with closing(db.connect(path)) as conn:
        with conn:
            db.add_file(conn, sha256="fake", name="Sensitive-name", path="fake.pdf",
                        month="2026-01", person="Me", account_type="checking", account_key="test")


def test_encryption_and_backup(tmp_path):
    path = tmp_path / "expenses.db"
    ledger(path)
    ledger(tmp_path / "expenses.old-format.db")
    protect.protect(path, PASS)
    copies = list(tmp_path.rglob("*.db"))
    assert len(copies) == 3
    for p in copies:
        assert not db.is_plain(p)
        assert b"Sensitive-name" not in p.read_bytes()
        assert p.stat().st_mode & 0o077 == 0
        with pytest.raises(sqlcipher3.DatabaseError):
            db.open_encrypted(p, "wrong")
        with closing(db.connect(p, password=PASS)) as conn:
            assert conn.execute("SELECT name FROM files").fetchone()["name"] == "Sensitive-name"
            assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_failed_conversion_keeps_original(tmp_path, monkeypatch):
    path = tmp_path / "expenses.db"
    ledger(path)
    def fail(*args):
        raise ValueError("verification failed")
    monkeypatch.setattr(protect, "_verify", fail)
    with pytest.raises(ValueError):
        protect.protect(path, PASS)
    assert db.is_plain(path)
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("SELECT count(*) FROM files").fetchone()[0] == 1


def test_unlock(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest
    path = tmp_path / "expenses.db"
    monkeypatch.setattr(db, "DB_PATH", path)
    protect.protect(path, PASS)
    at = AppTest.from_string("""
import streamlit as st
from app import lock
conn = lock.unlock()
st.text('Visible ledger')
""",default_timeout=10).run()
    assert not at.text
    at.text_input[0].set_value("incorrect")
    at.button[0].click().run()
    assert at.error and not at.text
    at.text_input[0].set_value(PASS)
    at.button[0].click().run()
    assert at.text and not at.exception
    at.session_state["activity"] = -99999
    at.run()
    assert not at.text and "ledger_key" not in at.session_state


def test_remote_ollama_disabled():
    from app import llm
    with pytest.raises(ValueError):
        llm._post_json("https://example.invalid/api/chat", {}, 1)


def test_default_dashboard_needs_no_passphrase(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest
    path = tmp_path / "expenses.db"
    monkeypatch.setattr(db, "DB_PATH", path)
    at = AppTest.from_string("""
import streamlit as st
from app import lock
conn = lock.unlock()
st.text("Dashboard ready")
""", default_timeout=10)
    for _ in range(2):
        at.run()
        assert not at.exception and not at.text_input
        assert at.text[0].value == "Dashboard ready"
        assert db.is_plain(path)
        assert path.stat().st_mode & 0o077 == 0
