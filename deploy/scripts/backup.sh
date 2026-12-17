#!/bin/sh
set -eu

script_dir=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
if [ -d "$script_dir/../../backend/app" ]; then
    backend=$(CDPATH='' cd -- "$script_dir/../../backend" && pwd)
elif [ -d /app/app ]; then
    backend=/app
else
    echo "Cannot locate backend directory" >&2
    exit 1
fi
cd "$backend"
if [ "${1:-}" = "purge" ]; then
    exec "${PYTHON:-python3}" -m app.modules.backup "$@"
fi
exec "${PYTHON:-python3}" -m app.modules.backup backup "$@"
