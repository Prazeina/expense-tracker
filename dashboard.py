"""Expense Tracker dashboard.

Run:  .venv/bin/streamlit run dashboard.py
Local statement imports with optional local Ollama categorization.
"""

import io
import os
import tempfile
from html import escape
from pathlib import Path

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

import subprocess
import sys

from app import ask_ai, comparison, db, llm, settings, lock, pdf_layouts
from app import discover, pdf_parser
from app.parser import StatementError
from app.compare_ui import controls as comparison_controls, render as render_comparison
from app.cashflow import credited_against_spending, deposits, earnings_mask
from app.categories import CATEGORIES, NON_SPENDING, UNCATEGORIZED, is_manual_choice
from app.classifier import (
    PERSONAL_RULES_FILE,
    RULES_FILE,
    add_personal_rule,
    load_all_rules,
    read_rules_file,
    suggest_keyword,
    write_rules_file,
)
from app.importer import (
    sha256_of, IMAGE_TYPES, KIND_LABELS, backfill_balances, folder_status, import_found, inspect, month_for, move_to_trash,
    apply_category_overrides, reclassify, scan_folder,
)

ROOT = Path(__file__).parent

ALL_CATEGORIES = list(CATEGORIES) + [UNCATEGORIZED]
ALL_SUBCATEGORIES = sorted({s for subs in CATEGORIES.values() for s in subs}) + [UNCATEGORIZED]
SOURCE_LABELS = {"rule": "📘 rule", "manual": "✍️ you", "ollama": "🤖 ollama", "none": "❓ unknown"}

PALETTE = ["#6366F1", "#10B981", "#F59E0B", "#EF4444", "#06B6D4", "#8B5CF6",
           "#EC4899", "#84CC16", "#F97316", "#14B8A6", "#A855F7", "#64748B"]
COLORS = {c: PALETTE[i % len(PALETTE)] for i, c in enumerate(CATEGORIES)}
COLORS[UNCATEGORIZED] = "#9CA3AF"

st.set_page_config(page_title="Expense Tracker", page_icon="💳", layout="wide")
st.markdown(
    """<style>
    [data-testid="stMetric"] {border: 1px solid rgba(128,128,128,.25); border-radius: 12px; padding: 14px 18px;}
    [data-testid="stMetricValue"] {font-size: 1.7rem;}
    [class*="st-key-metric_card_"] {position: relative; gap: 0;}
    [class*="st-key-metric_card_"] [class*="st-key-open_"] {
        position: absolute; inset: 0; height: 100%; width: 100%; z-index: 1;
    }
    [class*="st-key-metric_card_"] [class*="st-key-open_"] [data-testid="stButton"] {height: 100%;}
    [class*="st-key-metric_card_"] [class*="st-key-open_"] button {
        position: absolute; inset: 0; width: 100%; height: 100%; border-radius: 12px;
        background: transparent; border: 1px solid transparent;
    }
    [class*="st-key-metric_card_"] [class*="st-key-open_"] button p {position: absolute; clip-path: inset(50%);}
    [class*="st-key-metric_card_"] [class*="st-key-open_"] button::after {
        content: "→"; position: absolute; top: .65rem; right: 1rem; color: #6366F1;
    }
    [class*="st-key-metric_card_"] [class*="st-key-open_"] button:is(:hover, :focus-visible) {
        border-color: #6366F1; background: rgba(99,102,241,.06);
    }
    .block-container {padding-top: 2rem;}
    [data-testid="stSidebarUserContent"] {padding-top: 1rem;}
    [data-testid="stSidebar"] [data-testid="stDivider"] hr {margin: 0.35rem 0;}
    </style>""",
    unsafe_allow_html=True,
)

os.umask(0o077)
if os.environ.get("EXPENSE_DEMO") == "1":
    st.info("Demo · Synthetic transactions only. Changes disappear when you stop the demo. Do not upload personal files.")

conn = lock.unlock()
st.session_state.setdefault("sheet_version", 0)
st.session_state.setdefault("rules_version", 0)
st.session_state.setdefault("upload_version", 0)


def flash(message: str, kind: str = "success") -> None:
    """Show a message after the next rerun."""
    st.session_state["flash"] = (kind, message)


def money(x: float) -> str:
    return f"-${-x:,.2f}" if x < 0 else f"${x:,.2f}"


def clear_exclusions():
    st.session_state.excluded_categories = []
    st.session_state.excluded_merchants = []


def exclusion_picker(spending, column, label, key):
    totals = spending.groupby(column)["amount"].sum().sort_values(ascending=False)
    # Keep selections visible and removable even when switching to another month.
    choices = list(totals.index)
    choices.extend(name for name in st.session_state.get(key, []) if name not in totals)
    return st.multiselect(
        label, choices, key=key, placeholder="None excluded",
        format_func=lambda name: f"{name} · {money(totals.get(name, 0))}",
    )


# Sharp charts: the camera button saves PNGs at 3x resolution.
CHART_CONFIG = {
    "displaylogo": False,
    "toImageButtonOptions": {"format": "png", "scale": 3, "filename": "expense_chart"},
}


def drilldown_chart(tree: pd.DataFrame) -> go.Figure:
    """Ring chart showing ONE level at a time.

    Start: categories around a "Total" centre. Click a category -> its
    subcategories; click a subcategory -> its merchants; click the centre
    to go back up.
    """
    ids, labels, parents, values, colors = ["all"], ["Total"], [""], [tree["amount"].sum()], ["rgba(0,0,0,0)"]
    for cat, g in tree.groupby("category"):
        ids.append(cat); labels.append(cat); parents.append("all")
        values.append(g["amount"].sum()); colors.append(COLORS[cat])
        subs = g.groupby("subcategory")["amount"].sum().sort_values(ascending=False)
        for i, sub in enumerate(subs.index):
            sub_id = f"{cat}/{sub}"
            sub_color = shade(COLORS[cat], i, len(subs))
            ids.append(sub_id); labels.append(sub); parents.append(cat)
            values.append(subs[sub]); colors.append(sub_color)
            merchants = g[g["subcategory"] == sub].sort_values("amount", ascending=False)
            for j, (_, m) in enumerate(merchants.iterrows()):
                ids.append(f"{sub_id}/{m['merchant']}"); labels.append(m["merchant"]); parents.append(sub_id)
                values.append(m["amount"]); colors.append(shade(COLORS[cat], j, len(merchants)))

    fig = go.Figure(go.Sunburst(
        ids=ids, labels=labels, parents=parents, values=values,
        branchvalues="total",
        maxdepth=2,  # centre + one ring
        marker=dict(colors=colors, line=dict(color="white", width=2)),
        texttemplate="<b>%{label}</b><br>$%{value:,.0f}",
        hovertemplate="<b>%{label}</b><br>$%{value:,.2f} · %{percentParent:.0%} of %{parent}<extra></extra>",
        insidetextorientation="horizontal",
        textfont=dict(size=round(14 * scale)),
        sort=True,
    ))
    fig.update_layout(
        margin=dict(t=10, l=10, r=10, b=10), height=480,
        uniformtext=dict(minsize=round(11 * scale), mode="hide"),  # hide labels too small to read (hover still works)
    )
    return fig


