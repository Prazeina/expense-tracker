"""Run chat steps on synthetic entries only."""
from decimal import Decimal

import pandas as pd
import pytest

from app import expense_tools as tools
from app.expense_tools import Clarify, Data, QuestionError, make_step

PRIVATE = "private sample description"


def history():
    rows = pd.DataFrame([
        ("2026-11-30", "Me", "Market", "Groceries", "Supermarket", 55),
        ("2026-12-01", "Me", "Market", "Groceries", "Supermarket", 40),
        ("2026-12-02", "Me", "Market", "Groceries", "Supermarket", -5),
        ("2026-12-20", "Partner", "Cafe", "Restaurants/Food", "Coffee & Cafes", 10),
        ("2026-12-21", "Me", "Wise", "Transfers", "Transfer", 150),
        ("2026-12-22", "Me", "Robinhood", "Investments", "Brokerage", 250),
        ("2026-12-23", "Me", "Employer", "Income", "Salary", -900),
    ], columns=["date", "person", "merchant", "category", "subcategory", "amount"])
    rows["date"] = pd.to_datetime(rows["date"])
    rows["description"] = PRIVATE
    rows.loc[rows.merchant == "Employer", "description"] = "PAYROLL deposit"
    rows["id"] = range(1, len(rows) + 1)
    rows["source"] = "rule"
    rows["account_type"] = "checking"
    return rows


def data(current=None, **kwargs):
    rows = history()
    return Data(rows if current is None else current, rows, rows, ("Me", "Partner", "Joint"), **kwargs)


def run(**step):
    return tools.execute(make_step(**step), data())


@pytest.mark.parametrize("step, expected", [
    (dict(), "You spent $100.00 over the selected dates."),
    (dict(period="2026-12", category="Groceries"), "You spent $35.00 on groceries in December 2026."),
    (dict(person="Partner"), "Your partner spent $10.00"),
    (dict(metric="income"), "generated $900.00 in income"),
    (dict(metric="transfer"), "sent $150.00 in money transfers"),
    (dict(exclude_merchants=["Cafe"]), "spent $90.00 over the selected dates, excluding Cafe"),
    (dict(exclude_categories=["Groceries"]), "spent $10.00"),
    (dict(start="2026-12-01", end="2026-12-20"), "spent $45.00 from Dec 01, 2026 to Dec 20, 2026"),
    (dict(category="Transfers"), "spent $150.00"),
    (dict(tool="top_category"), "spent the most on Groceries ($90.00)"),
    (dict(tool="top_merchant", period="2026-12"), "spent the most at Market ($35.00)"),
    (dict(tool="transactions"), "4 matching transactions over the selected dates, $100.00 net"),
    (dict(tool="transactions", minimum=20), "2 matching transactions"),
    (dict(tool="largest", limit=1), "Your largest payment over the selected dates, totaling $55.00"),
    (dict(tool="refunds"), "Refunds totaled $5.00"),
    (dict(tool="count", merchant="Market"), "2 purchases at Market over the selected dates, totaling $95.00"),
    (dict(tool="categories"), "$100.00 spending across 2 categories"),
    (dict(tool="merchants", limit=1), "across 2 merchants over the selected dates. Showing 1."),
    (dict(tool="people"), "across 2 people"),
    (dict(tool="months"), "across 2 months"),
    (dict(tool="monthly_average"), "$50.00 spending per month across 2 months"),
    (dict(tool="recurring"), "1 merchants appear in two or more months"),
    (dict(tool="cash_flow"), "Money in was $905.00, including $900.00 in generated income"),
    (dict(tool="income_share", category="Groceries"), "$90.00 on groceries was 10.0% of $900.00 income generated"),
    (dict(tool="spending_share", category="Groceries"), "was 90.0% of $100.00 spending"),
    (dict(tool="savings_ideas", rate=50), "Spending 50% less on these would have freed up $5.00"),
])
def test_tools(step, expected):
    before = history()
    answer = run(**step)
    assert expected in answer.text
    assert PRIVATE not in answer.text and PRIVATE not in str(answer.facts)
    assert answer.step["tool"] == step.get("tool", "total")
    assert history().equals(before)


def test_breakdowns_have_tables_and_charts():
    answer = run(tool="categories")
    assert answer.chart == "bar"
    assert answer.table.to_dict("list") == {"Category": ["Groceries", "Restaurants/Food"], "Amount": [90.0, 10.0]}
    assert run(tool="months").chart == "columns"
    assert list(run(tool="transactions").table.columns) == ["Date", "Merchant", "Category", "Amount"]


def test_compare_shows_change_and_biggest_movers():
    answer = run(tool="compare", period="2026-12", compare_period="2026-11")
    assert answer.text == ("You spent $45.00 in December 2026, compared with $55.00 in November 2026. "
                           "That’s $10.00 less (18.2% lower).")
    assert answer.table.to_dict("list") == {
        "Category": ["Groceries", "Restaurants/Food"], "December 2026": [35.0, 10.0],
        "November 2026": [55.0, 0.0], "Change": [-20.0, 10.0]}
    assert answer.winner == "Groceries" and answer.chart == "change"
    assert answer.facts["percent change"] == "18.2% lower"


