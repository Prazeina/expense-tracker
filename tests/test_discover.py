"""Synthetic Discover statements, no household files."""
from datetime import date

import pytest

from app.parser import StatementError
from app.pdf_parser import parse_statement_text

SAMPLE = """DISCOVER IT CARD
Account Ending In 0001
Open Date: 12/22/2025 - Close Date: 01/21/2026
Payment Due Date 02/15/2026
Transactions
Payments and Credits
12/27 12/28 INTERNET PAYMENT - THANK YOU -$100.00
01/03 01/05 SAMPLE STORE -$ 7.50
Purchases
12/31 01/01 SAMPLE MARKET $ 1,222.30
01/11 01/12 SAMPLE MARKET $4.00
Total purchases $1,226.30
"""


def test_discover_posted_dates_and_signs():
    statement = parse_statement_text(SAMPLE)
    assert statement.kind == "credit_card"
    assert statement.account_last4 == "0001"
    assert statement.period_end == date(2026, 1, 21)
    assert [t.amount for t in statement.transactions] == [-100, -7.5, 1222.30, 4]
    purchase = statement.transactions[2]
    assert purchase.description == "SAMPLE MARKET"
    assert purchase.date == date(2025, 12, 31)


def test_discover_missing_activity():
    with pytest.raises(StatementError):
        parse_statement_text(SAMPLE.split("Transactions")[0])


def test_rejects_partial_import():
    with pytest.raises(StatementError, match="dated Discover"):
        parse_statement_text(SAMPLE + "01/14 01/14 STORE unreadable amount\n")


def test_discover_import(tmp_path, monkeypatch):
    from app import db, importer, pdf_parser
    monkeypatch.setattr(pdf_parser, "read_pdf_text", lambda path: SAMPLE)
    pdf = tmp_path / "sample.pdf"
    pdf.write_bytes(b"fake")
    conn = db.connect(tmp_path / "sample.db")
    args = dict(use_llm=False, settings_path=tmp_path / "settings.json",
                personal_path=tmp_path / "personal.json", person="Partner")
    assert importer.import_path(conn, pdf, **args).added == 4
    assert importer.import_path(conn, pdf, **args) is None
    rows = db.all_rows(conn)
    assert rows[0]["category"] == "Transfers"
    assert rows[0]["subcategory"] == "Credit Card Payment"
    assert all(r["month"] == "2026-01" and r["person"] == "Partner" for r in rows)


def test_open_close_range_and_balance():
    text = SAMPLE.replace("Open Date: 12/22/2025 - Close Date: 01/21/2026",
                          "Open - Close Date: 12/22/2025 - 01/21/2026")
    text += "Previous Balance $100.00\nNew Balance = $1,218.80\n"
    assert parse_statement_text(text).period_end == date(2026, 1, 21)
    with pytest.raises(StatementError, match="balance"):
        parse_statement_text(text.replace("1,218.80", "1,218.81"))


def test_credit_payment_abbreviation():
    from app.importer import classify_row
    assert classify_row("ONLINE PYMT", -10, "credit_card", []).category == "Transfers"
    assert classify_row("ONLINE PYMT", 10, "credit_card", []).category != "Transfers"
