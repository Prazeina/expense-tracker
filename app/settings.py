"""Small JSON settings in data/settings.json (git-ignored).

- statements_dir: the folder with month subfolders (can later point into Google Drive)
- people:         names to choose from when assigning an account
- accounts:       which person each account belongs to, remembered after the first import
"""

from copy import deepcopy
import json
import os
from pathlib import Path

ROOT = Path(__file__).parent.parent
SETTINGS_FILE = Path(os.environ.get("EXPENSE_SETTINGS", ROOT / "data" / "settings.json"))

DEFAULTS = {
    "statements_dir": str(ROOT / "statements"),
    "people": ["Me"],
    "accounts": {},  # account_key -> person
}


def load(path: Path = SETTINGS_FILE) -> dict:
    data = deepcopy(DEFAULTS)
    if Path(path).exists():
        data.update(json.loads(Path(path).read_text()))
    return data


def save(data: dict, path: Path = SETTINGS_FILE) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(data, indent=2))


def person_for(account_key: str, path: Path = SETTINGS_FILE) -> str | None:
    return load(path)["accounts"].get(account_key)


def remember_person(account_key: str, person: str, path: Path = SETTINGS_FILE) -> None:
    data = load(path)
    data["accounts"][account_key] = person
    if person not in data["people"]:
        data["people"].append(person)
    save(data, path)
