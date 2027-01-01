"""Run question steps on the filtered ledger.

Pure functions over DataFrames: no database, no files, no model. A *step* is a
small dict (see DEFAULTS) produced by the model or by a suggestion button; it
holds filters only, never amounts.
"""
import difflib
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Callable

import pandas as pd

from app.cashflow import credited_against_spending, deposits, earnings_mask
from app.categories import CATEGORIES, NON_SPENDING, UNCATEGORIZED, is_valid
from app.classifier import suggest_keyword


class QuestionError(ValueError):
    """A message for the user instead of an answer."""


class Clarify(QuestionError):
    """Ask the user to pick one of several steps."""

    def __init__(self, question: str, options: list[tuple[str, dict]], index: int = 0):
        super().__init__(question)
        self.options = options  # (button label, replacement step)
        self.index = index      # which step of the question the options replace


METRICS = {
    "spending": "spending",
    "income": "income generated",
    "money_in": "money in",
    "investments": "investments",
    "savings": "transfers to savings",
    "transfer": "money transfers",
}

DEFAULTS = dict(
    tool="total", metric="spending", period="", compare_period="", start="", end="",
    person="", category="", subcategory="", merchant="", new_merchant="",
    exclude_categories=(), exclude_merchants=(), limit=20, minimum=0, rate=10, remember=True,
)
LIST_FIELDS = ("exclude_categories", "exclude_merchants")


def make_step(**fields) -> dict:
    step = {**DEFAULTS, **fields}
    for name in LIST_FIELDS:
        step[name] = list(step[name] or ())
    return step


def compact(step: dict) -> dict:
    """The fields that differ from the defaults (what the model sees as context)."""
    out = {}
    for key, value in step.items():
        default = DEFAULTS.get(key)
        if key in ("tool", "metric") or (value != default and not (key in LIST_FIELDS and not value)):
            out[key] = value
    return out


@dataclass
class Data:
    current: pd.DataFrame            # what the dashboard shows
    history: pd.DataFrame            # all dates, same person/account/exclusion filters
    ledger: pd.DataFrame | None = None  # everything, for edits
    people: tuple = ("Me",)
    selected_month: str = ""         # YYYY-MM when exactly one month is selected
    balances: tuple = ()             # db.checking_balances(): one dict per checking account


@dataclass
class Answer:
    text: str
    table: pd.DataFrame | None = None
    chart: str = ""                  # "bar" | "columns" | "change" | ""
    facts: dict = field(default_factory=dict)  # aggregates only, for summaries
    step: dict | None = None
    winner: str = ""
    proposal: dict | None = None     # a change waiting for confirmation
    # Local snapshots only. Never add these to facts or model conversation steps.
    sources: list[tuple[str, pd.DataFrame]] = field(default_factory=list, repr=False, compare=False)

    def support(self, rows, step, label="Transactions", *, multiplier=1):
        """Keep just the columns needed to audit the original calculation."""
        if not rows.empty:
            ordered = rows.sort_values("date", ascending=False, kind="stable")
            table = rows_table(ordered, amounts(ordered, step) * multiplier, len(ordered))
            table["Person"] = ordered["person"].values
            if "subcategory" in ordered:
                table["Subcategory"] = ordered["subcategory"].values
            if "uid" in ordered:
                table.index = pd.Index(ordered["uid"], name="uid")
            self.sources.append((label, table))
        return self


# ---------------------------------------------------------------- wording

def money(value) -> str:
    return f"-${-value:,.2f}" if value < 0 else f"${value:,.2f}"


def period_name(period: str) -> str:
    if period == "all":
        return "all your data"
    if len(period) == 7:
        return date.fromisoformat(period + "-01").strftime("%B %Y")
    return period or "the selected dates"


def when(step: dict) -> str:
    if step["start"] or step["end"]:
        start = f"{pd.Timestamp(step['start']):%b %d, %Y}" if step["start"] else "the start"
        end = f"{pd.Timestamp(step['end']):%b %d, %Y}" if step["end"] else "today"
        return f"from {start} to {end}"
    if step["period"] == "all":
        return "across all your data"
    return f"in {period_name(step['period'])}" if step["period"] else "over the selected dates"


def who(person: str) -> str:
    return {"": "You", "Me": "You", "Partner": "Your partner",
            "Joint": "Your joint account"}.get(person, person)


