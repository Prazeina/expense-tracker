"""Use synthetic dates, including a partial December and a leap year."""
from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from app import classifier, comparison, db, llm, settings


def test_matching_calendar_cutoffs():
    assert [w.end for w in comparison.windows("2024-02", "2024-03")] == [29, 31]
    assert [w.end for w in comparison.windows("2024-02", "2024-03", 31)] == [29, 29]
    assert [w.end for w in comparison.windows("2026-12", "2027-01", 12)] == [12, 12]
    with pytest.raises(ValueError):
        comparison.windows("2026-11", "2026-11")


def test_new_and_disappearing_categories_and_negative_baseline():
    first = pd.DataFrame({"category": ["Groceries", "Shopping"], "amount": [20, -2]})
    second = pd.DataFrame({"category": ["Shopping", "Housing"], "amount": [12, 300]})
    changes = comparison.category_changes(first, second)
    assert changes.index.tolist() == ["Housing", "Groceries", "Shopping"]
    assert changes.change.tolist() == [300, -20, 12]
    assert comparison.percentage(0, 300) == comparison.percentage(-2, 12) == "—"
    assert comparison.percentage(20, 0) == "-100.0%"


RECORDS = [
    ("2026-11-01", "Income", "PAYROLL", -900),
    ("2026-11-02", "Groceries", "Market", 100),
    ("2026-11-25", "Shopping", "Store", 30),
    ("2026-12-01", "Income", "PAYROLL", -1000),
    ("2026-12-02", "Groceries", "Market", 80),
    ("2026-12-03", "Groceries", "Return", -10),
    ("2026-12-22", "Transfers", "Received", -50),
]


def test_left_over_counts_refunds_once():
    rows = pd.DataFrame(RECORDS[3:], columns=["date", "category", "description", "amount"])
    rows["account_type"] = "checking"
    assert comparison.summary(rows) == {"Money in": 1060, "Income generated": 1000, "Spent": 70,
                                         "Invested": 0, "Left over": 980}


