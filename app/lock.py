"""Session-local dashboard lock. No credentials in persistent caches."""
import time
import streamlit as st
from app import db

IDLE_SECONDS = 15 * 60


def expired():
    return time.monotonic() - st.session_state.get("activity", 0) >= IDLE_SECONDS


def lock():
    st.session_state.clear()
    st.rerun()


@st.fragment(run_every="30s")
def timeout():
    if "ledger_key" in st.session_state and expired():
        lock()


def unlock():
    # Only previously encrypted ledgers need the legacy unlock flow.
    if not db.requires_password():
        return db.connect()
    if "ledger_key" in st.session_state and expired():
        st.session_state.clear()
    if "ledger_key" not in st.session_state:
        st.title("Expense Tracker")
        with st.form("unlock", clear_on_submit=True):
            password = st.text_input("Tracker passphrase", type="password")
            submitted = st.form_submit_button("Unlock")
        if not submitted:
            st.stop()
        try:
            db.open_encrypted(db.DB_PATH, password).close()
        except Exception:
            st.error("Unable to unlock. Check your passphrase and database.")
            st.stop()
        st.session_state.ledger_key = password
        st.session_state.activity = time.monotonic()
        st.rerun()
    st.session_state.activity = time.monotonic()
    timeout()
    if st.sidebar.button("Lock tracker"):
        lock()
    st.sidebar.caption("Locks after 15 minutes without interaction.")
    return db.connect(password=st.session_state.ledger_key)