def test_compare_uses_selected_month_and_asks_for_the_other_period():
    rows = history()
    answer = tools.execute(make_step(tool="compare", compare_period="2026-11"),
                           Data(rows, rows, rows, ("Me",), "2026-12"))
    assert "$45.00 in December 2026" in answer.text
    with pytest.raises(Clarify) as ask:
        run(tool="compare", period="2026-12")
    labels = [label for label, _ in ask.value.options]
    assert labels == ["Compare with November 2026", "Compare with December 2025"]
    assert "$10.00 less" in tools.execute(ask.value.options[0][1], data()).text
    with pytest.raises(QuestionError, match="same period"):
        run(tool="compare", period="2026-12", compare_period="2026-12")


def test_custom_household_names():
    rows = history()
    rows.loc[3, "person"] = "Aarav"
    answer = tools.execute(make_step(person="Aarav"), Data(rows, rows, rows, ("Me", "Aarav")))
    assert answer.text.startswith("Aarav spent $10.00")
    with pytest.raises(QuestionError, match="Import settings"):
        tools.resolve([make_step(person="Priya")], Data(rows, rows, rows, ("Me", "Aarav")))


def test_empty_selection_explains_itself():
    with pytest.raises(QuestionError, match="couldn’t find matching transactions in October 2026"):
        run(period="2026-10")


def test_merchant_names_resolve_locally_or_ask():
    rows = history()
    rows.loc[0, "merchant"], rows.loc[1, "merchant"] = "Uber Eats", "Uber Trip"
    rows.loc[3, "merchant"] = "Starbucks"
    d = Data(rows, rows, rows, ("Me",))
    assert tools.resolve([make_step(merchant="starbucks")], d)[0]["merchant"] == "Starbucks"
    assert tools.resolve([make_step(merchant="starb")], d)[0]["merchant"] == "Starbucks"
    with pytest.raises(Clarify) as ask:
        tools.resolve([make_step(), make_step(merchant="uber")], d)
    assert ask.value.index == 1
    assert [label for label, _ in ask.value.options] == ["Uber Eats", "Uber Trip"]
    with pytest.raises(Clarify) as typo:
        tools.resolve([make_step(merchant="Starbuks")], d)
    assert [label for label, _ in typo.value.options] == ["Starbucks"]
    with pytest.raises(QuestionError, match="couldn’t find a merchant"):
        tools.resolve([make_step(merchant="Nowhere")], d)
    assert tools.resolve([make_step(exclude_merchants=["starbucks"])], d)[0]["exclude_merchants"] == ["Starbucks"]


def test_suggestions_run_without_the_model():
    d = data()
    answer = run(tool="top_category", period="2026-12")
    options = tools.suggestions(answer.step, answer, d)
    assert [label for label, _ in options] == [
        "Top merchants in Groceries", "Show Groceries transactions", "Compare with November 2026"]
    assert "$35.00" in tools.execute(options[1][1], d).text
    total = run(period="2026-12")
    labels = [label for label, _ in tools.suggestions(total.step, total, d)]
    assert labels == ["Break down by category", "Compare with November 2026", "Show the transactions"]
    compared = tools.execute(dict(tools.suggestions(total.step, total, d))["Compare with November 2026"], d)
    assert "$10.00 less" in compared.text


def test_dashboard_filters():
    step = make_step(period="2026-12", person="Partner", merchant="Cafe", category="Restaurants/Food",
                     exclude_merchants=["Wise"])
    assert tools.dashboard_filters(step) == dict(
        period="2026-12", dates=None, people=["Partner"], exclude_categories=[],
        exclude_merchants=["Wise"], search="Cafe", categories=["Restaurants/Food"])
    assert tools.dashboard_filters(make_step(start="2026-12-01"))["dates"] == ("2026-12-01", "")


def test_recategorize_builds_a_proposal_and_asks_for_missing_parts():
    answer = run(tool="recategorize", merchant="Cafe", category="Restaurants/Food", subcategory="Japanese",
                 new_merchant="Demo Ramen")
    assert answer.proposal == dict(ids=[4], old="Cafe", merchant="Demo Ramen", category="Restaurants/Food",
                                   subcategory="Japanese", remember=True, keywords=["PRIVATE SAMPLE DESCRIPTION"])
    assert "Nothing changes until you confirm" in answer.text
    with pytest.raises(Clarify) as ask:
        run(tool="recategorize", merchant="Cafe", category="Restaurants/Food")
    assert ("Japanese", ) == tuple(l for l, _ in ask.value.options if l == "Japanese")
    single = run(tool="recategorize", merchant="Cafe", category="Gas")
    assert single.proposal["subcategory"] == "Gas Station"


def test_quick_steps():
    assert tools.quick_steps("Top category?")[0]["tool"] == "top_category"
    assert tools.quick_steps("How much did I spend in March?") is None


