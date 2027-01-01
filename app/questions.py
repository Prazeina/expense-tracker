"""Turn a question (plus earlier questions and their plans) into steps.

The model only ever sees: the question, earlier questions, the steps it planned
for them (filters such as a month or merchant name, never amounts), today's
date, the category list and the household names. Local Python runs the steps.
"""
import calendar
import json
import re
from datetime import date, timedelta

from app import llm
from app.categories import CATEGORIES
from app.expense_tools import (
    ALL_CATEGORY_NAMES, ALL_SUBCATEGORY_NAMES, DEFAULTS, METRICS, TOOLS, Clarify, QuestionError,
    compact, make_step, shift_month,
)

__all__ = ["QuestionError", "Clarify", "interpret", "schema", "system_prompt", "messages"]

MAX_STEPS = 3
CONTEXT_TURNS = 4


def schema(people) -> dict:
    step = {
        "type": "object",
        "properties": {
            "tool": {"enum": list(TOOLS)},
            "metric": {"enum": list(METRICS)},
            "period": {"type": "string"},
            "person": {"enum": ["", *people]},
            "category": {"enum": ALL_CATEGORY_NAMES},
            "merchant": {"type": "string"},
            "subcategory": {"enum": ALL_SUBCATEGORY_NAMES},
            "compare_period": {"type": "string"},
            "start": {"type": "string"},
            "end": {"type": "string"},
            "exclude_categories": {"type": "array", "items": {"enum": ALL_CATEGORY_NAMES[1:]}},
            "exclude_merchants": {"type": "array", "items": {"type": "string"}},
            "limit": {"type": "integer"},
            "minimum": {"type": "number"},
            "rate": {"type": "integer"},
            "new_merchant": {"type": "string"},
            "remember": {"type": "boolean"},
        },
        "required": ["tool", "metric", "period", "person", "category", "merchant"],
        "additionalProperties": False,
    }
    return {"type": "object", "properties": {"steps": {"type": "array", "items": step}},
            "required": ["steps"], "additionalProperties": False}


def _dates(today: date) -> dict:
    this_month = today.strftime("%Y-%m")
    last_month = shift_month(this_month, -1)
    named = lambda p: date.fromisoformat(p + "-01").strftime("%B")
    return dict(today=today.isoformat(), this_month=this_month, last_month=last_month,
                this_year=str(today.year), last_year=str(today.year - 1),
                m1=named(last_month), p1=last_month,
                m2=named(shift_month(this_month, -2)), p2=shift_month(this_month, -2))


def _examples(today: date, people) -> list[tuple[str, list[dict]]]:
    d = _dates(today)
    s = lambda **kw: {"tool": "total", "metric": "spending", "period": "", "person": "",
                      "category": "", "merchant": "", **kw}
    other = next((p for p in people if p not in ("Me", "")), "")
    examples = [
        ("How much did I spend on groceries last month?", [s(period=d["last_month"], category="Groceries")]),
        ("Where did I spend the most?", [s(tool="top_merchant")]),
        ("Top 5 merchants this year", [s(tool="merchants", period=d["this_year"], limit=5)]),
        (f"Did we spend more in {d['m1']} than {d['m2']}?",
         [s(tool="compare", period=d["p1"], compare_period=d["p2"])]),
        ("What was my biggest purchase?", [s(tool="largest", limit=1)]),
        ("How many times did I go to Starbucks?", [s(tool="count", merchant="Starbucks")]),
        ("Spending without Costco and rent", [s(exclude_merchants=["Costco"], exclude_categories=["Housing"])]),
        ("How much money came in?", [s(metric="money_in")]),
        ("How much income did I generate last year?", [s(metric="income", period=d["last_year"])]),
        ("What percentage of my income goes to rent?", [s(tool="income_share", category="Housing")]),
        ("Show purchases over $100", [s(tool="transactions", minimum=100)]),
        ("Mark Demo Ramen as Japanese food",
         [s(tool="recategorize", merchant="Demo Ramen", category="Restaurants/Food", subcategory="Japanese",
            remember=True)]),
        ("How much should be in my checking account?", [s(tool="balance")]),
        ("How much have we spent on Amazon across all my data?", [s(merchant="Amazon", period="all")]),
        ("What will I spend next month?", [s(tool="unsupported")]),
        ("Restaurants by month and my top categories",
         [s(tool="months", category="Restaurants/Food"), s(tool="categories")]),
    ]
    if other:
        examples.append((f"What did {other.lower() if other == 'Partner' else other} spend from "
                         f"{d['m1']} 3 to {d['m1']} 20?",
                         [s(person=other, start=d["p1"] + "-03", end=d["p1"] + "-20")]))
    return examples


