#!/usr/bin/env bash
# Copy the Aegis live trader and Strategy Studio into adapters/aegis. Usage: tools/sync-aegis.sh ../aegis
set -euo pipefail
repo="${1:-../aegis}"
rev="$(git -C "$repo" rev-parse --short HEAD)"
here="$(dirname "$0")/../adapters/aegis"
note() { echo "# Vendored from vadzimchudzin/aegis python/aegis_lab/$1 @ $rev. Edit it there and run tools/sync-aegis.sh."; }
for f in __init__.py sleeves.py broker.py engine.py __main__.py; do
  { note "live/$f"; sed 's/python -m aegis_lab.live/python -m aegis_live/; s/from \.\.studio\./from aegis_studio./' "$repo/python/aegis_lab/live/$f"; } > "$here/aegis_live/$f"
done
mkdir -p "$here/aegis_studio" "$here/strategies"
for f in __init__.py __main__.py spec.py backtest.py; do
  { note "studio/$f"; sed 's/from \.\.live\./from aegis_live./; s/python -m aegis_lab.studio/python -m aegis_studio/' "$repo/python/aegis_lab/studio/$f"; } > "$here/aegis_studio/$f"
done
mkdir -p "$here/aegis_agents"
for f in __init__.py llm.py memory.py operator.py repair.py __main__.py; do
  { note "agents/$f"; sed 's/from \.\.live\./from aegis_live./; s/python -m aegis_lab.agents/python -m aegis_agents/' "$repo/python/aegis_lab/agents/$f"; } > "$here/aegis_agents/$f"
done
rm -f "$here"/strategies/*.json && cp "$repo"/strategies/*.json "$here/strategies/"
mkdir -p "$here/tests" && cp "$repo"/python/tests/{test_live.py,test_live_hardening.py,test_studio.py,test_agents.py} "$here/tests/"
sed -i 's/aegis_lab\.live/aegis_live/g; s/aegis_lab\.studio/aegis_studio/g; s/aegis_lab\.agents/aegis_agents/g; s/from tests\.test_live /from test_live /' "$here"/tests/*.py
sed -i 's|ROOT = pathlib.Path(__file__).resolve().parents\[2\]|ROOT = pathlib.Path(__file__).resolve().parents[1]|' "$here/tests/test_studio.py"
echo "synced $rev"
