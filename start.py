"""Launch the tracker or a temporary copy with synthetic statements."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent


def prepare_demo(folder):
    # Copy only application code and the synthetic CSV, never user settings or rules.
    for name in ("app", ".streamlit", "statements"):
        (folder / name).mkdir()
    for name in ("dashboard.py", ".streamlit/config.toml", "app/rules.json"):
        shutil.copyfile(ROOT / name, folder / name)
    for module in (ROOT / "app").glob("*.py"):
        shutil.copyfile(module, folder / "app" / module.name)
    shutil.copyfile(ROOT / "demo/checking.csv", folder / "statements/checking.csv")
    env = dict(os.environ, EXPENSE_DEMO="1", EXPENSE_DB=str(folder / "data/demo.db"),
               EXPENSE_SETTINGS=str(folder / "data/settings.json"))
    env.pop("PYTHONPATH", None)
    env["PYTHONUTF8"] = "1"
    subprocess.run([sys.executable, "-m", "app.run_folder", "--no-llm"],
                   cwd=folder, env=env, input="1\n", text=True, check=True)
    return env


def serve(folder, env, port):
    return subprocess.call([sys.executable, "-m", "streamlit", "run", "dashboard.py",
                            "--server.address=localhost", f"--server.port={port}",
                            "--server.headless=false"], cwd=folder, env=env)


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--demo", action="store_true", help="Use disposable demo data on port 8502")
    options = args.parse_args()
    os.umask(0o077)
    if options.demo:
        with tempfile.TemporaryDirectory(prefix="expense-demo-") as tmp:
            folder = Path(tmp)
            return serve(folder, prepare_demo(folder), 8502)
    return serve(ROOT, dict(os.environ, EXPENSE_DEMO="0"), 8501)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        pass