def system_prompt(today: date, people, selected_month: str = "") -> str:
    d = _dates(today)
    tools = "\n".join(f"- {name}: {tool.description}" for name, tool in TOOLS.items())
    shown = date.fromisoformat(selected_month + "-01").strftime("%B %Y") if selected_month else \
        "the dates picked in the dashboard"
    examples = "\n".join(f"Q: {q}\nA: {json.dumps({'steps': steps})}" for q, steps in _examples(today, people))
    household = ", ".join(f'"{p}"' for p in people)
    tree = "\n".join(f"  {c}: {', '.join(subs)}" for c, subs in CATEGORIES.items())
    return f"""You turn questions about a household's spending into JSON steps for a calculator.
You never see amounts and never calculate. Answer with JSON only: {{"steps": [...]}}, one step
per question asked (at most {MAX_STEPS}).

Tools:
{tools}

Fields:
- metric: spending (purchases), income (checking deposits containing payroll in the statement description;
  leave category, subcategory and merchant blank for general payroll or income generated questions),
  money_in (every checking deposit including Zelle, transfers and refunds, leave category blank unless explicitly requested), investments, savings (transfers to savings),
  transfer (money sent to other people through a transfer service such as Wise).
- period: "YYYY-MM" for a month, "YYYY" for a year, "all" for all time ("all my data", "ever", "in total"),
  "" for the dashboard selection ({shown}).
- start/end: "YYYY-MM-DD" for a date range or single day; leave period "" when using them.
- compare_period: the other period for the compare tool.
- person: one of {household}, or "" for everyone. "I"/"we"/"my" mean everyone; use "Me" only for "just me".
- category/subcategory: from this list (category: its subcategories). The subcategory must belong to the category.
{tree}
- To split one category by month or by merchant, set category and use the months or merchants tool.
- merchant: only a business the user names; never guess one. new_merchant: only when the user asks to rename.
- exclude_categories / exclude_merchants: things to leave out.
- limit: how many rows for lists and rankings ("top 5" -> 5). minimum: amount filter in dollars.
- rate: percent reduction for savings_ideas. recategorize: merchant, category, subcategory, new_merchant
  to rename, remember true to save a rule for future statements.

Dates: today is {d['today']}. This month = {d['this_month']}, last month = {d['last_month']},
this year = {d['this_year']}, last year = {d['last_year']}. A month named without a year is its most
recent occurrence up to today.

Follow-ups: earlier questions and the steps you made are in the conversation. For a follow-up like
"what about November?", "and my partner?", "without Costco?" or "show those transactions",
copy the previous step and change only what the user changed. "Compare with X" after an answer is
the compare tool with the previous filters and compare_period X. "What percentage is that?" after a
comparison repeats the compare step. A new complete question starts fresh.

Examples:
{examples}"""


def messages(question: str, context, today: date, people, selected_month: str = "") -> list[dict]:
    """context: earlier (question, steps) pairs, oldest first."""
    out = [{"role": "system", "content": system_prompt(today, people, selected_month)}]
    for prior, steps in list(context)[-CONTEXT_TURNS:]:
        out.append({"role": "user", "content": prior})
        out.append({"role": "assistant", "content": json.dumps({"steps": [compact(s) for s in steps]})})
    out.append({"role": "user", "content": question})
    return out


PARENT = {sub: category for category, subs in CATEGORIES.items() for sub in subs}
PERIOD = re.compile(r"all|20\d\d(?:-(?:0[1-9]|1[0-2]))?")
DAY = re.compile(r"20\d\d-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])")


