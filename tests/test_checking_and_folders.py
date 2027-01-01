"""Checking statements, transfers/income rules, and the month-folder importer.
All data here is made up."""

import json
from datetime import date

import pytest

from app import db, llm
from app.classifier import (
    add_personal_rule, classify, clean_description, load_all_rules, read_rules_file,
)
from app.importer import classify_row, import_found, import_path, reclassify, scan_folder
from app.pdf_parser import detect_kind, parse_statement_text

FAKE_CHECKING = """\
CHASE
September 23, 2026 through October 22, 2026
Account Number: 000000111122223333
TRANSACTION DETAIL
DATE DESCRIPTION AMOUNT BALANCE
Beginning Balance $2,816.96
09/23 Real Time Transfer Recd From Someone 1,205.87 4,022.83
Extra wrapped text line one
Extra wrapped text line two
09/28 Payment To Chase Card Ending IN 1234 -38.26 3,984.57
10/02 Card Purchase 10/01 Costco Whse #0001 Sampletown ZZ Card 1234 -1,676.19 2,308.38
10/02 Zelle Payment To Test Recipient 12345 -30.00 2,278.38
Page 1 of 2
CHASE
September 23, 2026 through October 22, 2026
TRANSACTION DETAIL (continued)
DATE DESCRIPTION AMOUNT BALANCE
10/16 Acme Corp Payroll PPD ID: 999 1,355.45 3,633.83
10/21 Mystery Deposit 50.00 3,683.83
Ending Balance $3,683.83
"""


# ---------------------------------------------------------------- checking PDF text

def test_detects_checking_vs_card():
    assert detect_kind(FAKE_CHECKING) == "checking"
    assert detect_kind("Statement Date: 10/20/26\n10/01 X 1.00") == "credit_card"


def test_checking_basics():
    st = parse_statement_text(FAKE_CHECKING)
    assert st.kind == "checking"
    assert st.period_end == date(2026, 10, 22)
    assert st.account_last4 == "3333"
    assert len(st.transactions) == 6  # Beginning/Ending balance are not transactions


def test_checking_signs_are_flipped():
    t = parse_statement_text(FAKE_CHECKING).transactions
    assert t[1].amount == 38.26      # money out -> positive (spent)
    assert t[2].amount == 1676.19
    assert t[0].amount == -1205.87   # money in -> negative


def test_wrapped_description_is_joined():
    first = parse_statement_text(FAKE_CHECKING).transactions[0]
    assert first.description.endswith("Extra wrapped text line one Extra wrapped text line two")


def test_page_header_is_not_joined_to_description():
    zelle = parse_statement_text(FAKE_CHECKING).transactions[3]
    assert zelle.description == "Zelle Payment To Test Recipient 12345"


def test_checking_year_boundary():
    text = ("December 20, 2026 through January 19, 2027\nBeginning Balance $1.00\n"
            "12/28 Thing 1 -5.00 10.00\n01/03 Thing 2 -6.00 4.00\n")
    t = parse_statement_text(text).transactions
    assert t[0].date == date(2026, 12, 28)
    assert t[1].date == date(2027, 1, 3)


# ---------------------------------------------------------------- rules for checking

RULES = load_all_rules(personal_path="/nonexistent.json")


def test_card_purchase_prefix_is_removed():
    assert clean_description("Card Purchase 10/01 Costco Whse #0001 Sampletown ZZ Card 1234") \
        == "Costco Whse #0001 Sampletown ZZ"
    assert classify("Card Purchase 10/01 Costco Whse #0001 Sampletown ZZ Card 1234", RULES).merchant == "Costco"


@pytest.mark.parametrize("description, category, subcategory", [
    ("Payment To Chase Card Ending IN 1234", "Transfers", "Credit Card Payment"),
    ("Payment Thank You-Mobile", "Transfers", "Credit Card Payment"),
    ("Zelle Payment From John Doe 123", "Income", "Zelle & Transfers In"),
    ("Zelle Payment To Test Recipient 12345", "Person to Person", "Zelle"),
    ("Acme Corp Payroll PPD ID: 999", "Income", "Salary"),
    ("Online Transfer To Sav ...5678", "Transfers", "Savings"),
    ("Non-Chase ATM Withdrawal 10/02", "Cash", "ATM Withdrawal"),
])
def test_checking_rules(description, category, subcategory):
    c = classify(description, RULES)
    assert (c.category, c.subcategory) == (category, subcategory)