def test_money_is_exact():
    rows = history()
    rows["amount"] = [0.1, 0.2, 0, 0, 0, 0, 0]
    answer = tools.execute(make_step(), Data(rows, rows, rows))
    assert answer.facts["total"] == "$0.30"
    assert tools.amounts(rows, make_step()).sum() == Decimal("0.30")


def test_supporting_rows_match_the_calculation():
    def totals(answer):
        return [rows.Amount.sum() for _, rows in answer.sources]

    largest = run(tool="largest", limit=1)
    assert totals(largest) == [55]
    assert largest.facts["total"] == "$55.00" and largest.facts["transactions"] == 1
    refund = run(tool="refunds")
    assert totals(refund) == [5] and refund.facts["total"] == "$5.00"
    assert totals(run(tool="top_category")) == [90]
    assert totals(run(tool="count")) == [105]
    assert totals(run(tool="compare", period="2026-12", compare_period="2026-11")) == [45, 55]
    assert totals(run(tool="cash_flow")) == [905, 100]
    assert totals(run(tool="income_share", category="Groceries")) == [90, 900]
    assert totals(run(tool="savings_ideas")) == [10]
    assert totals(run(tool="recurring")) == [95]
    assert totals(run(tool="transactions", limit=1)) == [100]
    assert totals(run(tool="monthly_average")) == [100]


def test_support_is_a_snapshot_and_not_in_model_facts():
    d = data()
    d.current["uid"] = ["private-id-" + str(i) for i in range(len(d.current))]
    answer = tools.execute(make_step(period="2026-12", person="Me"), d)
    d.history.loc[:, "merchant"] = "Changed"
    rows = answer.sources[0][1]
    assert rows.Merchant.tolist() == ["Market", "Market"]
    assert "private-id" not in str(answer.facts) and PRIVATE not in str(answer.facts)
    assert rows.index.name == "uid"


def test_comparison_does_not_treat_missing_period_as_zero():
    with pytest.raises(QuestionError, match="statement coverage"):
        run(tool="compare", period="2027-01", compare_period="2026-12")


def test_earnings_and_money_in_are_distinct_in_chat():
    rows = history()
    rows.loc[rows.merchant == "Wise", ["category", "subcategory", "amount"]] = [
        "Income", "Zelle & Transfers In", -150]
    d = Data(rows, rows)
    incoming = tools.execute(tools.quick_steps("Money in")[0], d)
    earnings = tools.execute(tools.quick_steps("Income generated")[0], d)
    assert incoming.facts["total"] == "$1,055.00"
    assert earnings.facts["total"] == "$900.00"
    assert tools.execute(make_step(tool="cash_flow"), d).facts["left over"] == "$950.00"
    assert tools.execute(make_step(tool="income_share", category="Groceries"), d).facts["share"] == "10.0%"


def test_deposits_follow_direction_and_account_not_labels():
    rows = history()
    rows.loc[rows.merchant == "Wise", "amount"] = -150
    rows.loc[rows.merchant == "Robinhood", ["account_type", "amount", "category"]] = [
        "credit_card", -250, "Transfers"]
    d = Data(rows, rows)
    # Checking deposits comprise a $900 salary, a $150 transfer and a $5 refund.
    received = tools.execute(make_step(metric="money_in"), d)
    assert received.facts["total"] == "$1,055.00"
    assert received.sources[0][1].Amount.tolist() == [900, 150, 5]
    flow = tools.execute(make_step(tool="cash_flow"), d)
    assert flow.facts["income generated"] == "$900.00"
    assert flow.facts["spending"] == "$100.00"
    assert flow.facts["left over"] == "$950.00"
    # A card refund still reduces net spending, but does not hit checking.
    rows.loc[rows.amount == -5, "account_type"] = "credit_card"
    flow = tools.execute(make_step(tool="cash_flow"), d)
    assert flow.facts["money in"] == "$1,050.00"
    assert flow.facts["left over"] == "$950.00"
    rows.loc[rows.merchant == "Employer", "amount"] = 900
    assert tools.execute(make_step(metric="money_in"), d).facts["total"] == "$150.00"


def test_income_generated_uses_only_checking_deposits_with_payroll_in_description():
    rows = history()
    rows.loc[rows.merchant == "Employer", "description"] = "Direct deposit"
    rows.loc[rows.merchant == "Wise", ["amount", "description"]] = [-150, "Acme pAyRoLl 123"]
    rows.loc[rows.merchant == "Cafe", "description"] = "PAYROLL debit"
    rows.loc[rows.amount == -5, ["account_type", "description"]] = ["credit_card", "Payroll credit"]
    d = Data(rows, rows)
    assert tools.execute(make_step(metric="income"), d).facts["total"] == "$150.00"
    assert tools.execute(make_step(metric="money_in"), d).facts["total"] == "$1,050.00"
    assert tools.execute(make_step(tool="cash_flow"), d).facts["income generated"] == "$150.00"