def _clean(raw, people) -> dict:
    if not isinstance(raw, dict) or not set(raw) <= set(DEFAULTS):
        raise QuestionError("I couldn't interpret the question. Please rephrase it.")
    step = make_step(**raw)
    for key in ("period", "compare_period", "person", "category", "subcategory", "merchant", "new_merchant",
                "start", "end"):
        if not isinstance(step[key], str) or len(step[key]) > 100:
            raise QuestionError("I couldn't interpret the question. Please rephrase it.")
        step[key] = step[key].strip()
    if (step["tool"] not in TOOLS or step["metric"] not in METRICS
            or step["person"] not in ("", *people) or step["category"] not in ALL_CATEGORY_NAMES
            or step["subcategory"] not in ALL_SUBCATEGORY_NAMES):
        raise QuestionError("I couldn't interpret the question. Please rephrase it.")
    for key in ("period", "compare_period"):
        if step[key] and not PERIOD.fullmatch(step[key]):
            raise QuestionError("Please name a calendar month or year.")
    for key in ("start", "end"):
        if step[key] and not DAY.fullmatch(step[key]):
            raise QuestionError("Please give dates like “March 3 to March 20”.")
        if step[key]:
            try:
                date.fromisoformat(step[key])
            except ValueError:
                raise QuestionError("That date doesn’t exist. Please check it.") from None
    if step["subcategory"] and step["subcategory"] not in CATEGORIES.get(step["category"], []):
        step["category"] = PARENT[step["subcategory"]]  # each subcategory has one category
    if step["start"] and step["end"] and step["start"] > step["end"]:
        step["start"], step["end"] = step["end"], step["start"]
    if step["start"] or step["end"]:
        step["period"] = ""
    for key in ("exclude_categories", "exclude_merchants"):
        values = step[key] = [v.strip() if isinstance(v, str) else v for v in step[key] if v != ""]
        if len(values) > 10 or not all(isinstance(v, str) and 0 < len(v) <= 100 for v in values):
            raise QuestionError("I couldn't interpret the question. Please rephrase it.")
        if key == "exclude_categories" and not set(values) <= set(ALL_CATEGORY_NAMES):
            raise QuestionError("I couldn't interpret the question. Please rephrase it.")
    if type(step["limit"]) is not int or not 1 <= step["limit"] <= 50:
        step["limit"] = DEFAULTS["limit"]
    if type(step["rate"]) is not int or not 1 <= step["rate"] <= 100:
        step["rate"] = DEFAULTS["rate"]
    if not isinstance(step["minimum"], (int, float)) or isinstance(step["minimum"], bool) \
            or not 0 <= step["minimum"] < 10**7:
        step["minimum"] = 0
    if not isinstance(step["remember"], bool):
        step["remember"] = True
    return step


# "May" is also a verb, so it only counts as a month next to a date word.
_MONTH_NAMES = {i: [calendar.month_name[i].lower(), calendar.month_abbr[i].lower()] for i in range(1, 13)}
_MONTH_NAMES[9].append("sept")


def mentioned_months(question: str, today: date | None = None) -> set[int]:
    text = question.casefold()
    found = set()
    if today:
        if re.search(r"\b(?:this|current) month\b", text):
            found.add(today.month)
        if re.search(r"\b(?:last|previous) month\b", text):
            found.add(int(shift_month(today.strftime("%Y-%m"), -1)[5:]))
    for number, names in _MONTH_NAMES.items():
        for name in set(names):
            pattern = rf"\b{name}\b"
            if name == "may":
                pattern = (r"\b(?:in|for|of|since|from|during|until|to|between|and|vs|than|last|this)\s+may\b"
                           r"|\bmay\s+(?:\d|20\d\d)")
            if re.search(pattern, text):
                found.add(number)
    return found


def covered_months(step: dict) -> set[int]:
    months = set()
    for key in ("period", "compare_period"):
        if len(step[key]) == 7:
            months.add(int(step[key][5:]))
        elif len(step[key]) in (3, 4):  # "all" or a year
            months.update(range(1, 13))
    if step["start"] or step["end"]:
        start = date.fromisoformat(step["start"] or step["end"])
        end = date.fromisoformat(step["end"] or step["start"])
        day = start.replace(day=1)
        while day <= end and len(months) < 12:
            months.add(day.month)
            day = (day + timedelta(days=32)).replace(day=1)
    return months


