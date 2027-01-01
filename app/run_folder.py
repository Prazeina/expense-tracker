"""Import every new statement in the statements folder from the terminal.

    .venv/bin/python -m app.run_folder              # uses the folder from settings
    .venv/bin/python -m app.run_folder statements/2026-11
    .venv/bin/python -m app.run_folder --no-llm     # skip Ollama

The first time an account is seen it asks whose it is, then remembers.
"""

import argparse

from app import db, llm, settings
from app.importer import KIND_LABELS, import_found, scan_folder


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folder", nargs="?", help="folder to scan (default: statements folder from settings)")
    parser.add_argument("--no-llm", action="store_true", help="don't ask Ollama about unknown merchants")
    args = parser.parse_args()

    import os
    from getpass import getpass
    os.umask(0o077)
    password = getpass("Existing database passphrase: ") if db.requires_password() else None
    conn = db.connect(password=password)
    cfg = settings.load()
    folder = args.folder or cfg["statements_dir"]
    use_llm = not args.no_llm and llm.is_available()
    if not args.no_llm and not use_llm:
        print("⚠️  Ollama isn't running - unknown merchants will stay Miscellaneous.")

    found = scan_folder(conn, folder)
    if not found:
        print(f"Nothing new in {folder}")
        return

    for f in found:
        if f.error:
            print(f"❌ {f.path.name}: {f.error}")
            continue
        person = f.person
        if not person:
            people = settings.load()["people"]
            print(f"\nNew account: {f.path.name} ({KIND_LABELS[f.kind]}, {f.month})")
            for i, p in enumerate(people, 1):
                print(f"  {i}. {p}")
            choice = input("Whose account is this? Number or a new name: ").strip()
            person = people[int(choice) - 1] if choice.isdigit() and 0 < int(choice) <= len(people) else choice or "Me"

        def progress(i, total, description):
            print(f"   🤖 {i}/{total} {description[:50]}")

        r = import_found(conn, f, person, use_llm=use_llm, progress=progress)
        print(f"✅ {r.month} · {r.person} · {KIND_LABELS[r.kind]} · {r.name}: "
              f"{r.added} added, {r.skipped} duplicates, {r.restored} manual edits restored, "
              f"{r.by_ollama} new Ollama rules, "
              f"{r.uncategorized} in Miscellaneous")


if __name__ == "__main__":
    main()