def shade(hex_color: str, i: int, n: int) -> str:
    """i-th of n shades: full colour for the biggest slice, lighter for smaller ones."""
    r, g, b = (int(hex_color[k:k + 2], 16) for k in (1, 3, 5))
    mix = 0 if n <= 1 else 0.6 * i / (n - 1)  # 0 = original, 0.6 = 60% towards white
    r, g, b = (round(c + (255 - c) * mix) for c in (r, g, b))
    return f"#{r:02x}{g:02x}{b:02x}"


def to_excel(frame: pd.DataFrame) -> bytes:
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        frame.to_excel(writer, index=False, sheet_name="Breakdown")
        sheet = writer.sheets["Breakdown"]
        for column, width in zip("ABCDEF", [20, 22, 26, 12, 8, 14]):
            sheet.column_dimensions[column].width = width
    return buffer.getvalue()


def ollama_progress(status):
    def report(i, total, description):
        status.update(label=f"🤖 Asking Ollama {i}/{total}: {description[:40]}")
    return report


# ---------------------------------------------------------------- sidebar
cfg = settings.load()
statements_dir = Path(cfg["statements_dir"])
statements_dir.mkdir(parents=True, exist_ok=True)


def run_import(files, people_for, use_llm):
    messages = []
    with st.status("Importing…", expanded=True) as status:
        for f in files:
            try:
                r = import_found(conn, f, people_for[f.sha256], use_llm=use_llm,
                                 progress=ollama_progress(status))
                messages.append(
                    f"✅ **{r.month} · {r.person} · {KIND_LABELS[r.kind]}** ({r.name}): {r.added} added"
                    + (f", {r.restored} manual edits restored" if r.restored else "")
                    + (f", {r.skipped} duplicates skipped" if r.skipped else "")
                    + (f", {r.by_ollama} new merchants from Ollama" if r.by_ollama else "")
                    + (f", ⚠️ {r.uncategorized} in Miscellaneous" if r.uncategorized else "")
                )
            except Exception as e:
                messages.append(f"❌ **{f.path.name}**: {e}")
    st.session_state.pop("pending", None)
    st.session_state.sheet_version += 1
    flash("  \n".join(messages))
    st.rerun()


ollama_ok = llm.is_available()
use_llm = ollama_ok and st.session_state.get("import_ollama", False)

with st.sidebar:
    st.subheader("Expense Tracker")
    if st.button("Import new files", icon=":material/folder_open:", type="primary",
                 width="stretch", help="Scan your statements folder for new PDFs and CSVs."):
        found = scan_folder(conn, statements_dir)
        errors = [f for f in found if f.error]
        ready = [f for f in found if not f.error]
        if not found:
            st.toast("No new statements found.", icon=":material/check_circle:")
        for f in errors:
            hint = " Open Statements to review the layout." if f.path.suffix.lower() == ".pdf" else ""
            st.error(f"{f.path.name}: {f.error}{hint}")
        if ready and all(f.person for f in ready):
            run_import(ready, {f.sha256: f.person for f in ready}, use_llm)
        elif ready:
            st.session_state["pending"] = ready  # some accounts are new: ask whose they are

    pending = st.session_state.get("pending")
    if pending:
        st.info("New account(s) found. Whose are they?")
        choices = {}
        for f in pending:
            people = cfg["people"]
            default = people.index(f.person) if f.person in people else 0
            choices[f.sha256] = st.selectbox(
                f"{f.month} · {KIND_LABELS[f.kind]} · {f.path.name}", people, index=default,
                key=f"person_{f.sha256}",
            )
        c1, c2 = st.columns(2)
        if c1.button("Import", type="primary", width="stretch"):
            run_import(pending, choices, use_llm)
        if c2.button("Cancel", width="stretch"):
            st.session_state.pop("pending")
            st.rerun()

    filter_panel = st.container(gap="small")
    display_panel = st.container()


# ---------------------------------------------------------------- text size
TEXT_LABELS = {"normal": "A", "large": "A+", "larger": "A++"}
st.session_state.setdefault("ui_text_size", cfg.get("ui_text_size", "large"))
with display_panel:
    st.divider()
    text_size = st.segmented_control(
        "Text size", list(ask_ai.TEXT_SIZES), key="ui_text_size", format_func=TEXT_LABELS.get,
        width="stretch", help="Makes everything bigger, including charts. Saved for next time.") or "large"
if text_size != cfg.get("ui_text_size", "large"):
    cfg["ui_text_size"] = text_size
    settings.save(cfg)
scale = ask_ai.TEXT_SIZES[text_size]
# Streamlit sizes everything in rem, so the root font size scales the whole page.
st.markdown(f"<style>html:root {{ font-size: {16 * scale:.0f}px; }}</style>", unsafe_allow_html=True)


def import_settings():
    with st.expander("Import settings", icon=":material/tune:"):
        st.toggle("Use Ollama for unknown merchants", key="import_ollama", disabled=not ollama_ok,
                  help="Uses a local model during import. Start Ollama and refresh to enable it.")
        new_dir = st.text_input("Statements folder", str(statements_dir),
                                help="Subfolders are scanned automatically.")
        new_people = st.text_input("People", ", ".join(cfg["people"]))
        amex_savings = st.checkbox("Treat outgoing Amex transfers as savings",
                                   value=cfg.get("amex_transfers_are_savings", False))
        if st.button("Save settings"):
            cfg["amex_transfers_are_savings"] = amex_savings
            cfg["statements_dir"] = new_dir.strip()
            cfg["people"] = [p.strip() for p in new_people.split(",") if p.strip()] or ["Me"]
            settings.save(cfg)
            flash("Settings saved.")
            st.rerun()


def month_label(m: str) -> str:
    if m == "Other":
        return "Not in a month folder"
    return pd.Timestamp(m + "-01").strftime("%B %Y")


STATUS = {
    "imported": ("✅", "Imported"),
    "new": ("🆕", "Not imported yet"),
    "error": ("⚠️", "Can't read this file"),
    "image": ("🖼️", "Screenshot: can't be imported yet"),
    "copy": ("♊", "Copy of a file already imported: ignored"),
    "missing": ("❔", "File is gone from the folder, but its transactions are still in the dashboard"),
}


