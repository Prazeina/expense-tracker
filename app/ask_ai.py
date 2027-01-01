"""Right-side Ask AI panel.

The local model turns a question into steps; expense_tools runs them here.
Suggestion and clarification buttons carry ready-made steps, so they work
without the model.
"""
import time
from decimal import Decimal
from datetime import date
from threading import Event, Thread

import plotly.express as px
import streamlit as st
from streamlit.errors import StreamlitAPIException

from app import chat_actions, expense_tools, llm, narrate, questions, settings
from app.expense_tools import Answer, Clarify, Data, QuestionError

# Panel widths. "full" covers the dashboard; the others leave room for it on wide screens.
SIZES = {"small": "28rem", "large": "46rem", "full": "100vw"}
SIZE_LABELS = {"small": ":material/view_sidebar: Small", "large": ":material/width_wide: Large",
               "full": ":material/fullscreen: Full"}

STYLE = """
<style>
:root { --ask-default: %(width)s; }
.st-key-ask_launcher, .st-key-ask_panel {
    position: fixed;
    right: 0;
    z-index: 990;
}
.st-key-ask_launcher {
    top: 6rem;
    width: fit-content !important;
}
.st-key-ask_launcher button {
    border-radius: 1.4rem 0 0 1.4rem;
    padding: .6rem 1rem;
    box-shadow: 0 4px 16px #3730a324;
}
.st-key-ask_panel {
    top: 3.8rem;
    bottom: 0;
    height: calc(100dvh - 3.8rem) !important;
    width: min(var(--ask-width, var(--ask-default)), 100vw) !important;
    padding: 1.25rem 1.5rem;
    overflow-y: auto;
    background: var(--background-color, Canvas);
    border-left: 1px solid #8883;
    box-shadow: -5px 0 24px #10102012;
}
.st-key-ask_panel [data-testid="stButton"] button { text-align: left; justify-content: flex-start; }
/* Fill the panel down to the composer. Streamlit sets the fixed height on a wrapper too. */
div:has(> .st-key-ask_thread), .st-key-ask_thread {
    height: max(9rem, calc(100dvh - 23.5rem)) !important;
    max-height: none !important;
}
.st-key-ask_thread { overflow-y: auto; padding: 0 .25rem 0 0; }
.st-key-ask_thread [data-testid="stChatMessage"] {
    padding: .35rem 0;
    background: transparent;
    align-items: flex-start;
}
.st-key-ask_thread [data-testid="stChatMessage"]:has([data-testid="stChatMessageAvatarUser"]) {
    margin-left: auto;
    max-width: 88%%;
    width: fit-content;
    border-radius: 1rem 1rem .25rem 1rem;
    background: rgba(99,102,241,.13);
    padding: .65rem .9rem;
}
.st-key-ask_thread [data-testid="stChatMessageAvatarUser"] { display: none; }
.st-key-ask_thread [data-testid="stText"] { font-family: inherit; line-height: 1.55; font-size: 1.02em; }
.st-key-ask_composer { margin-top: auto; }
/* Drag the panel's left edge to resize it. */
.ask-resize {
    display: none;
    position: fixed;
    top: 3.8rem;
    bottom: 0;
    right: calc(min(var(--ask-width, var(--ask-default)), 100vw) - 4px);
    width: 8px;
    cursor: col-resize;
    z-index: 991;
}
.ask-resize::after {
    content: "";
    position: absolute;
    top: 50%%;
    left: 2px;
    width: 4px;
    height: 3rem;
    margin-top: -1.5rem;
    border-radius: 2px;
    background: #8886;
}
.ask-resize:hover::after, .ask-resize.dragging::after { background: #6366F1; height: 5rem; margin-top: -2.5rem; }
body:has(.st-key-ask_panel) .ask-resize { display: %(handle)s; }
%(padding_rule)s
%(full_rule)s
</style>
"""