def test_unknown_money_into_checking_is_income():
    c = classify_row("Mystery Deposit", -50.00, "checking", RULES)
    assert (c.category, c.subcategory) == ("Income", "Other Income")


def test_unknown_refund_on_card_stays_uncategorized():
    assert classify_row("Mystery Refund", -50.00, "credit_card", RULES).category == "Miscellaneous"


def test_ollama_never_offered_income_or_transfers():
    assert "Income" not in llm.CHOICES and "Transfers" not in llm.CHOICES


# ---------------------------------------------------------------- folders

CARD_CSV = "Date,Description,Amount\n10/01/2026,COSTCO WHSE #1,100.00\n10/02/2026,SUSHI PLACE XYZ,40.00\n" \
           "10/03/2026,SUSHI PLACE XYZ,25.00\n10/04/2026,USPS 1,1.25\n10/04/2026,USPS 1,1.25\n"
CHECKING_CSV = "Posting Date,Description,Amount,Balance\n10/05/2026,Payment To Chase Card Ending IN 1234,-500.00,1000\n" \
               "10/06/2026,Acme Payroll,2000.00,3000\n10/07/2026,WALMART #1,-20.00,2980\n"


@pytest.fixture
def env(tmp_path, monkeypatch):
    root = tmp_path / "statements"
    (root / "2026-10").mkdir(parents=True)
    (root / "2026-10" / "card.csv").write_text(CARD_CSV)
    (root / "2026-10" / "checking.csv").write_text(CHECKING_CSV)
    conn = db.connect(tmp_path / "test.db")
    paths = {"personal_path": tmp_path / "personal.json"}
    settings_path = tmp_path / "settings.json"
    calls = []

    def fake_post(url, payload, timeout):
        calls.append(payload["messages"][1]["content"])
        answer = {"merchant": "Sushi Place", "category": "Restaurants/Food", "subcategory": "Japanese"}
        return {"message": {"content": json.dumps(answer)}}

    monkeypatch.setattr(llm, "_post_json", fake_post)
    return conn, root, paths, settings_path, calls


def test_scan_finds_files_with_month_and_type(env):
    conn, root, _, settings_path, _ = env
    found = {f.path.name: f for f in scan_folder(conn, root, settings_path)}
    assert set(found) == {"card.csv", "checking.csv"}
    assert found["card.csv"].month == "2026-10"
    assert found["card.csv"].kind == "credit_card"
    assert found["checking.csv"].kind == "checking"
    assert found["card.csv"].person is None  # never seen -> ask


def test_import_folder_then_nothing_new(env):
    conn, root, paths, settings_path, _ = env
    for f in scan_folder(conn, root, settings_path):
        import_found(conn, f, "Me", use_llm=False, settings_path=settings_path, **paths)
    assert len(db.all_rows(conn)) == 8
    assert scan_folder(conn, root, settings_path) == []


def test_renamed_or_moved_copy_is_not_imported_again(env):
    conn, root, paths, settings_path, _ = env
    for f in scan_folder(conn, root, settings_path):
        import_found(conn, f, "Me", use_llm=False, settings_path=settings_path, **paths)
    (root / "2026-10" / "card copy.csv").write_text(CARD_CSV)
    assert scan_folder(conn, root, settings_path) == []


def test_person_is_remembered_for_next_month(env):
    conn, root, paths, settings_path, _ = env
    for f in scan_folder(conn, root, settings_path):
        import_found(conn, f, "Partner" if f.kind == "credit_card" else "Joint",
                     use_llm=False, settings_path=settings_path, **paths)
    (root / "2026-11").mkdir()
    (root / "2026-11" / "card.csv").write_text("Date,Description,Amount\n11/01/2026,TARGET,9.00\n")
    nov = scan_folder(conn, root, settings_path)
    assert [(f.month, f.person) for f in nov] == [("2026-11", "Partner")]