def save_uploads(uploads, month_choice: str) -> None:
    saved, problems = [], []
    for u in uploads:
        if Path(u.name).name != u.name or u.name in {"", ".", ".."}:
            problems.append("Invalid statement filename")
            continue
        suffix = Path(u.name).suffix.lower()
        if month_choice == "auto":
            if suffix in IMAGE_TYPES:
                problems.append(f"{u.name}: pick a month for screenshots")
                continue
            with tempfile.TemporaryDirectory() as folder:
                tmp = Path(folder) / u.name
                tmp.write_bytes(u.getvalue())
                found = inspect(tmp)
            if found.error and suffix != ".pdf":
                problems.append(f"{u.name}: {found.error}")
                continue
            # Keep unfamiliar PDFs available for review before a month is known.
            month = "" if found.error else month_for(tmp, found.statement)
        else:
            month = month_choice
        target = statements_dir / month / u.name
        n = 1
        while target.exists():
            target = statements_dir / month / f"{Path(u.name).stem} ({n}){suffix}"
            n += 1
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as output:
            output.write(u.getvalue())
        saved.append(str(target.relative_to(statements_dir)))
    message = ""
    if saved:
        message += "Added " + ", ".join(saved) + ". "
    if problems:
        message += "  \n⚠️ " + "  \n⚠️ ".join(problems)
    flash(message, "warning" if problems else "success")
    st.session_state.upload_version += 1
    st.rerun()


def render_statements() -> None:
    """See every statement in the folder, add new ones, import or remove them."""
    entries = folder_status(conn, statements_dir)
    new = [e for e in entries if e.status == "new"]
    people = cfg["people"]

    def chosen_person(e) -> str:
        key = f"person_new_{e.found.sha256}"
        if key in st.session_state:
            return st.session_state[key]
        return e.found.person if e.found.person in people else people[0]

    import_settings()
    top = st.columns([3, 1.4, 1])
    imported_count = sum(e.status == "imported" for e in entries)
    top[0].markdown(f"**{imported_count}** imported · **{len(new)}** waiting to import  \n"
                    f"<small>📁 {escape(str(statements_dir))}</small>", unsafe_allow_html=True)
    if top[1].button(f"📥 Import all new ({len(new)})", type="primary", disabled=not new, width="stretch"):
        run_import([e.found for e in new], {e.found.sha256: chosen_person(e) for e in new}, use_llm)
    if top[2].button("📂 Open folder", width="stretch"):
        try:
            if sys.platform == "win32":
                os.startfile(str(statements_dir.resolve()))
            else:
                opener = "open" if sys.platform == "darwin" else "xdg-open"
                subprocess.run([opener, str(statements_dir.resolve())], check=True)
        except (OSError, subprocess.CalledProcessError):
            st.warning("Open the statements folder manually using the path above.")

    # ---- add
    with st.container(border=True):
        st.markdown("**➕ Add statements** — drag files onto the box; they're saved as soon as you drop them")
        c1, c2 = st.columns([3, 1.3])
        uploads = c1.file_uploader("Statement files", type=["pdf", "csv", "png", "jpg", "jpeg"],
                                   accept_multiple_files=True, label_visibility="collapsed",
                                   key=f"uploads_{st.session_state.upload_version}")
        today = pd.Timestamp.today()
        recent = [(today - pd.DateOffset(months=i)).strftime("%Y-%m") for i in range(12)]
        existing = [e.month for e in entries if e.month != "Other"]
        options = ["auto"] + sorted(set(recent) | set(existing), reverse=True)
        month_choice = c2.selectbox(
            "Month folder", options,
            format_func=lambda m: "Detect from statement" if m == "auto" else month_label(m),
            help="Choose this before dropping files. Screenshots need a month picked here.",
        )
        if uploads:
            # Dropped (or browsed) files go straight into the month folder. save_uploads
            # bumps upload_version, which resets the box, so they aren't saved twice.
            save_uploads(uploads, month_choice)

    if not entries:
        st.info("No statements yet. Add some above, or put them in month folders inside the folder.")
        return

    # ---- list, newest month first
    for month in sorted({e.month for e in entries}, reverse=True):
        rows = [e for e in entries if e.month == month]
        st.markdown(f"##### {month_label(month)}")
        with st.container(border=True):
            for i, e in enumerate(rows):
                if i:
                    st.divider()
                render_entry(e)


def render_entry(e) -> None:
    icon, status_text = STATUS[e.status]
    key = f"{e.status}_{e.path or e.name}_{(e.file or {}).get('id', '')}"
    c_name, c_person, c_act = st.columns([4, 2, 1.6], vertical_alignment="center")

    details = status_text
    if e.status in ("imported", "missing"):
        details = f"{KIND_LABELS[e.file['account_type']]} · {e.file['transactions']} transactions · {status_text}"
    elif e.status == "new":
        st_ = e.found.statement
        details = f"{KIND_LABELS[e.found.kind]} · {len(st_.transactions)} transactions · {status_text}"
    elif e.status == "error":
        details = f"{status_text}: {e.found.error}"
    elif e.status == "copy":
        details = f"{status_text} (same as {e.file['name']})"
    c_name.markdown(f"{icon} **{escape(e.name)}**  \n<small>{escape(details)}</small>", unsafe_allow_html=True)

    people = cfg["people"]
    if e.status == "new":
        default = e.found.person if e.found.person in people else people[0]
        c_person.selectbox("Whose?", people, index=people.index(default),
                           key=f"person_new_{e.found.sha256}", label_visibility="collapsed")
    elif e.status in ("imported", "missing"):
        current = e.file["person"]
        options = people if current in people else people + [current]
        picked = c_person.selectbox("Whose?", options, index=options.index(current),
                                    key=f"person_{key}", label_visibility="collapsed")
        if picked != current:
            db.set_file_person(conn, e.file["id"], picked)
            settings.remember_person(e.file["account_key"], picked)
            flash(f"{e.name} now belongs to {picked}.")
            st.rerun()

    with c_act:
        if e.status == "new":
            a, b = st.columns(2)
            if a.button("📥", key=f"imp_{key}", help="Import this file"):
                run_import([e.found], {e.found.sha256: st.session_state[f"person_new_{e.found.sha256}"]},
                           use_llm)
            with b.popover("🗑️", help="Remove"):
                trash_button(e, key)
        else:
            if e.status == "error" and e.path.suffix.lower() == ".pdf":
                if st.button("Learn layout", key=f"learn_{key}", width="stretch"):
                    st.session_state.layout_review = key
            with st.popover("🗑️ Remove", width="stretch"):
                if e.status in ("imported", "missing"):
                    st.markdown(f"**{e.file['transactions']} transactions** from {e.name}")
                    st.caption("Manual edits stay in this ledger and return when you reimport matching transactions.")
                    if st.button("Remove from dashboard", key=f"forget_{key}", width="stretch",
                                 help="Keeps the file. It shows up as 'Not imported yet'."):
                        n = db.delete_file(conn, e.file["id"])
                        st.session_state.sheet_version += 1
                        flash(f"Removed {n} transactions from {e.name}. Manual edits were kept.")
                        st.rerun()
                if e.path:
                    trash_button(e, key)

    if e.status == "error" and st.session_state.get("layout_review") == key:
        review_layout(e)
    elif e.status == "new" and e.found.statement.learned_layout:
        with st.expander("Saved PDF layout · Review transactions"):
            layout_preview(e.found.statement)
            if st.button("Forget this layout", key=f"forget_layout_{key}"):
                try:
                    pdf_layouts.forget(pdf_parser.read_pdf_text(e.path))
                except (OSError, StatementError):
                    st.error("Couldn't remove this saved layout.")
                    return
                st.session_state.pop("pending", None)
                st.rerun()


