import http.client
import socket
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from streamlit.testing.v1 import AppTest

from app import llm, questions


@pytest.mark.parametrize("action", ["ask_stop", "ask_clear", "close_ask", "finish"])
def test_interrupt_panel(monkeypatch, action):
    release = Event()
    calls = []

    def slow(prompt, context=(), **kwargs):
        calls.append(prompt)
        release.wait(5)
        raise questions.QuestionError("Late answer")

    monkeypatch.setattr(llm, "local_models", lambda *a: ["llama3.1:8b"])
    monkeypatch.setattr(llm, "warm", lambda model: None)
    monkeypatch.setattr(questions, "interpret", slow)
    app = AppTest.from_string("""
from app import ask_ai
from tests.test_expense_tools import history
rows = history()
ask_ai.render(rows, rows)
""", default_timeout=10).run()
    app.button(key="open_ask").click().run()
    app.chat_input(key="ask_input").set_value("Top category?").run()
    prior = list(app.session_state.ask_turns)
    try:
        app.chat_input(key="ask_input").set_value("Explain my budget please").run()
        assert not app.exception and app.button(key="ask_stop")
        pending = app.session_state.ask_pending
        if action != "finish":
            app.button(key=action).click().run()
            assert "ask_pending" not in app.session_state
    finally:
        release.set()
    assert pending.done.wait(2)
    if action == "close_ask":
        app.button(key="open_ask").click().run()
    app.run()
    assert not app.exception and app.chat_input(key="ask_input")
    assert len(calls) == 1
    if action == "finish":
        assert app.session_state.ask_turns[-1]["error"] == "Late answer"
    else:
        assert app.session_state.ask_turns == ([] if action == "ask_clear" else prior)
    app.chat_input(key="ask_input").set_value("Top merchant?").run()
    assert not app.exception and app.session_state.ask_turns[-1]["steps"]


@pytest.mark.parametrize("send_headers", [False, True])
def test_stop_disconnects_local_request(monkeypatch, send_headers):
    client, server = socket.socketpair()
    with client, server, ThreadPoolExecutor(max_workers=1) as pool:
        client.settimeout(4)
        server.settimeout(1)
        monkeypatch.setattr(http.client.HTTPConnection, "connect", lambda conn: setattr(conn, "sock", client))
        interrupt = llm.Interrupt()
        worker = pool.submit(llm.interruptible_call, interrupt, llm._post_json,
                             "http://127.0.0.1:11434/api/chat", {}, 5)
        request = b""
        while not request.endswith(b"{}"):
            chunk = server.recv(4096)
            assert chunk
            request += chunk
        if send_headers:
            server.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 500\r\n\r\n{")
        interrupt.stop()
        assert server.recv(1) == b""
        assert isinstance(worker.exception(timeout=1), (OSError, http.client.IncompleteRead))
