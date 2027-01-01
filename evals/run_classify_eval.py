"""How well does a model sort merchants it has no rule for?

Uses your own ledger as the answer key: every spending transaction whose label
came from a rule (yours or the built-in ones) is sent to the model as raw
statement text, with the rules hidden, exactly as during import. Labels the
model guessed earlier ("ollama") and unknown rows are left out.

Everything stays on this computer. Results, which include statement text,
are written to evals/results/ (git-ignored).

    .venv/bin/python -m evals.run_classify_eval --model gemma4:12b-it-qat
"""
import argparse
import getpass
import json
import time
from pathlib import Path

from app import db, llm

HERE = Path(__file__).parent


def labelled_rows(conn):
    rows = conn.execute(
        """SELECT description, category, subcategory, COUNT(*) AS n FROM transactions
           WHERE source = 'rule' GROUP BY description ORDER BY description""").fetchall()
    return [dict(r) for r in rows if r["category"] in llm.CHOICES]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--model", default=llm.OLLAMA_MODEL)
    parser.add_argument("-v", "--verbose", action="store_true", help="print every disagreement")
    args = parser.parse_args()
    if args.model not in llm.local_models():
        raise SystemExit(f"{args.model} isn't installed.")
    password = getpass.getpass("Tracker passphrase: ") if db.requires_password() else None
    with db.connect(password=password) as conn:
        cases = labelled_rows(conn)
    print(f"Model {args.model} · {len(cases)} labelled descriptions\n")

    results, times = [], []
    for case in cases:
        started = time.monotonic()
        guess = llm.ask_ollama(case["description"], model=args.model)
        times.append(time.monotonic() - started)
        got = (guess.category, guess.subcategory) if guess else ("(no answer)", "")
        results.append(dict(case, model_category=got[0], model_subcategory=got[1],
                            model_merchant=guess.merchant if guess else "",
                            category_ok=got[0] == case["category"],
                            subcategory_ok=got == (case["category"], case["subcategory"])))
        if args.verbose and not results[-1]["subcategory_ok"]:
            print(f"✗ {case['description'][:45]:45s} {case['category']} › {case['subcategory']}"
                  f"  ←  {got[0]} › {got[1]}")

    n = len(results)
    category = sum(r["category_ok"] for r in results)
    sub = sum(r["subcategory_ok"] for r in results)
    print(f"\nCategory right    {category}/{n} ({category / n:.0%})")
    print(f"Subcategory right {sub}/{n} ({sub / n:.0%})")
    print(f"Median time       {sorted(times)[n // 2]:.1f}s (first call {times[0]:.1f}s, includes loading)")
    out = HERE / "results" / f"classify-{args.model.replace(':', '_')}-{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(dict(model=args.model, category=category, subcategory=sub, total=n,
                                   results=results), indent=1))
    print(f"Saved {out.relative_to(HERE.parent)}")


if __name__ == "__main__":
    main()