def test_card_payment_from_checking_is_a_transfer_and_payroll_is_income(env):
    conn, root, paths, settings_path, _ = env
    for f in scan_folder(conn, root, settings_path):
        import_found(conn, f, "Me", use_llm=False, settings_path=settings_path, **paths)
    rows = {r["description"]: r for r in db.all_rows(conn)}
    payment = rows["Payment To Chase Card Ending IN 1234"]
    assert payment["category"] == "Transfers" and payment["amount"] == 500.00
    assert rows["Acme Payroll"]["category"] == "Income" and rows["Acme Payroll"]["amount"] == -2000.00
    assert rows["WALMART #1"]["amount"] == 20.00


def test_ollama_asked_once_per_merchant(env):
    conn, root, paths, settings_path, calls = env
    r = import_path(conn, root / "2026-10" / "card.csv", use_llm=True, settings_path=settings_path, **paths)
    assert r.by_ollama == 1 and len(calls) == 1
    assert read_rules_file(paths["personal_path"])[0]["keywords"] == ["SUSHI PLACE XYZ"]
    sushi = [x for x in db.all_rows(conn) if x["merchant"] == "Sushi Place"]
    assert len(sushi) == 2 and all(x["source"] == "ollama" for x in sushi)


def test_identical_rows_in_one_file_are_both_kept(env):
    conn, root, paths, settings_path, _ = env
    import_path(conn, root / "2026-10" / "card.csv", use_llm=False, settings_path=settings_path, **paths)
    assert len([r for r in db.all_rows(conn) if r["description"] == "USPS 1"]) == 2


def test_same_file_twice_returns_none(env):
    conn, root, paths, settings_path, _ = env
    assert import_path(conn, root / "2026-10" / "card.csv", use_llm=False, settings_path=settings_path, **paths)
    assert import_path(conn, root / "2026-10" / "card.csv", use_llm=False, settings_path=settings_path, **paths) is None


def test_reclassify_keeps_hand_edits_but_updates_rule_rows(env):
    conn, root, paths, settings_path, _ = env
    import_path(conn, root / "2026-10" / "card.csv", use_llm=False, settings_path=settings_path, **paths)
    costco = next(r for r in db.all_rows(conn) if r["merchant"] == "Costco")
    db.update_classification(conn, costco["id"], "Costco", "Shopping", "General Merchandise", "manual")

    add_personal_rule("SUSHI PLACE", "Sushi Place", "Restaurants/Food", "Japanese", "manual",
                      paths["personal_path"])
    assert reclassify(conn, **paths) == 2
    rows = {r["id"]: r for r in db.all_rows(conn)}
    assert rows[costco["id"]]["category"] == "Shopping"            # your edit survived
    sushi = [r for r in rows.values() if r["merchant"] == "Sushi Place"]
    assert all(r["source"] == "rule" for r in sushi)                 # personal rule -> "rule", not "you"


def test_delete_file_allows_reimport(env):
    conn, root, paths, settings_path, _ = env
    import_path(conn, root / "2026-10" / "card.csv", use_llm=False, settings_path=settings_path, **paths)
    file_id = db.all_files(conn)[0]["id"]
    assert db.delete_file(conn, file_id) == 5
    assert len(scan_folder(conn, root, settings_path)) == 2


# ---------------------------------------------------------------- statements list

from app.importer import folder_status, move_to_trash  # noqa: E402


def statuses(conn, root, settings_path):
    return {(e.month, e.name): e.status for e in folder_status(conn, root, settings_path)}


def test_folder_status_shows_new_imported_image_copy_and_missing(env):
    conn, root, paths, settings_path, _ = env
    import_path(conn, root / "2026-10" / "card.csv", use_llm=False, settings_path=settings_path, **paths)
    (root / "2026-10" / "screenshot.png").write_bytes(b"fake image")
    (root / "2026-10" / "card again.csv").write_text(CARD_CSV)
    (root / "2026-10" / "notes.csv").write_text("hello\nworld\n")
    assert statuses(conn, root, settings_path) == {
        ("2026-10", "card.csv"): "imported",
        ("2026-10", "card again.csv"): "copy",
        ("2026-10", "checking.csv"): "new",
        ("2026-10", "screenshot.png"): "image",
        ("2026-10", "notes.csv"): "error",
    }
    (root / "2026-10" / "card.csv").unlink()
    (root / "2026-10" / "card again.csv").unlink()
    assert statuses(conn, root, settings_path)[("2026-10", "card.csv")] == "missing"


