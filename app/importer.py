"""Find statements in the folder -> read -> classify (rules, then Ollama) -> save.

Folder layout (month folders are optional but recommended):

    statements/
        2026-10/
            Chase card.pdf
            Checking.pdf
            Partner card.pdf
        2026-11/
            ...

Each file is identified by its CONTENT (sha256), so renaming or moving a file
never imports it twice.
"""

import hashlib
import re
import sys
import shutil
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from app import db, llm, settings
from app.categories import UNCATEGORIZED
from app.classifier import (
    PERSONAL_RULES_FILE,
    Classification,
    add_personal_rule,
    classify,
    clean_description,
    load_rules,
    load_all_rules,
    suggest_keyword,
)
from app.parser import Statement, StatementError, read_statement

Progress = Callable[[int, int, str], None] | None
MONTH_FOLDER = re.compile(r"^\d{4}-\d{2}$")
KIND_LABELS = {"credit_card": "Credit card", "checking": "Checking"}


@dataclass
class FoundFile:
    path: Path
    sha256: str
    month: str | None = None
    kind: str | None = None
    account_key: str | None = None
    person: str | None = None          # remembered owner, if we've seen this account before
    statement: Statement | None = field(default=None, repr=False)
    error: str | None = None


@dataclass
class ImportResult:
    name: str
    month: str
    person: str
    kind: str
    added: int
    skipped: int        # rows already in the database (e.g. overlapping statements)
    by_ollama: int      # new rules Ollama created
    uncategorized: int  # still unknown after everything
    restored: int = 0


