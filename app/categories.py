"""The fixed list of categories and their subcategories.

Automatic classifications use the standard pairs. A manual edit can combine
any two labels from the dropdowns without changing the automatic taxonomy.
"""

CATEGORIES: dict[str, list[str]] = {
    "Restaurants/Food": [
        "Fast Food",
        "Chinese",
        "Japanese",
        "Mexican",
        "Indian",
        "Italian",
        "Pizza",
        "Coffee & Cafes",
        "Food Delivery",
        "Other Restaurants",
    ],
    "Groceries": [
        "Supermarket",
        "Warehouse Club",
        "Asian Market",
    ],
    "Online Shopping": [
        "Amazon",
        "Other Online",
    ],
    "Gas": [
        "Gas Station",
    ],
    "Subscriptions": [
        "Streaming",
        "Software & Web",
        "Memberships",
    ],
    "Shopping": [
        "Clothing",
        "Home & Furniture",
        "Home Improvement",
        "General Merchandise",
    ],
    "Transportation": [
        "Rideshare",
        "Flights",
        "Parking",
    ],
    "Housing": [
        "Rent",
    ],
    "Bills & Utilities": [
        "Utilities",
        "Phone & Internet",
    ],
    "Other": [
        "Postal & Shipping",
        "Other",
    ],
    "Person to Person": [
        "Zelle",
        "Venmo",
        "Cash App",
    ],
    "Cash": [
        "ATM Withdrawal",
    ],
    # ---- Not spending: the dashboard leaves these out of "Total spent" ----
    # Money moving between your own accounts. A credit card payment from
    # checking is NOT spending - the purchases were already counted on the card.
    "Transfers": [
        "Credit Card Payment",
        "Savings",
        "Between My Accounts",
        "Transfer",
    ],
    "Investments": ["Brokerage"],
    "Income": [
        "Salary",
        "Freelance pay",
        "Interest",
        "Other confirmed earnings",
        "Zelle & Transfers In",
        "Other Income",
    ],
}

# Categories that are not spending.
NON_SPENDING = {"Transfers", "Income", "Investments"}

UNCATEGORIZED = "Miscellaneous"


def is_valid(category: str, subcategory: str) -> bool:
    return subcategory in CATEGORIES.get(category, [])


def is_manual_choice(category: str, subcategory: str) -> bool:
    """People can choose the two labels independently, including Miscellaneous."""
    return (category in CATEGORIES or category == UNCATEGORIZED) and (
        subcategory == UNCATEGORIZED or any(subcategory in subs for subs in CATEGORIES.values())
    )
