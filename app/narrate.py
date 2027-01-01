"""Optional one- or two-sentence summary of computed answers.

Only aggregates (the Answer.facts dicts: totals, top groups, changes) are sent
to the local model, never individual transactions. The reply is shown only if
financial figures come from those facts. Requested top-N counts may also appear, so the
calculated answer below it stays the source of truth.
"""
import json
import re
from decimal import Decimal, InvalidOperation

from app import llm

SYSTEM = (
    "You explain household spending results in plain English. Using only the facts given, "
    "answer the question in one or two short sentences. Copy every number exactly as written "
    "in the facts, including the $ sign and cents. Do not calculate, round, estimate or add "
    "numbers that are not in the facts. No greetings, no advice unless the facts contain it."
)
NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _numbers(text: str) -> set[Decimal]:
    found = set()
    for token in NUMBER.findall(text):
        try:
            found.add(Decimal(token.replace(",", "")))
        except InvalidOperation:
            pass
    return found


def verified(summary: str, facts: list[dict], question: str) -> bool:
    source = json.dumps(facts, ensure_ascii=False)
    # A target in the question is not a measured amount. Preserve signs and units.
    figures = r"-?\$[\d,]+(?:\.\d+)?|[-+]?\d+(?:\.\d+)?%"
    if not set(re.findall(figures, summary)) <= set(re.findall(figures, source)):
        return False
    requested = set(re.findall(r"\btop (\d+)\b", question, re.I))
    text = re.sub(r"\btop (\d+)\b", lambda m: "" if m[1] in requested else m[0], summary, flags=re.I)
    return bool(summary) and len(summary) <= 500 and _numbers(text) <= _numbers(source)


def summarize(question: str, facts: list[dict], model: str) -> str | None:
    facts = [f for f in facts if f]
    if not facts or not model:
        return None
    content = json.dumps({"question": question, "facts": facts}, ensure_ascii=False)
    try:
        summary = llm.chat(model, [{"role": "system", "content": SYSTEM},
                                   {"role": "user", "content": content}],
                           num_predict=160, timeout=60).strip()
    except InterruptedError:
        raise
    except Exception:
        return None
    return summary if verified(summary, facts, question) else None
