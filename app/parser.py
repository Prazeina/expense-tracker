"""Read a credit card statement CSV and turn each row into a Transaction.

Banks name their columns differently ("Transaction Date" vs "Date",
"Description" vs "Merchant", one "Amount" column vs separate
"Debit"/"Credit" columns). This parser looks for any of the common names.

Sign convention used everywhere in this project:
    amount > 0  -> money you spent (a purchase)
    amount < 0  -> money coming back (refund, payment, credit)
"""

import csv
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

# Possible column names for each field (compared in lowercase).
DATE_COLUMNS = ["transaction date", "trans. date", "date", "posting date", "posted date", "post date"]
DESCRIPTION_COLUMNS = ["description", "merchant", "payee", "name", "details"]
AMOUNT_COLUMNS = ["amount", "transaction amount"]
DEBIT_COLUMNS = ["debit", "purchases", "purchase", "withdrawal", "charge", "charges"]
CREDIT_COLUMNS = ["credit", "credits", "payments", "payment", "deposit"]

DATE_FORMATS = ["%m/%d/%Y", "%Y-%m-%d", "%m/%d/%y", "%m-%d-%Y"]


class StatementError(ValueError):
    """Raised when a file can't be read as a statement."""


@dataclass
class Transaction:
    date: date
    description: str
    amount: float  # > 0 spent, < 0 refund/payment


@dataclass
class Statement:
    """One statement file: what kind it is + its transactions."""
    kind: str                     # "credit_card" or "checking"
    period_end: date              # closing date (gives the month)
    transactions: list[Transaction]
    account_last4: str | None = None  # last 4 digits of the account, if printed
    holder: str | None = None         # name on the card, if printed
    ending_balance: float | None = None  # checking: balance at period_end, if printed
    learned_layout: bool = False


def _find_column(headers: list[str], options: list[str]) -> str | None:
    """Return the real header name that matches one of the options."""
    lookup = {h.strip().lower(): h for h in headers}
    for option in options:
        if option in lookup:
            return lookup[option]
    return None


def _parse_date(text: str) -> date:
    text = text.strip()
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise StatementError(f"Unrecognised date: {text!r}")


def _parse_money(text: str) -> float:
    """'$1,234.50' -> 1234.5, '(12.00)' -> -12.0, '' -> 0.0"""
    text = (text or "").strip().replace("$", "").replace(",", "")
    if not text:
        return 0.0
    if text.startswith("(") and text.endswith(")"):
        return -float(text[1:-1])
    try:
        return float(text)
    except ValueError:
        raise StatementError(f"Unrecognised amount: {text!r}") from None


def read_statement(path: str | Path) -> Statement:
    """Read any statement file (CSV or PDF, card or checking)."""
    suffix = Path(path).suffix.lower()
    if suffix == ".pdf":
        from app.pdf_parser import parse_pdf  # imported here to avoid a circular import

        return parse_pdf(path)
    if suffix == ".csv":
        with open(path, newline="", encoding="utf-8-sig") as f:
            text = f.read()
        transactions = parse_csv_text(text)
        if not transactions:
            raise StatementError("No transactions found in the CSV.")
        header = text.splitlines()[0].lower() if text.strip() else ""
        return Statement(
            kind="checking" if "balance" in header else "credit_card",
            period_end=max(t.date for t in transactions),
            transactions=transactions,
        )
    raise StatementError(f"Unsupported file type: {suffix!r} (use .csv or .pdf)")


def parse_file(path: str | Path) -> list[Transaction]:
    """Just the transactions of a statement file."""
    return read_statement(path).transactions


def parse_csv(path: str | Path) -> list[Transaction]:
    """Read a statement CSV file and return its transactions."""
    with open(path, newline="", encoding="utf-8-sig") as f:
        return parse_csv_text(f.read())


def parse_csv_text(text: str) -> list[Transaction]:
    """Same as parse_csv, but takes the file contents as a string.

    (Handy later for the upload API, where we get text, not a file path.)
    """
    reader = csv.DictReader(text.splitlines())
    headers = reader.fieldnames
    if not headers:
        raise StatementError("The file is empty or has no header row.")

    date_col = _find_column(headers, DATE_COLUMNS)
    desc_col = _find_column(headers, DESCRIPTION_COLUMNS)
    amount_col = _find_column(headers, AMOUNT_COLUMNS)
    debit_col = _find_column(headers, DEBIT_COLUMNS)
    credit_col = _find_column(headers, CREDIT_COLUMNS)

    if not date_col or not desc_col:
        raise StatementError(f"Could not find date/description columns in: {headers}")
    if not amount_col and not debit_col:
        raise StatementError(f"Could not find an amount column in: {headers}")

    transactions = []
    for row in reader:
        if not any((v or "").strip() for v in row.values()):
            continue  # skip blank lines

        if amount_col:
            amount = _parse_money(row[amount_col])
        else:
            # Separate Debit/Credit columns: debit = spent, credit = money back
            amount = _parse_money(row[debit_col]) - _parse_money(
                row.get(credit_col, "") if credit_col else ""
            )

        transactions.append(
            Transaction(
                date=_parse_date(row[date_col]),
                description=row[desc_col].strip(),
                amount=amount,
            )
        )

    # Single "Amount" column: some banks show purchases as negative (Chase),
    # others as positive (Amex). If most rows are negative, flip the signs
    # so purchases are always positive.
    if amount_col and transactions:
        negatives = sum(1 for t in transactions if t.amount < 0)
        if negatives > len(transactions) / 2:
            for t in transactions:
                t.amount = -t.amount

    return transactions
