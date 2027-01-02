"""Learn constrained PDF table layouts. Only local Python reads transaction values."""
import hashlib
import json
import os
from datetime import date
from decimal import Decimal
from itertools import product
from pathlib import Path
import re
import tempfile

from app import llm, settings
from app.parser import Statement, StatementError, Transaction

STORE = settings.SETTINGS_FILE.parent / "pdf_layouts.json"
OPTIONS = {
    "kind": {"checking": "Checking", "credit_card": "Credit card"},
    "date_order": {"MDY": "Month / day", "DMY": "Day / month", "YMD": "Year / month / day"},
    "amounts": {"negative": "Negative purchases", "positive": "Positive purchases",
                "debit_credit": "Debit then credit", "credit_debit": "Credit then debit"},
    "balance": {"no": "No balance column", "yes": "Last column is balance"},
}
SCHEMA = {"type": "object", "additionalProperties": False, "required": list(OPTIONS),
          "properties": {k: {"type": "string", "enum": list(v)} for k, v in OPTIONS.items()}}
DATE = r"(?:\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|\d{1,2}[-/.]\d{1,2}(?:[-/.](?:\d{4}|\d{2}))?)"
START = re.compile(rf"^({DATE})\s+")
CLOSE = re.compile(rf"(?i)\b(?:statement (?:date|ending|end date)|closing date|period end(?:ing)?|"
                   rf"through|to)\s*:?\s*({DATE})\b")
MONEY = re.compile(r"(?:\$[+-]?|[+-]?\$?)(?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2}")
LABELS = set("transaction trans date posted posting value description details payee merchant memo "
             "activity reference narration debit debits credit credits withdrawal withdrawals "
             "deposit deposits amount amounts payment payments balance running money in out charge "
             "charges purchase purchases spent received paid type".split())


def validate(plan):
    if (not isinstance(plan, dict) or plan.keys() != OPTIONS.keys()
            or any(not isinstance(plan[k], str) or plan[k] not in opts for k, opts in OPTIONS.items())):
        raise StatementError("Invalid layout. Try a different local model.")
    return plan


def _lines(text):
    return [" ".join(line.split()) for line in text.splitlines() if line.strip()]


def _header(line):
    tokens = re.findall("[a-z]+", line.lower())
    return ("date" in tokens or "posted" in tokens) and len(set(tokens) & LABELS) >= 3 and not START.match(line)


def _table(text):
    lines = _lines(text)
    if not lines:
        raise StatementError("No readable text. Use a text PDF or CSV.")
    header = next((i for i, line in enumerate(lines) if _header(line)), None)
    if header is None:
        raise StatementError("No transaction column headings found. Try a CSV.")
    before = lines[:header]
    issuer = next((line for line in before if re.search(r"\b(bank|credit union|financial)\b", line, re.I)),
                  before[0] if before else "")
    if not issuer or re.fullmatch(r"(?:account|monthly|credit card|checking)?\s*statement", issuer, re.I):
        raise StatementError("Missing issuer heading. Use a CSV to avoid mixing banks.")
    if any(START.match(line) and MONEY.fullmatch(line.split()[-1]) for line in before):
        raise StatementError("Possible transactions outside the table. Use a CSV.")
    heading = lines[header].lower()
    rows = []
    for line in lines[header + 1:]:
        if _header(line) and line.lower() != heading:
            raise StatementError("Multiple table layouts found. Use a CSV.")
        if START.match(line):
            rows.append(line)
        elif re.match(r"^\d{1,4}[-/.]\d|^(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d", line, re.I):
            raise StatementError("An unfamiliar date row was found. Use a CSV.")
    if not rows:
        raise StatementError("No single-line transactions with numeric dates found. Try a CSV.")
    account = re.search(r"\b(checking|credit card|savings)\b", " ".join(before), re.I)
    signature = re.sub(r"\d+", lambda m: "YYYY" if len(m[0]) == 4 else "#", START.match(rows[0])[1])
    identity = [issuer.casefold(), account[0].lower() if account else "", heading, signature]
    key = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    return key, heading, rows


def check_supported(text):
    _table(text)


