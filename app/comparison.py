"""Calendar-month comparisons over the dashboard's already filtered ledger."""
from dataclasses import dataclass

import pandas as pd

from app.cashflow import deposit_mask, deposits, earnings_mask
from app.categories import NON_SPENDING


def month_name(month):
    return pd.Period(month, freq="M").strftime("%b %Y")


@dataclass(frozen=True)
class Window:
    month: str
    end: int

    @property
    def name(self):
        return month_name(self.month)

    def mask(self, rows):
        return rows.month.eq(self.month) & rows.date.dt.day.le(self.end)


def windows(first, second, through=None):
    """Use calendar lengths, including Feb 29, and never roll into another month."""
    if first == second:
        raise ValueError("Choose two different months.")
    lengths = [pd.Period(m, freq="M").days_in_month for m in (first, second)]
    if through is not None:
        if through < 1:
            raise ValueError("Choose a day starting at 1.")
        lengths = [min(*lengths, through)] * 2
    return Window(first, lengths[0]), Window(second, lengths[1])


def contributions(rows):
    """Money in less spending. A checking refund contributes exactly once."""
    return rows.loc[deposit_mask(rows) | ~rows.category.isin(NON_SPENDING)]


def summary(rows):
    receipts = deposits(rows)
    spending = rows.loc[~rows.category.isin(NON_SPENDING)]
    return {
        "Money in": round(-float(receipts.amount.sum()), 2) or 0.0,
        "Income generated": round(-float(receipts.loc[earnings_mask(receipts), "amount"].sum()), 2) or 0.0,
        "Spent": round(float(spending.amount.sum()), 2),
        "Invested": round(float(rows.loc[rows.category.eq("Investments"), "amount"].sum()), 2),
        "Left over": round(-float(contributions(rows).amount.sum()), 2) or 0.0,
    }


def purchases(rows):
    return rows.loc[~rows.category.isin(NON_SPENDING) & rows.amount.gt(0)]


def card_credits(rows):
    # Repayments are transfers, not purchase refunds or checking deposits.
    return rows.loc[rows.account_type.eq("credit_card") & rows.amount.lt(0)
                    & ~rows.category.isin(NON_SPENDING)]


def receipt_sources(receipts):
    """Assign exactly one source to every checking credit, in priority order."""
    sources = pd.Series("Other deposits", index=receipts.index, dtype="object")
    sources.loc[~receipts.category.isin(NON_SPENDING)] = "Refunds & other credits"
    sources.loc[receipts.category.eq("Transfers")
                | receipts.subcategory.eq("Zelle & Transfers In")] = "Other transfers"
    sources.loc[receipts.description.str.contains(r"\bzelle\b", case=False, na=False)] = "Zelle received"
    sources.loc[earnings_mask(receipts)] = "Payroll"
    return sources


def _changes(totals):
    result = pd.DataFrame(dict(before=totals[0], after=totals[1])).fillna(0).round(2)
    result["change"] = (result.after - result.before).round(2)
    return result.sort_values("change", key=abs, ascending=False, kind="stable")


def category_changes(before, after):
    return _changes([purchases(rows).groupby("category").amount.sum() for rows in (before, after)])


def receipt_changes(before, after):
    return _changes([-r.groupby(receipt_sources(r)).amount.sum() for r in (deposits(before), deposits(after))])


def percentage(before, after):
    if before <= 0:
        return "—" if after != before else "0%"
    return f"{(after - before) / before:+.1%}" if before != after else "0%"
