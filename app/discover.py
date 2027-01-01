"""Discover credit card statement text, using transaction rather than posting dates."""
import re
from datetime import date
from decimal import Decimal

from app.parser import Statement, StatementError, Transaction, _parse_money

CLOSE = re.compile(
    r"(?:clos(?:e|ing)\s*date|statement\s*(?:ending|date)|billing\s*cycle\s*end(?:ing)?)"
    r"\s*:?\s*(?:\d{1,2}/\d{1,2}/\d{2,4}\s*[-–—]\s*)?"
    r"(\d{1,2}/\d{1,2}/\d{2,4})\b", re.I)
ENDING = re.compile(r"(?:account|card)\s*(?:number\s*)?ending\s*(?:in)?\s*:?\s*[*x-]*(\d{4})\b", re.I)
ROW = re.compile(
    r"^\s*(\d{1,2})/(\d{1,2})\s+(?:\d{1,2}/\d{1,2}\s+)?(.+?)\s+"
    r"([+\-(]?\s*\$?\s*-?\s*\d[\d,]*\.\d{2}\)?)(\s*CR|\s*-)?\s*$", re.I)


def matches(text):
    return bool(re.search(r"discover", text, re.I) and
                (ENDING.search(text) or re.search(r"^\s*discover\s*(?:it\b|card|more\b)", text, re.I | re.M)))


def _verify_balance(text, rows):
    # Only use explicit statement summary fields, never the payment due amount.
    def balance(label):
        match = re.search(r"^\s*" + label + r"\s*[:=]?\s*\$\s*([\d,]+\.\d{2})\b",
                          text, re.I | re.M)
        return Decimal(match[1].replace(",", "")) if match else None

    opening = balance("previous balance")
    closing = balance("new balance")
    if opening is not None and closing is not None:
        change = sum(Decimal(str(row.amount)) for row in rows)
        if opening + change != closing:
            raise StatementError("Discover totals do not match the statement balance. Import stopped.")


def parse(text):
    close = CLOSE.search(text)
    if not close:
        raise StatementError("Could not identify the Discover closing date. Check the statement layout.")
    rows = []
    unreadable = 0
    try:
        month, day, year = map(int, close[1].split("/"))
        end = date(year + 2000 if year < 100 else year, month, day)
        for line in text.splitlines():
            match = ROW.match(line)
            if not match:
                if re.match(r"^\s*\d{1,2}/\d{1,2}\s+\S", line):
                    unreadable += 1
                continue
            month, day = int(match[1]), int(match[2])
            when = date(end.year - int(month > end.month), month, day)
            amount = _parse_money(re.sub(r"\s+", "", match[4]))
            description = match[3].strip()
            if match[5] or re.match(r"^(?:INTERNET|DIRECTPAY|AUTOMATIC|ONLINE) PAYMENT\b", description, re.I):
                amount = -abs(amount)
            rows.append(Transaction(when, description, amount))
    except ValueError:
        raise StatementError("Could not read a Discover transaction date or amount.") from None
    if unreadable:
        raise StatementError(f"Could not read {unreadable} dated Discover rows. Import stopped to avoid missing transactions.")
    if not rows:
        raise StatementError("No readable Discover transactions found. Check that the PDF has selectable text.")
    _verify_balance(text, rows)
    account = ENDING.search(text)
    return Statement("credit_card", end, rows, account_last4=account[1] if account else None)
