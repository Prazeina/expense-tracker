#!/bin/sh
set -eu
cd "$(dirname "$0")"
exec sh "./Start Expense Tracker.command" "$@"