def focus(step: dict) -> str:
    text = ""
    if step["category"]:
        text += f" on {(step['subcategory'] or step['category']).lower()}"
    if step["merchant"]:
        text += f" at {step['merchant']}"
    return text


def excluding(step: dict) -> str:
    left_out = [*step["exclude_categories"], *step["exclude_merchants"]]
    return ", excluding " + " and ".join(left_out) if left_out else ""


def verb(metric: str, value: str) -> str:
    return {
        "spending": f"spent {value}",
        "income": f"generated {value} in income",
        "money_in": f"received {value} in total",
        "investments": f"invested {value}",
        "savings": f"moved {value} into savings",
        "transfer": f"sent {value} in money transfers",
    }[metric]


def shift_month(period: str, months: int) -> str:
    year, month = map(int, period.split("-"))
    index = year * 12 + month - 1 + months
    return f"{index // 12}-{index % 12 + 1:02d}"


# ---------------------------------------------------------------- selecting rows

def sign(step: dict) -> int:
    return -1 if step["metric"] in ("income", "money_in") or step["category"] == "Income" else 1


def amounts(rows: pd.DataFrame, step: dict) -> pd.Series:
    factor = sign(step)
    return rows["amount"].map(lambda value: Decimal(f"{value:.2f}") * factor)


def select(step: dict, data: Data, *, allow_empty: bool = False, metric: str | None = None) -> pd.DataFrame:
    """Rows for a step. A period or date range replaces only the dashboard's dates."""
    rows = data.history
    if step["start"] or step["end"]:
        low = pd.Timestamp(step["start"] or "1900-01-01")
        high = pd.Timestamp(step["end"] or "2999-12-31")
        rows = rows[rows["date"].between(low, high)]
    elif step["period"] == "all":
        pass  # every imported date, still within the dashboard's person/account filters
    elif step["period"]:
        rows = rows[rows["date"].dt.strftime("%Y-%m").str.startswith(step["period"])]
    else:
        rows = data.current
    if step["person"]:
        rows = rows[rows["person"] == step["person"]]
    metric = metric or step["metric"]
    if metric == "income":
        rows = deposits(rows)
        rows = rows[earnings_mask(rows)]
    elif metric == "money_in":
        rows = deposits(rows)
    elif metric == "all" or step["category"] in NON_SPENDING:
        pass  # "Transfers" etc. name their own rows
    elif metric == "spending":
        rows = rows[~rows["category"].isin(NON_SPENDING)]
    elif metric == "investments":
        rows = rows[rows["category"] == metric.title()]
    else:
        sub = {"savings": "Savings", "transfer": "Transfer"}[metric]
        rows = rows[(rows["category"] == "Transfers") & (rows["subcategory"] == sub)]
    if step["category"]:
        rows = rows[rows["category"] == step["category"]]
    if step["subcategory"] and step["tool"] != "recategorize":
        rows = rows[rows["subcategory"] == step["subcategory"]]
    if step["merchant"]:
        rows = rows[rows["merchant"].str.casefold() == step["merchant"].casefold()]
    if step["exclude_categories"]:
        rows = rows[~rows["category"].isin(step["exclude_categories"])]
    if step["exclude_merchants"]:
        rows = rows[~rows["merchant"].isin(step["exclude_merchants"])]
    if step["minimum"]:
        rows = rows[amounts(rows, step) > Decimal(str(step["minimum"]))]
    if rows.empty and not allow_empty:
        raise QuestionError(f"I couldn’t find matching transactions {when(step)}. "
                            "Try another period or check your filters.")
    return rows


def totals_by(rows: pd.DataFrame, step: dict, field_name: str) -> pd.Series:
    group = rows["date"].dt.strftime("%Y-%m") if field_name == "month" else rows[field_name]
    return amounts(rows, step).groupby(group).sum()


def table_of(totals: pd.Series, label: str, limit: int) -> pd.DataFrame:
    return pd.DataFrame({label: list(totals.index[:limit]),
                         "Amount": [float(v) for v in totals.values[:limit]]})


def rows_table(rows: pd.DataFrame, values: pd.Series, limit: int) -> pd.DataFrame:
    rows = rows.head(limit)
    return pd.DataFrame({"Date": rows["date"].dt.date.values, "Merchant": rows["merchant"].values,
                         "Category": rows["category"].values,
                         "Amount": [float(v) for v in values.loc[rows.index]]})


# ---------------------------------------------------------------- tools

