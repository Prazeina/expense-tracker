"""The Ask AI panel and its answer pipeline, with a fake model."""
import json
from contextlib import closing

import pytest
from streamlit.testing.v1 import AppTest

from app import ask_ai, chat_actions, classifier, db, llm, questions
from app.expense_tools import make_step
from app.expense_tools import Data
from tests.test_expense_tools import data, history

PANEL = """
from app import ask_ai
from tests.test_expense_tools import history
rows = history()
ask_ai.render(rows, rows, ledger=rows, people=["Me", "Partner", "Joint"])
"""


def fake_model(monkeypatch, *replies):
    """Each question gets the next reply: a list of steps."""
    replies = list(replies)
    calls = []

    def interpret(question, context=(), **kwargs):
        calls.append((question, list(context)))
        steps = replies.pop(0)
        if isinstance(steps, Exception):
            raise steps
        return [make_step(**step) for step in steps]
    monkeypatch.setattr(questions, "interpret", interpret)
    monkeypatch.setattr(llm, "local_models", lambda *a: ["llama3.1:8b"])
    monkeypatch.setattr(llm, "warm", lambda model: None)
    return calls


def test_respond_multi_step_and_suggestions(monkeypatch):
    fake_model(monkeypatch, [dict(tool="categories"), dict(tool="compare", period="2026-12",
                                                            compare_period="2026-11")])
    turn = ask_ai.respond("Categories, and Dec vs Nov?", data(), model="m")
    assert [a.text.split(" ")[0] for a in turn["answers"]] == ["$100.00", "You"]
    assert turn["suggestions"][0][0] == "Show Groceries transactions"
    assert turn["steps"][1]["compare_period"] == "2026-11"


def test_one_failed_step_does_not_hide_the_others(monkeypatch):
    fake_model(monkeypatch, [dict(period="2026-12"), dict(period="2025-01")])
    turn = ask_ai.respond("Dec and Jan 2025?", data(), model="m")
    assert "$45.00" in turn["answers"][0].text and "couldn’t find" in turn["answers"][1].text


def test_clarify_offers_whole_questions(monkeypatch):
    fake_model(monkeypatch, [dict(period="2026-12"), dict(merchant="Mar")])
    rows = history()
    rows.loc[3, "merchant"] = "Mart"
    turn = ask_ai.respond("?", Data(rows, rows, rows), model="m")
    assert turn["error"] == "Which “Mar” do you mean?" and not turn["answers"]
    label, steps = turn["options"][0]
    assert label == "Market" and steps[0]["period"] == "2026-12" and steps[1]["merchant"] == "Market"
    assert "$90.00" in ask_ai.respond(label, data(), steps=steps)["answers"][1].text


def test_offline_needs_a_model_except_for_starters():
    assert "Ollama isn’t connected" in ask_ai.respond("How much in March?", data())["error"]
    assert "Groceries ($90.00)" in ask_ai.respond("Top category?", data())["answers"][0].text


def test_summary_is_optional(monkeypatch):
    fake_model(monkeypatch, [dict(tool="compare", period="2026-12", compare_period="2026-11")],
               [dict(tool="compare", period="2026-12", compare_period="2026-11")])
    monkeypatch.setattr(llm, "chat", lambda *a, **k: "December was $10.00 less.")
    assert ask_ai.respond("q", data(), model="m")["summary"] is None
    assert ask_ai.respond("q", data(), model="m", summaries=True)["summary"] == "December was $10.00 less."


def panel(monkeypatch):
    app = AppTest.from_string(PANEL, default_timeout=10).run()
    app.button(key="open_ask").click().run()
    assert not app.exception
    return app


def send(app, text):
    app.chat_input(key="ask_input").set_value(text).run()
    assert not app.exception


def test_panel_conversation(monkeypatch):
    calls = fake_model(monkeypatch, [dict(period="2026-12", category="Groceries")],
                       [dict(period="2026-11", category="Groceries")])
    app = panel(monkeypatch)
    send(app, "Groceries in December?")
    assert "You spent $35.00 on groceries in December 2026." in [t.value for t in app.text]
    send(app, "What about November?")
    assert calls[1] == ("What about November?", [("Groceries in December?", [make_step(
        period="2026-12", category="Groceries")])])
    assert app.text[-1].value == "You spent $55.00 on groceries in November 2026."
    # Suggestions run locally, and become context for the next question.
    labels = [b.label for b in app.button if b.key and b.key.startswith("ask_option_")]
    assert labels == ["Top merchants in Groceries", "Compare with October 2026", "Show the transactions"]
    next(b for b in app.button if b.label == "Show the transactions").click().run()
    assert "1 matching transactions on groceries in November 2026" in app.text[-1].value
    assert app.dataframe and app.session_state.ask_turns[-1]["prompt"] == "Show the transactions"
    app.button(key="ask_clear").click().run()
    assert not app.session_state.ask_turns


