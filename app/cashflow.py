"""Shared dashboard and Ask AI definitions for the selected ledger rows."""
from app.categories import NON_SPENDING


def deposit_mask(rows):
    # Importers normalize money received to negative amounts. A credit card
    # payment or credit reduces a liability and is not a bank deposit.
    return rows["account_type"].eq("checking") & rows["amount"].lt(0)


def deposits(rows):
    return rows.loc[deposit_mask(rows)]


def earnings_mask(receipts):
    """Use the original deposit description, independent of editable labels."""
    return receipts["description"].str.contains("payroll", case=False, regex=False, na=False)


def credited_against_spending(receipts):
    """These deposits already reduce net spending, so count them only once."""
    return ~receipts["category"].isin(NON_SPENDING)