def sha256_of(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def account_key(statement: Statement, path: Path) -> str:
    if statement.account_last4:
        return f"{statement.kind}:{statement.account_last4}"
    if statement.holder:
        return f"{statement.kind}:{statement.holder}"
    return f"{statement.kind}:file:{path.stem}"


def month_for(path: Path, statement: Statement) -> str:
    """The month folder name if there is one, otherwise the statement's closing month."""
    if MONTH_FOLDER.match(path.parent.name):
        return path.parent.name
    return statement.period_end.strftime("%Y-%m")


def inspect(path: Path, settings_path: Path = settings.SETTINGS_FILE) -> FoundFile:
    found = FoundFile(path=Path(path), sha256=sha256_of(path))
    try:
        st = read_statement(path)
    except StatementError as e:
        found.error = str(e)
        return found
    found.statement = st
    found.kind = st.kind
    found.month = month_for(found.path, st)
    found.account_key = account_key(st, found.path)
    found.person = settings.person_for(found.account_key, settings_path)
    return found


def scan_folder(
    conn: sqlite3.Connection, root: str | Path, settings_path: Path = settings.SETTINGS_FILE
) -> list[FoundFile]:
    """Every statement file under `root` that hasn't been imported yet."""
    root = Path(root)
    if not root.exists():
        return []
    files = sorted(
        p for p in root.rglob("*")
        if p.is_file() and p.suffix.lower() in (".pdf", ".csv") and not p.name.startswith(".")
    )
    new = []
    for p in files:
        if db.file_seen(conn, sha256_of(p)):
            continue
        new.append(inspect(p, settings_path))
    return new


# ---------------------------------------------------------------- classifying

AMEX = re.compile(r"\b(?:AMERICAN\s*EXPRESS|AMEX|AMEXBANK|AMEXSAVINGS)\b", re.I)
SAVINGS = re.compile(r"\b(?:SAVINGS?|SAV|HYSA|AMEXSAVINGS)\b", re.I)
TRANSFER = re.compile(r"\b(?:TRANSFER|TRNSFR|TRANSFR|XFER|TFR)\b", re.I)
NOT_SAVINGS = re.compile(
    r"\b(?:FEE|PURCHASE|AUTOPAY|E?PAYMENT|PMT|PYMT|CARD|FROM|REVERSAL)\b", re.I
)


def amex_savings(description, amount, account_type):
    """A household can opt in to treating outgoing Amex transfers as savings."""
    if (account_type != "checking" or amount <= 0 or not AMEX.search(description)
            or NOT_SAVINGS.search(description)):
        return None
    if SAVINGS.search(description) or (
        TRANSFER.search(description) and settings.load().get("amex_transfers_are_savings", False)
    ):
        return Classification("American Express", "Transfers", "Savings", "rule")
    return None


MOBILE_CARD_PAYMENT = re.compile(
    r"\b(?:DISCOVER[\s-]+MOBILE|CAP(?:ITAL)?[\s-]*ONE[\s-]+MOBILE[\s-]+(?:PMT|PYMT|PAYMENT))\b",
    re.I,
)


def category_override(description, amount, account_type):
    if account_type == "checking" and amount < 0:
        if re.search(r"\bZELLE\b", description, re.I) and not re.search(
                r"\b(?:REVERSAL|REFUND|RETURNED|PAYMENT TO)\b", description, re.I):
            return Classification("Money received", "Income", "Zelle & Transfers In", "rule")
        if re.search(r"\bINTEREST (?:PAYMENT|EARNED|PAID)\b", description, re.I):
            return Classification("Interest", "Income", "Interest", "rule")
    if re.search(r"\bHOME[\s-]*GOODS(?![A-Z])", description, re.I):
        return Classification("HomeGoods", "Shopping", "Home & Furniture", "rule")
    if re.search(r"\bALDI(?![A-Z])", description, re.I):
        return Classification("ALDI", "Groceries", "Supermarket", "rule")
    if (account_type == "checking" and amount > 0
            and re.search(r"\bROBIN\s*HOOD\b", description, re.I)
            and not re.search(r"\b(?:FEES?|SUBSCRIPTION|GOLD|PURCHASE|REVERSAL|REFUND)\b", description, re.I)):
        return Classification("Robinhood", "Investments", "Brokerage", "rule")
    # Checking debits and card credits are the two sides of a repayment.
    repayment = ((account_type == "checking" and amount > 0)
                 or (account_type == "credit_card" and amount < 0))
    if (repayment and MOBILE_CARD_PAYMENT.search(description)
            and not re.search(r"\b(?:FEE|PURCHASE|REFUND|REVERSAL)\b", description, re.I)):
        return Classification("Credit Card Payment", "Transfers", "Credit Card Payment", "rule")
    return amex_savings(description, amount, account_type)


def manual_match(description, rules):
    """Remembered choices outrank even the special payment and transfer rules.

    A row matched by a rule remains reclassifiable. Only a direct edit locks it.
    """
    text = clean_description(description).upper()
    for rule in rules:
        if rule.source == "manual" and rule.pattern.search(text):
            return Classification(rule.merchant, rule.category, rule.subcategory, "rule")
    return None


def apply_category_overrides(conn, rows, rules=None):
    """Update only matching historical rows, preserving manual edits."""
    rules = load_rules() if rules is None else rules
    manual = [rule for rule in rules if rule.source == "manual"]
    recurring = [rule for rule in rules if rule.apply_to_history]
    changes = []
    for row in rows:
        if row["source"] == "manual":
            continue
        match = manual_match(row["description"], manual) or category_override(
            row["description"], row["amount"], row["account_type"])
        if not match:
            text = clean_description(row["description"]).upper()
            if any(rule.pattern.search(text) for rule in recurring):
                match = classify(row["description"], rules)
        if match and (row["merchant"], row["category"], row["subcategory"], row["source"]) != (
            match.merchant, match.category, match.subcategory, match.source
        ):
            changes.append((match.merchant, match.category, match.subcategory, match.source, row["id"]))
    if changes:
        with conn:
            conn.executemany(
                """UPDATE transactions SET merchant=?, category=?, subcategory=?, source=?
                   WHERE id=? AND source != 'manual'""", changes)
        return db.all_rows(conn)
    return rows


def classify_row(description: str, amount: float, account_type: str, rules) -> Classification:
    override = manual_match(description, rules) or category_override(description, amount, account_type)
    if override:
        return override
    c = classify(description, rules)
    if (c.source == "none" and account_type == "credit_card" and amount < 0
            and re.search(r"\bPYMT\b", description, re.I)):
        return Classification("Card Payment", "Transfers", "Credit Card Payment", "rule")
    # Unknown money coming INTO checking is income (a deposit), not a refund.
    if c.source == "none" and account_type == "checking" and amount < 0:
        return Classification(c.merchant, "Income", "Other Income", "rule")
    return c


def classify_with_llm(
    items: list[tuple[str, float, str]],
    use_llm: bool,
    personal_path: Path = PERSONAL_RULES_FILE,
    progress: Progress = None,
) -> int:
    """Ask Ollama about spending lines no rule matches; save answers as rules.

    items: (description, amount, account_type). Returns how many rules were created.
    """
    if not use_llm:
        return 0
    rules = load_all_rules(personal_path)
    unknown: dict[str, str] = {}  # keyword -> example description (ask once per keyword)
    for description, amount, account_type in items:
        if classify_row(description, amount, account_type, rules).source == "none":
            unknown.setdefault(suggest_keyword(description), description)

    created = 0
    for i, (keyword, description) in enumerate(unknown.items(), start=1):
        if progress:
            progress(i, len(unknown), description)
        answer = llm.ask_ollama(description)
        if answer:
            add_personal_rule(keyword, answer.merchant, answer.category, answer.subcategory,
                              source="ollama", path=personal_path)
            created += 1
    return created


# ---------------------------------------------------------------- importing

def import_found(
    conn: sqlite3.Connection,
    found: FoundFile,
    person: str,
    use_llm: bool = True,
    personal_path: Path = PERSONAL_RULES_FILE,
    settings_path: Path = settings.SETTINGS_FILE,
    progress: Progress = None,
) -> ImportResult:
    if found.error or not found.statement:
        raise StatementError(found.error or "Not a statement")
    st = found.statement
    settings.remember_person(found.account_key, person, settings_path)

    # Resolve edits before sending any unknown merchants to Ollama.
    seen = Counter()
    pending = []
    for t in st.transactions:
        key = f"{t.date}|{t.description}|{t.amount:.2f}"
        seen[key] += 1
        uid = f"{found.account_key}|{key}|{seen[key]}"
        pending.append((t, uid, db.saved_edit(conn, uid, found.account_key, found.sha256)))
    by_ollama = classify_with_llm(
        [(t.description, t.amount, st.kind) for t, _, edit in pending if edit is None],
        use_llm, personal_path, progress,
    )
    rules = load_all_rules(personal_path)

    file_id = db.add_file(
        conn, sha256=found.sha256, path=str(found.path), name=found.path.name, month=found.month,
        person=person, account_type=st.kind, account_key=found.account_key,
        period_end=st.period_end.isoformat(), ending_balance=st.ending_balance,
    )
    rows = []
    for t, uid, edit in pending:
        c = (Classification(*edit, "manual") if edit is not None
             else classify_row(t.description, t.amount, st.kind, rules))
        rows.append({
            "uid": uid,
            "file_id": file_id, "month": found.month, "person": person, "account_type": st.kind,
            "date": t.date.isoformat(), "description": t.description, "amount": t.amount,
            "merchant": c.merchant, "category": c.category, "subcategory": c.subcategory,
            "source": c.source,
        })
    added = db.insert(conn, rows)
    conn.commit()
    return ImportResult(
        name=found.path.name, month=found.month, person=person, kind=st.kind,
        added=added, skipped=len(rows) - added, by_ollama=by_ollama,
        uncategorized=sum(1 for r in rows if r["category"] == UNCATEGORIZED),
        restored=conn.execute("SELECT COUNT(*) FROM transactions WHERE file_id=? AND source='manual'",
                              (file_id,)).fetchone()[0],
    )


def backfill_balances(conn: sqlite3.Connection) -> int:
    """Read closing dates and ending balances for checking statements imported before they were kept."""
    filled = 0
    for f in conn.execute("""SELECT id, path, sha256 FROM files
                             WHERE account_type = 'checking' AND period_end IS NULL""").fetchall():
        try:
            if not f["sha256"] or sha256_of(Path(f["path"])) != f["sha256"]:
                continue  # The original path may now point to a different statement.
            st = read_statement(f["path"])
        except (StatementError, OSError):
            continue  # file moved or gone: the balance can still come from another statement
        conn.execute("UPDATE files SET period_end = ?, ending_balance = ? WHERE id = ?",
                     (st.period_end.isoformat(), st.ending_balance, f["id"]))
        filled += 1
    conn.commit()
    return filled


def import_path(
    conn: sqlite3.Connection,
    path: str | Path,
    person: str = "Me",
    use_llm: bool = True,
    personal_path: Path = PERSONAL_RULES_FILE,
    settings_path: Path = settings.SETTINGS_FILE,
    progress: Progress = None,
) -> ImportResult | None:
    """Import one file. Returns None if this exact file was imported before."""
    found = inspect(Path(path), settings_path)
    if db.file_seen(conn, found.sha256):
        return None
    return import_found(conn, found, found.person or person, use_llm, personal_path,
                        settings_path, progress)


def reclassify(
    conn: sqlite3.Connection,
    use_llm: bool = False,
    personal_path: Path = PERSONAL_RULES_FILE,
    progress: Progress = None,
) -> int:
    """Re-run rules on every transaction. Rows you edited by hand are left alone."""
    rows = [r for r in db.all_rows(conn) if r["source"] != "manual"]
    classify_with_llm([(r["description"], r["amount"], r["account_type"]) for r in rows],
                      use_llm, personal_path, progress)
    rules = load_all_rules(personal_path)

    changed = 0
    for r in rows:
        c = classify_row(r["description"], r["amount"], r["account_type"], rules)
        new = (c.merchant, c.category, c.subcategory, c.source)
        if new != (r["merchant"], r["category"], r["subcategory"], r["source"]):
            db.update_classification(conn, r["id"], *new)
            changed += 1
    return changed


# ---------------------------------------------------------------- folder overview

IMAGE_TYPES = (".png", ".jpg", ".jpeg", ".heic")
STATEMENT_TYPES = (".pdf", ".csv")


@dataclass
class FolderEntry:
    """One line in the Statements list."""
    month: str                     # "2026-10", or "Other" for files outside a month folder
    name: str
    status: str                    # imported | new | error | image | copy | missing
    path: Path | None = None       # None only for "missing"
    found: FoundFile | None = None # set for new / error
    file: dict | None = None       # database row for imported / missing / copy


def _month_of(path: Path, root: Path) -> str:
    for part in path.relative_to(root).parts[:-1]:
        if MONTH_FOLDER.match(part):
            return part
    return "Other"


def folder_status(
    conn: sqlite3.Connection, root: str | Path, settings_path: Path = settings.SETTINGS_FILE
) -> list[FolderEntry]:
    """Everything in the statements folder plus imported files that are no longer on disk."""
    root = Path(root)
    imported = {f["sha256"]: f for f in db.all_files(conn) if not f["path"].startswith("plaid://")}
    on_disk = set()
    entries = []
    files = sorted(
        p for p in root.rglob("*")
        if p.is_file() and not p.name.startswith(".")
        and p.suffix.lower() in STATEMENT_TYPES + IMAGE_TYPES
    ) if root.exists() else []
    hashes = {p: sha256_of(p) for p in files if p.suffix.lower() in STATEMENT_TYPES}
    # The file that was imported is the "real" one; same-content files elsewhere are copies.
    original = {}
    for p, sha in hashes.items():
        if sha in imported and (sha not in original or str(p) == imported[sha]["path"]):
            original[sha] = p
    for p in files:
        month = _month_of(p, root)
        if p.suffix.lower() in IMAGE_TYPES:
            entries.append(FolderEntry(month, p.name, "image", path=p))
            continue
        sha = hashes[p]
        if sha in imported:
            status = "imported" if original[sha] == p else "copy"
            on_disk.add(sha)
            f = imported[sha]
            entries.append(FolderEntry(f["month"] if status == "imported" else month, p.name, status,
                                       path=p, file=f))
            continue
        found = inspect(p, settings_path)
        entries.append(FolderEntry(found.month or month, p.name, "error" if found.error else "new",
                                   path=p, found=found))
    for sha, f in imported.items():
        if sha not in on_disk:
            entries.append(FolderEntry(f["month"], f["name"], "missing", file=f))
    return sorted(entries, key=lambda e: (e.month, e.name))


def move_to_trash(path: Path) -> None:
    """Use the OS trash, preserving the original on unsupported systems."""
    if sys.platform != "darwin":
        from send2trash import send2trash
        send2trash(str(path))
        return
    trash = Path.home() / ".Trash"
    trash.mkdir(mode=0o700, exist_ok=True)
    target = trash / path.name
    n = 1
    while target.exists():
        target = trash / f"{path.stem} ({n}){path.suffix}"
        n += 1
    shutil.move(str(path), str(target))