# Our own static script (no data in it): a drag handle that sets --ask-width.
# Each size remembers its own dragged width in this browser; double-click resets it.
RESIZE_SCRIPT = """
<script>
(() => {
  const mode = "%(mode)s";
  const root = document.documentElement;
  const KEY = "expenseTracker.askWidth";
  const load = () => { try { return JSON.parse(localStorage.getItem(KEY) || "{}"); } catch (e) { return {}; } };
  const apply = () => {
    const saved = load()[window.__askMode];
    if (saved && window.__askMode !== "full") root.style.setProperty("--ask-width", saved + "px");
    else root.style.removeProperty("--ask-width");
  };
  window.__askMode = mode;
  apply();
  if (window.__askResizeReady) return;
  window.__askResizeReady = true;
  const handle = document.createElement("div");
  handle.className = "ask-resize";
  handle.title = "Drag to resize · double-click to reset";
  document.body.appendChild(handle);
  handle.addEventListener("pointerdown", (start) => {
    start.preventDefault();
    handle.setPointerCapture(start.pointerId);
    handle.classList.add("dragging");
    document.body.style.userSelect = "none";
    const move = (event) => {
      const width = Math.max(320, Math.min(window.innerWidth - 120, window.innerWidth - event.clientX));
      root.style.setProperty("--ask-width", Math.round(width) + "px");
    };
    const stop = () => {
      handle.removeEventListener("pointermove", move);
      handle.removeEventListener("pointerup", stop);
      handle.classList.remove("dragging");
      document.body.style.userSelect = "";
      const width = parseInt(root.style.getPropertyValue("--ask-width"), 10);
      if (width) { const saved = load(); saved[window.__askMode] = width; localStorage.setItem(KEY, JSON.stringify(saved)); }
    };
    handle.addEventListener("pointermove", move);
    handle.addEventListener("pointerup", stop);
  });
  handle.addEventListener("dblclick", () => {
    const saved = load(); delete saved[window.__askMode];
    localStorage.setItem(KEY, JSON.stringify(saved));
    apply();
  });
})();
</script>
"""


PADDING_RULE = """@media (min-width: 1100px) {
    .block-container:has(.st-key-ask_panel) {
        padding-right: calc(min(var(--ask-width, var(--ask-default)), 100vw) + 2rem);
    }
}"""


# Full width: keep the conversation to a readable line length, centred.
FULL_RULE = """.st-key-ask_thread > div, .st-key-ask_composer {
    max-width: 78rem; width: 100%; margin-left: auto; margin-right: auto;
}"""


def style(size: str) -> str:
    full = size == "full"
    return STYLE % dict(width=SIZES[size], handle="none" if full else "block",
                        padding_rule="" if full else PADDING_RULE, full_rule=FULL_RULE if full else "")


TEXT_SIZES = {"normal": 1.0, "large": 1.15, "larger": 1.3}


def text_scale() -> float:
    return TEXT_SIZES.get(st.session_state.get("ui_text_size") or "large", 1.15)


def scale_fonts(fig, base: int = 12):
    """Streamlit's chart theme ignores the layout font size, so set each part's size."""
    size = round(base * text_scale())
    fig.update_layout(font_size=size, legend_font_size=size, hoverlabel_font_size=size)
    fig.update_xaxes(tickfont_size=size, title_font_size=size)
    fig.update_yaxes(tickfont_size=size, title_font_size=size)
    return fig


def panel_size(cfg) -> str:
    size = st.session_state.get("ask_size") or cfg.get("chat_size", "small")
    return size if size in SIZES else "small"


QUESTIONS = {
    "total": "How much did I spend?",
    "category": "Which category cost the most?",
    "merchant": "Where did I spend the most?",
}
OFFLINE = ("Ollama isn’t connected, so I can only answer the starter questions and the "
           "suggestion buttons. Start Ollama and try again. If no model is installed, run "
           "ollama pull " + llm.OLLAMA_MODEL)
MAX_TURNS = 20
AVATAR = ":material/auto_awesome:"


# ---------------------------------------------------------------- answering (worker thread)

def respond(prompt, data: Data, context=(), *, steps=None, model="", summaries=False, today=None):
    """Return a finished turn. Runs off the Streamlit thread: no st.* calls here."""
    turn = dict(prompt=prompt, steps=None, answers=[], summary=None, error="", options=[], suggestions=[])
    planned = steps
    try:
        if planned is None:
            planned = expense_tools.quick_steps(prompt)
        if planned is None:
            if not model:
                raise QuestionError(OFFLINE)
            planned = questions.interpret(prompt, context, people=data.people, today=today or date.today(),
                                          selected_month=data.selected_month, model=model)
        planned = expense_tools.resolve(planned, data)
        answers = []
        for index, step in enumerate(planned):
            try:
                answers.append(expense_tools.execute(step, data))
            except QuestionError as error:
                if len(planned) == 1:
                    if isinstance(error, Clarify):
                        error.index = index
                    raise
                answers.append(Answer(str(error)))
    except Clarify as ask:
        base = list(planned or [])
        turn.update(error=str(ask), options=[
            (label, base[:ask.index] + [option] + base[ask.index + 1:]) for label, option in ask.options])
        return turn
    except QuestionError as error:
        turn["error"] = str(error)
        return turn
    turn.update(steps=planned, answers=answers)
    if summaries and model:
        turn["summary"] = narrate.summarize(prompt, [a.facts for a in answers], model)
    last = next((a for a in reversed(answers) if a.step and not a.proposal), None)
    if last:
        turn["suggestions"] = [(label, [step]) for label, step in
                               expense_tools.suggestions(last.step, last, data)]
    return turn


