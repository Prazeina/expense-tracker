from contextlib import closing
import sqlite3
import sys
from types import SimpleNamespace

from app import importer, settings
from start import prepare_demo


def test_demo_uses_disposable_ledger(tmp_path, monkeypatch):
    monkeypatch.setenv("EXPENSE_DB", str(tmp_path / "private.db"))
    monkeypatch.setenv("EXPENSE_SETTINGS", str(tmp_path / "private.json"))
    env = prepare_demo(tmp_path)
    assert not (tmp_path / "private.db").exists()
    assert not (tmp_path / "private.json").exists()
    assert not (tmp_path / "app/personal_rules.json").exists()
    with closing(sqlite3.connect(env["EXPENSE_DB"])) as db:
        assert db.execute("SELECT count(*), count(DISTINCT substr(date,1,7)) FROM transactions").fetchone() == (18, 2)


def test_people_are_configurable_without_changing_defaults(tmp_path):
    path = tmp_path / "settings.json"
    assert settings.load(path)["people"] == ["Me"]
    settings.remember_person("demo", "Taylor", path)
    assert settings.load(path)["people"] == ["Me", "Taylor"]
    assert settings.load(tmp_path / "new.json")["people"] == ["Me"]


def test_portable_trash(tmp_path, monkeypatch):
    moved = []
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setitem(sys.modules, "send2trash", SimpleNamespace(send2trash=moved.append))
    importer.move_to_trash(tmp_path / "sample.csv")
    assert moved == [str(tmp_path / "sample.csv")]


def test_household_savings_preference(monkeypatch):
    monkeypatch.setattr(settings, "load", lambda: {"amex_transfers_are_savings": True})
    assert importer.amex_savings("Transfer to Amex", 50, "checking").subcategory == "Savings"
    assert importer.amex_savings("Transfer from Amex", -50, "checking") is None
    assert importer.amex_savings("Transfer to Amex", 50, "credit_card") is None
    assert importer.amex_savings("Amex payment transfer", 50, "checking") is None
