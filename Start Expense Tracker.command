#!/bin/sh
set -eu
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
    echo "Complete the Python setup in README.md first."
    exit 1
fi
exec .venv/bin/python start.py "$@"