class PendingAnswer:
    """The worker never touches Streamlit or the conversation history."""

    def __init__(self, prompt, *args, **kwargs):
        self.prompt = prompt
        self.interrupt = llm.Interrupt()
        self.done = Event()
        Thread(target=self._answer, args=args, kwargs=kwargs, daemon=True).start()

    def _answer(self, *args, **kwargs):
        try:
            self.turn = llm.interruptible_call(self.interrupt, respond, self.prompt, *args, **kwargs)
        except Exception:
            self.turn = dict(prompt=self.prompt, steps=None, answers=[], summary=None, options=[],
                             suggestions=[], error="I couldn’t finish that reply. Please try again.")
        finally:
            self.done.set()


def stop_answer():
    pending = st.session_state.pop("ask_pending", None)
    if pending:
        pending.interrupt.stop()


@st.fragment(run_every=0.4)
def _poll_answer():
    pending = st.session_state.get("ask_pending")
    if pending and pending.done.is_set():
        st.rerun()
    st.caption("Thinking…")


def set_open(opened):
    if not opened:
        stop_answer()
    else:
        _warm(st.session_state.get("ask_model", ""))
    st.session_state.ask_open = opened


def clear_chat():
    stop_answer()
    st.session_state.pop("ask_turns", None)


def _rerun_panel():
    """Rerun just the panel when possible (not allowed during a full-page run)."""
    try:
        st.rerun(scope="fragment")
    except StreamlitAPIException:
        st.rerun()


def _warm(model):
    if model and st.session_state.get("ask_warmed") != model:
        st.session_state.ask_warmed = model
        llm.warm(model)


def installed_models():
    """Ask Ollama at most every 15 seconds; the panel reruns often."""
    cached = st.session_state.get("ask_models")
    if not cached or time.monotonic() - cached[0] > 15:
        cached = (time.monotonic(), llm.local_models())
        st.session_state.ask_models = cached
    return cached[1]


# ---------------------------------------------------------------- showing answers

MONEY = st.column_config.NumberColumn(format="dollar")


def _chart(answer: Answer, key: str, big: bool = False):
    table = answer.table
    label = table.columns[0]
    table = table.assign(**{label: table[label].astype(str)})
    if answer.chart == "columns":
        fig = px.bar(table, x=label, y="Amount")
        height = 220
    elif answer.chart == "change":
        rows = table.iloc[::-1]
        fig = px.bar(rows, x="Change", y=label, orientation="h",
                     color=rows["Change"].map(lambda v: "up" if v > 0 else "down"),
                     color_discrete_map={"up": "#EF4444", "down": "#10B981"})
        height = 60 + 26 * len(rows)
    else:
        rows = table.head(8).iloc[::-1]
        fig = px.bar(rows, x="Amount", y=label, orientation="h")
        height = 60 + 26 * len(rows)
    fig.update_traces(hovertemplate="%{y}: $%{x:,.2f}<extra></extra>" if answer.chart != "columns"
                      else "%{x}: $%{y:,.2f}<extra></extra>")
    scale = (1.35 if big else 1.0) * text_scale()
    fig.update_layout(height=round(max(160, height) * scale), margin=dict(t=4, l=0, r=4, b=0), showlegend=False,
                      xaxis_title=None, yaxis_title=None)
    st.plotly_chart(scale_fonts(fig, 13 if big else 12), key=key, config={"displayModeBar": False},
                    width="stretch")


def _table(table, key: str, big: bool = False):
    config = {c: MONEY for c in table.columns if table[c].dtype.kind == "f"}
    st.dataframe(table, hide_index=True, width="stretch", column_config=config, key=key,
                 height=min(36 * (len(table) + 1) + 2, 560 if big else 300))


def _toggle_sources(turn, index):
    visible = turn.setdefault("visible_sources", set())
    visible.symmetric_difference_update({index})