def test_move_to_trash_keeps_both_when_names_clash(tmp_path, monkeypatch):
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    monkeypatch.setattr("sys.platform", "darwin")
    (tmp_path / ".Trash").mkdir()
    for _ in range(2):
        f = tmp_path / "a.csv"
        f.write_text("x")
        move_to_trash(f)
    assert sorted(p.name for p in (tmp_path / ".Trash").iterdir()) == ["a (1).csv", "a.csv"]


def test_change_whose_statement(env):
    conn, root, paths, settings_path, _ = env
    import_path(conn, root / "2026-10" / "card.csv", use_llm=False, settings_path=settings_path, **paths)
    f = db.all_files(conn)[0]
    db.set_file_person(conn, f["id"], "Partner")
    assert {r["person"] for r in db.all_rows(conn)} == {"Partner"}


@pytest.mark.parametrize("description", [
    "Online Transfer To American Express Savings",
    "AMERICAN EXPRESS HYSA ACH TRNSFR",
    "AMEX PERSONAL SAVINGS",
    "XFER TO AMEX SAV",
])
def test_amex_savings(description):
    from app.categories import NON_SPENDING
    c = classify_row(description, 125, "checking", RULES)
    assert (c.category, c.subcategory) == ("Transfers", "Savings")
    assert c.category in NON_SPENDING


@pytest.mark.parametrize("description,amount,kind", [
    ("Transfer to Amex", 100, "checking"),
    ("AMEX EPAYMENT", 55, "checking"),
    ("American Express transfer fee", 5, "checking"),
    ("Transfer to American Express", 55, "credit_card"),
    ("Transfer from American Express", -55, "checking"),
    ("American Express Travel", 55, "checking"),
])
def test_other_amex_activity(description, amount, kind, monkeypatch):
    monkeypatch.setattr("app.settings.load", lambda: {})
    assert classify_row(description, amount, kind, RULES).subcategory != "Savings"


def test_existing_savings_and_manual_edits(env):
    from app.importer import apply_category_overrides
    conn, root, paths, settings_path, _ = env
    path = root / "sample.csv"
    path.write_text("Date,Description,Amount,Balance\n"
                    "2026-01-01,Transfer to Amex Savings,100,200\n"
                    "2026-01-02,Transfer to Amex Savings,50,150\n")
    import_path(conn, path, settings_path=settings_path, use_llm=False, **paths)
    a, b = db.all_rows(conn)
    db.update_classification(conn, a["id"], "Unknown", "Other", "Other", "ollama")
    db.update_classification(conn, b["id"], "Custom", "Other", "Other", "manual")
    rows = apply_category_overrides(conn, db.all_rows(conn))
    assert [r["subcategory"] for r in rows] == ["Savings", "Other"]
    before = conn.total_changes
    apply_category_overrides(conn, db.all_rows(conn))
    assert conn.total_changes == before


@pytest.mark.parametrize("description", [
    "Discover Mobile", "DISCOVER MOBILE CAP ONE MOBILE PMT",
    "ACH Cap One Mobile Pmt 1234", "CAPONE MOBILE PYMT",
])
def test_mobile_repayments(description):
    for kind, amount in [("checking", 75), ("credit_card", -75)]:
        result = classify_row(description, amount, kind, RULES)
        assert (result.category, result.subcategory) == ("Transfers", "Credit Card Payment")
    assert classify_row(description, 75, "credit_card", RULES).category != "Transfers"