def _shape(line):
    parts = []
    for token in line.split():
        if re.fullmatch(DATE, token):
            parts.append(re.sub(r"\d", "#", token))
        elif token.upper() in {"CR", "DR", "-"}:
            parts.append(token.upper())
        elif re.fullmatch(r"[-+$()\d,.]+(?:CR|DR)?", token, re.I) and "." in token:
            parts.append(re.sub(r"[\d,]+", "#", token.upper()))
        elif not parts or parts[-1] != "TEXT":
            parts.append("TEXT")
    return " ".join(parts[:12])


def suggest(text, model):
    _, heading, rows = _table(text)
    if not model or "cloud" in model.lower() or model not in llm.local_models():
        raise StatementError("Choose a downloaded Ollama model to learn this layout.")
    sample = {"columns": [w for w in re.findall("[a-z]+", heading) if w in LABELS][:20],
              "checking": bool(re.search(r"\bchecking\b", text, re.I)),
              "card": bool(re.search(r"\bcredit card\b", text, re.I)),
              "patterns": list(dict.fromkeys(_shape(line) for line in rows[:30]))[:6]}
    messages = [{"role": "system", "content":
                 "Infer a bank statement table layout. Return only the JSON layout. "
                 "Use YMD for a four-digit year first. Default to MDY for US statements. "
                 "For one signed amount use negative for checking withdrawals, positive for card purchases. "
                 "Use debit_credit or credit_debit only for two separate money columns excluding balance. "
                 "balance=yes only if the last field is a running balance."},
                {"role": "user", "content": json.dumps(sample)}]
    try:
        suggestion = validate(json.loads(llm.chat(model, messages, schema=SCHEMA, num_predict=180)))
    except StatementError:
        raise
    except Exception as exc:
        raise StatementError("Ollama couldn't suggest a layout. Retry or choose another model.") from exc

    # Keep AI choices only where the columns and local arithmetic permit them.
    columns = sample["columns"]
    if sample["checking"] != sample["card"]:
        suggestion["kind"] = "checking" if sample["checking"] else "credit_card"
    suggestion["balance"] = "yes" if columns[-1:] == ["balance"] else "no"
    if "amount" in columns and suggestion["amounts"] in ("debit_credit", "credit_debit"):
        suggestion["amounts"] = "negative" if suggestion["kind"] == "checking" else "positive"
    if "debit" in columns and "credit" in columns:
        suggestion["amounts"] = ("debit_credit" if columns.index("debit") < columns.index("credit")
                                 else "credit_debit")
    dates = [suggestion["date_order"], "MDY", "DMY", "YMD"]
    modes = [suggestion["amounts"], "negative", "positive", "debit_credit", "credit_debit"]
    for mode, order in product(dict.fromkeys(modes), dict.fromkeys(dates)):
        candidate = dict(suggestion, date_order=order, amounts=mode)
        try:
            parse(text, candidate)
        except StatementError:
            continue
        return candidate
    # Allow a human to correct the fields. Saving still requires a valid parse.
    return suggestion


def _date(token, order, closing=None):
    values = [int(v) for v in re.split("[-/.]", token)]
    if len(values) == 2:
        if not closing or order == "YMD":
            raise ValueError
        m, d = values if order == "MDY" else reversed(values)
        return date(closing.year - (m > closing.month), m, d)
    if (len(re.split("[-/.]", token)[0]) == 4) != (order == "YMD"):
        raise ValueError
    fields = dict(zip(order, values))
    return date(fields["Y"] + (2000 if fields["Y"] < 100 else 0), fields["M"], fields["D"])


def _money(raw):
    negative = raw.startswith("(") and raw.endswith(")")
    value = raw[1:-1] if negative else raw
    if len(value) > 20 or not MONEY.fullmatch(value):
        raise ValueError
    amount = Decimal(value.replace(",", "").replace("$", ""))
    if abs(amount) >= 10**12:
        raise ValueError
    return -abs(amount) if negative else amount


def _row(line, plan, closing):
    parts = line.split()
    day = _date(parts.pop(0), plan["date_order"], closing)
    if parts and re.fullmatch(DATE, parts[0]):
        _date(parts.pop(0), plan["date_order"], closing)  # posting date
    balance = _money(parts.pop()) if plan["balance"] == "yes" else None
    mode = plan["amounts"]
    if mode in ("credit_debit", "debit_credit"):
        pair = [Decimal(0) if s == "-" else _money(s) for s in parts[-2:]]
        if len(pair) != 2 or min(pair) != 0 or max(pair) <= 0:
            raise ValueError
        amount = (pair[0] - pair[1]) * (1 if mode == "debit_credit" else -1)
        del parts[-2:]
    else:
        marker = parts.pop().upper() if parts[-1].upper() in ("CR", "DR") else None
        raw = parts.pop()
        if raw.upper().endswith(("CR", "DR")):
            marker, raw = raw[-2:].upper(), raw[:-2]
        amount = _money(raw)
        if marker:
            amount = abs(amount) * (-1 if marker == "CR" else 1)
        elif mode == "negative":
            amount = -amount
    if not parts or MONEY.fullmatch(parts[-1].strip("()")) or parts[-1] in ("-", "$") or not any(
            c.isalpha() for c in " ".join(parts)):
        raise ValueError
    return Transaction(day, " ".join(parts), float(amount)), balance