def layout_preview(statement):
    rows = statement.transactions
    outgoing = sum(max(0, t.amount) for t in rows)
    incoming = sum(max(0, -t.amount) for t in rows)
    st.write(f"{len(rows)} transactions · Out {money(outgoing)} · In / credits {money(incoming)}")
    st.dataframe([{"Date": t.date, "Description": t.description,
                   "Out": max(0, t.amount), "In / credits": max(0, -t.amount)} for t in rows],
                 hide_index=True, width="stretch")


def review_layout(e):
    token = e.found.sha256
    plan_key = "layout_plan_" + token
    if st.button("Cancel review", key="cancel_" + token):
        st.session_state.pop(plan_key, None)
        st.session_state.pop("layout_review", None)
        st.rerun()
    try:
        text = pdf_parser.read_pdf_text(e.path)
        if discover.matches(text):
            st.warning("This Discover statement failed its built-in checks. Try a CSV instead.")
            return
        pdf_layouts.check_supported(text)
        if plan_key not in st.session_state:
            models = llm.local_models()
            if not models:
                st.info("Start Ollama with a downloaded local model and refresh to suggest a layout.")
                return
            default = llm.chat_model(cfg.get("chat_model", ""), models)
            model = st.selectbox("Local model", models, index=models.index(default), key="model_" + token)
            st.caption("Ollama receives column labels and masked row patterns. Review the result before saving.")
            if not st.button("Suggest layout", key="suggest_" + token):
                return
            with st.spinner("Reading table layout…"):
                st.session_state[plan_key] = pdf_layouts.suggest(text, model)
        suggestion = st.session_state[plan_key]
        plan = {}
        labels = ["Account type", "Date order", "Amounts", "Balance"]
        for col, label, (field, options) in zip(st.columns(4), labels, pdf_layouts.OPTIONS.items()):
            plan[field] = col.selectbox(label, list(options), format_func=options.get,
                                        index=list(options).index(suggestion[field]),
                                        key=f"layout_{token}_{field}")
        statement = pdf_layouts.parse(text, plan)
        layout_preview(statement)
        st.caption("Check every row, date and amount against the PDF. This layout will apply to matching statements.")
        if st.button("Confirm and save layout", type="primary", key=f"confirm_{token}_{tuple(plan.values())}"):
            if sha256_of(e.path) != token:
                st.error("The file changed. Reopen the review.")
                return
            pdf_layouts.save(text, plan)
            st.session_state.pop(plan_key, None)
            st.session_state.pop("layout_review", None)
            flash("Layout saved. Choose the account owner and import the statement.")
            st.rerun()
    except StatementError as exc:
        st.warning(str(exc))
    except OSError:
        st.error("Could not read the file or save the layout. Check folder permissions.")


def trash_button(e, key: str) -> None:
    label = "Remove from dashboard and move file to Trash" if e.status == "imported" else "Move file to Trash"
    if st.button(label, key=f"trash_{key}", type="primary", width="stretch",
                 help="You can put it back from the Trash."):
        try:
            move_to_trash(e.path)
        except (OSError, ImportError):
            st.error("Could not move the file to Trash. The ledger was left unchanged.")
            return
        n = db.delete_file(conn, e.file["id"]) if e.status == "imported" else 0
        st.session_state.sheet_version += 1
        flash(f"Moved {e.name} to the Trash" + (f" and removed {n} transactions." if n else "."))
        st.rerun()


rows = apply_category_overrides(conn, db.all_rows(conn), load_all_rules(PERSONAL_RULES_FILE))
if not rows:
    ask_ai.render(people=cfg["people"])
    st.title("Welcome 👋")
    st.info(
        f"1. Make a folder for the month inside **{statements_dir}**, e.g. `2026-10/`\n"
        "2. Put that month's statements in it: credit cards or checking\n"
        "3. Click **Import new files** in the sidebar"
    )
    if "flash" in st.session_state:
        kind, message = st.session_state.pop("flash")
        getattr(st, kind)(message)
    render_statements()
    st.stop()

df = pd.DataFrame(rows)
df["date"] = pd.to_datetime(df["date"])
# Billing cycles can straddle months. All reporting uses the transaction date.
df["month"] = df["date"].dt.strftime("%Y-%m")
df["account"] = df["account_type"].map(KIND_LABELS)
data_start, data_end = df["date"].min(), df["date"].max()


def period_label(m: str, short: bool = False) -> str:
    """Flag calendar months at the edges of the imported history."""
    first = pd.Timestamp(m + "-01")
    name = first.strftime("%b %Y" if short else "%B %Y")
    last = first + pd.offsets.MonthEnd(0)
    if last > data_end:
        return f"{name} (so far, to {data_end:%b %d})"
    if first < data_start:
        return f"{name} (from {data_start:%b %d})"
    return name


months = sorted(df["month"].unique(), reverse=True)
people_in_data = sorted(df["person"].unique())


def apply_chat_filters(wanted: dict) -> None:
    """Show the rows an Ask AI answer used. Filters the answer didn't set stay as they are:
    its "everyone" or "selected dates" already meant the dashboard's current choice."""
    state = st.session_state
    period, dates = wanted["period"], wanted["dates"]
    if dates:
        low = max(pd.Timestamp(dates[0] or data_start).date(), data_start.date())
        high = min(pd.Timestamp(dates[1] or data_end).date(), data_end.date())
        state.filter_pick, state.filter_dates = "dates", (min(low, high), high)
    elif period == "all":
        state.filter_pick, state.filter_months = "months", []  # no month picked = every month
    elif period:
        state.filter_pick = "months"
        state.filter_months = [m for m in months if m.startswith(period)]
        if not state.filter_months:
            flash(f"No transactions in {period} yet. Showing all months.", "warning")
            return
    if wanted["people"]:
        state.filter_people = [p for p in wanted["people"] if p in people_in_data]
    for key in ("exclude_categories", "exclude_merchants"):
        target = key.replace("exclude_", "excluded_")
        state[target] = list(dict.fromkeys([*state.get(target, []), *wanted[key]]))
    state.compare_months = False
    state.sheet_metric = "All"
    state.sheet_search = wanted["search"]
    state.sheet_cats = list(wanted["categories"])
    state.sheet_review = False
    state.ask_sheet_uids = wanted.get("uids")
    state.pop("ask_sheet_scope", None)
    flash("Filters updated from Ask AI. The Transactions tab is filtered too.", "info")


