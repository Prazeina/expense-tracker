"""Month comparison controls, summary cards and tables."""
import pandas as pd
import streamlit as st

from app import comparison as calc

COLORS = ("#0D9488", "#6366F1")


def controls(months, selected, latest):
    state = st.session_state
    target = max(selected) if selected else months[0]
    base = min(selected) if len(selected) > 1 else next((m for m in months if m < target), None)
    if base is None:
        base, target = target, months[-2]
    a, b, mode = st.columns([1, 1, 1.4])
    for key, initial in (("compare_first", base), ("compare_second", target)):
        if state.get(key) not in months:
            state[key] = initial
    first = a.selectbox("From", months, format_func=calc.month_name, key="compare_first")
    second = b.selectbox("To", months, format_func=calc.month_name, key="compare_second")
    matching = mode.segmented_control("Compare", ["Full month", "Same period"], default="Same period",
                                      key="compare_mode", width="stretch") != "Full month"
    if first == second:
        st.info("Choose two different months to compare.")
        return None
    periods = calc.windows(first, second)
    if matching:
        limit = min(w.end for w in periods)
        default = min(limit, latest.day) if latest.strftime("%Y-%m") in (first, second) else limit
        if "compare_through" not in state or state.get("compare_pair") != (first, second, limit):
            state.compare_pair = (first, second, limit)
            state.compare_through = default
        day = st.slider("Compare from day 1 through day", 1, limit, key="compare_through")
        periods = calc.windows(first, second, day)
    st.caption("  ·  ".join(f"{w.name}  (days 1–{w.end})" for w in periods))
    return periods


def change_label(previous, value, money):
    change = round(value - previous, 2)
    if change == 0:
        return "No change"
    direction = "more" if change > 0 else "less"
    pct = calc.percentage(previous, value)
    suffix = "" if pct == "—" else f" ({pct.lstrip('+-')})"
    return f"{money(abs(change))} {direction}{suffix}"


def comparison_table(changes, periods, open_transactions, money, *, incoming=False):
    first, second = periods
    widths = [1.4, 1.6, 1.6, 1.6]
    headers = ["Source" if incoming else "Category", first.name, second.name, "Change"]
    for col, label in zip(st.columns(widths), headers):
        col.markdown(f"**{label}**")
    peak = changes[["before", "after"]].max().max()
    prefix = "received" if incoming else "compare"
    metric = "Money in" if incoming else "Purchases"
    for i, (name, row) in enumerate(changes.iterrows()):
        label, a, b, difference = st.columns(widths, vertical_alignment="center")
        label.write(name)
        filters = (None, name) if incoming else (name, None)
        for col, period, amount, color in zip((a, b), periods, (row.before, row.after), COLORS):
            with col.container(gap=None):
                st.button(money(amount), key=f"{prefix}_{period.month}_{i}", type="tertiary",
                          on_click=open_transactions, args=(metric, period.month, *filters),
                          help=f"Show {name} transactions for {period.name}")
                # Both months use the same scale. Only numeric widths and fixed colors enter HTML.
                width = 100 * amount / peak if peak else 0
                st.html(f'<div style="height:6px;border-radius:4px;background:#8080801c">'
                        f'<div style="height:100%;width:{width:.3f}%;border-radius:4px;background:{color}"></div></div>')
        text = change_label(row.before, row.after, money)
        if row.change and not incoming:
            color = "red" if row.change > 0 else "green"
            text = f":{color}[{text}]"
        difference.button(text, key=f"{prefix}_change_{i}", type="tertiary",
                          on_click=open_transactions, args=(metric, None, *filters),
                          help=f"Show {name} transactions in both months")


def render(periods, available, view, card, open_transactions, money):
    if not periods:
        return
    first, second = periods
    for period in periods:
        if not period.mask(available).any():
            st.info(f"No matching records for {period.name} through day {period.end}. "
                    "Check your filters, cutoff or statements.")
            return
    start, end = available.date.min(), available.date.max()
    if any(pd.Timestamp(w.month + "-01") < start or
           pd.Timestamp(w.month + f"-{w.end:02d}") > end for w in periods):
        st.warning(f"Your filtered history runs from {start:%b %d, %Y} to {end:%b %d, %Y}. "
                   "One or both periods may be incomplete. Totals use imported transactions only.")
    before, after = [view.loc[w.mask(view)] for w in periods]
    old, new = calc.summary(before), calc.summary(after)
    st.markdown(f"#### {second.name} compared with {first.name}")
    for column, (metric, value) in zip(st.columns(len(new)), new.items()):
        previous = old[metric]
        diff = round(value - previous, 2)
        delta = change_label(previous, value, money)
        favorable = diff < 0 if metric == "Spent" else diff > 0
        color = "off" if diff == 0 else "normal" if favorable else "inverse"
        card(column, metric, value, period=second.month, delta=delta, color=color)
        column.button(f"{first.name} · {money(previous)}", key=f"base_{metric}", type="tertiary",
                      on_click=open_transactions, args=(metric, first.month))

    st.markdown("#### Purchases by category", help="Before refunds, sorted by largest change.")
    purchases = calc.category_changes(before, after)
    if purchases.empty:
        st.info("No purchases for these filters.")
    else:
        comparison_table(purchases, periods, open_transactions, money)

    st.markdown("#### Money received", help="Checking deposits by source. Card credits reduce spending.")
    received = calc.receipt_changes(before, after)
    if received.empty:
        st.info("No checking deposits for these filters.")
    else:
        comparison_table(received, periods, open_transactions, money, incoming=True)

    credits = [-calc.card_credits(rows).amount.sum() for rows in (before, after)]
    if any(credits):
        label, a, b, change = st.columns([1.4, 1.6, 1.6, 1.6], vertical_alignment="center")
        label.write("Card refunds & credits")
        for col, w, value in zip((a, b), periods, credits):
            col.button(f"{w.name} · {money(value or 0)}", type="tertiary", key=f"credits_{w.month}",
                       on_click=open_transactions, args=("Card credits", w.month))
        change.button(change_label(*credits, money), key="credits_change", type="tertiary",
                      on_click=open_transactions, args=("Card credits",))
