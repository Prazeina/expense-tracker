"""SQLite storage (file: data/expenses.db, git-ignored)."""

import hashlib
import os
import sqlite3
import sqlcipher3
from pathlib import Path

from app.categories import UNCATEGORIZED

DB_PATH = Path(os.environ.get("EXPENSE_DB", Path(__file__).parent.parent / "data" / "expenses.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    id           INTEGER PRIMARY KEY,
    sha256       TEXT UNIQUE,     -- same file content is never imported twice
    path         TEXT NOT NULL,
    name         TEXT NOT NULL,
    month        TEXT NOT NULL,   -- YYYY-MM (from the folder name, or the statement)
    person       TEXT NOT NULL,   -- Me / Partner / Joint ...
    account_type TEXT NOT NULL,   -- credit_card / checking
    account_key  TEXT NOT NULL,   -- e.g. checking:1234
    imported_at  TEXT NOT NULL DEFAULT (datetime('now')),
    period_end   TEXT,            -- YYYY-MM-DD the statement closes
    ending_balance REAL           -- checking: balance printed at period_end
);

CREATE TABLE IF NOT EXISTS transactions (
    id           INTEGER PRIMARY KEY,
    uid          TEXT UNIQUE,     -- account + date + description + amount + n
    file_id      INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    month        TEXT NOT NULL,
    person       TEXT NOT NULL,
    account_type TEXT NOT NULL,
    date         TEXT NOT NULL,   -- YYYY-MM-DD
    description  TEXT NOT NULL,   -- exactly as on the statement
    amount       REAL NOT NULL,   -- > 0 money out, < 0 money in
    merchant     TEXT NOT NULL,
    category     TEXT NOT NULL,
    subcategory  TEXT NOT NULL,
    source       TEXT NOT NULL    -- rule / manual / ollama / none
);
"""


def is_plain(path):
    with Path(path).open("rb") as stream:
        return stream.read(16) == b"SQLite format 3\x00"


def requires_password(path=None):
    path = DB_PATH if path is None else Path(path)
    return path.exists() and path.stat().st_size > 0 and not is_plain(path)


def open_encrypted(path, password):
    if not password:
        raise ValueError("Passphrase required")
    conn = sqlcipher3.connect(str(path))
    try:
        conn.set_key(password.encode("utf-8"))
        conn.execute("PRAGMA temp_store=MEMORY")
        conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
        return conn
    except Exception:
        conn.close()
        raise


def connect(path: str | Path | None = None, *, password=None):
    path = DB_PATH if path is None else Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if password is not None:
        conn = open_encrypted(path, password)
        path.chmod(0o600)
        conn.row_factory = sqlcipher3.Row
    elif requires_password(path):
        raise ValueError("This existing database requires its original passphrase.")
    else:
        conn = sqlite3.connect(path)
        path.chmod(0o600)
        conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    columns = {r["name"] for r in conn.execute("PRAGMA table_info(transactions)")}
    if columns and "file_id" not in columns:
        raise RuntimeError(
            f"{path} uses the old format. Move it aside and re-import your statements."
        )
    conn.executescript(SCHEMA)
    file_columns = {r["name"] for r in conn.execute("PRAGMA table_info(files)")}
    for column, kind in (("period_end", "TEXT"), ("ending_balance", "REAL")):
        if column not in file_columns:  # databases made before balances were kept
            conn.execute(f"ALTER TABLE files ADD COLUMN {column} {kind}")
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='manual_edits'").fetchone():
        # One transaction so a failed migration can be retried on the next open.
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("""CREATE TABLE IF NOT EXISTS manual_edits (
                fingerprint TEXT PRIMARY KEY,
                merchant TEXT NOT NULL,
                category TEXT NOT NULL,
                subcategory TEXT NOT NULL
            )""")
            _save_edits(conn)
    return conn


def _fingerprint(uid, account_key, sha256):
    """Match the importer's exact transaction, including its duplicate occurrence.

    CSVs without an account identifier use a filename as the account key. In
    that case use file contents instead, so renaming the original is safe.
    Don't retain the raw UID (which includes statement text) after removal.
    """
    if sha256 and ":file:" in account_key and uid.startswith(account_key + "|"):
        uid = "file:" + sha256 + uid[len(account_key):]
    return hashlib.sha256(uid.encode("utf-8")).hexdigest()


def _save_edits(conn, *, tx_id=None, file_id=None):
    query = """SELECT t.uid, f.account_key, f.sha256, t.merchant, t.category, t.subcategory
               FROM transactions t JOIN files f ON f.id=t.file_id WHERE t.source='manual'"""
    params = ()
    if tx_id is not None:
        query += " AND t.id=?"
        params = (tx_id,)
    elif file_id is not None:
        query += " AND t.file_id=?"
        params = (file_id,)
    rows = conn.execute(query, params)
    conn.executemany(
        """INSERT INTO manual_edits (fingerprint, merchant, category, subcategory)
           VALUES (?, ?, ?, ?) ON CONFLICT(fingerprint) DO UPDATE SET
           merchant=excluded.merchant, category=excluded.category, subcategory=excluded.subcategory""",
        ((_fingerprint(uid, account, sha), merchant, cat, sub)
         for uid, account, sha, merchant, cat, sub in rows),
    )


def saved_edit(conn, uid, account_key, sha256):
    return conn.execute(
        "SELECT merchant, category, subcategory FROM manual_edits WHERE fingerprint=?",
        (_fingerprint(uid, account_key, sha256),),
    ).fetchone()


def file_seen(conn: sqlite3.Connection, sha256: str) -> bool:
    return conn.execute("SELECT 1 FROM files WHERE sha256=?", (sha256,)).fetchone() is not None


def add_file(conn: sqlite3.Connection, **info) -> int:
    info = {"period_end": None, "ending_balance": None, **info}
    cur = conn.execute(
        """INSERT INTO files (sha256, path, name, month, person, account_type, account_key,
                              period_end, ending_balance)
           VALUES (:sha256, :path, :name, :month, :person, :account_type, :account_key,
                   :period_end, :ending_balance)""",
        info,
    )
    return cur.lastrowid


def insert(conn: sqlite3.Connection, rows: list[dict]) -> int:
    """Insert rows; ones already in the database (same uid) are skipped."""
    before = conn.total_changes
    conn.executemany(
        """INSERT OR IGNORE INTO transactions
           (uid, file_id, month, person, account_type, date, description, amount,
            merchant, category, subcategory, source)
           VALUES (:uid, :file_id, :month, :person, :account_type, :date, :description, :amount,
                   :merchant, :category, :subcategory, :source)""",
        rows,
    )
    return conn.total_changes - before


def all_rows(conn: sqlite3.Connection) -> list[dict]:
    cur = conn.execute(
        """SELECT t.*, f.name AS statement
           FROM transactions t JOIN files f ON f.id = t.file_id
           ORDER BY t.date, t.id"""
    )
    rows = [dict(r) for r in cur]
    # Display older imports under the same label without rewriting the ledger.
    for row in rows:
        for field in ("category", "subcategory"):
            if row[field] == "Uncategorized":
                row[field] = UNCATEGORIZED
    return rows


def all_files(conn: sqlite3.Connection) -> list[dict]:
    cur = conn.execute(
        """SELECT f.*, COUNT(t.id) AS transactions
           FROM files f LEFT JOIN transactions t ON t.file_id = f.id
           GROUP BY f.id ORDER BY f.month DESC, f.name"""
    )
    return [dict(r) for r in cur.fetchall()]


def checking_balances(conn) -> list[dict]:
    """Each checking account's balance as of its latest imported transaction.

    Starts from the newest statement that printed an ending balance. Transactions
    imported after that date (e.g. from a statement whose file is gone) are subtracted.
    """
    out = []
    accounts = conn.execute(
        "SELECT DISTINCT account_key FROM files WHERE account_type = 'checking' ORDER BY account_key")
    for (key,) in accounts.fetchall():
        known = conn.execute(
            """SELECT period_end, ending_balance, person FROM files
               WHERE account_key = ? AND ending_balance IS NOT NULL AND period_end IS NOT NULL
               ORDER BY period_end DESC LIMIT 1""", (key,)).fetchone()
        owner = conn.execute("SELECT person FROM files WHERE account_key = ? ORDER BY month DESC LIMIT 1",
                             (key,)).fetchone()["person"]
        if not known:
            out.append(dict(account_key=key, person=owner, balance=None, as_of=None, later=0))
            continue
        later = conn.execute(
            """SELECT GROUP_CONCAT(t.id) AS ids, COALESCE(SUM(t.amount), 0) AS spent, MAX(t.date) AS last
               FROM transactions t JOIN files f ON f.id = t.file_id
               WHERE f.account_key = ? AND t.date > ?""", (key, known["period_end"])).fetchone()
        ids = tuple(map(int, later["ids"].split(","))) if later["ids"] else ()
        out.append(dict(account_key=key, person=owner,
                        statement_date=known["period_end"], statement_balance=known["ending_balance"],
                        later_ids=ids, balance=round(known["ending_balance"] - later["spent"], 2),
                        as_of=later["last"] or known["period_end"], later=len(ids)))
    return out


def update_classification(
    conn: sqlite3.Connection, tx_id: int, merchant: str, category: str, subcategory: str, source: str
) -> None:
    with conn:
        conn.execute(
            """UPDATE transactions SET merchant=?, category=?, subcategory=?, source=?
               WHERE id=? AND (source != 'manual' OR ? = 'manual')""",
            (merchant, category, subcategory, source, tx_id, source),
        )
        if source == "manual":
            _save_edits(conn, tx_id=tx_id)


def delete_file(conn: sqlite3.Connection, file_id: int) -> int:
    """Remove a statement, retaining its manual labels for a later import."""
    with conn:
        _save_edits(conn, file_id=file_id)
        n = conn.execute("DELETE FROM transactions WHERE file_id=?", (file_id,)).rowcount
        conn.execute("DELETE FROM files WHERE id=?", (file_id,))
    return n


def set_file_person(conn: sqlite3.Connection, file_id: int, person: str) -> None:
    """Change whose statement this is (the file and all its transactions)."""
    conn.execute("UPDATE files SET person=? WHERE id=?", (person, file_id))
    conn.execute("UPDATE transactions SET person=? WHERE file_id=?", (person, file_id))
    conn.commit()