if "apply_filters" in st.session_state:
    apply_chat_filters(st.session_state.pop("apply_filters"))
if "filter_dates" in st.session_state:
    # A single date means the user is still picking the end of the range.
    chosen_dates = tuple(st.session_state.filter_dates or ())
    if not chosen_dates or not all(data_start.date() <= d <= data_end.date() for d in chosen_dates):
        del st.session_state.filter_dates  # data changed since: fall back to everything
for key, options in (("filter_months", months), ("filter_people", people_in_data)):
    if key in st.session_state:  # drop choices that a removed statement took away
        st.session_state[key] = [v for v in st.session_state[key] if v in options]
st.session_state.setdefault("filter_pick", "months")
st.session_state.setdefault("filter_dates", (data_start.date(), data_end.date()))

can_compare = len(months) >= 2
if not can_compare:
    st.session_state.compare_months = False
comparing = st.session_state.get("compare_months", False)
with filter_panel:
    st.divider()
    st.markdown("**Filters**")
    pick = st.segmented_control("Show", ["months", "dates"], width="stretch", key="filter_pick", disabled=comparing,
                                format_func=lambda p: "Months" if p == "months" else "Date range") or "months"
    if pick == "months":
        chosen_months = st.multiselect(
            "Month", months, placeholder="All months", key="filter_months", disabled=comparing,
            format_func=lambda m: pd.Timestamp(m + "-01").strftime("%b %Y"),
            help="Includes transactions dated in the selected calendar months across all statements.",
        )
        in_range = df["month"].isin(chosen_months or months)
    else:
        picked = st.date_input(
            "From – to", key="filter_dates", disabled=comparing,
            min_value=data_start.date(), max_value=data_end.date(), format="MM/DD/YYYY",
            help=f"Your statements cover {data_start:%b %d, %Y} – {data_end:%b %d, %Y}.",
        )
        if len(picked) < 2:  # still choosing the end date
            picked = (picked[0], picked[0]) if picked else (data_start.date(), data_end.date())
        range_start, range_end = (pd.Timestamp(d) for d in picked)
        in_range = df["date"].between(range_start, range_end)
    chosen_people = st.multiselect("Person", people_in_data, placeholder="Everyone",
                                   key="filter_people") or people_in_data
    accounts = sorted(df["account"].unique())
    chosen_accounts = st.multiselect("Account", accounts, placeholder="All accounts") or accounts


if "flash" in st.session_state:
    kind, message = st.session_state.pop("flash")
    getattr(st, kind)(message)

TRANSACTIONS_TAB = "📝 Transactions"


def open_transactions(metric, period=None, category=None, source=None):
    state = st.session_state
    state.main_tab = TRANSACTIONS_TAB
    state.sheet_metric = metric
    state.sheet_period = period or "Both months"
    state.receipt_source = source or "All sources"
    state.sheet_search = ""
    state.sheet_cats = [category] if category else []
    state.sheet_review = False
    state.pop("ask_sheet_uids", None)
    state.pop("ask_sheet_scope", None)


def transaction_card(column, metric, amount, icon="", *, period=None, delta=None, color="normal"):
    key = metric.lower().replace(" ", "_")
    with column.container(key=f"metric_card_{key}"):
        st.metric(f"{icon} {metric}".strip(), money(amount), delta=delta, delta_color=color, delta_arrow="off")
        st.button(f"View {metric} transactions", key=f"open_{key}", on_click=open_transactions,
                  args=(metric, period), width="stretch", type="tertiary")


tab_dash, tab_sheet, tab_files, tab_rules = st.tabs(
    ["📊 Dashboard", TRANSACTIONS_TAB, "📂 Statements", "⚙️ Rules"],
    key="main_tab", on_change="rerun")

available = df[df["person"].isin(chosen_people) & df["account"].isin(chosen_accounts)]
periods = None
with tab_dash:
    comparing = st.toggle("Compare months", key="compare_months", disabled=not can_compare,
                          help="Compare two calendar months using the same people, accounts and exclusions.")
    if comparing:
        periods = comparison_controls(months, chosen_months if pick == "months" else [], data_end)
        if periods:
            in_range = periods[0].mask(df) | periods[1].mask(df)
    elif not can_compare:
        st.caption("Import transactions from another month to enable comparison.")

view = available.loc[in_range.loc[available.index]]
original_spend = view[~view["category"].isin(NON_SPENDING)]
with filter_panel.expander("Exclude", icon=":material/filter_alt_off:"):
    excluded_categories = exclusion_picker(original_spend, "category", "Categories", "excluded_categories")
    excluded_merchants = exclusion_picker(original_spend, "merchant", "Merchants", "excluded_merchants")
    active_exclusions = bool(excluded_categories or excluded_merchants)
    st.button("Clear exclusions", on_click=clear_exclusions, disabled=not active_exclusions, width="stretch")

# Union of row IDs counts a merchant inside an excluded category only once.
excluded = original_spend["category"].isin(excluded_categories) | original_spend["merchant"].isin(excluded_merchants)
spend = original_spend.loc[~excluded]
if active_exclusions:
    view = view.drop(index=original_spend.index[excluded])
    excluded_total = original_spend.loc[excluded, "amount"].sum()
    summary, reset = st.columns([5, 1], vertical_alignment="center")
    summary.info(f"Original spending **{money(original_spend['amount'].sum())}**  ·  "
                 f"Excluded **{money(excluded_total)}**  ·  Remaining **{money(spend['amount'].sum())}**")
    reset.button("Reset", icon=":material/restart_alt:", on_click=clear_exclusions,
                 help="Clear category and merchant exclusions", width="stretch")

investments = view.loc[view["category"] == "Investments"]
invested = investments["amount"].sum()
receipts = deposits(view).copy()
receipts["received"] = -receipts["amount"]
generated = earnings_mask(receipts)
refunds_in = credited_against_spending(receipts)
money_in = receipts["received"].sum()
earnings = receipts.loc[generated, "received"].sum()

# Dates mentioned in a question can reach outside the displayed month.
# Keep the same person, account and spending exclusions.
history = available
if active_exclusions:
    history = history[history["category"].isin(NON_SPENDING) | ~(
        history["category"].isin(excluded_categories) | history["merchant"].isin(excluded_merchants)
    )]
selected_month = chosen_months[0] if not comparing and pick == "months" and len(chosen_months) == 1 else ""
if not st.session_state.get("balances_backfilled"):
    backfill_balances(conn)  # statements imported before balances were kept
    st.session_state.balances_backfilled = True
