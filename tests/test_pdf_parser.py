"""PDF parser tests. Uses made-up statement text, never a real statement."""

from datetime import date

import pytest

from app.parser import StatementError, parse_file
from app.pdf_parser import parse_statement_text

FAKE_STATEMENT = """\
Congratulations! Your credit line has been increased.
Date of
Transaction Merchant Name or Transaction Description $ Amount
09/26 Payment Thank You-Mobile -38.26
10/06 Payment Thank You-Mobile -1,111.87
10/17 COSTCO WHSE #0001 SAMPLETOWN ZZ -144.94
09/24 TST*SUSHI PLACE - DOWNTOWN Sampletown ZZ 35.05
10/02 AMERICAN AIR0012345678901 555-010-0000 ZZ 631.41
999999 1 B AAA BBB
2 B BBB CCC
10/05 AMAZON MKTPL*1A2B3C4D5 Amzn.com/bill WA 4.86
TEST CUSTOMER Page 2 of 4 Statement Date: 10/20/26
0000001 FIS33339 D 453 Y 9 20 26/10/20 Page 2 of 4 06610
Total fees charged in 2026 $0.00
"""


def test_finds_only_transaction_lines():
    t = parse_statement_text(FAKE_STATEMENT).transactions
    assert len(t) == 6  # flight detail lines, footer and totals are ignored


def test_purchase_is_positive_and_payment_is_negative():
    t = parse_statement_text(FAKE_STATEMENT).transactions
    assert t[3].description == "TST*SUSHI PLACE - DOWNTOWN Sampletown ZZ"
    assert t[3].amount == 35.05
    assert t[0].amount == -38.26


def test_amount_with_comma():
    assert parse_statement_text(FAKE_STATEMENT).transactions[1].amount == -1111.87


def test_merchant_return_is_negative():
    costco_return = parse_statement_text(FAKE_STATEMENT).transactions[2]
    assert costco_return.amount == -144.94


def test_year_comes_from_statement_date():
    t = parse_statement_text(FAKE_STATEMENT).transactions
    assert t[0].date == date(2026, 9, 26)


def test_december_purchase_on_january_statement_uses_last_year():
    text = "12/28 STARBUCKS 5.00\n01/03 STARBUCKS 6.00\nStatement Date: 01/20/27\n"
    t = parse_statement_text(text).transactions
    assert t[0].date == date(2026, 12, 28)
    assert t[1].date == date(2027, 1, 3)


def test_missing_statement_date_raises_error():
    with pytest.raises(StatementError):
        parse_statement_text("10/05 STARBUCKS 5.00\n")


def test_no_transactions_raises_error():
    with pytest.raises(StatementError):
        parse_statement_text("Statement Date: 10/20/26\nNothing here\n")


def test_parse_file_rejects_unknown_type(tmp_path):
    f = tmp_path / "statement.txt"
    f.write_text("hello")
    with pytest.raises(StatementError):
        parse_file(f)


def test_parse_file_rejects_broken_pdf(tmp_path):
    f = tmp_path / "broken.pdf"
    f.write_text("this is not really a pdf")
    with pytest.raises(StatementError):
        parse_file(f)
