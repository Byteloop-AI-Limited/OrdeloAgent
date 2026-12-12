#!/usr/bin/env bash
# G2 only: rebuild a local throwaway database using a privately saved snapshot.
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
if [[ -x "$root/.venv/bin/python" ]]; then
    python="$root/.venv/bin/python"
else
    python=python3
fi
exec "$python" "$root/scripts/restaurant_mode/rehearse.py" "$@"