ask_ai.render(view, history, ledger=df, conn=conn, people=cfg["people"], selected_month=selected_month,
              balances=[b for b in db.checking_balances(conn) if b["person"] in chosen_people]
              if KIND_LABELS["checking"] in chosen_accounts else [])

with tab_files:
    render_statements()

# ---------------------------------------------------------------- dashboard
def render_dashboard():
    if pick == "dates":
        start, end = range_start, range_end
    elif chosen_months:
        start = pd.Timestamp(min(chosen_months) + "-01")
        end = pd.Timestamp(max(chosen_months) + "-01") + pd.offsets.MonthEnd(0)
    else:
        start, end = data_start, data_end

    if pick == "months" and len(chosen_months) > 1:
        st.caption(" · ".join(month_label(m) for m in sorted(chosen_months)))
    else:
        caption = f"{start:%b %d, %Y} – {end:%b %d, %Y}"
        if end > data_end:
            caption += f" · Latest imported transaction {data_end:%b %d}"
        st.caption(caption)

    net = spend["amount"].sum()
    if not receipts.empty:
        incoming, earned, spent, investment, left_over = st.columns(5)
        transaction_card(incoming, "Money in", money_in, "💰")
        transaction_card(earned, "Income generated", earnings)
        transaction_card(spent, "Spent", net, "💸")
        transaction_card(investment, "Invested", invested)
        overlap = receipts.loc[refunds_in, "received"].sum()
        remaining = money_in - net - overlap
        left_over.metric("After exclusions" if active_exclusions else "🏦 Left over", money(remaining),
                         help="Money in minus spending, counting refunds once. Includes incoming transfers "
                              "and does not subtract savings or investments.",
                         delta=f"{remaining / money_in:.0%} of money in")
    else:
        transaction_card(st, "Invested", invested)
        if not spend.empty or active_exclusions:
            transaction_card(st, "Spent", net, "💸")

    if spend["month"].nunique() > 1 or not receipts.empty:
        st.markdown("#### Month by month")
        monthly = pd.DataFrame({
            "Spent": spend.groupby("month")["amount"].sum(),
            "Money in": receipts.groupby("month")["received"].sum(),
            "Income generated": receipts.loc[generated].groupby("month")["received"].sum(),
        }).fillna(0).reset_index().melt(id_vars="month", var_name="type", value_name="amount")
        monthly["label"] = monthly["month"].map(lambda m: period_label(m, short=True))
        fig = px.bar(monthly, x="label", y="amount", color="type", barmode="group", text="amount",
                     color_discrete_map={"Spent": "#EF4444", "Money in": "#10B981", "Income generated": "#6366F1"})
        fig.update_traces(texttemplate="$%{text:,.0f}", textposition="outside", cliponaxis=False,
                          hovertemplate="%{x}: $%{y:,.2f}<extra></extra>")
        fig.update_layout(height=320, margin=dict(t=20, l=0, r=0, b=0), legend_title=None,
                          xaxis_title=None, yaxis_title=None, yaxis_tickprefix="$",
                          legend=dict(orientation="h", y=1.12))
        st.plotly_chart(ask_ai.scale_fonts(fig, 13), width="stretch", config=CHART_CONFIG)

    if spend.empty:
        st.info("No spending for these filters.")
    else:
        by_cat = spend.groupby("category")["amount"].sum().sort_values(ascending=False)
        review = view["source"].isin(["ollama", "none"]).sum()
        if review:
            st.caption(f"🔎 {review} transactions were guessed by Ollama or are unknown. Check them in **📝 Transactions**.")

        # Net per merchant (refunds subtract); charts can only show positive totals
        tree = (
            spend.groupby(["category", "subcategory", "merchant"], as_index=False)["amount"].sum()
            .query("amount > 0")
        )

        left, right = st.columns([1.15, 1])
        with left:
            st.markdown("#### Where it went")
            st.caption("Click a slice to see what's inside it · click the centre to go back")
            st.plotly_chart(ask_ai.scale_fonts(drilldown_chart(tree), 13), width="stretch", config=CHART_CONFIG)
        with right:
            st.markdown("#### By category")
            cat = by_cat[by_cat > 0].reset_index().sort_values("amount")
            fig = px.bar(cat, x="amount", y="category", orientation="h", color="category",
                         color_discrete_map=COLORS, text="amount")
            fig.update_traces(texttemplate="$%{text:,.0f}", textposition="outside", cliponaxis=False,
                              hovertemplate="%{y}: $%{x:,.2f}<extra></extra>")
            fig.update_layout(showlegend=False, height=480, margin=dict(t=10, l=0, r=20, b=0),
                              xaxis_title=None, yaxis_title=None, xaxis_tickprefix="$",
                              xaxis_range=[0, cat["amount"].max() * 1.22] if not cat.empty else None, yaxis_categoryorder="total ascending")  # room for the $ labels
            st.plotly_chart(ask_ai.scale_fonts(fig, 13), width="stretch", config=CHART_CONFIG)

        if view["person"].nunique() > 1:
            st.markdown("#### Who spent what")
            who = spend.groupby(["person", "category"], as_index=False)["amount"].sum().query("amount > 0")
            fig = px.bar(who, x="amount", y="person", color="category", orientation="h",
                         color_discrete_map=COLORS)
            fig.update_traces(hovertemplate="%{y} · %{fullData.name}: $%{x:,.2f}<extra></extra>")
            fig.update_layout(height=120 + 60 * who["person"].nunique(), margin=dict(t=10, l=0, r=0, b=0),
                              legend_title=None, xaxis_title=None, yaxis_title=None, xaxis_tickprefix="$",
                              legend=dict(orientation="h", y=-0.3))
            st.plotly_chart(ask_ai.scale_fonts(fig, 13), width="stretch", config=CHART_CONFIG)

        left, right = st.columns(2)
        with left:
            st.markdown("#### Top merchants")
            top = (spend.groupby(["merchant", "category"], as_index=False)["amount"].sum()
                   .nlargest(10, "amount").sort_values("amount"))
            fig = px.bar(top, x="amount", y="merchant", orientation="h", color="category",
                         color_discrete_map=COLORS, text="amount")
            fig.update_traces(texttemplate="$%{text:,.0f}", textposition="outside", cliponaxis=False,
                              hovertemplate="%{y}: $%{x:,.2f}<extra></extra>")
            fig.update_layout(height=420, margin=dict(t=10, l=0, r=20, b=0), legend_title=None,
                              xaxis_title=None, yaxis_title=None, xaxis_tickprefix="$",
                              xaxis_range=[0, top["amount"].max() * 1.22] if top["amount"].min() >= 0 else None, yaxis_categoryorder="total ascending",
                              legend=dict(orientation="h", y=-0.15))
            st.plotly_chart(ask_ai.scale_fonts(fig, 13), width="stretch", config=CHART_CONFIG)
        with right:
            st.markdown("#### Day by day")
            daily = spend[spend["amount"] > 0].groupby(["date", "category"], as_index=False)["amount"].sum()
            fig = px.bar(daily, x="date", y="amount", color="category", color_discrete_map=COLORS)
            fig.update_traces(hovertemplate="%{x|%b %d}: $%{y:,.2f}<extra></extra>")
            fig.update_layout(height=420, margin=dict(t=10, l=0, r=10, b=0), legend_title=None,
                              xaxis_title=None, yaxis_title=None, yaxis_tickprefix="$",
                              legend=dict(orientation="h", y=-0.15))
            st.plotly_chart(ask_ai.scale_fonts(fig, 13), width="stretch", config=CHART_CONFIG)

        st.markdown("#### Breakdown")
        breakdown = (spend.groupby(["category", "subcategory", "merchant"], as_index=False)
                     .agg(total=("amount", "sum"), visits=("amount", "size"))
                     .sort_values(["category", "total"], ascending=[True, False]))
        breakdown["share"] = breakdown["total"] / net * 100 if net > 0 else None

        export = breakdown.rename(columns={
            "category": "Category", "subcategory": "Subcategory", "merchant": "Merchant",
            "total": "Total ($)", "visits": "Visits", "share": "% of spending",
        }).round(2)
        file_stem = f"breakdown_{start:%Y-%m-%d}_to_{end:%Y-%m-%d}"
        if active_exclusions:
            file_stem += "_filtered"
        d1, d2, _ = st.columns([1, 1, 4])
        d1.download_button("⬇️ Download CSV", export.to_csv(index=False), f"{file_stem}.csv",
                           "text/csv", width="stretch")
        d2.download_button("⬇️ Download Excel", to_excel(export), f"{file_stem}.xlsx",
                           "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                           width="stretch")
        st.dataframe(
            breakdown, hide_index=True, width="stretch",
            column_config={
                "category": "Category", "subcategory": "Subcategory", "merchant": "Merchant",
                "total": st.column_config.NumberColumn("Total", format="dollar"),
                "visits": st.column_config.NumberColumn("Visits"),
                "share": st.column_config.ProgressColumn("% of spending", format="%.1f%%",
                                                         min_value=0, max_value=100),
            },
        )

with tab_dash:
    if comparing:
        render_comparison(periods, available, view, transaction_card, open_transactions, money)
    else:
        render_dashboard()


# ---------------------------------------------------------------- sheet
def render_transaction_editor(sheet, only_review, show_received, contribution=False):
    if sheet.empty:
        st.caption("No transactions need review for these filters." if only_review
                   else "No transactions match these filters.")
        return

    st.caption(
        "Edit **Merchant**, **Category** or **Subcategory**, then click **Save changes**. "
        "Your edits override automatic labels. Choose any category and subcategory together. "
        "Tick **Remember** to apply the same rule to matching transactions."
    )
    sheet = sheet.set_index("id")[
        ["date", "person", "account", "description", "amount", "merchant", "category", "subcategory", "source"]
    ].sort_values("date", ascending=False)
    sheet["source"] = sheet["source"].map(SOURCE_LABELS)
    sheet["remember"] = False

    edited = st.data_editor(
        sheet,
        key=f"sheet_{st.session_state.sheet_version}",
        hide_index=True,
        width="stretch",
        disabled=["date", "person", "account", "description", "amount", "source"],
        column_config={
            "date": st.column_config.DateColumn("Date", format="MMM D"),
            "person": st.column_config.TextColumn("Person", width="small"),
            "account": st.column_config.TextColumn("Account", width="small"),
            "description": st.column_config.TextColumn("On statement", width="large"),
            "amount": (st.column_config.NumberColumn("Contribution", format="dollar") if contribution else
                       st.column_config.NumberColumn("Received", format="dollar") if show_received else
                       st.column_config.NumberColumn("Amount", format="dollar",
                                                     help="Positive = money out, negative = money in")),
            "merchant": st.column_config.TextColumn("Merchant", required=True),
            "category": st.column_config.SelectboxColumn("Category", options=ALL_CATEGORIES, required=True),
            "subcategory": st.column_config.SelectboxColumn("Subcategory", options=ALL_SUBCATEGORIES, required=True),
            "source": st.column_config.TextColumn("Set by", help="📘 built-in rule · ✍️ you · 🤖 Ollama · ❓ unknown"),
            "remember": st.column_config.CheckboxColumn("Remember", help="Save as a rule for future statements"),
        },
    )
    total_label = "received" if show_received else "net"
    st.caption(f"{len(sheet)} rows · {total_label} {money(sheet['amount'].sum())}")

    cols = ["merchant", "category", "subcategory"]
    changed = edited[(edited[cols] != sheet[cols]).any(axis=1) | edited["remember"]]

    if st.button(f"💾 Save changes ({len(changed)})", type="primary", disabled=changed.empty):
        errors, saved, new_rules = [], 0, 0
        for tx_id, row in changed.iterrows():
            if not is_manual_choice(row["category"], row["subcategory"]):
                errors.append("Choose a category and subcategory from the lists.")
                continue
            db.update_classification(conn, int(tx_id), row["merchant"], row["category"],
                                     row["subcategory"], "manual")
            saved += 1
            if row["remember"]:
                add_personal_rule(suggest_keyword(row["description"]), row["merchant"],
                                  row["category"], row["subcategory"], "manual", path=PERSONAL_RULES_FILE)
                new_rules += 1
        updated = reclassify(conn, personal_path=PERSONAL_RULES_FILE) if new_rules else 0
        st.session_state.sheet_version += 1  # reset the editor
        msg = f"Saved {saved} change(s)."
        if new_rules:
            st.session_state.rules_version += 1
            msg += f" Created {new_rules} rule(s), which updated {updated} other transaction(s)."
        if errors:
            msg += "\n\nNot saved:\n- " + "\n- ".join(errors)
        flash(msg, "warning" if errors else "success")
        st.rerun()


with tab_sheet:
    st.markdown("#### Transactions")
    f1, f2, f3 = st.columns([2, 2, 1])
    search = f1.text_input("Search", placeholder="e.g. costco, uber, ramen", key="sheet_search")
    cats = f2.multiselect("Category", ALL_CATEGORIES, key="sheet_cats")
    only_review = f3.toggle("Needs review", key="sheet_review", help="Only rows guessed by Ollama or unknown")

    # Reuse the dashboard selections so each transaction list reconciles to its card.
    metric_rows = {"All": view, "Money in": receipts, "Income generated": receipts.loc[generated],
                   "Spent": spend, "Invested": investments}
    if periods:
        metric_rows["Left over"] = comparison.contributions(view)
        metric_rows["Purchases"] = comparison.purchases(view)
        metric_rows["Card credits"] = comparison.card_credits(view)
        choices = {"Both months": "Both months", **{w.month: f"{w.name} · days 1–{w.end}" for w in periods}}
        if st.session_state.get("sheet_period") not in choices:
            st.session_state.sheet_period = "Both months"
        period = st.radio("Comparison period", list(choices), key="sheet_period", horizontal=True,
                          format_func=choices.get)
    else:
        period = "Both months"
    if st.session_state.get("sheet_metric") not in metric_rows:
        st.session_state.sheet_metric = "All"
    metric = st.segmented_control("Transaction type", list(metric_rows),
                                  key="sheet_metric", label_visibility="collapsed") or "All"
    sheet = metric_rows[metric]
    if period != "Both months":
        sheet = sheet[sheet.month == period]
    if periods and metric == "Money in":
        sources = comparison.receipt_sources(sheet)
        options = ["All sources", *sorted(comparison.receipt_sources(receipts).unique())]
        if st.session_state.get("receipt_source") not in options:
            st.session_state.receipt_source = "All sources"
        source = st.selectbox("Deposit source", options, key="receipt_source")
        if source != "All sources":
            sheet = sheet[sources == source]
    sheet = sheet.copy()
    show_received = metric in ("Money in", "Income generated", "Card credits")
    if show_received:
        # Display receipts as positive amounts without changing the stored sign.
        sheet["amount"] = -sheet["amount"]
    if metric == "Left over":
        sheet["amount"] = -sheet["amount"]
        st.caption("Deposits and credits add to Left over. Purchases subtract from it.")
    if metric == "Income generated":
        st.caption("Checking deposits with “payroll” in the statement description.")
    elif metric == "Spent":
        st.caption("Purchases minus refunds, excluding transfers, investments and income.")
    if st.session_state.get("ask_sheet_uids") is not None:
        scope = (periods, period, pick, tuple(chosen_months) if pick == "months" else tuple(picked),
                 tuple(chosen_people), tuple(chosen_accounts), tuple(excluded_categories),
                 tuple(excluded_merchants), search, tuple(cats), only_review, metric)
        if st.session_state.setdefault("ask_sheet_scope", scope) != scope or st.button(
                "Clear Ask AI transaction filter", key="clear_ask_sheet"):
            st.session_state.pop("ask_sheet_uids", None)
            st.session_state.pop("ask_sheet_scope", None)
        else:
            sheet = sheet[sheet["uid"].isin(st.session_state.ask_sheet_uids)]
    if search:
        s = search.lower()
        sheet = sheet[sheet["description"].str.lower().str.contains(s, regex=False)
                      | sheet["merchant"].str.lower().str.contains(s, regex=False)]
    if cats:
        sheet = sheet[sheet["category"].isin(cats)]
    if only_review:
        sheet = sheet[sheet["source"].isin(["ollama", "none"])]

    render_transaction_editor(sheet, only_review, show_received, metric == "Left over")

# ---------------------------------------------------------------- rules
with tab_rules:
    st.markdown("#### Your rules")
    st.caption(
        "Manual rules take priority over recurring merchant rules and Ollama suggestions. "
        "A rule matches when any keyword appears in the statement description. "
        "Separate several keywords with commas. Stored in `app/personal_rules.json` (git-ignored)."
    )
    personal = read_rules_file(PERSONAL_RULES_FILE)
    rules_df = pd.DataFrame(
        [{**r, "keywords": ", ".join(r["keywords"]), "source": r.get("source", "manual")} for r in personal],
        columns=["keywords", "merchant", "category", "subcategory", "source"],
    )
    rules_edit = st.data_editor(
        rules_df,
        key=f"rules_{st.session_state.rules_version}",
        num_rows="dynamic",
        disabled=["source"],
        hide_index=True,
        width="stretch",
        column_config={
            "keywords": st.column_config.TextColumn("Keywords", required=True, width="medium"),
            "merchant": st.column_config.TextColumn("Merchant", required=True),
            "category": st.column_config.SelectboxColumn("Category", options=ALL_CATEGORIES, required=True),
            "subcategory": st.column_config.SelectboxColumn("Subcategory", options=ALL_SUBCATEGORIES, required=True),
            "source": st.column_config.SelectboxColumn("Made by", options=["manual", "ollama"], default="manual"),
        },
    )

    b1, b2, b3 = st.columns(3)
    if b1.button("💾 Save rules & re-apply", type="primary", width="stretch"):
        clean, errors = [], []
        for idx, r in rules_edit.dropna(subset=["keywords", "merchant", "category", "subcategory"]).iterrows():
            if not is_manual_choice(r["category"], r["subcategory"]):
                errors.append(f"{r['merchant']}: '{r['subcategory']}' isn't in {r['category']}")
                continue
            changed_rule = idx not in rules_df.index or any(
                r[col] != rules_df.at[idx, col] for col in ("keywords", "merchant", "category", "subcategory")
            )
            clean.append({
                "keywords": [k.strip().upper() for k in str(r["keywords"]).split(",") if k.strip()],
                "merchant": r["merchant"], "category": r["category"],
                "subcategory": r["subcategory"], "source": "manual" if changed_rule else (r["source"] or "manual"),
            })
        if errors:
            st.error("Nothing saved. Fix these first:\n- " + "\n- ".join(errors))
        else:
            write_rules_file(PERSONAL_RULES_FILE, clean)
            n = reclassify(conn, personal_path=PERSONAL_RULES_FILE)
            st.session_state.rules_version += 1
            st.session_state.sheet_version += 1
            flash(f"Saved {len(clean)} rules. {n} transaction(s) updated (your hand edits were kept).")
            st.rerun()

    if b2.button("🔁 Re-apply rules", width="stretch"):
        n = reclassify(conn, personal_path=PERSONAL_RULES_FILE)
        st.session_state.sheet_version += 1
        flash(f"{n} transaction(s) updated.")
        st.rerun()

    unknown = int((df["source"] == "none").sum())
    if b3.button(f"🤖 Ask Ollama about {unknown} unknown", width="stretch",
                 disabled=not (ollama_ok and unknown)):
        with st.status("Asking Ollama…") as status:
            n = reclassify(conn, use_llm=True, progress=ollama_progress(status))
        st.session_state.rules_version += 1
        st.session_state.sheet_version += 1
        flash(f"{n} transaction(s) updated. Check the 🤖 rows in 📝 Transactions.")
        st.rerun()

    with st.expander(f"Built-in rules ({len(read_rules_file(RULES_FILE))}, read-only)"):
        st.dataframe(
            pd.DataFrame([{**r, "keywords": ", ".join(r["keywords"])} for r in read_rules_file(RULES_FILE)]),
            hide_index=True, width="stretch",
        )
    with st.expander("Categories & subcategories"):
        st.caption("To add or rename one, edit `app/categories.py` and restart the dashboard.")
        for c, subs in CATEGORIES.items():
            st.markdown(f"**{c}**: {', '.join(subs)}")
