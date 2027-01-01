import json

import pytest

from app.categories import CATEGORIES, UNCATEGORIZED
from app.classifier import classify, load_rules
from app.parser import parse_csv_text

RULES = load_rules()


@pytest.mark.parametrize(
    "description, merchant, category, subcategory",
    [
        ("AMZN Mktp US*DEMO01", "Amazon", "Online Shopping", "Amazon"),
        ("AMAZON.COM*RT4KL2", "Amazon", "Online Shopping", "Amazon"),
        ("WALMART SUPERCENTER #1234", "Walmart", "Groceries", "Supermarket"),
        ("WM SUPERCENTER #99", "Walmart", "Groceries", "Supermarket"),
        ("COSTCO WHSE #0567", "Costco", "Groceries", "Warehouse Club"),
        ("PANDA EXPRESS #1822", "Panda Express", "Restaurants/Food", "Chinese"),
        ("CHIPOTLE 2291", "Chipotle", "Restaurants/Food", "Mexican"),
        ("SHELL OIL 57444", "Shell", "Gas", "Gas Station"),
        ("NETFLIX.COM", "Netflix", "Subscriptions", "Streaming"),
        ("AUTOMATIC PAYMENT - THANK YOU", "Card Payment", "Transfers", "Credit Card Payment"),
    ],
)
def test_known_merchants(description, merchant, category, subcategory):
    result = classify(description, RULES)
    assert (result.merchant, result.category, result.subcategory) == (merchant, category, subcategory)
    assert result.source == "rule"


def test_uber_eats_is_food_but_uber_trip_is_transport():
    assert classify("UBER *EATS HELP.UBER.COM CA", RULES).category == "Restaurants/Food"
    assert classify("UBER *TRIP HELP.UBER.COM CA", RULES).category == "Transportation"


def test_walmart_plus_membership_is_not_groceries():
    assert classify("Walmart+ Member 10/26 555-010-0000 ZZ", RULES).subcategory == "Memberships"
    assert classify("Walmart100000000000001 555-010-0000 ZZ", RULES).merchant == "Walmart"
    assert classify("WAL-MART #1111", RULES).merchant == "Walmart"


def test_matching_ignores_upper_and_lower_case():
    assert classify("panda express", RULES).merchant == "Panda Express"


def test_specific_restaurant_wins_over_delivery_app():
    # McDonald's ordered through DoorDash -> show the restaurant
    assert classify("DOORDASH*MCDONALDS", RULES).merchant == "McDonald's"
    # Plain DoorDash order -> Food Delivery
    assert classify("DOORDASH*DASHPASS", RULES).subcategory == "Food Delivery"


def test_keyword_inside_another_word_does_not_match():
    # "SHELL" is inside "SEASHELL" but this is not a gas station
    assert classify("SEASHELL GIFT SHOP", RULES).category == UNCATEGORIZED


def test_unknown_merchant_is_uncategorized():
    result = classify("SUSHI DEMO HOUSE", RULES)
    assert result.category == UNCATEGORIZED
    assert result.subcategory == UNCATEGORIZED
    assert result.merchant == "SUSHI DEMO HOUSE"
    assert result.source == "none"


def test_every_rule_uses_a_real_category():
    # load_rules() already checks this; this test makes it explicit
    for rule in RULES:
        assert rule.subcategory in CATEGORIES[rule.category]


def test_rule_with_bad_category_is_rejected(tmp_path):
    bad = tmp_path / "rules.json"
    bad.write_text(json.dumps([
        {"keywords": ["X"], "merchant": "X", "category": "Restaurants/Food", "subcategory": "Made Up"}
    ]))
    with pytest.raises(ValueError):
        load_rules(bad)


def test_purchases_and_payments_columns_are_recognised():
    csv_text = (
        "Date,Description,Purchases,Payments\n"
        "11/01/2026,PANDA EXPRESS #1822,12.50,\n"
        "11/05/2026,PAYMENT THANK YOU,,300.00\n"
    )
    t = parse_csv_text(csv_text)
    assert t[0].amount == 12.50
    assert t[1].amount == -300.00
