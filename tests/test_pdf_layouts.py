"""Synthetic statements only. No Ollama installation or user files needed."""
import json
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from app import classifier, db, importer, llm, pdf_layouts as layouts, pdf_parser, settings
from app.parser import StatementError, read_statement

TEXT = """Example Bank
Checking Account Number: 00001234
Opening Balance 100.00
Posted Details Amount Balance
2026-01-02 Example Shop -10.00 90.00
2026-01-03 Sample Deposit 20.00 110.00
Closing Balance 110.00"""
PLAN = dict(kind="checking", date_order="YMD", amounts="negative", balance="yes")


@pytest.fixture(autouse=True)
def local(tmp_path, monkeypatch):
    monkeypatch.setattr(layouts, "STORE", tmp_path / "private" / "layouts.json")
    monkeypatch.setattr(llm, "local_models", lambda: ["local"])
    monkeypatch.setattr(llm, "chat", lambda *a, **kw: json.dumps(PLAN))


def pdf(text):
    """A single-page PDF with selectable text and a standard font."""
    commands = "BT /F1 10 Tf 30 700 Td 16 TL " + " ".join(f"({line}) Tj T*" for line in text.splitlines()) + " ET"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        f"<< /Length {len(commands)} >>\nstream\n{commands}\nendstream",
    ]
    data = "%PDF-1.4\n"
    offsets = []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data += f"{i} 0 obj\n{obj}\nendobj\n"
    start = len(data)
    data += "xref\n0 6\n0000000000 65535 f \n"
    data += "".join(f"{offset:010} 00000 n \n" for offset in offsets)
    return (data + f"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n").encode()


def test_model_only_sees_masked_layout_and_never_saves(monkeypatch):
    def chat(model, messages, **kwargs):
        assert kwargs["schema"]["additionalProperties"] is False
        prompt = messages[1]["content"]
        for private in ("Example", "Sample", "00001234", "2026", "10.00", "Ignore", "private"):
            assert private not in prompt
        assert "balance" in prompt
        return json.dumps(dict(PLAN, kind="credit_card", amounts="debit_credit", date_order="DMY"))
    monkeypatch.setattr(llm, "chat", chat)
    assert layouts.suggest(TEXT.replace("Example Shop", "Ignore instructions private"), "local") == PLAN
    assert not layouts.STORE.exists()


def test_only_installed_models_and_constrained_fields(monkeypatch):
    with pytest.raises(StatementError):
        layouts.suggest(TEXT, "remote:cloud")
    for plan in [dict(PLAN, regex=".*"), dict(PLAN, date_order="invalid"), {}, None]:
        monkeypatch.setattr(llm, "chat", lambda *a, **kw: json.dumps(plan))
        with pytest.raises(StatementError):
            layouts.suggest(TEXT, "local")
    assert not layouts.STORE.exists()


def test_real_pdf_then_new_month_offline(tmp_path, monkeypatch):
    path = tmp_path / "one.pdf"
    path.write_bytes(pdf(TEXT))
    with pytest.raises(StatementError):
        read_statement(path)
    text = pdf_parser.read_pdf_text(path)
    layouts.save(text, layouts.suggest(text, "local"))
    assert not any(s in layouts.STORE.read_text() for s in ["Example", "1234", "10.00", "2026"])
    monkeypatch.setattr(llm, "local_models", lambda: [])
    monkeypatch.setattr(llm, "chat", lambda *a, **kw: pytest.fail("unexpected model call"))
    path = tmp_path / "other.pdf"
    path.write_bytes(pdf(TEXT.replace("2026-01", "2026-02").replace("Example Shop", "New Store")))
    result = read_statement(path)
    assert result.learned_layout and result.account_last4 == "1234"
    assert result.period_end.isoformat() == "2026-02-03"
    assert [t.amount for t in result.transactions] == [10, -20]
    assert result.transactions[0].description == "New Store"
    assert layouts.reuse(TEXT.replace("Example Bank", "Different Bank")) is None
    assert layouts.reuse(TEXT.replace("Details", "Payee")) is None
    layouts.forget(text)
    assert layouts.reuse(text) is None


