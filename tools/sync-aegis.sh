#!/usr/bin/env bash
# Copy the Aegis live trader into adapters/aegis/aegis_live. Usage: tools/sync-aegis.sh ../aegis
set -euo pipefail
src="${1:-../aegis}/python/aegis_lab/live"
rev="$(git -C "${1:-../aegis}" rev-parse --short HEAD)"
dst="$(dirname "$0")/../adapters/aegis/aegis_live"
for f in __init__.py sleeves.py broker.py engine.py __main__.py; do
  { echo "# Vendored from vadzimchudzin/aegis python/aegis_lab/live/$f @ $rev. Edit it there and run tools/sync-aegis.sh."
    sed 's/python -m aegis_lab.live/python -m aegis_live/' "$src/$f"; } > "$dst/$f"
done
mkdir -p "$dst/../tests" && cp "${1:-../aegis}/python/tests/test_live.py" "${1:-../aegis}/python/tests/test_live_hardening.py" "$dst/../tests/"
sed -i 's/aegis_lab\.live/aegis_live/g; s/from tests\.test_live /from test_live /' "$dst"/../tests/*.py
echo "synced $rev"
