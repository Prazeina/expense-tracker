"""The model plans steps; these tests replace it with fixed replies."""
import json
from datetime import date

import pytest

from app import llm, questions
from app.expense_tools import QuestionError, make_step
from tests.test_expense_tools import PRIVATE

TODAY = date(2026, 12, 15)
PEOPLE = ["Me", "Partner", "Joint"]


def s(**kwargs):
    return dict(dict(tool="total", metric="spending", period="", person="", category="", merchant=""), **kwargs)


def mock_model(monkeypatch, *steps, sent=None):
    def chat(model, messages, *, schema=None, **kwargs):
        assert schema == questions.schema(PEOPLE)
        text = json.dumps(messages)
        assert PRIVATE not in text and "$" not in text.split("Examples:")[0].split("Tools:")[1].split("Fields:")[0]
        if sent is not None:
            sent.append(messages)
        return json.dumps({"steps": list(steps)})
    monkeypatch.setattr(llm, "chat", chat)


def ask(question, context=(), **kwargs):
    return questions.interpret(question, context, people=PEOPLE, today=TODAY, model="llama3.1:8b", **kwargs)


def test_plans_are_cleaned_and_filled_in(monkeypatch):
    mock_model(monkeypatch, s(tool="merchants", period="2026", limit=5),
               s(tool="compare", period="2026-12", compare_period="2026-11", exclude_merchants=["Costco"]))
    steps = ask("Top 5 merchants this year, and did we spend more in December than November without Costco?")
    assert steps == [make_step(tool="merchants", period="2026", limit=5),
                     make_step(tool="compare", period="2026-12", compare_period="2026-11",
                               exclude_merchants=["Costco"])]


def test_context_carries_earlier_plans_but_no_amounts(monkeypatch):
    sent = []
    mock_model(monkeypatch, s(period="2026-11", category="Groceries"), sent=sent)
    earlier = [("How much on groceries in December?", [make_step(period="2026-12", category="Groceries")])]
    assert ask("What about November?", earlier) == [make_step(period="2026-11", category="Groceries")]
    messages = sent[0]
    assert [m["role"] for m in messages] == ["system", "user", "assistant", "user"]
    assert json.loads(messages[2]["content"]) == {"steps": [
        {"tool": "total", "metric": "spending", "period": "2026-12", "category": "Groceries"}]}
    assert "last month = 2026-11" in messages[0]["content"]


def test_only_the_last_turns_are_sent(monkeypatch):
    sent = []
    mock_model(monkeypatch, s(), sent=sent)
    earlier = [(f"Question {i}", [make_step()]) for i in range(9)]
    ask("Total?", earlier)
    assert len(sent[0]) == 1 + 2 * questions.CONTEXT_TURNS + 1
    assert sent[0][1]["content"] == "Question 5"


def test_household_names_come_from_settings():
    schema = questions.schema(["Me", "Aarav"])
    assert schema["properties"]["steps"]["items"]["properties"]["person"]["enum"] == ["", "Me", "Aarav"]
    assert '"Aarav"' in questions.system_prompt(TODAY, ["Me", "Aarav"])
    assert "What did Aarav spend" in questions.system_prompt(TODAY, ["Me", "Aarav"])


@pytest.mark.parametrize("reply", [
    s(sql="drop"), s(tool="delete"), s(period="2026-15"), s(person="Stranger"), s(category="Bitcoin"),
    s(start="2026-02-30"), s(exclude_categories=["Nope"]), s(merchant="x" * 101), "not a step",
])
def test_invalid_replies(monkeypatch, reply):
    mock_model(monkeypatch, reply)
    with pytest.raises(QuestionError):
        ask("What did I spend?")


def test_no_steps_or_broken_json(monkeypatch):
    monkeypatch.setattr(llm, "chat", lambda *a, **k: '{"steps": []}')
    with pytest.raises(QuestionError, match="rephrase"):
        ask("Hmm")
    monkeypatch.setattr(llm, "chat", lambda *a, **k: "{")
    with pytest.raises(QuestionError, match="Ollama couldn't answer"):
        ask("Hmm")


def test_values_are_tidied(monkeypatch):
    mock_model(monkeypatch, s(tool="transactions", limit=900, minimum=-3, start="2026-12-20",
                              end="2026-12-01", period="2026-12"))
    step = ask("Purchases from Dec 1 to Dec 20")[0]
    assert (step["limit"], step["minimum"], step["start"], step["end"], step["period"]) == (
        20, 0, "2026-12-01", "2026-12-20", "")


def test_named_month_wins_over_a_wrong_model_guess(monkeypatch):
    mock_model(monkeypatch, s(category="Groceries", period="2026-01"))
    assert ask("How much on groceries in December?")[0]["period"] == "2026-12"
    mock_model(monkeypatch, s(period=""))
    assert ask("Spending in March 2025")[0]["period"] == "2025-03"
    mock_model(monkeypatch, s(tool="compare", period="2026-12", compare_period="2026-10"))
    with pytest.raises(QuestionError, match="which months"):
        ask("Did we spend more in December than November?")


def test_may_is_only_a_month_next_to_a_date():
    assert questions.mentioned_months("May I see my spending?") == set()
    assert questions.mentioned_months("spending in May") == {5}
    assert questions.mentioned_months("Sept vs Oct 2026") == {9, 10}


def test_cloud_model_blocked():
    with pytest.raises(QuestionError):
        questions.interpret("How much did I spend?", model="model:cloud")
    with pytest.raises(ValueError):
        llm.chat("model:cloud", [])


def test_model_guesses_are_grounded(monkeypatch):
    mock_model(monkeypatch, s(category="Bills & Utilities", subcategory="Coffee & Cafes", merchant="Starbucks",
                              person="Me"))
    step = ask("How much did I spend on coffee?")[0]
    assert (step["category"], step["merchant"], step["person"]) == ("Restaurants/Food", "", "")
    mock_model(monkeypatch, s(merchant="Amazon", person="Partner"))
    assert ask("How much did my partner spend at amzn?")[0]["merchant"] == "Amazon"
    mock_model(monkeypatch, s(tool="recategorize", merchant="Shell", category="Gas", new_merchant="Chevron"))
    assert ask("Change Shell to gas")[0]["new_merchant"] == ""
    mock_model(monkeypatch, s(exclude_merchants=[""], period="2026-12"))
    assert ask("Include Costco again")[0]["exclude_merchants"] == []


def test_compare_with_a_missing_period_is_filled_from_the_question(monkeypatch):
    mock_model(monkeypatch, s(tool="compare", compare_period="2026-10"))
    assert ask("Biggest changes from October to November?")[0]["period"] == "2026-11"


def test_relative_months_and_category_rankings(monkeypatch):
    mock_model(monkeypatch, s(tool="compare", person="Partner", compare_period="2026-11"))
    assert ask("Compare my partner's spending this month with last month")[0]["period"] == "2026-12"
    mock_model(monkeypatch, s(tool="largest", period="2025", limit=1))
    assert ask("What was my biggest category in 2025?")[0]["tool"] == "top_category"
    mock_model(monkeypatch, s(tool="largest", limit=1))
    assert ask("Biggest purchase in the shopping category?")[0]["tool"] == "largest"