def test_historical_repayments_count_only_original_spending(env):
    from app.categories import NON_SPENDING
    from app.importer import apply_category_overrides
    conn, root, paths, settings_path, _ = env
    path = root / "payments.csv"
    path.write_text("Date,Description,Amount,Balance\n"
                    "2026-01-01,Discover Mobile,50,200\n"
                    "2026-01-02,Cap One Mobile PMT,25,175\n")
    import_path(conn, path, settings_path=settings_path, use_llm=False, **paths)
    card = root / "purchases.csv"
    card.write_text("Date,Description,Amount\n2026-01-01,Costco,75\n")
    import_path(conn, card, settings_path=settings_path, use_llm=False, **paths)
    conn.execute("UPDATE transactions SET category='Other', source='ollama' WHERE account_type='checking'")
    conn.commit()
    rows = apply_category_overrides(conn, db.all_rows(conn))
    assert sum(r["amount"] for r in rows if r["category"] not in NON_SPENDING) == 75
    assert sum(r["subcategory"] == "Credit Card Payment" for r in rows) == 2


def test_robinhood_debits_are_investments(env):
    from app.categories import NON_SPENDING, is_valid
    from app.importer import apply_category_overrides
    conn, root, paths, settings_path, _ = env
    path = root / "brokerage.csv"
    path.write_text("Date,Description,Amount,Balance\n"
                    "2026-01-01,Robinhood Securities ACH Debit,-125,500\n"
                    "2026-01-02,ROBINHOOD DEBITS,-25,475\n")
    import_path(conn, path, settings_path=settings_path, use_llm=False, **paths)
    assert all(r["category"] == "Investments" for r in db.all_rows(conn))
    conn.execute("UPDATE transactions SET category='Other', source='none'")
    conn.commit()
    rows = apply_category_overrides(conn, db.all_rows(conn))
    assert all(r["category"] == "Investments" and r["merchant"] == "Robinhood" for r in rows)
    assert is_valid("Investments", "Brokerage")
    assert "Investments" in NON_SPENDING
    assert sum(r["amount"] for r in rows if r["category"] == "Investments") == 150


@pytest.mark.parametrize("description,amount,kind", [
    ("Robinhood Gold subscription", 5, "checking"),
    ("Robinhood fee", 1, "checking"),
    ("Robinhood ACH", -100, "checking"),
    ("Robinhood", 50, "credit_card"),
])
def test_other_robinhood_activity(description, amount, kind):
    assert classify_row(description, amount, kind, RULES).category != "Investments"


def test_shopping_overrides(env):
    from app.importer import apply_category_overrides
    conn, root, paths, settings_path, _ = env
    path = root / "shopping.csv"
    path.write_text("Date,Description,Amount\n"
                    "2026-01-01,HOMEGOODS #123,35\n"
                    "2026-01-02,Aldi0001,40\n"
                    "2026-01-03,Home Goods,-10\n")
    import_path(conn, path, settings_path=settings_path, use_llm=False, **paths)
    assert [r["merchant"] for r in db.all_rows(conn)] == ["HomeGoods", "ALDI", "HomeGoods"]
    conn.execute("UPDATE transactions SET category='Groceries',source='ollama'")
    conn.commit()
    rows = apply_category_overrides(conn, db.all_rows(conn))
    assert [r["category"] for r in rows] == ["Shopping", "Groceries", "Shopping"]
    assert sum(r["amount"] for r in rows) == 65


@pytest.mark.parametrize("description,category,subcategory", [
    ("KOREAN AIR 12345", "Transportation", "Flights"),
    ("KoreanAir001", "Transportation", "Flights"),
    ("Wise Inc. ACH", "Transfers", "Transfer"),
    ("UBER *EATS", "Restaurants/Food", "Food Delivery"),
    ("Uber Eats", "Restaurants/Food", "Food Delivery"),
    ("Panda Express #24", "Restaurants/Food", "Chinese"),
    ("Google *Google One*", "Subscriptions", "Software & Web"),
])
def test_recurring_categories(description, category, subcategory):
    result = classify_row(description, 100, "checking", RULES)
    assert (result.category, result.subcategory) == (category, subcategory)