def total(step, data):
    rows = select(step, data)
    value = amounts(rows, step).sum()
    text = f"{who(step['person'])} {verb(step['metric'], money(value))}{focus(step)} {when(step)}{excluding(step)}."
    return Answer(text, facts={"total": money(value), "transactions": len(rows), "when": when(step)}).support(rows, step)


def top(field_name):
    def run(step, data):
        rows = select(step, data)
        totals = totals_by(rows, step, field_name).sort_values(ascending=False)
        if totals.empty or totals.iloc[0] <= 0:
            raise QuestionError("There was no positive net amount in this selection.")
        winner, value = totals.index[0], totals.iloc[0]
        link = "on" if field_name == "category" else "at"
        doing = "spent the most" if step["metric"] == "spending" else f"had the most {METRICS[step['metric']]}"
        text = f"{who(step['person'])} {doing} {link} {winner} ({money(value)}){focus(step)} {when(step)}{excluding(step)}."
        facts = {"top": winner, "amount": money(value), "when": when(step),
                 "others": {k: money(v) for k, v in totals.iloc[1:4].items()}}
        return Answer(text, table_of(totals, field_name.title(), 10), "bar", facts, winner=winner).support(
            rows[rows[field_name] == winner], step, str(winner))
    return run


def compare(step, data):
    base = dict(step)
    if not base["period"] and not (base["start"] or base["end"]):
        base["period"] = data.selected_month
    reference = base["compare_period"]
    if not reference:
        options = []
        if len(base["period"]) == 7:
            for label, period in [("the month before", shift_month(base["period"], -1)),
                                  ("the same month last year", shift_month(base["period"], -12))]:
                options.append((f"Compare with {period_name(period)}", dict(step, compare_period=period,
                                                                         period=base["period"])))
        elif len(base["period"]) == 4:
            year = str(int(base["period"]) - 1)
            options.append((f"Compare with {year}", dict(step, compare_period=year)))
        if not options:
            raise QuestionError("Which two periods should I compare? "
                                "Try “Did we spend more in December than in November?”")
        raise Clarify("Which period should I compare with?", options)
    other = dict(base, period=reference, start="", end="")
    if compact(other) == compact(base):
        raise QuestionError("That’s the same period twice. Which other period should I compare with?")
    rows_a = select(base, data, allow_empty=True)
    rows_b = select(other, data, allow_empty=True)
    if rows_a.empty and rows_b.empty:
        raise QuestionError(f"I couldn’t find matching transactions {when(base)} or {when(other)}.")
    if rows_a.empty or rows_b.empty:
        missing = base if rows_a.empty else other
        raise QuestionError(f"No matching transactions {when(missing)}. "
                            "Check statement coverage and filters before comparing.")
    a, b = amounts(rows_a, base).sum(), amounts(rows_b, other).sum()
    diff = a - b
    name_a = period_name(base["period"]) if not (base["start"] or base["end"]) else when(base)
    name_b = period_name(reference)
    word = "more" if diff > 0 else "less"
    change = f"{money(abs(diff))} {word}" if diff else "the same amount"
    percent = ""
    facts = {f"total {name_a}": money(a), f"total {name_b}": money(b), "difference": change}
    if b > 0 and diff:
        pct = (abs(diff) / b * 100).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        percent = f" ({pct}% {'higher' if diff > 0 else 'lower'})"
        facts["percent change"] = f"{pct}% {'higher' if diff > 0 else 'lower'}"
    text = (f"{who(step['person'])} {verb(step['metric'], money(a))}{focus(base)} {when(base)}{excluding(base)}, "
            f"compared with {money(b)} {when(other)}. That’s {change}{percent}.")
    answer = Answer(text, facts=facts, step=base)
    answer.support(rows_a, base, name_a).support(rows_b, other, name_b)
    if not base["merchant"]:
        group = "merchant" if base["category"] else "category"
        both = pd.DataFrame({name_a: totals_by(rows_a, base, group),
                             name_b: totals_by(rows_b, other, group)}).fillna(Decimal(0))
        both["Change"] = both[name_a] - both[name_b]
        both = both[both["Change"] != 0]
        both = both.reindex(both["Change"].map(abs).sort_values(ascending=False).index).head(8)
        if not both.empty:
            table = both.reset_index(names=group.title())
            for column in (name_a, name_b, "Change"):
                table[column] = table[column].map(float)
            answer.table, answer.chart = table, "change"
            answer.facts["biggest changes"] = {k: money(v) for k, v in both["Change"].head(3).items()}
            answer.winner = str(both.index[0])
    return answer


