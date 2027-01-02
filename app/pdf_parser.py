"""Read statement PDFs: credit card AND checking.

Credit card statements list lines like:
    10/03  WM SUPERCENTER #0002 SAMPLETOWN ZZ     89.20
    10/01  Payment Thank You-Mobile             -902.76
  -> amounts already follow our convention (purchase +, payment -).
  -> year comes from "Statement Date: MM/DD/YY".

Checking statements (e.g. Chase) list lines with a running balance:
    09/28  Payment To Chase Card Ending IN 1234     -38.26    8,984.57
    10/16  Payroll PPD ID: 123                   1,355.45    3,704.34
  -> money out is negative there, so we FLIP the sign (spent = +).
  -> descriptions can wrap onto the next lines; those are joined.
  -> year comes from "September 23, 2026 through October 22, 2026".
"""

import re
from datetime import date, datetime
from pathlib import Path

import pdfplumber

from app import discover
from app.parser import Statement, StatementError, Transaction, _parse_money

MONEY = r"-?\$?[\d,]+\.\d{2}"

CARD_LINE = re.compile(
    rf"^\s*(?P<month>\d{{2}})/(?P<day>\d{{2}})\s+(?P<description>.+?)\s+(?P<amount>{MONEY})\s*$"
)
CHECKING_LINE = re.compile(
    rf"^\s*(?P<month>\d{{2}})/(?P<day>\d{{2}})\s+(?P<description>.+?)\s+"
    rf"(?P<amount>{MONEY})\s+(?P<balance>{MONEY})\s*$"
)
STATEMENT_DATE = re.compile(
    r"Statement Date:?\s*(?P<month>\d{1,2})/(?P<day>\d{1,2})/(?P<year>\d{2,4})", re.IGNORECASE
)
# "Ending Balance $3,704.34" (some summaries put a count before the amount).
ENDING_BALANCE = re.compile(rf"Ending Balance\s+(?:\d+\s+)?(?P<amount>{MONEY})", re.IGNORECASE)
PERIOD = re.compile(
    r"(?P<start>[A-Z][a-z]+ \d{1,2}, \d{4})\s*through\s*(?P<end>[A-Z][a-z]+ \d{1,2}, \d{4})"
)
ACCOUNT_NUMBER = re.compile(r"Account Number:?\s*(?P<number>[\dXx*\s-]{4,30}\d)", re.IGNORECASE)
CARD_HOLDER = re.compile(r"^(?P<name>[A-Z][A-Z .'-]{3,40}?)\s+Page\s*\d+\s*of\s*\d+", re.MULTILINE)

# Lines inside the checking transaction list that are NOT part of a description.
CHECKING_NOISE = re.compile(
    r"(TRANSACTION DETAIL|^\s*DATE\s+DESCRIPTION|Beginning Balance|Ending Balance|"
    r"Page\s*\d+\s*of|through|Account Number|^\s*CHASE|^\s*\(continued\)|^\s*Total)",
    re.IGNORECASE,
)


def _year_for(month: int, period_end: date) -> int:
    # A statement ending in January can include December lines from last year.
    return period_end.year - 1 if month > period_end.month else period_end.year


def _last4(text: str) -> str | None:
    match = ACCOUNT_NUMBER.search(text)
    if not match:
        return None
    digits = re.sub(r"\D", "", match["number"])
    return digits[-4:] if len(digits) >= 4 else None


def detect_kind(text: str) -> str:
    if PERIOD.search(text) and re.search(r"Beginning Balance", text, re.IGNORECASE):
        return "checking"
    if STATEMENT_DATE.search(text) or discover.matches(text):
        return "credit_card"
    raise StatementError(
        "Couldn't tell what kind of statement this is (no 'Statement Date' "
        "and no 'Beginning Balance ... through ...')."
    )


def parse_card_text(text: str) -> Statement:
    match = STATEMENT_DATE.search(text)
    if not match:
        raise StatementError("Could not find 'Statement Date' in the PDF.")
    year = int(match["year"]) + (2000 if int(match["year"]) < 100 else 0)
    period_end = date(year, int(match["month"]), int(match["day"]))

    transactions = []
    for line in text.splitlines():
        m = CARD_LINE.match(line)
        if m:
            month, day = int(m["month"]), int(m["day"])
            transactions.append(Transaction(
                date=date(_year_for(month, period_end), month, day),
                description=m["description"].strip(),
                amount=_parse_money(m["amount"]),
            ))
    if not transactions:
        raise StatementError("No transactions found in the PDF.")

    holder = CARD_HOLDER.search(text)
    return Statement(
        kind="credit_card",
        period_end=period_end,
        transactions=transactions,
        account_last4=_last4(text),
        holder=holder["name"].strip() if holder else None,
    )


def parse_checking_text(text: str) -> Statement:
    period = PERIOD.search(text)
    if not period:
        raise StatementError("Could not find the statement period ('... through ...').")
    period_end = datetime.strptime(period["end"], "%B %d, %Y").date()

    transactions: list[Transaction] = []
    extra_lines = 0  # how many wrapped lines we've joined onto the last transaction
    in_list = False
    last_balance = None  # running balance printed on the latest transaction line
    for line in text.splitlines():
        if re.search(r"Beginning Balance", line, re.IGNORECASE):
            in_list = True
            continue
        if re.search(r"Ending Balance", line, re.IGNORECASE):
            in_list = False
            continue

        m = CHECKING_LINE.match(line)
        if m:
            in_list = True
            month, day = int(m["month"]), int(m["day"])
            transactions.append(Transaction(
                date=date(_year_for(month, period_end), month, day),
                description=m["description"].strip(),
                amount=-_parse_money(m["amount"]),  # flip: money out -> positive "spent"
            ))
            last_balance = _parse_money(m["balance"])
            extra_lines = 0
        elif in_list and transactions and line.strip() and extra_lines < 4:
            if CHECKING_NOISE.search(line):
                extra_lines = 4  # page break etc. - stop joining until next transaction
            else:
                transactions[-1].description += " " + line.strip()
                extra_lines += 1

    if not transactions:
        raise StatementError("No transactions found in the PDF.")
    endings = ENDING_BALANCE.findall(text)
    return Statement(
        kind="checking",
        period_end=period_end,
        transactions=transactions,
        account_last4=_last4(text),
        holder=None,
        ending_balance=_parse_money(endings[-1]) if endings else last_balance,
    )


def parse_statement_text(text: str) -> Statement:
    kind = detect_kind(text)
    if kind == "checking":
        return parse_checking_text(text)
    if discover.matches(text):
        return discover.parse(text)
    return parse_card_text(text)


def read_pdf_text(path: str | Path) -> str:
    try:
        with pdfplumber.open(path) as pdf:
            return "\n".join(page.extract_text() or "" for page in pdf.pages)
    except Exception as e:
        raise StatementError(f"Could not open PDF: {e}") from e


def parse_pdf(path: str | Path) -> Statement:
    from app import pdf_layouts

    text = read_pdf_text(path)
    if not text.strip():
        raise StatementError("No readable text. Use a text PDF or CSV.")
    try:
        return parse_statement_text(text)
    except ValueError as exc:
        # Never bypass Discover's transaction and statement balance checks.
        if not discover.matches(text):
            learned = pdf_layouts.reuse(text)
            if learned:
                return learned
        if isinstance(exc, StatementError):
            raise
        raise StatementError("Invalid statement date or amount.") from exc
