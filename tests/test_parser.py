from datetime import date
from pathlib import Path

import pytest

from app.parser import StatementError, parse_csv, parse_csv_text

SAMPLE = Path(__file__).parent / "fixtures" / "sample_statement.csv"


def test_reads_every_row_of_sample_statement():
    transactions = parse_csv(SAMPLE)
    assert len(transactions) == 9


def test_first_row_is_parsed_correctly():
    first = parse_csv(SAMPLE)[0]
    assert first.date == date(2026, 11, 1)
    assert first.description == "AMZN Mktp US*DEMO01"
    assert first.amount == 42.99  # purchase -> positive


def test_refunds_and_payments_are_negative():
    transactions = parse_csv(SAMPLE)
    refund = transactions[7]
    payment = transactions[8]
    assert refund.amount == -25.00
    assert payment.amount == -500.00


def test_bank_that_shows_purchases_as_positive():
    csv_text = "Date,Description,Amount\n11/01/2026,COSTCO WHSE,100.00\n11/02/2026,PAYMENT,-50.00\n"
    t = parse_csv_text(csv_text)
    assert t[0].amount == 100.00
    assert t[1].amount == -50.00


def test_separate_debit_and_credit_columns():
    csv_text = (
        "Transaction Date,Description,Debit,Credit\n"
        "2026-11-01,WALMART,30.00,\n"
        "2026-11-02,REFUND WALMART,,10.00\n"
    )
    t = parse_csv_text(csv_text)
    assert t[0].amount == 30.00
    assert t[1].amount == -10.00
    assert t[0].date == date(2026, 11, 1)


def test_dollar_signs_and_commas_are_handled():
    csv_text = 'Date,Description,Amount\n11/01/2026,BEST BUY,"$1,250.00"\n'
    assert parse_csv_text(csv_text)[0].amount == 1250.00


def test_blank_lines_are_skipped():
    csv_text = "Date,Description,Amount\n11/01/2026,TARGET,20.00\n,,\n"
    assert len(parse_csv_text(csv_text)) == 1


def test_empty_file_raises_error():
    with pytest.raises(StatementError):
        parse_csv_text("")


def test_missing_columns_raises_error():
    with pytest.raises(StatementError):
        parse_csv_text("Foo,Bar\n1,2\n")


def test_bad_date_raises_error():
    with pytest.raises(StatementError):
        parse_csv_text("Date,Description,Amount\nnot-a-date,TARGET,20.00\n")