def listing(mode):
    def run(step, data):
        if mode == "refunds" and step["metric"] != "spending":
            raise QuestionError("Refunds are available for spending only.")
        rows = select(step, data)
        values = amounts(rows, step)
        if mode == "refunds":
            rows = rows[values < 0].sort_values("date", ascending=False)
        elif mode == "largest":
            rows = rows[values > 0].loc[values[values > 0].sort_values(ascending=False).index]
        else:
            rows = rows.sort_values("date", ascending=False)
        if rows.empty:
            raise QuestionError("I found no matching refunds." if mode == "refunds" else
                                "I found no matching purchases.")
        limit = step["limit"]
        shown = values.loc[rows.index]
        if mode == "refunds":
            text = f"Refunds totaled {money(-shown.sum())} across {len(rows)} transactions {when(step)}."
        elif mode == "largest":
            text = (f"Your largest {'payment' if limit == 1 else str(min(limit, len(rows))) + ' payments'}"
                    f"{focus(step)} {when(step)}{excluding(step)}, totaling {money(shown.head(limit).sum())}.")
        else:
            text = f"{len(rows)} matching transactions{focus(step)} {when(step)}{excluding(step)}, {money(shown.sum())} net."
        if len(rows) > limit:
            text += f" Showing {limit} of {len(rows)}."
        matched = rows.head(limit) if mode == "largest" else rows
        multiplier = -1 if mode == "refunds" else 1
        facts = {"transactions": len(matched), "total": money(multiplier * shown.loc[matched.index].sum()),
                 "when": when(step)}
        return Answer(text, rows_table(rows, values * multiplier, limit), "", facts).support(
            matched, step, "Refunds" if mode == "refunds" else "Transactions", multiplier=multiplier)
    return run


def count(step, data):
    rows = select(step, data)
    values = amounts(rows, step)
    n = int((values > 0).sum())
    noun = "purchase" if step["metric"] == "spending" else "payment"
    text = (f"I counted {n} {noun}{'' if n == 1 else 's'}{focus(step)} {when(step)}{excluding(step)}, "
            f"totaling {money(values[values > 0].sum())} before refunds.")
    return Answer(text, facts={"count": n, "total": money(values[values > 0].sum())}).support(
        rows[values > 0], step)


def breakdown(field_name):
    def run(step, data):
        rows = select(step, data)
        totals = totals_by(rows, step, field_name)
        totals = totals.sort_index() if field_name == "month" else totals.sort_values(ascending=False)
        limit = step["limit"]
        shown = totals.tail(limit) if field_name == "month" else totals.head(limit)
        noun = {"category": "categories", "merchant": "merchants", "person": "people",
                "month": "months"}[field_name]
        text = f"{money(totals.sum())} {METRICS[step['metric']]}{focus(step)} across {len(totals)} {noun} {when(step)}{excluding(step)}."
        if len(totals) > limit:
            text += f" Showing {limit}."
        facts = {"total": money(totals.sum()), noun: {str(k): money(v) for k, v in shown.head(5).items()}}
        return Answer(text, table_of(shown, field_name.title(), limit),
                      "columns" if field_name == "month" else "bar", facts).support(rows, step)
    return run


def monthly_average(step, data):
    rows = select(step, data)
    months = rows["date"].dt.to_period("M").nunique()
    average = (amounts(rows, step).sum() / months).quantize(Decimal("0.01"))
    text = (f"{money(average)} {METRICS[step['metric']]} per month{focus(step)} across {months} "
            f"month{'' if months == 1 else 's'} with activity. Partial months count fully.")
    totals = totals_by(rows, step, "month").sort_index()
    return Answer(text, table_of(totals, "Month", 24), "columns",
                  {"average per month": money(average), "months": months}).support(rows, step)


def recurring(step, data):
    rows = select(step, data)
    values = amounts(rows, step)
    rows = rows[values > 0].assign(value=values[values > 0])
    stats = (rows.assign(month=rows["date"].dt.to_period("M")).groupby("merchant")
             .agg(months=("month", "nunique"), total=("value", "sum")))
    stats = stats[stats["months"] >= 2].sort_values(["months", "total"], ascending=False)
    if stats.empty:
        raise QuestionError("I didn’t find the same merchant in two or more months. Try a longer period.")
    text = (f"{len(stats)} merchants appear in two or more months. "
            "Some are regular shopping rather than subscriptions.")
    table = pd.DataFrame({"Merchant": stats.index, "Months": stats["months"].values,
                          "Amount": [float(v) for v in stats["total"]]}).head(step["limit"])
    return Answer(text, table, "", {"merchants": {k: money(v) for k, v in stats["total"].head(5).items()}}).support(
        rows[rows["merchant"].isin(stats.index)], step)


