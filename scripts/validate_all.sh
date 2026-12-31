#!/bin/sh
# Validate every plugin directory in this repo with the same gate catalog CI runs.
# Needs an Eva CLI: `eva` on PATH, or set EVA=/path/to/eva
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
EVA=${EVA:-eva}
status=0

for dir in "$root"/plugins/*/; do
    name=$(basename "$dir")
    echo "== $name"
    if ! "$EVA" plugins validate "$dir" --require-sdk; then
        status=1
    fi
done

if [ "$status" -eq 0 ]; then
    echo "All plugins validated."
fi
exit "$status"