def _supporting_rows(turn, answer, index, j, big):
    sources = getattr(answer, "sources", ())
    if not sources:
        return
    visible = j in turn.get("visible_sources", ())
    key = f"ask_support_{index}_{j}"
    st.button("Hide supporting transactions" if visible else "Show supporting transactions",
              icon=":material/expand_less:" if visible else ":material/receipt_long:",
              key=key, type="tertiary", on_click=_toggle_sources, args=(turn, j))
    if not visible:
        return
    st.caption("Snapshot from when you asked. Later edits won’t change these rows.")
    for i, (label, rows) in enumerate(sources):
        total = expense_tools.money(sum(Decimal(f"{x:.2f}") for x in rows["Amount"]))
        st.text(f"{label} · {len(rows)} {'row' if len(rows) == 1 else 'rows'} · {total}")
        _table(rows.reset_index(drop=True), f"{key}_{i}", big)


def _apply_filters(answer):
    filters = expense_tools.dashboard_filters(answer.step)
    sources = getattr(answer, "sources", ())
    if sources and sources[0][1].index.name == "uid":
        # Compare and share apply the primary selection, not the reference group.
        groups = sources if answer.step["tool"] == "cash_flow" else sources[:1]
        filters["uids"] = {uid for _, rows in groups for uid in rows.index}
    st.session_state.apply_filters = filters


def _show_turn(turn, index, latest, conn, big=False):
    """Return (label, steps) when a button asks for a new answer."""
    chosen = None
    with st.chat_message("user"):
        st.text(turn["prompt"])
    with st.chat_message("assistant", avatar=AVATAR):
        if turn.get("summary"):
            safe = "".join("\\" + c if c in "\\`*_[]<>#$|~" else c for c in turn["summary"])
            st.markdown(f"*{safe}*")
        if turn["error"]:
            st.text(turn["error"])
        for j, answer in enumerate(turn["answers"]):
            st.text(answer.text)
            if answer.table is not None and not answer.table.empty:
                if latest and answer.chart:
                    _chart(answer, f"ask_chart_{index}_{j}", big)
                _table(answer.table, f"ask_table_{index}_{j}", big)
            _supporting_rows(turn, answer, index, j, big)
            if not latest:
                continue
            if answer.proposal and not turn.get("applied"):
                left, right = st.columns(2)
                if left.button("Confirm change", key=f"ask_confirm_{index}_{j}", type="primary",
                               disabled=conn is None, width="stretch"):
                    try:
                        turn["applied"] = chat_actions.apply_recategorize(conn, answer.proposal)
                    except Exception as exc:
                        turn["applied"] = f"Nothing changed: {exc}"
                    for counter in ("sheet_version", "rules_version"):
                        st.session_state[counter] = st.session_state.get(counter, 0) + 1
                    st.rerun(scope="app")
                if right.button("Cancel", key=f"ask_cancel_{index}_{j}", width="stretch"):
                    turn["applied"] = "Cancelled. Nothing changed."
                    _rerun_panel()
            elif answer.step and not answer.proposal and answer.step["tool"] not in ("balance",):
                if st.button("Apply to dashboard", key=f"ask_apply_{index}_{j}", type="tertiary",
                             icon=":material/filter_alt:",
                             help="Set the sidebar and Transactions filters to match this answer"):
                    _apply_filters(answer)
                    st.rerun(scope="app")
        if turn.get("applied"):
            st.text(turn["applied"])
        if latest:
            for k, (label, steps) in enumerate(turn["options"] + turn["suggestions"]):
                if st.button(label, key=f"ask_option_{index}_{k}", width="stretch"):
                    chosen = (label, steps)
    return chosen


