from app import llm, narrate

FACTS = [{"total December 2026": "$45.00", "total November 2026": "$55.00",
          "difference": "$10.00 less", "percent change": "18.2% lower",
          "biggest changes": {"Groceries": "-$20.00"}}]


def test_summary_must_reuse_the_calculated_numbers():
    good = "You spent $10.00 less in December 2026 than November, mostly groceries (-$20.00), 18.2% lower."
    assert narrate.verified(good, FACTS, "Did we spend more?")
    assert not narrate.verified("You spent about $10 less, 18% lower.", FACTS, "q")
    assert not narrate.verified("You spent $12.00 less.", FACTS, "q")
    assert narrate.verified("Your top 5 merchants changed.", FACTS, "Top 5 merchants?")
    assert not narrate.verified("", FACTS, "q")


def test_summarize_sends_only_facts(monkeypatch):
    sent = []

    def chat(model, messages, **kwargs):
        sent.append(messages)
        return " You spent $10.00 less than in November 2026. "
    monkeypatch.setattr(llm, "chat", chat)
    assert narrate.summarize("Did we spend more?", FACTS, "m") == "You spent $10.00 less than in November 2026."
    assert "description" not in str(sent)
    monkeypatch.setattr(llm, "chat", lambda *a, **k: "You saved $999.99!")
    assert narrate.summarize("Did we spend more?", FACTS, "m") is None
    assert narrate.summarize("q", [{}], "m") is None


def test_question_amount_is_not_a_calculated_fact():
    assert not narrate.verified("You spent $500.", [{"total": "$35.00"}], "Did we spend over $500?")
    assert not narrate.verified("You spent $20.00.", FACTS, "How much?")