def test_recurring_history_and_future_preferences(env):
    from app.importer import apply_category_overrides
    conn, root, paths, settings_path, _ = env
    path = root / "recurring.csv"
    path.write_text("Date,Description,Amount\n"
                    "2026-01-01,Wise Inc.,100\n2026-01-02,Korean Air,50\n")
    import_path(conn, path, settings_path=settings_path, use_llm=False, **paths)
    conn.execute("UPDATE transactions SET category='Other', source='ollama'")
    conn.commit()
    db.update_classification(conn, db.all_rows(conn)[1]["id"], "Custom", "Other", "Other", "manual")
    personal = paths["personal_path"]
    add_personal_rule("WISE INC", "Guess", "Other", "Other", "ollama", personal)
    rules = load_all_rules(personal)
    rows = apply_category_overrides(conn, db.all_rows(conn), rules)
    assert rows[0]["subcategory"] == "Transfer"
    assert rows[1]["merchant"] == "Custom"
    assert classify_row("Wise Inc. 222", 125, "checking", rules).subcategory == "Transfer"
    add_personal_rule("WISE INC", "Custom", "Other", "Other", "manual", personal)
    assert classify_row("Wise Inc.", 125, "checking", load_all_rules(personal)).merchant == "Custom"
    assert classify_row("Google *YouTube", 10, "checking", rules).merchant != "Google One"


def test_legacy_miscellaneous_label(env):
    conn, root, paths, settings_path, _ = env
    import_path(conn, root / "2026-10" / "card.csv", settings_path=settings_path,
                use_llm=False, **paths)
    row = db.all_rows(conn)[0]
    db.update_classification(conn, row["id"], "Example", "Uncategorized", "Uncategorized", "none")
    updated = db.all_rows(conn)[0]
    assert updated["category"] == updated["subcategory"] == "Miscellaneous"
    assert updated["amount"] == row["amount"]


def test_balance_source_and_replaced_statement(tmp_path, monkeypatch):
    from app import importer
    from app.expense_tools import Data, execute, make_step
    import pandas as pd

    path = tmp_path / "sample.pdf"
    path.write_bytes(b"original")
    with db.connect(tmp_path / "sample.db") as conn:
        file_id = db.add_file(conn, sha256=importer.sha256_of(path), path=str(path), name=path.name,
                              month="2026-10", person="Me", account_type="checking", account_key="checking:3333")
        path.write_bytes(b"replacement")
        monkeypatch.setattr(importer, "read_statement", lambda _: parse_statement_text(FAKE_CHECKING))
        assert importer.backfill_balances(conn) == 0
        path.write_bytes(b"original")
        assert importer.backfill_balances(conn) == 1
        for i, amount in enumerate([4, -10]):
            db.insert(conn, [dict(uid=str(i), file_id=file_id, month="2026-11", person="Me",
                account_type="checking", date="2026-11-01", description="Sample", amount=amount,
                merchant="Sample", category="Other", subcategory="Other", source="rule")])
        balance = db.checking_balances(conn)[0]
        assert balance["balance"] == round(balance["statement_balance"] + 6, 2)
        rows = pd.DataFrame(db.all_rows(conn))
        rows["date"] = pd.to_datetime(rows["date"])
        answer = execute(make_step(tool="balance"), Data(rows, rows, rows, balances=(balance,)))
        assert answer.sources[0][1].Amount.sum() == 6
        assert "2026-10-22" in answer.text


def test_manual_rule_beats_special_cases_and_model_but_not_direct_edits(env):
    from app.importer import apply_category_overrides
    conn, root, paths, settings_path, _ = env
    personal = paths["personal_path"]
    path = root / "custom.csv"
    path.write_text("Date,Description,Amount\n2026-01-01,ALDI,20\n2026-01-02,ALDI,25\n")
    import_path(conn, path, settings_path=settings_path, use_llm=False, **paths)
    first, second = db.all_rows(conn)
    db.update_classification(conn, first["id"], "My edit", "Transfers", "Zelle & Transfers In", "manual")
    add_personal_rule("ALDI", "My rule", "Housing", "Home Improvement", "manual", personal)
    add_personal_rule("ALDI", "Guess", "Other", "Other", "ollama", personal)
    rules = load_all_rules(personal)
    assert classify_row("ALDI", 10, "checking", rules).category == "Housing"
    rows = apply_category_overrides(conn, db.all_rows(conn), rules)
    assert [r["category"] for r in rows] == ["Transfers", "Housing"]
    reclassify(conn, personal_path=personal)
    assert [r["subcategory"] for r in db.all_rows(conn)] == ["Zelle & Transfers In", "Home Improvement"]


