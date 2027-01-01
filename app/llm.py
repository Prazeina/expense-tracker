"""Ask a local Ollama model to classify a merchant we have no rule for.

Requests are restricted to a loopback Ollama endpoint.

Settings (environment variables, optional):
    OLLAMA_URL         default http://localhost:11434
    OLLAMA_MODEL       default gemma4:12b-it-qat (merchant classification, and Ask AI)
    OLLAMA_CHAT_MODEL  Ask AI model when none is picked in the panel (else OLLAMA_MODEL)
"""

import http.client
import json
import socket
import threading
import os
import urllib.request
from urllib.parse import urlsplit

from app.categories import CATEGORIES, NON_SPENDING, is_valid
from app.classifier import Classification, clean_description

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "gemma4:12b-it-qat")
OLLAMA_CHAT_MODEL = os.environ.get("OLLAMA_CHAT_MODEL", "")
KEEP_ALIVE = "30m"  # keep the chat model in memory between questions

# Ollama only classifies SPENDING. Income/transfers are handled by rules, so a
# wrong guess can never hide a real purchase from your totals.
CHOICES = {c: subs for c, subs in CATEGORIES.items() if c not in NON_SPENDING}

SYSTEM_PROMPT = (
    "You classify credit card transactions. Given one line from a statement, "
    "identify the business and pick exactly one category and one subcategory "
    "from this list:\n\n"
    + "\n".join(f"- {cat}: {', '.join(subs)}" for cat, subs in CHOICES.items())
    + "\n\nRules:\n"
    "- merchant: the clean, human-readable business name (e.g. 'AMZN Mktp US*2K4' -> 'Amazon'). "
    "Leave out store numbers, city, state and phone numbers.\n"
    "- The subcategory MUST belong to the category you chose.\n"
    "- For restaurants, choose the cuisine (e.g. ramen or sushi -> Japanese).\n"
    "- If you are unsure, use category 'Other' and subcategory 'Other'.\n"
    "Answer with JSON only."
)

RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "merchant": {"type": "string"},
        "category": {"type": "string", "enum": list(CHOICES)},
        "subcategory": {
            "type": "string",
            "enum": sorted({s for subs in CHOICES.values() for s in subs}),
        },
    },
    "required": ["merchant", "category", "subcategory"],
}


class Interrupt:
    """Disconnect only the local HTTP request owned by one chat worker."""

    def __init__(self):
        self._lock = threading.Lock()
        self._socket = None
        self._stopped = False

    def attach(self, connection):
        with self._lock:
            if self._stopped:
                connection.close()
                raise InterruptedError("Stopped")
            self._socket = connection.sock

    def stop(self):
        with self._lock:
            self._stopped = True
            if self._socket is not None:
                try:
                    self._socket.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass  # Already disconnected.


_worker = threading.local()


def interruptible_call(interrupt, function, *args, **kwargs):
    _worker.interrupt = interrupt
    try:
        return function(*args, **kwargs)
    finally:
        del _worker.interrupt


class _Connection(http.client.HTTPConnection):
    def connect(self):
        super().connect()
        interrupt = getattr(_worker, "interrupt", None)
        if interrupt:
            interrupt.attach(self)


class _LocalHTTP(urllib.request.HTTPHandler):
    def http_open(self, request):
        return self.do_open(_Connection, request)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _local_request(request, timeout):
    url = urlsplit(request.full_url)
    if (url.scheme != "http" or url.hostname not in {"localhost", "127.0.0.1", "::1"}
            or url.username is not None or url.password is not None):
        raise ValueError("Only local Ollama endpoints are supported")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect(), _LocalHTTP())
    return opener.open(request, timeout=timeout)


def _post_json(url: str, payload: dict, timeout: float) -> dict:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    with _local_request(request, timeout=timeout) as response:
        return json.loads(response.read())