def parse(text, plan):
    from app.pdf_parser import _last4
    validate(plan)
    _, heading, lines = _table(text)
    columns = re.findall("[a-z]+", heading)
    if (any(w in columns for w in ("debit", "debits", "withdrawals", "withdrawal"))
            and any(w in columns for w in ("credit", "credits", "deposits", "deposit"))
            and plan["amounts"] not in ("debit_credit", "credit_debit")):
        raise StatementError("Choose both debit and credit columns. If empty cells collapsed, use a CSV.")
    if columns[-1:] == ["balance"] and plan["balance"] != "yes":
        raise StatementError("The final balance column is required.")
    end = CLOSE.search(text.split(lines[0], 1)[0])
    try:
        closing = _date(end[1], plan["date_order"]) if end else None
    except ValueError as exc:
        raise StatementError("Check the statement closing date and date order.") from exc
    rows, balances = [], []
    for i, line in enumerate(lines, 1):
        try:
            row, balance = _row(line, plan, closing)
        except (IndexError, ValueError, OverflowError) as exc:
            raise StatementError(f"Cannot read transaction {i}. Check the columns and date order.") from exc
        rows.append(row)
        balances.append(balance)
    end_day = closing or max(r.date for r in rows)
    if any(r.date > end_day or (end_day - r.date).days > 370 for r in rows):
        raise StatementError("Transaction dates fall outside the expected period.")
    sign = -1 if plan["kind"] == "checking" else 1
    opening, final = (("opening|beginning", "ending|closing") if sign == -1 else ("previous", "new"))

    def summary(label):
        match = re.search(rf"(?im)^\s*(?:{label}) balance\s*:?\s*(\S+)\s*$", text)
        if match:
            try:
                return _money(match[1])
            except ValueError as exc:
                raise StatementError("Cannot verify a printed balance.") from exc

    initial, last = summary(opening), summary(final)
    changes = [sign * Decimal(str(row.amount)) for row in rows]
    if initial is not None and last is not None and initial + sum(changes) != last:
        raise StatementError("Opening and closing balances don't reconcile. Check the amounts.")
    if balances[0] is not None:
        def reconciles(indices):
            prior = initial
            for i in indices:
                if prior is not None and prior + changes[i] != balances[i]:
                    return False
                prior = balances[i]
            return last is None or prior == last
        indices = list(range(len(rows)))
        if not reconciles(indices) and not reconciles(indices[::-1]):
            raise StatementError("Running balances don't reconcile. Check the amounts.")
    return Statement(plan["kind"], end_day, rows, account_last4=_last4(text), learned_layout=True,
                     ending_balance=float(last) if last is not None and sign == -1 else None)


def _load():
    if not STORE.exists():
        return {}
    try:
        layouts = json.loads(STORE.read_text(encoding="utf-8"))
        if not isinstance(layouts, dict):
            raise ValueError
        for plan in layouts.values():
            validate(plan)
        return layouts
    except (OSError, ValueError) as exc:
        raise StatementError("Cannot read saved PDF layouts. Check the local layout file.") from exc


def save(text, plan):
    parse(text, plan)
    key, _, _ = _table(text)
    layouts = _load()
    layouts[key] = plan
    _write(layouts)


def forget(text):
    key, _, _ = _table(text)
    layouts = _load()
    layouts.pop(key, None)
    _write(layouts)


def _write(layouts):
    STORE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=STORE.parent, delete=False, mode="w", encoding="utf-8") as f:
        json.dump(layouts, f)
    os.replace(f.name, STORE)


def reuse(text):
    if not STORE.exists():
        return None
    key, _, _ = _table(text)
    plan = _load().get(key)
    return parse(text, plan) if plan else None
