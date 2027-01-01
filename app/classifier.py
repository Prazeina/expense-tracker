"""Turn a messy statement description into merchant / category / subcategory.

Example:
    "AMZN Mktp US*DEMO01"  ->  Amazon / Online Shopping / Amazon

Two rule files, checked in this order (first match wins):
    personal_rules.json  your own merchants + fixes + Ollama answers (git-ignored)
    rules.json           common chains (safe to commit)

Each rule has a "source": "rule" (built in), "manual" (you made it) or
"ollama" (the local LLM guessed it - worth double-checking).
"""

import json
import re
from dataclasses import dataclass
from pathlib import Path

from app.categories import UNCATEGORIZED, is_manual_choice, is_valid

RULES_FILE = Path(__file__).parent / "rules.json"
PERSONAL_RULES_FILE = Path(__file__).parent / "personal_rules.json"


@dataclass
class Classification:
    merchant: str
    category: str
    subcategory: str
    # How a TRANSACTION got its label:
    #   "rule"   - a built-in or personal rule matched
    #   "ollama" - a rule Ollama created matched (worth double-checking)
    #   "manual" - you edited this row by hand (set by the dashboard, never here)
    #   "none"   - nothing matched
    source: str


# Debit card lines on checking statements look like
#   "Card Purchase 10/01 Costco Whse #0001 Sampletown ZZ Card 1234"
# The prefix/suffix aren't part of the merchant name.
CARD_PURCHASE_PREFIX = re.compile(
    r"^(RECURRING\s+)?CARD\s+(PURCHASE|RETURN)(\s+WITH\s+PIN)?(\s+RETURN)?\s+\d{2}/\d{2}\s+",
    re.IGNORECASE,
)
CARD_SUFFIX = re.compile(r"\s+CARD\s+\d{4}\s*$", re.IGNORECASE)


def clean_description(description: str) -> str:
    text = CARD_PURCHASE_PREFIX.sub("", description.strip())
    return CARD_SUFFIX.sub("", text).strip()


@dataclass
class Rule:
    pattern: re.Pattern
    merchant: str
    category: str
    subcategory: str
    source: str = "rule"
    apply_to_history: bool = False


def _compile(keywords: list[str]) -> re.Pattern:
    # \b = keyword must start at a word boundary, so "SHELL" won't match
    # inside "SEASHELL", but "CHIPOTLE2291" still matches "CHIPOTLE".
    alternatives = "|".join(re.escape(k.upper()) for k in keywords)
    return re.compile(rf"\b(?:{alternatives})")


def read_rules_file(path: str | Path) -> list[dict]:
    path = Path(path)
    if not path.exists():
        return []
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def write_rules_file(path: str | Path, rules: list[dict]) -> None:
    # One rule per line so the file stays easy to read and edit by hand.
    text = "[\n" + ",\n".join("  " + json.dumps(r) for r in rules) + "\n]\n"
    Path(path).write_text(text, encoding="utf-8")


def load_rules(path: str | Path = RULES_FILE, default_source: str = "rule") -> list[Rule]:
    """Load a rules file and check every rule uses a real category/subcategory."""
    rules = []
    for i, r in enumerate(read_rules_file(path)):
        validate = is_manual_choice if r.get("source", default_source) == "manual" else is_valid
        if not validate(r["category"], r["subcategory"]):
            raise ValueError(
                f"Rule #{i} ({r['merchant']}) in {Path(path).name} uses unknown "
                f"category/subcategory: {r['category']} / {r['subcategory']}"
            )
        keywords = [k for k in r["keywords"] if k.strip()]
        if not keywords:
            continue
        rules.append(
            Rule(
                pattern=_compile(keywords),
                merchant=r["merchant"],
                category=r["category"],
                subcategory=r["subcategory"],
                source=r.get("source", default_source),
                apply_to_history=r.get("apply_to_history", False),
            )
        )
    return rules


def load_all_rules(
    personal_path: str | Path = PERSONAL_RULES_FILE, base_path: str | Path = RULES_FILE
) -> list[Rule]:
    """Manual preferences win over recurring merchant rules and model guesses."""
    personal = load_rules(personal_path, default_source="manual")
    base = load_rules(base_path)
    return ([r for r in personal if r.source != "ollama"]
            + [r for r in base if r.apply_to_history]
            + [r for r in personal if r.source == "ollama"]
            + [r for r in base if not r.apply_to_history])


def classify(description: str, rules: list[Rule]) -> Classification:
    text = clean_description(description).upper()
    for rule in rules:
        if rule.pattern.search(text):
            source = "ollama" if rule.source == "ollama" else "rule"
            return Classification(rule.merchant, rule.category, rule.subcategory, source)
    return Classification(clean_description(description), UNCATEGORIZED, UNCATEGORIZED, "none")


def suggest_keyword(description: str) -> str:
    """Pick the stable start of a description to use as a rule keyword.

    Drops order numbers / store numbers that change on every purchase:
        "AMAZON MKTPL*5E16N2TD1 Amzn.com/bill WA" -> "AMAZON MKTPL"
        "DEMO RAMEN HOUSE Sampletown ZZ"       -> "DEMO RAMEN HOUSE"
        "COSTCO WHSE #0001 SAMPLETOWN ZZ"         -> "COSTCO WHSE"
    """
    words = []
    description = clean_description(description)
    for token in description.upper().split():
        if "*" in token:
            head, _, tail = token.partition("*")
            if any(c.isdigit() for c in tail):  # "*5E16N2TD1" is an order id
                if head:
                    words.append(head)
                break
        if token.startswith("#") or any(c.isdigit() for c in token):
            break
        words.append(token)
        if len(words) == 3:
            break
    if not words:  # description starts with a number - use the first word as-is
        words = description.upper().split()[:1]
    return " ".join(words)


def add_personal_rule(
    keyword: str,
    merchant: str,
    category: str,
    subcategory: str,
    source: str,
    path: str | Path = PERSONAL_RULES_FILE,
) -> dict:
    """Save a rule to personal_rules.json.

    Manual rules go to the TOP (they win over everything); Ollama rules go to
    the bottom. Any older personal rule with the same keyword is replaced.
    """
    validate = is_manual_choice if source == "manual" else is_valid
    if not validate(category, subcategory):
        raise ValueError(f"Unknown category/subcategory: {category} / {subcategory}")
    keyword = keyword.strip().upper()
    if not keyword:
        raise ValueError("Keyword can't be empty")

    new = {
        "keywords": [keyword],
        "merchant": merchant.strip(),
        "category": category,
        "subcategory": subcategory,
        "source": source,
    }
    rules = []
    for rule in read_rules_file(path):
        if [k.strip().upper() for k in rule["keywords"]] == [keyword]:
            if source == "ollama" and rule.get("source", "manual") != "ollama":
                return rule
            continue
        rules.append(rule)
    if source == "manual":
        rules.insert(0, new)
    else:
        rules.append(new)
    write_rules_file(path, rules)
    return new