def check_dates(question: str, steps: list[dict], today: date) -> list[dict]:
    """Never silently answer for a different month than the one the user named."""
    named = mentioned_months(question, today)
    covered = set().union(*(covered_months(s) for s in steps))
    missing = named - covered
    if not missing:
        return steps
    step = steps[0]
    if (len(steps) == 1 and len(missing) == 1 and not step["period"] and step["compare_period"]
            and not (step["start"] or step["end"])):
        month = missing.pop()  # e.g. "changes from October to November" with only October planned
        years = re.findall(r"\b20\d\d\b", question)
        year = int(years[0]) if len(years) == 1 else today.year - (month > today.month)
        return [dict(step, period=f"{year}-{month:02d}")]
    fixable = (len(steps) == 1 and len(named) == 1 and not step["compare_period"]
               and not (step["start"] or step["end"]))
    if not fixable:
        raise QuestionError("I wasn’t sure which months you meant. Try naming them with the year, "
                            "like “November 2026”.")
    month = missing.pop()
    years = re.findall(r"\b20\d\d\b", question)
    year = int(years[0]) if len(years) == 1 else today.year - (month > today.month)
    return [dict(steps[0], period=f"{year}-{month:02d}")]


def _said(name: str, text: str) -> bool:
    words = [w for w in re.findall(r"\w+", name.casefold()) if len(w) >= 3] or [name.casefold()]
    return any(re.search(rf"\b{re.escape(w)}", text) for w in words)


def ground(question: str, context, steps: list[dict]) -> list[dict]:
    """Drop names the user never mentioned: small models like to fill in an example."""
    earlier = [s for _, prior in context for s in prior]
    text = " ".join([question, *(q for q, _ in context)]).casefold()
    said_before = {s["merchant"].casefold() for s in earlier} | {
        m.casefold() for s in earlier for m in s["exclude_merchants"]}
    people_before = {s["person"] for s in earlier}
    out = []
    for step in steps:
        step = dict(step)
        # "coffee" -> category plus an example merchant. Without a category, an unmentioned
        # name is usually a translation ("amzn" -> "Amazon") that the ledger lookup checks.
        if (step["merchant"] and step["category"] and step["tool"] != "recategorize"
                and step["merchant"].casefold() not in said_before and not _said(step["merchant"], text)):
            step["merchant"] = ""
        if step["new_merchant"] and not _said(step["new_merchant"], question.casefold()):
            step["new_merchant"] = ""
        person = step["person"]
        if person and person not in people_before:
            if person == "Me":
                mentioned = re.search(r"\b(?:just|only) me\b|\bme only\b|\bmy own\b|\bpersonal\b", text)
            else:
                mentioned = _said(person, text)
            if not mentioned:
                step["person"] = ""
        out.append(step)
    return out


def interpret(question: str, context=(), *, people=("Me",), today: date | None = None,
              selected_month: str = "", model: str | None = None) -> list[dict]:
    today = today or date.today()
    model = model or llm.chat_model()
    if "cloud" in model.lower():
        raise QuestionError("Select a downloaded local model to use Ask AI.")
    people = list(people)
    try:
        content = llm.chat(model, messages(question, context, today, people, selected_month),
                           schema=schema(people))
        reply = json.loads(content)
    except InterruptedError:
        raise
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise QuestionError("Ollama couldn't answer. Check the local model and try again.") from exc
    raw = reply.get("steps") if isinstance(reply, dict) else None
    if not isinstance(raw, list) or not raw:
        raise QuestionError("I couldn't interpret the question. Please rephrase it.")
    steps = [_clean(item, people) for item in raw[:MAX_STEPS]]
    steps = ground(question, list(context)[-CONTEXT_TURNS:], steps)
    if re.search(r"\bcategor", question, re.I) and not re.search(
            r"\b(?:purchase|transaction|payment|expense|charge)s?\b", question, re.I):
        # "biggest category" is a category total, not one big purchase.
        steps = [dict(s, tool="top_category", limit=DEFAULTS["limit"]) if s["tool"] == "largest" else s
                 for s in steps]
    return check_dates(question, steps, today)
