"""Run the dashboard with isolated sample data only."""
from pathlib import Path
from streamlit.testing.v1 import AppTest
from app import classifier, db, settings, llm


def test_sidebar(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(classifier, "PERSONAL_RULES_FILE", tmp_path / "rules.json")
    monkeypatch.setattr(llm, "is_available", lambda *a, **k: False)
    monkeypatch.setattr(llm, "local_models", lambda *a: [])
    folder = tmp_path / "statements"
    monkeypatch.setattr(settings, "load", lambda: dict(people=["Me"], statements_dir=str(folder)))
    app = AppTest.from_file(str(Path(__file__).parents[1]/"dashboard.py"), default_timeout=20).run()
    assert not app.exception
    assert not app.sidebar.toggle
    assert app.sidebar.button[0].label == "Import new files"
    assert all(e.label != "Connected banks" for e in app.sidebar.expander)
    assert app.expander and any(e.label == "Import settings" for e in app.expander)
    app.sidebar.button[0].click().run()
    assert not app.exception and app.toast
    with db.connect() as conn:
        for month, cost in [("2026-01", 12), ("2026-02", 30)]:
            file_id = db.add_file(conn, sha256=month, path="fake", name="fake", month=month,
                                  person="Me", account_key="test", account_type="checking")
            db.insert(conn, [dict(uid=month, file_id=file_id, month=month, person="Me",
                       account_type="checking", date=month+"-01", description="Sample",
                       amount=cost, merchant="Sample", category="Groceries", subcategory="Other", source="rule")])
    app.run()
    assert not app.exception
    assert [e.label for e in app.sidebar.expander] == ["Exclude"]
    assert [m.label for m in app.sidebar.multiselect] == ["Month", "Person", "Account", "Categories", "Merchants"]
    assert all(not m.value for m in app.sidebar.multiselect)
    assert next(m.value for m in app.metric if "💸 Spent" in m.label) == "$42.00"
    assert next(m.value for m in app.metric if m.label == "Invested") == "$0.00"
    app.toggle(key="sheet_review").set_value(True).run()
    assert not app.exception
    assert any(c.value == "No transactions need review for these filters." for c in app.caption)
    assert not any("Save changes" in b.label for b in app.button)
    assert not any("remember" in frame.value.columns for frame in app.dataframe)
    app.toggle(key="sheet_review").set_value(False).run()
    app.text_input(key="sheet_search").set_value("missing merchant").run()
    assert any(c.value == "No transactions match these filters." for c in app.caption)
    app.text_input(key="sheet_search").set_value("").run()
    assert any("remember" in frame.value.columns for frame in app.dataframe)
    app.sidebar.multiselect[0].set_value(["2026-01"]).run()
    assert not app.exception and next(m.value for m in app.metric if "💸 Spent" in m.label) == "$12.00"
    app.button(key="open_ask").click().run()
    app.button(key="ask_merchant").click().run()
    assert "Sample ($12.00)" in app.text[-1].value
    app.chat_input(key="ask_input").set_value("Top category?").run()
    assert "Groceries ($12.00)" in app.text[-1].value
    app.chat_input(key="ask_input").set_value("How much did I spend in March?").run()
    assert "Ollama isn’t connected" in app.text[-1].value
    app.chat_input(key="ask_input").set_value("How much did I spend?").run()
    assert any(m.label == "💸 Spent" and m.value == "$12.00" for m in app.metric)
    app.button(key="close_ask").click().run()
    assert not app.exception and app.button(key="open_ask")
    assert app.sidebar.multiselect[0].value == ["2026-01"]
    app.sidebar.multiselect[0].set_value([]).run()
    assert next(m.value for m in app.metric if "💸 Spent" in m.label) == "$42.00"

    with db.connect() as conn:
        db.insert(conn, [dict(uid=description, file_id=file_id, month=month, person="Me",
                              account_type="checking", date=month+"-02", description=description,
                              amount=amount, merchant="Sample", category=category,
                              subcategory="Other", source="rule")
                         for description, amount, category in [
                             ("Robinhood Debit", 150, "Other"), ("Payroll", -500, "Income")]])
    app.run()
    assert not app.exception
    totals = {m.label: m.value for m in app.metric}
    assert {"Total spent", "Purchases", "Refunds", "Top category"}.isdisjoint(totals)
    assert {"💰 Money in", "💸 Spent", "🏦 Left over"} <= totals.keys()
    assert totals["Invested"] == "$150.00"
    assert totals["💸 Spent"] == "$42.00"


def test_month_filter_uses_transaction_dates_across_statement_cycles(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(classifier, "PERSONAL_RULES_FILE", tmp_path / "rules.json")
    monkeypatch.setattr(llm, "is_available", lambda *a, **k: False)
    monkeypatch.setattr(llm, "local_models", lambda *a: [])
    monkeypatch.setattr(settings, "load", lambda: dict(people=["Me"], statements_dir=str(tmp_path / "empty")))
    with db.connect() as conn:
        for month, entries in [
            ("2026-12", [("2026-11-30", 10), ("2026-12-01", 20)]),
            ("2027-01", [("2026-12-31", 30), ("2027-01-01", 40)]),
        ]:
            file_id = db.add_file(conn, sha256=month, path="fake", name=month, month=month,
                                  person="Me", account_key="test", account_type="credit_card")
            for day, cost in entries:
                db.insert(conn, [dict(uid=day, file_id=file_id, month=month, person="Me",
                    account_type="credit_card", date=day, description="Sample", amount=cost,
                    merchant="Sample", category="Shopping", subcategory="Clothing", source="rule")])
    app = AppTest.from_file(str(Path(__file__).parents[1]/"dashboard.py"), default_timeout=20).run()
    for month, total, label in [
        ("2026-12", "$50.00", "Dec 01, 2026 – Dec 31, 2026"),
        ("2026-11", "$10.00", "Nov 01, 2026 – Nov 30, 2026"),
        ("2027-01", "$40.00", "Jan 01, 2027 – Jan 31, 2027"),
    ]:
        app.sidebar.multiselect[0].set_value([month]).run()
        assert not app.exception
        assert any(c.value.startswith(label) for c in app.caption)
        assert next(m.value for m in app.metric if m.label == "💸 Spent") == total


def test_exclusions(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(classifier, "PERSONAL_RULES_FILE", tmp_path / "rules.json")
    monkeypatch.setattr(llm, "is_available", lambda *a, **k: False)
    monkeypatch.setattr(llm, "local_models", lambda *a: [])
    monkeypatch.setattr(settings, "load", lambda: dict(people=["Me"], statements_dir=str(tmp_path / "empty")))
    with db.connect() as conn:
        file_id = db.add_file(conn, sha256="fake", path="fake", name="fake", month="2026-01",
                              person="Me", account_key="test", account_type="checking")
        for i, (merchant, category, cost) in enumerate([
            ("Market", "Groceries", 120), ("Market", "Groceries", -20),
            ("Store", "Shopping", 35), ("Market", "Shopping", 5),
            ("Rent", "Housing", 300), ("Rent", "Income", -700),
        ]):
            db.insert(conn, [dict(uid=str(i), file_id=file_id, month="2026-01", person="Me",
                account_type="checking", date="2026-01-01", description=merchant, amount=cost,
                merchant=merchant, category=category, subcategory="Other", source="rule")])
    app = AppTest.from_file(str(Path(__file__).parents[1]/"dashboard.py"), default_timeout=20).run()

    def check(total):
        assert not app.exception
        assert next(m.value for m in app.metric if m.label == "💸 Spent") == total

    check("$440.00")
    assert app.multiselect(key="excluded_merchants").options[0] == "Rent · $300.00"
    app.multiselect(key="excluded_merchants").set_value(["Market"]).run()
    check("$335.00")
    app.multiselect(key="excluded_categories").set_value(["Shopping"]).run()
    check("$300.00")
    assert "$140.00" in app.info[0].value
    app.multiselect(key="excluded_merchants").set_value(["Market", "Rent"]).run()
    check("$0.00")
    next(b for b in app.sidebar.button if b.label == "Clear exclusions").click().run()
    check("$440.00")

    with db.connect() as conn:
        db.insert(conn, [dict(uid="return", file_id=file_id, month="2026-01", person="Me",
            account_type="checking", date="2026-01-01", description="Return", amount=-7,
            merchant="Returns", category="Other", subcategory="Other", source="rule")])
    app.run()
    app.multiselect(key="excluded_categories").set_value(["Groceries", "Shopping", "Housing"]).run()
    check("-$7.00")


def test_apply_chat_answer_to_dashboard(tmp_path, monkeypatch):
    from app import questions
    from app.expense_tools import make_step
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(classifier, "PERSONAL_RULES_FILE", tmp_path / "rules.json")
    monkeypatch.setattr(llm, "is_available", lambda *a, **k: False)
    monkeypatch.setattr(llm, "local_models", lambda *a: ["llama3.1:8b"])
    monkeypatch.setattr(llm, "warm", lambda model: None)
    monkeypatch.setattr(questions, "interpret", lambda q, context=(), **k: [
        make_step(period="2026-01", category="Groceries")])
    monkeypatch.setattr(settings, "load", lambda: dict(people=["Me"], statements_dir=str(tmp_path / "empty")))
    with db.connect() as conn:
        for month, cost, category in [("2026-01", 12, "Groceries"), ("2026-02", 30, "Shopping")]:
            file_id = db.add_file(conn, sha256=month, path="fake", name="fake", month=month,
                                  person="Me", account_key="test", account_type="checking")
            db.insert(conn, [dict(uid=month, file_id=file_id, month=month, person="Me",
                       account_type="checking", date=month + "-01", description="Sample",
                       amount=cost, merchant="Sample", category=category, subcategory="Other", source="rule")])
    app = AppTest.from_file(str(Path(__file__).parents[1]/"dashboard.py"), default_timeout=20).run()
    app.button(key="open_ask").click().run()
    app.chat_input(key="ask_input").set_value("Groceries in January?").run()
    assert "You spent $12.00 on groceries in January 2026." in [t.value for t in app.text]
    next(b for b in app.button if b.label == "Apply to dashboard").click().run()
    assert not app.exception
    assert app.sidebar.multiselect[0].value == ["2026-01"]
    assert app.multiselect(key="sheet_cats").value == ["Groceries"]
    assert next(m.value for m in app.metric if m.label == "💸 Spent") == "$12.00"
    assert any("Filters updated from Ask AI" in i.value for i in app.info)
    assert app.session_state.ask_sheet_uids == {"2026-01"}
    app.button(key="clear_ask_sheet").click().run()
    assert "ask_sheet_uids" not in app.session_state


def test_text_size_is_saved_and_applied(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(classifier, "PERSONAL_RULES_FILE", tmp_path / "rules.json")
    monkeypatch.setattr(llm, "is_available", lambda *a, **k: False)
    monkeypatch.setattr(llm, "local_models", lambda *a: [])
    saved = []
    monkeypatch.setattr(settings, "load", lambda: dict(people=["Me"], statements_dir=str(tmp_path / "empty")))
    monkeypatch.setattr(settings, "save", saved.append)
    app = AppTest.from_file(str(Path(__file__).parents[1]/"dashboard.py"), default_timeout=20).run()
    assert app.segmented_control(key="ui_text_size").value == "large" and not saved
    assert any("font-size: 18px" in m.value for m in app.markdown)
    app.segmented_control(key="ui_text_size").set_value("larger").run()
    assert not app.exception and saved[-1]["ui_text_size"] == "larger"
    assert any("font-size: 21px" in m.value for m in app.markdown)


def test_chat_balances_and_income_follow_dashboard_selection(tmp_path, monkeypatch):
    from app import questions
    from app.expense_tools import make_step
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(classifier, "PERSONAL_RULES_FILE", tmp_path / "rules.json")
    monkeypatch.setattr(llm, "local_models", lambda *a: ["llama3.1:8b"])
    monkeypatch.setattr(llm, "warm", lambda model: None)
    monkeypatch.setattr(settings, "load", lambda: dict(people=["Me", "Partner"],
                                                      statements_dir=str(tmp_path / "empty")))
    with db.connect() as conn:
        for owner, amount in [("Me", 100), ("Partner", 200)]:
            file_id = db.add_file(conn, sha256=owner, path="fake", name="fake", month="2026-01",
                person=owner, account_key=owner, account_type="checking", period_end="2026-01-31",
                ending_balance=amount)
            for category, cost in [("Income", -50), ("Shopping", 10)]:
                db.insert(conn, [dict(uid=owner + category, file_id=file_id, month="2026-01", person=owner,
                    account_type="checking", date="2026-01-01", description="Payroll" if category == "Income" else "Sample", amount=cost,
                    merchant="Sample", category=category, subcategory="Salary" if category == "Income" else "Other", source="rule")])
    app = AppTest.from_file(str(Path(__file__).parents[1]/"dashboard.py"), default_timeout=20).run()
    app.multiselect(key="filter_people").set_value(["Me"]).run()
    app.button(key="open_ask").click().run()
    monkeypatch.setattr(questions, "interpret", lambda q, *a, **k: [make_step(tool="balance")])
    app.chat_input(key="ask_input").set_value("Checking balance?").run()
    assert "$100.00" in app.text[-1].value and "$200.00" not in app.text[-1].value
    monkeypatch.setattr(questions, "interpret", lambda q, *a, **k: [make_step(metric="income")])
    app.chat_input(key="ask_input").set_value("Income?").run()
    next(b for b in app.button if b.label == "Apply to dashboard").click().run()
    assert not app.exception and app.session_state.ask_sheet_uids == {"MeIncome"}
    assert any(list(frame.value["category"]) == ["Income"] for frame in app.dataframe
               if "category" in frame.value.columns)


def test_save_manual_labels_across_categories(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(classifier, "PERSONAL_RULES_FILE", tmp_path / "rules.json")
    monkeypatch.setattr(llm, "is_available", lambda *a, **k: False)
    monkeypatch.setattr(settings, "load", lambda: dict(people=["Me"], statements_dir=str(tmp_path / "empty")))
    with db.connect() as conn:
        file_id = db.add_file(conn, sha256="test", path="fake", name="fake", month="2026-01",
                              person="Me", account_key="test", account_type="credit_card")
        for i, merchant in enumerate(["Sample bonus", "Sample repair"]):
            db.insert(conn, [dict(uid=str(i), file_id=file_id, month="2026-01", person="Me",
                account_type="credit_card", date=f"2026-01-0{2-i}", description=merchant, amount=10,
                merchant=merchant, category="Other", subcategory="Other", source="ollama")])
    app = AppTest.from_file(str(Path(__file__).parents[1]/"dashboard.py"), default_timeout=20).run()
    app.session_state["sheet_0"] = {"edited_rows": {
        0: {"category": "Transfers", "subcategory": "Zelle & Transfers In"},
        1: {"category": "Housing", "subcategory": "Home Improvement", "remember": True},
    }, "added_rows": [], "deleted_rows": []}
    app.run()
    next(b for b in app.button if "Save changes (2)" in b.label).click().run()
    assert not app.exception
    next(b for b in app.button if "Re-apply rules" in b.label).click().run()
    assert not app.exception
    with db.connect() as conn:
        assert [(r["category"], r["subcategory"], r["source"]) for r in db.all_rows(conn)] == [
            ("Housing", "Home Improvement", "manual"), ("Transfers", "Zelle & Transfers In", "manual")]
    assert classifier.load_all_rules(tmp_path / "rules.json")[0].category == "Housing"


def test_money_in_includes_earnings_once_even_without_purchases(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(classifier, "PERSONAL_RULES_FILE", tmp_path / "rules.json")
    monkeypatch.setattr(llm, "is_available", lambda *a, **k: False)
    monkeypatch.setattr(settings, "load", lambda: dict(people=["Me"], statements_dir=str(tmp_path / "empty")))
    with db.connect() as conn:
        file_id = db.add_file(conn, sha256="sample", path="fake", name="fake", month="2026-12",
                              person="Me", account_key="test", account_type="checking")
        for sub, amount in [("Salary", 1000), ("Freelance pay", 200), ("Interest", 5),
                            ("Other confirmed earnings", 50), ("Zelle & Transfers In", 150),
                            ("Other Income", 30), ("Between My Accounts", 900)]:
            db.insert(conn, [dict(uid=sub, file_id=file_id, month="2026-12", person="Me",
                account_type="checking", date="2026-12-01", description="ACME PaYrOlL" if sub == "Salary" else "Sample", amount=-amount,
                merchant="Sample", category="Transfers" if sub == "Between My Accounts" else "Income",
                subcategory=sub, source="manual")])
    app = AppTest.from_file(str(Path(__file__).parents[1]/"dashboard.py"), default_timeout=20).run()
    assert not app.exception
    totals = {m.label: m.value for m in app.metric}
    assert totals["💰 Money in"] == totals["🏦 Left over"] == "$2,335.00"
    assert totals["Income generated"] == "$1,000.00"
    assert not any(c.value.startswith("Money in includes") for c in app.caption)
    assert not any(e.label == "Money in breakdown" for e in app.expander)
    assert not any("Received" in f.value.columns for f in app.dataframe)
    assert any("Month by month" in m.value for m in app.markdown)
    app.multiselect(key="filter_months").set_value(["2026-12"]).run()
    assert next(m.value for m in app.metric if m.label == "Invested") == "$0.00"
    app.button(key="open_invested").click().run()
    assert not app.exception and app.session_state.main_tab == "📝 Transactions"
    assert app.segmented_control(key="sheet_metric").value == "Invested"
    assert app.multiselect(key="filter_months").value == ["2026-12"]
    assert any(c.value == "No transactions match these filters." for c in app.caption)


def test_dashboard_cards_open_matching_transactions(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(classifier, "PERSONAL_RULES_FILE", tmp_path / "rules.json")
    monkeypatch.setattr(llm, "is_available", lambda *a, **k: False)
    monkeypatch.setattr(settings, "load", lambda: dict(people=["Me", "Joint"], statements_dir=str(tmp_path / "empty")))
    with db.connect() as conn:
        for i, (month, person, account, category, amount) in enumerate([
            ("2026-12", "Me", "checking", "Income", -600),
            ("2026-12", "Me", "checking", "Investments", 130),
            ("2026-12", "Me", "checking", "Transfers", -70),
            ("2026-12", "Me", "checking", "Other", -12),
            ("2026-12", "Me", "checking", "Shopping", 27),
            ("2026-12", "Me", "credit_card", "Transfers", -110),
            ("2026-11", "Me", "checking", "Income", -800),
            ("2026-12", "Joint", "checking", "Income", -500),
        ]):
            file_id = db.add_file(conn, sha256=str(i), path="fake", name=str(i), month=month,
                                  person=person, account_key=account, account_type=account)
            db.insert(conn, [dict(uid=str(i), file_id=file_id, month=month, person=person,
                account_type=account, date=month+"-01", description="Acme PAYROLL" if category == "Income" else "Sample", amount=amount,
                merchant="Sample", category=category, subcategory="Other", source="manual")])
    app = AppTest.from_file(str(Path(__file__).parents[1]/"dashboard.py"), default_timeout=20).run()
    app.multiselect(key="filter_months").set_value(["2026-12"])
    app.multiselect(key="filter_people").set_value(["Me"])
    app.text_input(key="sheet_search").set_value("no matches")
    app.multiselect(key="sheet_cats").set_value(["Shopping"])
    app.toggle(key="sheet_review").set_value(True).run()
    assert next(m.value for m in app.metric if m.label == "💰 Money in") == "$682.00"
    app.button(key="open_money_in").click().run()
    assert not app.exception and app.session_state.main_tab == "📝 Transactions"
    assert app.segmented_control(key="sheet_metric").value == "Money in"
    assert not app.text_input(key="sheet_search").value
    assert not app.multiselect(key="sheet_cats").value
    assert not app.toggle(key="sheet_review").value

    def amounts():
        return sorted(next(f.value.amount.tolist() for f in app.dataframe if "remember" in f.value))

    assert amounts() == [12, 70, 600]
    assert any("received $682.00" in c.value for c in app.caption)
    for key, label, expected in [
        ("income_generated", "Income generated", [600]),
        ("invested", "Invested", [130]),
        ("spent", "Spent", [-12, 27]),
    ]:
        app.button(key=f"open_{key}").click().run()
        assert not app.exception and app.session_state.main_tab == "📝 Transactions"
        assert app.segmented_control(key="sheet_metric").value == label
        assert amounts() == expected
        assert next(m.value for m in app.metric if m.label.endswith(label)) == f"${sum(expected):.2f}"
    app.segmented_control(key="sheet_metric").set_value("All").run()
    assert amounts() == [-600, -110, -70, -12, 27, 130]