def is_local(model: dict) -> bool:
    name = model.get("name", "")
    return bool(name) and "cloud" not in name.lower() and not model.get("remote_host") \
        and not model.get("remote_model")


def local_models(url: str = OLLAMA_URL) -> list[str]:
    """Downloaded models only; [] when Ollama isn't running."""
    try:
        request = urllib.request.Request(f"{url}/api/tags")
        with _local_request(request, timeout=2) as response:
            models = json.loads(response.read()).get("models", [])
        return sorted(m["name"] for m in models if is_local(m))
    except Exception:
        return []


def is_available(url: str = OLLAMA_URL, model: str | None = None) -> bool:
    """True if Ollama is running and has the model (default: the classifier model)."""
    model = model or OLLAMA_MODEL
    return "cloud" not in model.lower() and model in local_models(url)


def chat_model(saved: str = "", installed: list[str] | None = None) -> str:
    """The Ask AI model: the choice saved in the panel, then OLLAMA_CHAT_MODEL, then OLLAMA_MODEL."""
    for name in (saved, OLLAMA_CHAT_MODEL, OLLAMA_MODEL):
        if name and "cloud" not in name.lower() and (installed is None or name in installed):
            return name
    return (installed or [""])[0]


_thinkers: dict[str, bool] = {}


def thinks(model: str) -> bool:
    """True if the model has a thinking mode (Gemma 4, Qwen 3.x...). Asked once per model."""
    if model not in _thinkers:
        try:
            info = _post_json(f"{OLLAMA_URL}/api/show", {"model": model}, 10)
            _thinkers[model] = "thinking" in info.get("capabilities", [])
        except Exception:
            return False  # ask again next time
    return _thinkers[model]


def _no_thinking(payload: dict) -> dict:
    """Thinking makes these short JSON answers 4-5x slower without improving them."""
    if thinks(payload["model"]):
        payload["think"] = False
    return payload


def chat(model: str, messages: list[dict], *, schema: dict | None = None,
         num_predict: int = 600, timeout: float = 90) -> str:
    """One non-streaming chat request; returns the reply text."""
    if not model or "cloud" in model.lower():
        raise ValueError("Choose a downloaded local model")
    payload = {
        "model": model, "stream": False, "keep_alive": KEEP_ALIVE,
        "options": {"temperature": 0, "num_predict": num_predict},
        "messages": messages,
    }
    if schema is not None:
        payload["format"] = schema
    return _post_json(f"{OLLAMA_URL}/api/chat", _no_thinking(payload), timeout)["message"]["content"]


def warm(model: str) -> None:
    """Load the model in the background so the first question isn't slow."""
    def load():
        try:
            _post_json(f"{OLLAMA_URL}/api/generate", {"model": model, "keep_alive": KEEP_ALIVE}, 120)
        except Exception:
            pass  # A cold model still works, just slower.
    if model and "cloud" not in model.lower():
        threading.Thread(target=load, daemon=True).start()


def ask_ollama(
    description: str, model: str = OLLAMA_MODEL, url: str = OLLAMA_URL, timeout: float = 120
) -> Classification | None:
    """Return the model's classification, or None if anything goes wrong.

    None means "leave it Miscellaneous" - the app never crashes because of the LLM.
    """
    payload = {
        "model": model,
        "stream": False,
        "format": RESPONSE_SCHEMA,  # forces valid JSON in this exact shape
        "options": {"temperature": 0},  # same input -> same answer
        "keep_alive": KEEP_ALIVE,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": clean_description(description)},
        ],
    }
    try:
        reply = _post_json(f"{url}/api/chat", _no_thinking(payload), timeout)
        answer = json.loads(reply["message"]["content"])
        merchant = str(answer["merchant"]).strip()
        category, subcategory = answer["category"], answer["subcategory"]
    except Exception:
        return None

    if not merchant or category not in CHOICES or not is_valid(category, subcategory):
        return None
    return Classification(merchant, category, subcategory, "ollama")