def test_reimport_restores_only_the_edited_occurrence_even_after_rename(env):
    conn, root, paths, settings_path, _ = env
    path = root / "2026-10" / "card.csv"
    import_path(conn, path, use_llm=False, settings_path=settings_path, **paths)
    first, second = db.all_rows(conn)[-2:]
    assert first["description"] == second["description"]
    db.update_classification(conn, second["id"], "Earlier", "Other", "Other", "manual")
    db.update_classification(conn, second["id"], "Latest", "Housing", "Home Improvement", "manual")
    db.update_classification(conn, second["id"], "Guess", "Other", "Other", "ollama")
    assert db.delete_file(conn, second["file_id"]) == 5
    assert not db.all_rows(conn)
    conn.close()
    conn = db.connect(root.parent / "test.db")
    renamed = path.rename(root / "renamed.csv")
    result = import_path(conn, renamed, use_llm=False, settings_path=settings_path, **paths)
    assert result.restored == 1
    reclassify(conn, **paths)
    first, second = db.all_rows(conn)[-2:]
    assert first["source"] != "manual"
    assert [second[k] for k in ("merchant", "category", "subcategory", "source")] == [
        "Latest", "Housing", "Home Improvement", "manual"]
    assert conn.execute("SELECT COUNT(*) FROM manual_edits").fetchone()[0] == 1


def test_old_ledger_manual_edits_migrate_before_removal(env):
    import sqlite3
    conn, root, paths, settings_path, calls = env
    path = root / "sample.csv"
    path.write_text("Date,Description,Amount\n2026-01-02,Mystery Shop,12.00\n")
    import_path(conn, path, use_llm=False, settings_path=settings_path, **paths)
    conn.execute("DROP TABLE manual_edits")
    conn.execute("UPDATE transactions SET source='manual', merchant='Saved name'")
    conn.commit()
    conn.close()
    conn = db.connect(root.parent / "test.db")
    assert conn.execute("SELECT merchant FROM manual_edits").fetchone()[0] == "Saved name"
    file_id = db.all_files(conn)[0]["id"]
    conn.execute("""CREATE TRIGGER fail_restore BEFORE INSERT ON manual_edits
                    BEGIN SELECT RAISE(ABORT, 'archive unavailable'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        db.delete_file(conn, file_id)
    assert len(db.all_rows(conn)) == 1
    conn.execute("DROP TRIGGER fail_restore")
    db.delete_file(conn, file_id)
    result = import_path(conn, path, use_llm=True, settings_path=settings_path, **paths)
    assert calls == [] and result.restored == 1
    assert db.all_rows(conn)[0]["merchant"] == "Saved name"


def test_reimport_does_not_turn_edit_into_a_merchant_rule(env):
    conn, root, paths, settings_path, _ = env
    path = root / "sample.csv"
    path.write_text("Date,Description,Amount\n2026-01-02,ALDI,12.00\n")
    import_path(conn, path, use_llm=False, settings_path=settings_path, **paths)
    row = db.all_rows(conn)[0]
    db.update_classification(conn, row["id"], "One purchase", "Gas", "Gas Station", "manual")
    db.delete_file(conn, row["file_id"])
    path.write_text("Date,Description,Amount\n2026-01-03,ALDI,12.00\n")
    result = import_path(conn, path, use_llm=False, settings_path=settings_path, **paths)
    assert result.restored == 0 and db.all_rows(conn)[0]["category"] == "Groceries"


@pytest.mark.parametrize("description,amount,expected", [
    ("Zelle received", -100, "Zelle & Transfers In"),
    ("Zelle payment to Sample", 100, "Zelle"),
    ("Interest earned", -2, "Interest"),
    ("Direct deposit", -25, "Other Income"),
    ("Acme Payroll Direct Deposit", -500, "Salary"),
])
def test_money_in_classification(description, amount, expected):
    assert classify_row(description, amount, "checking", RULES).subcategory == expected