def test_panel_clarify_buttons_and_apply_to_dashboard(monkeypatch):
    fake_model(monkeypatch, [dict(tool="compare", period="2026-12")])
    app = panel(monkeypatch)
    send(app, "Compare December")
    assert app.text[-1].value == "Which period should I compare with?"
    next(b for b in app.button if b.label == "Compare with November 2026").click().run()
    assert "That’s $10.00 less (18.2% lower)." in app.text[-1].value
    assert app.get("plotly_chart")
    next(b for b in app.button if b.label == "Apply to dashboard").click().run()
    assert app.session_state.apply_filters["period"] == "2026-12"


def test_panel_recategorize_needs_confirmation(monkeypatch, tmp_path):
    fake_model(monkeypatch, [dict(tool="recategorize", merchant="Cafe", category="Restaurants/Food",
                                  subcategory="Japanese")])
    applied = []
    monkeypatch.setattr(chat_actions, "apply_recategorize", lambda conn, p: applied.append(p) or "Changed 1.")
    app = AppTest.from_string(PANEL.replace("people=", "conn=object(), people="), default_timeout=10).run()
    app.button(key="open_ask").click().run()
    send(app, "Mark Cafe as Japanese")
    assert "Nothing changes until you confirm" in app.text[-1].value and not applied
    next(b for b in app.button if b.label == "Confirm change").click().run()
    assert not app.exception and applied[0]["ids"] == [4]
    assert "Changed 1." in [t.value for t in app.text]
    assert not any(b.label == "Confirm change" for b in app.button)


def test_apply_recategorize_writes_and_remembers(tmp_path):
    rules = tmp_path / "rules.json"
    with closing(db.connect(tmp_path / "t.db")) as conn:
        file_id = db.add_file(conn, sha256="x", path="p", name="n", month="2026-12", person="Me",
                              account_type="credit_card", account_key="k")
        db.insert(conn, [dict(uid=str(i), file_id=file_id, month="2026-12", person="Me",
                              account_type="credit_card", date="2026-12-0" + str(i + 1),
                              description=d, amount=12, merchant=m, category="Other",
                              subcategory="Other", source="none")
                         for i, (d, m) in enumerate([("DEMO RAMEN HOUSE 123", "Demo Ramen tbaar"),
                                                     ("DEMO RAMEN HOUSE 456", "Demo Ramen tbaar"),
                                                     ("OTHER PLACE", "Other place")])])
        conn.commit()
        proposal = dict(ids=[1], merchant="Demo Ramen", category="Restaurants/Food", subcategory="Japanese",
                        remember=True, keywords=["DEMO RAMEN HOUSE"])
        message = chat_actions.apply_recategorize(conn, proposal, rules_path=rules)
        rows = {r["id"]: r for r in db.all_rows(conn)}
    assert message.startswith("Changed 1 transaction(s) to Restaurants/Food › Japanese. Saved 1 rule(s)")
    assert (rows[1]["merchant"], rows[1]["subcategory"], rows[1]["source"]) == ("Demo Ramen", "Japanese", "manual")
    assert rows[2]["subcategory"] == "Japanese" and rows[3]["subcategory"] != "Japanese"
    assert json.loads(rules.read_text())[0]["keywords"] == ["DEMO RAMEN HOUSE"]
    with pytest.raises(ValueError):
        chat_actions.apply_recategorize(None, dict(proposal, subcategory="Pizza!"), rules_path=rules)


def test_panel_size_is_chosen_and_saved(monkeypatch):
    from app import settings
    saved = []
    monkeypatch.setattr(settings, "load", lambda: {"people": ["Me"]})
    monkeypatch.setattr(settings, "save", saved.append)
    fake_model(monkeypatch)
    app = panel(monkeypatch)
    style = lambda: next(m.value for m in app.markdown if "--ask-default" in m.value)
    assert "--ask-default: 28rem" in style() and "padding-right" in style()
    app.segmented_control(key="ask_size").set_value("full").run()
    assert not app.exception and saved[-1]["chat_size"] == "full"
    assert "--ask-default: 100vw" in style() and "padding-right" not in style()
    assert ask_ai.style("large").count("46rem") == 1


def test_text_size_scales_charts(monkeypatch):
    import plotly.express as px
    from streamlit.testing.v1 import AppTest
    app = AppTest.from_string("""
import streamlit as st, plotly.express as px
from app import ask_ai
st.session_state.ui_text_size = "larger"
fig = ask_ai.scale_fonts(px.bar(x=[1], y=[2]), 10)
st.text(f"{fig.layout.xaxis.tickfont.size} {fig.layout.font.size}")
""").run()
    assert app.text[0].value == "13 13"


def test_support_button_is_local_and_keeps_original_rows(monkeypatch):
    calls = fake_model(monkeypatch, [dict(period="2026-12", category="Groceries")])
    app = panel(monkeypatch)
    send(app, "Groceries in December?")
    assert not app.dataframe
    app.button(key="ask_support_0_0").click().run()
    assert not app.exception
    assert app.dataframe[0].value["Amount"].tolist() == [-5, 40]
    assert "description" not in app.dataframe[0].value.columns
    assert any("$35.00" in t.value and "2 rows" in t.value for t in app.text)
    app.button(key="ask_support_0_0").click().run()
    assert not app.dataframe and len(calls) == 1