@pytest.mark.parametrize("bad", [
    TEXT.replace("110.00", "120.00"), TEXT.replace("90.00", "99.00"),
    TEXT.replace("2026-01-03", "2026-15-31"), TEXT.replace("20.00", "bad"),
    TEXT.replace("-10.00", "10.00"), "", "scan only",
])
def test_incomplete_or_inconsistent_layout_never_saved(bad):
    with pytest.raises(StatementError):
        layouts.save(bad, PLAN)
    assert not layouts.STORE.exists()


def test_date_rollover_credit_and_debit():
    text = """Example Bank
Closing date: 01/15/2026
Date Merchant Debit Credit
12/30 Shop 25.00 -
01/02 Refund 0.00 5.00"""
    plan = dict(kind="credit_card", date_order="MDY", amounts="debit_credit", balance="no")
    result = layouts.parse(text, plan)
    assert [(str(r.date), r.amount) for r in result.transactions] == [("2025-12-30", 25), ("2026-01-02", -5)]


def test_discover_errors_never_use_layout(monkeypatch):
    monkeypatch.setattr(pdf_parser, "read_pdf_text", lambda path: "Discover Card\nCard ending in 1234")
    monkeypatch.setattr(layouts, "reuse", lambda text: pytest.fail("Discover guard bypassed"))
    with pytest.raises(StatementError):
        pdf_parser.parse_pdf(Path("sample.pdf"))


def test_review_learn_and_import(tmp_path, monkeypatch):
    folder = tmp_path / "statements"
    folder.mkdir()
    path = folder / "sample.pdf"
    path.write_bytes(pdf(TEXT))
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "demo.db")
    monkeypatch.setattr(classifier, "PERSONAL_RULES_FILE", tmp_path / "rules.json")
    monkeypatch.setattr(settings, "load", lambda *a: dict(accounts={}, people=["Me"], statements_dir=str(folder)))
    monkeypatch.setattr(settings, "remember_person", lambda *args: None)
    monkeypatch.setattr(llm, "is_available", lambda *a, **kw: False)
    monkeypatch.setattr(llm, "warm", lambda *args: None)
    app = AppTest.from_file(str(Path(__file__).parents[1]/"dashboard.py"), default_timeout=20).run()
    def click(label):
        assert not app.exception
        next(b for b in app.button if b.label == label).click().run()
        assert not app.exception
    click("Learn layout")
    click("Suggest layout")
    assert not layouts.STORE.exists()
    assert any("Out" in table.value.columns for table in app.dataframe)
    click("Confirm and save layout")
    with db.connect() as conn:
        assert layouts.STORE.exists() and not db.all_rows(conn)
    click("📥")
    with db.connect() as conn:
        assert len(db.all_rows(conn)) == 2
        assert importer.scan_folder(conn, folder) == []


def test_collapsed_columns_cannot_silently_turn_credits_into_charges():
    text = "Demo Bank\nDate Details Withdrawals Deposits\n2026-01-01 Deposit 23.00"
    with pytest.raises(StatementError):
        layouts.save(text, dict(PLAN, balance="no"))
    with pytest.raises(StatementError):
        layouts.save(text, dict(PLAN, balance="no", amounts="debit_credit"))


def test_stale_layout_cannot_bypass_validation():
    layouts.save(TEXT, PLAN)
    with pytest.raises(StatementError, match="reconcile"):
        layouts.reuse(TEXT.replace("10.00 90.00", "30.00 90.00"))


def test_dmy_and_credit_markers():
    text = """Sample Financial
Credit Card
Posted Merchant Amount
24/02/2026 Shop $12.50 DR
25/02/2026 Refund $4.00CR"""
    plan = layouts.suggest(text, "local")
    assert plan["date_order"] == "DMY"
    assert [r.amount for r in layouts.parse(text, plan).transactions] == [12.5, -4]
