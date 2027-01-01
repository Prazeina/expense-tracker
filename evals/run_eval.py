"""How often does the chat model plan a question correctly?

Sends each question in cases.jsonl (with its earlier turns) through the same
questions.interpret() the app uses, and compares the planned steps with the
expected ones. Only the fields listed under "expect" are checked. No ledger
data is involved: the questions and the expected plans are made up.

Run from the project folder, with Ollama running:
    .venv/bin/python -m evals.run_eval                       # the Ask AI model
    .venv/bin/python -m evals.run_eval --model qwen3:8b      # try another model
    .venv/bin/python -m evals.run_eval --only 70-89 -v       # a few cases, with details
"""
import argparse
import json
import time
from datetime import date
from pathlib import Path

from app import llm, questions, settings
from app.expense_tools import QuestionError, make_step

HERE = Path(__file__).parent
TODAY = date(2026, 12, 15)  # the dates in cases.jsonl are relative to this day
PEOPLE = ["Me", "Partner", "Joint"]
NAMES = ("merchant", "new_merchant")


def same(key, expected, actual):
    if key in NAMES:
        return str(actual).casefold() == str(expected).casefold()
    if isinstance(expected, list):
        fold = lambda values: sorted(str(v).casefold() for v in values)
        return isinstance(actual, list) and fold(actual) == fold(expected)
    return actual == expected


def mistakes(expected: list[dict], actual: list[dict]) -> list[str]:
    if len(expected) != len(actual):
        return [f"{len(actual)} steps instead of {len(expected)}"]
    return [f"step {i + 1} {key}: {step.get(key)!r} instead of {value!r}"
            for i, (want, step) in enumerate(zip(expected, actual))
            for key, value in want.items() if not same(key, value, step.get(key))]


def kind(case):
    return "follow-up" if case.get("context") else "multi-step" if len(case["expect"]) > 1 else "single"


def run_case(case, model):
    context = [(turn["q"], [make_step(**s) for s in turn["steps"]]) for turn in case.get("context", [])]
    started = time.monotonic()
    try:
        steps = questions.interpret(case["q"], context, people=PEOPLE, today=TODAY, model=model)
        problems = mistakes(case["expect"], steps)
    except QuestionError as error:
        steps, problems = None, [f"error: {error}"]
    return steps, problems, time.monotonic() - started


def pick(cases, only):
    if not only:
        return list(enumerate(cases, 1))
    low, _, high = only.partition("-")
    return [(n, c) for n, c in enumerate(cases, 1) if int(low) <= n <= int(high or low)]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--model", help="an Ollama model on this computer (default: the Ask AI model)")
    parser.add_argument("--cases", default=HERE / "cases.jsonl", type=Path)
    parser.add_argument("--only", help="case numbers, e.g. 12 or 70-89")
    parser.add_argument("-v", "--verbose", action="store_true", help="print the planned steps of failures")
    args = parser.parse_args()

    installed = llm.local_models()
    model = args.model or llm.chat_model(settings.load().get("chat_model", ""), installed)
    if model not in installed:
        raise SystemExit(f"{model or 'No model'} isn't installed. Installed: {', '.join(installed) or 'none'}")
    cases = [json.loads(line) for line in args.cases.read_text().splitlines() if line.strip()]
    print(f"Model {model} · {len(cases)} cases · today = {TODAY}\n")

    results, by_kind = [], {}
    for number, case in pick(cases, args.only):
        steps, problems, seconds = run_case(case, model)
        ok = not problems
        by_kind.setdefault(kind(case), []).append(ok)
        results.append(dict(number=number, q=case["q"], ok=ok, problems=problems, seconds=round(seconds, 2),
                            steps=steps))
        print(f"{'✓' if ok else '✗'} {number:3d} {seconds:5.1f}s  {case['q']}")
        for problem in problems:
            print(f"           {problem}")
        if problems and args.verbose and steps:
            print(f"           planned: {json.dumps([questions.compact(s) for s in steps])}")

    passed = sum(r["ok"] for r in results)
    print(f"\n{passed}/{len(results)} correct ({passed / len(results):.0%})")
    for name, oks in sorted(by_kind.items()):
        print(f"  {name:10s} {sum(oks)}/{len(oks)}")
    print(f"  median time {sorted(r['seconds'] for r in results)[len(results) // 2]:.1f}s")
    out = HERE / "results" / f"{model.replace(':', '_').replace('/', '_')}-{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(dict(model=model, today=str(TODAY), passed=passed, total=len(results),
                                   results=results), indent=1))
    print(f"  saved {out.relative_to(HERE.parent)}")


if __name__ == "__main__":
    main()
