"""One-time, local terminal setup. Never accept passwords via command arguments."""
from contextlib import closing
from getpass import getpass
import os
from pathlib import Path
import shutil
import tempfile
import uuid

import sqlcipher3

from app import db


def _verify(source, sealed):
    if sealed.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("Database check failed")
    tables = "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
    names = source.execute(tables).fetchall()
    if names != sealed.execute(tables).fetchall():
        raise ValueError("Table list mismatch")
    for (name,) in names:
        table = '"' + name.replace('"', '""') + '"'
        query = f"SELECT * FROM {table} ORDER BY rowid"
        if source.execute(query).fetchall() != sealed.execute(query).fetchall():
            raise ValueError("Row mismatch")


def encrypt_file(path, password, backup=None):
    """Verify the encrypted copy before atomically replacing the original."""
    if path.is_symlink() or any(Path(str(path)+s).exists() for s in ("-wal","-shm","-journal")):
        raise ValueError("Close other database users before setup")
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        staged = Path(folder) / "sealed.db"
        with closing(sqlcipher3.connect(str(path))) as source:
            source.execute("PRAGMA temp_store=MEMORY")
            source.execute("PRAGMA locking_mode=EXCLUSIVE")
            source.execute("ATTACH DATABASE ? AS sealed KEY ?", (str(staged), password))
            source.execute("BEGIN EXCLUSIVE")
            source.execute("SELECT sqlcipher_export('sealed')").fetchall()
            source.commit()
            source.execute("DETACH DATABASE sealed")
            staged.chmod(0o600)
            with closing(db.open_encrypted(staged, password)) as sealed:
                _verify(source, sealed)
            if backup:
                backup.parent.mkdir(mode=0o700, exist_ok=True)
                with staged.open("rb") as src, backup.open("xb") as dest:
                    if hasattr(os, "fchmod"):
                        os.fchmod(dest.fileno(), 0o600)
                    shutil.copyfileobj(src, dest)
                    dest.flush()
                    os.fsync(dest.fileno())
                with closing(db.open_encrypted(backup, password)) as sealed:
                    _verify(source, sealed)
            os.replace(staged, path)


def protect(path, password):
    if len(password) < 14 or not password.strip() or "\0" in password:
        raise ValueError("Choose a longer passphrase")
    if not path.exists() or not path.stat().st_size:
        with closing(db.connect(path, password=password)):
            pass
        return
    if not db.is_plain(path):
        with closing(db.open_encrypted(path, password)):
            pass
        return
    backups = path.parent / "backups"
    candidates = []
    if path.name == "expenses.db":
        candidates = [*path.parent.glob("expenses.backup-*.db"),
                      path.parent / "expenses.old-format.db", *backups.glob("before-plaid-*.db")]
    for old in candidates:
        if old != path and old.is_file() and db.is_plain(old):
            encrypt_file(old, password)
    encrypt_file(path, password, backups / f"encrypted-{uuid.uuid4().hex}.db")


def main():
    os.umask(0o077)
    path = db.DB_PATH
    if path.exists() and path.stat().st_size and not db.is_plain(path):
        return
    print("Expense Tracker • Encrypt ledger and existing local database backups")
    print("Close other tracker windows. Save this passphrase in your password manager.")
    print("There is no reset. Original statements and exports remain separate.")
    password = getpass("New passphrase (14+ characters, typing is hidden): ")
    if len(password) < 14 or not password.strip() or password != getpass("Repeat passphrase: "):
        raise SystemExit("Passphrase too short or different. No changes made.")
    try:
        protect(path, password)
    except Exception:
        raise SystemExit("Setup stopped. Keep this passphrase for any backups already encrypted. "
                         "Close the tracker and retry with the same passphrase.")
    print("Database encryption verified.")


if __name__ == "__main__":
    main()