@st.fragment
def render(current=None, history=None, *, ledger=None, conn=None, people=None, selected_month="", balances=()):
    """Keep question clicks independent from the statement importer and charts."""
    cfg = settings.load()
    size = panel_size(cfg)
    st.markdown(style(size), unsafe_allow_html=True)
    if not st.session_state.get("ask_open"):
        with st.container(key="ask_launcher"):
            st.button("Ask AI", icon=":material/auto_awesome:", type="primary",
                      on_click=set_open, args=(True,), key="open_ask")
        return
    st.html(RESIZE_SCRIPT % dict(mode=size), unsafe_allow_javascript=True)
    models = installed_models()
    model = llm.chat_model(cfg.get("chat_model", ""), models) if models else ""
    st.session_state.ask_model = model
    _warm(model)
    known = list(dict.fromkeys([*(people or cfg.get("people", ["Me"]))]))
    if history is not None and not history.empty:
        known += [p for p in history["person"].unique() if p not in known]
    data = None if history is None else Data(current, history, ledger, tuple(known), selected_month,
                                             tuple(balances))

    with st.container(key="ask_panel"):
        with st.container(horizontal=True, vertical_alignment="center", wrap=False):
            st.subheader("Ask AI", anchor=False)
            st.button("New chat", key="ask_clear", type="tertiary", on_click=clear_chat)
            st.button("Close", icon=":material/close:", type="tertiary",
                      on_click=set_open, args=(False,), key="close_ask")
        st.caption(f"🟢 {model} · runs on this computer" if model else
                   "Ollama offline · starter and suggestion buttons still work")

        st.session_state.setdefault("ask_size", size)
        picked = st.segmented_control("Panel size", list(SIZES), key="ask_size", format_func=SIZE_LABELS.get,
                                      label_visibility="collapsed", width="stretch",
                                      help="Or drag the panel's left edge. Double-click the edge to reset.")
        if picked and picked != cfg.get("chat_size", "small"):
            settings.save(dict(cfg, chat_size=picked))
        with st.container(horizontal=True):
            with st.popover("What can I ask?", icon=":material/help_outline:"):
                st.caption("Ask follow-ups like “What about November?”, “Without Costco?” or "
                           "“Compare with last month”.")
                for tool in expense_tools.TOOLS.values():
                    if tool.example:
                        st.write(tool.example)
            with st.popover("Settings", icon=":material/tune:"):
                if models:
                    choice = st.selectbox("Model", models, index=models.index(model), key="ask_model_pick",
                                          help="Models installed in Ollama on this computer. Compare them "
                                               "with evals/run_eval.py.")
                    if choice != model:
                        settings.save(dict(cfg, chat_model=choice))
                        _rerun_panel()
                else:
                    st.caption(f"No local models found. Install one with `ollama pull {llm.OLLAMA_MODEL}`.")
                summaries = st.toggle(
                    "Plain-English summary", value=bool(cfg.get("chat_summaries", False)),
                    key="ask_summaries", disabled=not model,
                    help="Sends the calculated totals (never individual transactions) back to the local "
                         "model for a short summary. Shown only if every number in it matches.")
                if summaries != bool(cfg.get("chat_summaries", False)):
                    settings.save(dict(cfg, chat_summaries=summaries))

        pending = st.session_state.get("ask_pending")
        turns = [t for t in st.session_state.setdefault("ask_turns", []) if "answers" in t]
        if pending is not None and pending.done.is_set():
            st.session_state.pop("ask_pending")
            turns = (turns + [pending.turn])[-MAX_TURNS:]
            pending = None
        st.session_state.ask_turns = turns
        empty = history is None or history.empty
        thread = st.container(key="ask_thread", height=480, border=False, autoscroll=True)
        waiting = pending is not None
        prompt, steps = None, None
        with st.container(key="ask_composer"):
            composer = st.empty()
            if not waiting:
                prompt = composer.chat_input("Ask a follow-up…" if turns else "Ask about your spending…",
                                             key="ask_input", max_chars=500, disabled=empty)
        with thread:
            if empty:
                st.info("Import statements or check your filters to get started.")
            if not turns and not empty and not prompt and not waiting:
                with st.chat_message("assistant", avatar=AVATAR):
                    st.write("What would you like to know about your spending?")
                for field, question in QUESTIONS.items():
                    if st.button(question, key=f"ask_{field}", width="stretch"):
                        prompt = question

            for i, turn in enumerate(turns):
                chosen = _show_turn(turn, i, latest=(i == len(turns) - 1 and not waiting), conn=conn,
                                    big=size != "small")
                if chosen and not waiting:
                    prompt, steps = chosen

            if not waiting and prompt and prompt.strip() and not empty:
                context = [(t["prompt"], t["steps"]) for t in turns if t.get("steps")]
                pending = PendingAnswer(prompt.strip(), data, context, steps=steps, model=model,
                                        summaries=bool(cfg.get("chat_summaries", False)))
                st.session_state.ask_pending = pending
                # Local calculations usually finish right away: show them without a spinner.
                if pending.done.wait(0.15):
                    _rerun_panel()

            if pending:
                with st.chat_message("user"):
                    st.text(pending.prompt)
                with st.chat_message("assistant", avatar=AVATAR):
                    composer.button("Stop", icon=":material/stop_circle:", key="ask_stop",
                                    on_click=stop_answer, width="stretch")
                    _poll_answer()
