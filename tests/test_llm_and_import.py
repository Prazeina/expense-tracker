"""Phase 3 tests. Ollama is faked (monkeypatch), so these run without it."""

import json

import pytest

from app import db, llm
from app.classifier import add_personal_rule, load_all_rules, read_rules_file, suggest_keyword


def fake_ollama_reply(monkeypatch, content):
    """Make llm._post_json return `content` as the model's message."""
    def fake_post(url, payload, timeout):
        text = content if isinstance(content, str) else json.dumps(content)
        return {"message": {"content": text}}
    monkeypatch.setattr(llm, "_post_json", fake_post)


# ---------- ask_ollama ----------

def test_valid_answer_is_accepted(monkeypatch):
    fake_ollama_reply(monkeypatch, {"merchant": "Sushi Place", "category": "Restaurants/Food", "subcategory": "Japanese"})
    c = llm.ask_ollama("SUSHI PLACE XYZ")
    assert (c.merchant, c.category, c.subcategory, c.source) == ("Sushi Place", "Restaurants/Food", "Japanese", "ollama")


def test_not_json_returns_none(monkeypatch):
    fake_ollama_reply(monkeypatch, "Sure! This looks like a restaurant.")
    assert llm.ask_ollama("SUSHI PLACE XYZ") is None


def test_subcategory_from_wrong_category_returns_none(monkeypatch):
    fake_ollama_reply(monkeypatch, {"merchant": "X", "category": "Gas", "subcategory": "Japanese"})
    assert llm.ask_ollama("X") is None


def test_made_up_category_returns_none(monkeypatch):
    fake_ollama_reply(monkeypatch, {"merchant": "X", "category": "Pets", "subcategory": "Vet"})
    assert llm.ask_ollama("X") is None


def test_ollama_not_running_returns_none(monkeypatch):
    def boom(*args, **kwargs):
        raise ConnectionRefusedError("Ollama is not running")
    monkeypatch.setattr(llm, "_post_json", boom)
    assert llm.ask_ollama("X") is None


# ---------- keywords & personal rules ----------

@pytest.mark.parametrize("description, keyword", [
    ("AMAZON MKTPL*5E16N2TD1 Amzn.com/bill WA", "AMAZON MKTPL"),
    ("COSTCO WHSE #0001 SAMPLETOWN ZZ", "COSTCO WHSE"),
    ("TST*SUSHI PLACE - DOWNTOWN", "TST*SUSHI PLACE -"),
    ("SUSHI DEMO HOUSE SAMPLETOWN ZZ", "SUSHI DEMO HOUSE"),
    ("7-ELEVEN 12345", "7-ELEVEN"),
])
def test_suggest_keyword(description, keyword):
    assert suggest_keyword(description) == keyword


def test_manual_rule_goes_on_top_and_replaces_same_keyword(tmp_path):
    path = tmp_path / "personal.json"
    add_personal_rule("PARKMOBILE", "ParkMobile", "Transportation", "Rideshare", "ollama", path)
    add_personal_rule("parkmobile", "ParkMobile", "Transportation", "Parking", "manual", path)
    rules = read_rules_file(path)
    assert len(rules) == 1
    assert rules[0]["subcategory"] == "Parking"
    assert rules[0]["source"] == "manual"


def test_personal_rules_beat_built_in_rules(tmp_path):
    path = tmp_path / "personal.json"
    add_personal_rule("WALMART", "Walmart", "Shopping", "General Merchandise", "manual", path)
    from app.classifier import classify
    assert classify("WALMART #1", load_all_rules(path)).category == "Shopping"


def test_invalid_personal_rule_is_rejected(tmp_path):
    with pytest.raises(ValueError):
        add_personal_rule("X", "X", "Gas", "Unknown label", "manual", tmp_path / "p.json")
    with pytest.raises(ValueError):
        add_personal_rule("X", "X", "Gas", "Japanese", "ollama", tmp_path / "p.json")




def test_thinking_is_turned_off_only_for_models_that_think(monkeypatch):
    from app import llm
    sent = []

    def post(url, payload, timeout):
        if url.endswith("/api/show"):
            return {"capabilities": ["completion", "thinking"] if payload["model"] == "thinker" else ["completion"]}
        sent.append(payload)
        return {"message": {"content": "{}"}}
    monkeypatch.setattr(llm, "_post_json", post)
    monkeypatch.setattr(llm, "_thinkers", {})
    llm.chat("thinker", [])
    llm.chat("plain", [])
    assert sent[0]["think"] is False and "think" not in sent[1]