@pytest.fixture
def panel(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(classifier, "PERSONAL_RULES_FILE", tmp_path / "rules.json")
    monkeypatch.setattr(llm, "is_available", lambda *a, **k: False)
    monkeypatch.setattr(settings, "load", lambda: dict(people=["Me", "Joint"], statements_dir=str(tmp_path / "empty")))
    with db.connect() as conn:
        file_id = db.add_file(conn, sha256="sample", path="fake", name="fake", month="2026-12",
                              person="Me", account_key="test", account_type="checking")
        for i, (day, category, merchant, cost) in enumerate(RECORDS + [("2026-12-15","Shopping","Other",50)]):
            db.insert(conn, [dict(uid=str(i), file_id=file_id, month="2026-12",
                person="Joint" if merchant == "Other" else "Me", account_type="checking",
                date=day, description=merchant, amount=cost, merchant=merchant,
                category=category, subcategory="Other", source="manual")])
    app = AppTest.from_file(str(Path(__file__).parents[1]/"dashboard.py"), default_timeout=20).run()
    app.multiselect(key="filter_people").set_value(["Me"])
    app.multiselect(key="filter_months").set_value(["2026-12"]).run()
    app.toggle(key="compare_months").set_value(True).run()
    assert not app.exception
    return app


def test_compare_dashboard_and_drilldowns(panel):
    app = panel
    assert app.slider(key="compare_through").value == 22
    assert not app.get("plotly_chart")
    headings = [m.value for m in app.markdown if m.value.startswith("#### ")]
    assert "#### Cumulative net spending" not in headings
    assert "#### Purchases by category" in headings
    assert "#### Money received" in headings
    for element in [*app.caption, *app.markdown]:
        assert "Select a total to see its transactions" not in element.value
        assert "Left over counts refunds once" not in element.value
    totals = {m.label: m for m in app.metric}
    assert totals["Spent"].value == "$70.00" and "less (30.0%)" in totals["Spent"].delta
    assert totals["Invested"].value == "$0.00"
    assert totals["Income generated"].value == "$1,000.00"

    def amounts():
        assert not app.exception and app.session_state.main_tab == "📝 Transactions"
        return sorted(next(f.value.amount.tolist() for f in app.dataframe if "remember" in f.value))

    app.button(key="open_spent").click().run()
    assert amounts() == [-10, 80]
    app.button(key="base_Spent").click().run()
    assert amounts() == [100]
    app.button(key="compare_2026-12_0").click().run()
    assert amounts() == [80]
    assert app.multiselect(key="sheet_cats").value == ["Groceries"]
    app.button(key="compare_change_0").click().run()
    assert amounts() == [80, 100]
    assert "$20.00 less (20.0%)" in app.button(key="compare_change_0").label
    assert not any("Biggest changes" in m.value for m in app.markdown)
    app.button(key="received_2026-12_0").click().run()
    assert amounts() == [1000]
    app.button(key="received_2026-12_2").click().run()
    assert amounts() == [10]
    app.button(key="received_2026-11_2").click().run()
    assert any("No transactions match" in c.value for c in app.caption)
    app.button(key="open_left_over").click().run()
    assert sum(amounts()) == 980
    app.segmented_control(key="compare_mode").set_value("Full month").run()
    assert not app.exception and app.warning
    assert app.button(key="base_Spent").label.endswith("$130.00")
    app.segmented_control(key="compare_mode").set_value("Same period").run()
    assert app.slider(key="compare_through").value == 22
    app.slider(key="compare_through").set_value(2).run()
    assert next(m.value for m in app.metric if m.label == "Spent") == "$80.00"
    app.toggle(key="compare_months").set_value(False).run()
    assert not app.exception and app.multiselect(key="filter_months").value == ["2026-12"]


def test_compare_exclusions_and_missing_history(panel):
    app = panel
    app.multiselect(key="excluded_merchants").set_value(["Market"]).run()
    assert not app.exception
    assert next(m.value for m in app.metric if m.label == "Spent") == "-$10.00"
    app.multiselect(key="filter_people").set_value(["Joint"]).run()
    assert not app.exception and not app.metric
    assert any("No matching records" in m.value for m in app.info)


def test_receipts_and_card_credits_are_separate_from_purchases():
    rows = pd.DataFrame([
        ("checking", "Income", "Salary", "Payroll", -900),
        ("checking", "Other", "Other", "Zelle from Lee", -100),
        ("checking", "Transfers", "Transfer", "Bank transfer", -50),
        ("checking", "Other", "Other", "Shop refund", -30),
        ("checking", "Income", "Other Income", "Deposit", -10),
        ("credit_card", "Shopping", "Other", "Shop refund", -25),
        ("credit_card", "Transfers", "Credit Card Payment", "Card payment", -500),
        ("credit_card", "Shopping", "Other", "Shop", 15),
    ], columns=["account_type", "category", "subcategory", "description", "amount"])
    empty = rows.iloc[:0]
    sources = comparison.receipt_changes(empty, rows)
    assert sources.after.to_dict() == {
        "Payroll": 900, "Zelle received": 100, "Other transfers": 50,
        "Refunds & other credits": 30, "Other deposits": 10,
    }
    assert sources.after.sum() == comparison.summary(rows)["Money in"]
    assert comparison.card_credits(rows).amount.tolist() == [-25]
    assert comparison.category_changes(empty, rows).after.to_dict() == {"Shopping": 15}


def test_changes_use_words_and_handle_zero():
    from app.compare_ui import change_label
    def money(value):
        return f"${value:.2f}"
    assert change_label(100, 120, money) == "$20.00 more (20.0%)"
    assert change_label(100, 50, money) == "$50.00 less (50.0%)"
    assert change_label(0, 50, money) == "$50.00 more"
    assert change_label(0, 0, money) == "No change"