def cash_flow(step, data):
    if step["category"] or step["merchant"]:
        raise QuestionError("Cash flow uses every category. Choose a person or a period instead.")
    rows = select(dict(step, metric="spending"), data, metric="all")
    receipts = deposits(rows)
    incoming = -Decimal(f"{receipts.amount.sum():.2f}")
    earned = -Decimal(f"{receipts.loc[earnings_mask(receipts), 'amount'].sum():.2f}")
    spent = Decimal(f"{rows.loc[~rows['category'].isin(NON_SPENDING), 'amount'].sum():.2f}")
    overlap = -Decimal(f"{receipts.loc[credited_against_spending(receipts), 'amount'].sum():.2f}")
    remaining = incoming - spent - overlap
    text = (f"Money in was {money(incoming)}, including {money(earned)} in generated income {when(step)}. "
            f"Net spending was {money(spent)}, leaving {money(remaining)} before savings and investments.")
    facts = {"money in": money(incoming), "income generated": money(earned),
             "spending": money(spent), "left over": money(remaining)}
    if overlap:
        text += f" The {money(overlap)} in checking credits already reduced spending and counted only once."
        facts["credits already in net spending"] = money(overlap)
    answer = Answer(text, facts=facts)
    answer.support(receipts, dict(step, metric="money_in"), "Money in")
    return answer.support(rows[~rows.category.isin(NON_SPENDING)], dict(step, metric="spending"), "Spending")


def share(base_metric):
    def run(step, data):
        if not (step["category"] or step["merchant"] or step["metric"] != base_metric):
            raise QuestionError("Which category or merchant should I measure as a share of the total?")
        subset = select(step, data)
        part = amounts(subset, step).sum()
        base_step = dict(step, category="", subcategory="", merchant="", metric=base_metric)
        base_rows = select(base_step, data)
        whole = amounts(base_rows, base_step).sum()
        if whole <= 0:
            raise QuestionError(f"I need positive {base_metric} to calculate a share.")
        pct = (Decimal(part) / Decimal(whole) * 100).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        text = (f"{money(part)}{focus(step)} was {pct}% of {money(whole)} {METRICS[base_metric]} {when(step)}.")
        answer = Answer(text, facts={"part": money(part), "whole": money(whole), "share": f"{pct}%"})
        return answer.support(subset, step, "Selected amount").support(
            base_rows, base_step, f"Total {base_metric}")
    return run


SAVING_TIPS = {
    "Restaurants/Food": "Try replacing one takeout order a week with a meal at home.",
    "Shopping": "Try a 48-hour wait before your next optional purchase.",
    "Online Shopping": "Review your cart once a week before checking out.",
    "Subscriptions": "Check which renewals you could pause or cancel.",
}


def savings_ideas(step, data):
    rate = step["rate"]
    rows = select(dict(step, metric="spending"), data)
    totals = amounts(rows, dict(step, metric="spending")).groupby(rows["category"]).sum()
    ranked = totals[totals.index.isin(SAVING_TIPS) & (totals > 0)].sort_values(ascending=False).head(3)
    if ranked.empty:
        raise QuestionError("I found no dining, shopping or subscription spending in this selection.")
    cuts = {name: (value * rate / 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            for name, value in ranked.items()}
    first = ranked.index[0]
    text = (f"Start with {'dining out' if first == 'Restaurants/Food' else first.lower()}. "
            f"{SAVING_TIPS[first]} Spending {rate}% less on these would have freed up "
            f"{money(sum(cuts.values()))} {when(step)}.")
    table = pd.DataFrame({"Category": list(cuts), "Spent": [float(ranked[c]) for c in cuts],
                          "Amount": [float(v) for v in cuts.values()]})
    return Answer(text, table, "", {"rate": f"{rate}%", "freed up": money(sum(cuts.values())),
                                    "by category": {k: money(v) for k, v in cuts.items()}}).support(
        rows[rows.category.isin(ranked.index)], dict(step, metric="spending"), "Actual spending")


def recategorize(step, data):
    """Build a change for the user to confirm. Nothing is written here."""
    ledger = data.ledger if data.ledger is not None else data.history
    if not step["merchant"]:
        raise QuestionError("Which merchant should I change? Try “Mark Demo Ramen as Japanese food”.")
    rows = ledger[ledger["merchant"].str.casefold() == step["merchant"].casefold()]
    if rows.empty:
        raise QuestionError(f"I couldn’t find transactions at {step['merchant']}.")
    category, sub = step["category"], step["subcategory"]
    if category not in CATEGORIES:
        raise Clarify(f"Which category should {step['merchant']} go in?",
                      [(c, dict(step, category=c, subcategory="")) for c in CATEGORIES])
    if not is_valid(category, sub):
        subs = CATEGORIES[category]
        if len(subs) != 1:
            raise Clarify(f"Which kind of {category}?",
                          [(s, dict(step, subcategory=s)) for s in subs])
        sub = subs[0]
    new_name = step["new_merchant"].strip() or step["merchant"]
    keywords = sorted({suggest_keyword(d) for d in rows["description"]} - {""})
    proposal = dict(ids=[int(i) for i in rows["id"]], old=step["merchant"], merchant=new_name,
                    category=category, subcategory=sub, remember=bool(step["remember"]),
                    keywords=keywords)
    n = len(rows)
    text = (f"I can change {n} transaction{'' if n == 1 else 's'} at {step['merchant']} to "
            f"{category} › {sub}")
    if new_name != step["merchant"]:
        text += f" and rename the merchant to {new_name}"
    text += "."
    if proposal["remember"]:
        text += f" I’ll also save a rule so future statements match ({', '.join(keywords)})."
    text += " Nothing changes until you confirm."
    table = pd.DataFrame({"Date": rows["date"].dt.date.values, "On statement": rows["description"].values,
                          "Now": (rows["category"] + " › " + rows["subcategory"]).values,
                          "Amount": rows["amount"].astype(float).values}).head(10)
    return Answer(text, table, "", proposal=proposal)


def balance(step, data):
    """Checking balances as of the latest imported statement. Not live bank data."""
    accounts = [b for b in data.balances if not step["person"] or b["person"] == step["person"]]
    if not accounts and data.balances:
        raise QuestionError("No checking account matches this person. Check your filters.")
    if not accounts:
        raise QuestionError("I don’t have any checking statements to read a balance from. "
                            "Import a checking statement PDF; it prints the balance.")
    lines, total, known = [], Decimal(0), []
    answer = Answer("")
    for b in accounts:
        name = "checking account" + (f" ending {b['account_key'].split(':')[-1]}"
                                     if b["account_key"].split(":")[-1].isdigit() else "")
        owner = f" ({b['person']})" if len(data.people) > 1 else ""
        if b["balance"] is None:
            lines.append(f"Your {name}{owner}: balance unavailable. Import a statement with an ending balance.")
            continue
        value = Decimal(f"{b['balance']:.2f}")
        total += value
        known.append(b)
        as_of = pd.Timestamp(b["as_of"])
        extra = ""
        if b.get("statement_date"):
            extra = f", statement balance {money(b['statement_balance'])} on {b['statement_date']}"
            if b["later"]:
                extra += f" plus {b['later']} later transactions"
                ledger = data.ledger if data.ledger is not None else data.history
                answer.support(ledger[ledger.id.isin(b["later_ids"])], make_step(),
                               f"Changes to {name}{owner}", multiplier=-1)
        lines.append(f"Your {name}{owner} had {money(value)} on {as_of:%b %d, %Y}{extra}.")
    if len(known) > 1:
        lines.append(f"Together: {money(total)}.")
    lines.append("Based on imported checking records only. This balance isn’t live.")
    facts = {"checking balance": money(total), "as of": max((b["as_of"] for b in known), default="")}
    answer.text = "\n".join(lines)
    if len(known) == len(accounts) and len({b["as_of"] for b in known}) == 1:
        answer.facts = facts
    return answer


CAPABILITIES = ("I can total, rank, list and compare your spending, income, savings and transfers, "
                "show your checking balance from your latest statement, and recategorize merchants.")


def unsupported(step, data):
    raise QuestionError("I can’t answer that from your statements. " + CAPABILITIES +
                        " Try “What can I ask?” for examples.")


@dataclass(frozen=True)
class Tool:
    description: str
    example: str
    run: Callable


TOOLS = {
    "total": Tool("One sum of the metric", "How much did I spend on groceries last month?", total),
    "top_category": Tool("The one category with the highest total ('biggest category', 'what did I spend most on')", "Which category cost the most?", top("category")),
    "top_merchant": Tool("The one merchant with the highest total ('where did I spend the most')", "Where did I spend the most?", top("merchant")),
    "compare": Tool("Compare period with compare_period, with the biggest changes",
                    "Did we spend more in December than in November?", compare),
    "transactions": Tool("List individual transactions, newest first ('show those', 'list my purchases')", "Show my Costco purchases in December",
                         listing("transactions")),
    "largest": Tool("Individual transactions ranked by amount ('biggest purchases'). Never for categories", "What were my 5 largest purchases?", listing("largest")),
    "refunds": Tool("List refunds and total them", "Show my refunds this year", listing("refunds")),
    "count": Tool("Count purchases or payments", "How many times did I go to Starbucks?", count),
    "categories": Tool("Split the total into categories ('by category', 'category breakdown')", "Break down spending by category", breakdown("category")),
    "merchants": Tool("Split the total into merchants, stores or restaurants, largest first ('by merchant', 'top 10 restaurants')", "Show my top 5 merchants", breakdown("merchant")),
    "people": Tool("Totals by household member", "Break down spending by person", breakdown("person")),
    "months": Tool("Split the total into calendar months ('by month', 'each month', 'month by month')", "Show month-by-month grocery spending", breakdown("month")),
    "monthly_average": Tool("Average per month", "What's my average monthly spending?", monthly_average),
    "recurring": Tool("Merchants paid in two or more months", "Find recurring payments", recurring),
    "cash_flow": Tool("Money in, income generated and money left after spending", "How much was left over in December?", cash_flow),
    "spending_share": Tool("Category or merchant as a percentage of all spending",
                           "What percentage of spending went to groceries?", share("spending")),
    "income_share": Tool("Category or merchant as a percentage of income",
                         "What percentage of income went to rent?", share("income")),
    "savings_ideas": Tool("Ways to spend less, with a reduction of rate percent",
                          "How can I save more?", savings_ideas),
    "recategorize": Tool("Change a merchant's category (asks the user to confirm first)",
                         "Mark Demo Ramen as Japanese food", recategorize),
    "balance": Tool("Checking account balance from the latest statement ('how much is in my checking', "
                    "'what should my balance be'). Not income minus spending",
                    "How much is in my checking account?", balance),
    "unsupported": Tool("Anything the other tools can't answer: forecasts, advice, budgets, credit scores, "
                        "questions not about these statements", "", unsupported),
}


def execute(step: dict, data: Data) -> Answer:
    step = make_step(**step)
    tool = TOOLS.get(step["tool"])
    if not tool:
        raise QuestionError("I can’t answer that kind of question yet. See “What can I ask?”")
    if type(step["limit"]) is not int or not 1 <= step["limit"] <= 50:
        step["limit"] = 20
    if type(step["rate"]) is not int or not 1 <= step["rate"] <= 100:
        raise QuestionError("Choose a whole percentage from 1 to 100.")
    answer = tool.run(step, data)
    if answer.step is None:
        answer.step = step
    return answer


# ---------------------------------------------------------------- names

def match_merchant(name: str, merchants) -> tuple[str | None, list[str]]:
    """(the merchant, []) when it is clear, else (None, candidates)."""
    key = name.casefold().strip()
    merchants = sorted(set(merchants))
    exact = [m for m in merchants if m.casefold() == key]
    if exact:
        return exact[0], []
    words = [m for m in merchants if re.search(rf"\b{re.escape(key)}", m.casefold())]
    if len(words) == 1:
        return words[0], []
    if words:
        return None, words[:6]
    by_key = {m.casefold(): m for m in merchants}
    close = difflib.get_close_matches(key, list(by_key), n=4, cutoff=0.75)
    return None, [by_key[c] for c in close]


def resolve(steps: list[dict], data: Data) -> list[dict]:
    """Swap the names the user typed for the merchants in the ledger, or ask."""
    resolved = []
    for index, step in enumerate(steps):
        step = make_step(**step)
        if step["person"] and step["person"] not in data.people:
            raise QuestionError(f"I don’t know “{step['person']}”. Add them under Import settings › People.")
        frame = data.ledger if step["tool"] == "recategorize" and data.ledger is not None else data.history
        merchants = frame["merchant"].dropna().unique()
        if step["merchant"]:
            found, options = match_merchant(step["merchant"], merchants)
            if not found:
                if not options:
                    raise QuestionError(f"I couldn’t find a merchant called “{step['merchant']}”.")
                raise Clarify(f"Which “{step['merchant']}” do you mean?",
                              [(m, dict(step, merchant=m)) for m in options], index)
            step["merchant"] = found
        excluded = []
        for name in step["exclude_merchants"]:
            found, options = match_merchant(name, merchants)
            if not found:
                if not options:
                    raise QuestionError(f"I couldn’t find a merchant called “{name}” to leave out.")
                raise Clarify(f"Which “{name}” should I leave out?",
                              [(m, dict(step, exclude_merchants=[*excluded, m])) for m in options], index)
            excluded.append(found)
        step["exclude_merchants"] = excluded
        resolved.append(step)
    return resolved


# ---------------------------------------------------------------- follow-ups

def suggestions(step: dict, answer: Answer, data: Data) -> list[tuple[str, dict]]:
    """Two or three next questions that run without the model."""
    tool = step["tool"]
    base = make_step(**{k: v for k, v in step.items() if k not in ("tool", "limit", "compare_period")})
    winner = answer.winner
    out = []
    if tool in ("recategorize", "balance", "unsupported"):
        return []
    if tool == "top_category" and winner:
        out += [(f"Top merchants in {winner}", dict(base, tool="merchants", category=winner, limit=10)),
                (f"Show {winner} transactions", dict(base, tool="transactions", category=winner))]
    elif tool == "top_merchant" and winner:
        out += [(f"Show {winner} transactions", dict(base, tool="transactions", merchant=winner)),
                (f"How many visits to {winner}?", dict(base, tool="count", merchant=winner))]
    elif tool == "compare" and winner:
        group = "merchant" if base["category"] else "category"
        out.append((f"Show {winner} transactions",
                    dict(base, tool="transactions", **{group: winner})))
    if not base["category"] and not base["merchant"] and tool not in ("categories", "top_category"):
        out.append(("Break down by category", dict(base, tool="categories", limit=10)))
    elif base["category"] and not base["merchant"] and tool not in ("merchants", "top_category"):
        out.append((f"Top merchants in {base['category']}", dict(base, tool="merchants", limit=10)))
    month = base["period"] or (data.selected_month if not (base["start"] or base["end"]) else "")
    if tool != "compare" and len(month) == 7 and base["metric"] in METRICS:
        before = shift_month(month, -1)
        out.append((f"Compare with {period_name(before)}",
                    dict(base, tool="compare", period=month, compare_period=before)))
    if tool not in ("transactions", "largest", "refunds", "top_category", "top_merchant", "compare"):
        out.append(("Show the transactions", dict(base, tool="transactions")))
    unique = {}
    for label, option in out:
        unique.setdefault(label, make_step(**option))
    return list(unique.items())[:3]


def dashboard_filters(step: dict) -> dict:
    """Sidebar and Transactions filters that show the same rows as a step."""
    return dict(
        period=step["period"],
        dates=(step["start"], step["end"]) if step["start"] or step["end"] else None,
        people=[step["person"]] if step["person"] else [],
        exclude_categories=list(step["exclude_categories"]),
        exclude_merchants=list(step["exclude_merchants"]),
        search=step["merchant"],
        categories=[step["category"]] if step["category"] else [],
    )


ALL_CATEGORY_NAMES = ["", *CATEGORIES, UNCATEGORIZED]
ALL_SUBCATEGORY_NAMES = ["", *sorted({s for subs in CATEGORIES.values() for s in subs})]


def quick_steps(prompt: str) -> list[dict] | None:
    """The starter questions work without a model."""
    text = re.sub(r"[^a-z ]+", "", prompt.casefold()).strip()
    if text in ("money in", "total deposits", "how much was deposited", "how much money came in", "how much money did we receive"):
        return [make_step(metric="money_in")]
    if text in ("income generated", "payroll", "total payroll", "how much did i earn", "how much income did i generate",
                "how much did we earn", "how much income did we generate"):
        return [make_step(metric="income")]
    if text in ("money in and income generated", "money in vs income generated"):
        return [make_step(tool="cash_flow")]
    tool = {
        "how much did i spend": "total", "how much did we spend": "total", "total spending": "total",
        "which category cost the most": "top_category", "top category": "top_category",
        "where did i spend the most": "top_merchant", "top merchant": "top_merchant",
    }.get(text)
    return [make_step(tool=tool)] if tool else None
