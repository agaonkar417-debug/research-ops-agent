#!/usr/bin/env bash
# Offline demo: scripted model + real agent loop, MCP server, approval gate and tracer.
# Approvals are piped in so it runs unattended: "a" = always allow notebook__add_finding,
# "y" x5 for labels, "y" for the #104 comment, "n" + reason for the #105 comment, "y" for the report.
set -euo pipefail
cd "$(dirname "$0")/.."
DEMO=demo-output
rm -rf "$DEMO" && mkdir -p "$DEMO"
cp examples/demo_issues.json "$DEMO/issues.json"
export OPSAGENT_GITHUB_FIXTURE="$DEMO/issues.json"
printf 'a\ny\ny\ny\ny\ny\ny\nn\nsecurity details should not go on a public issue\ny\n' | \
  python -m opsagent.cli --trace-dir "$DEMO/traces" run \
    "Triage the open issues in acme/widgets: categorize, set severity, label them, flag duplicates, and write a triage report." \
    --mock examples/triage_demo.script.json --no-web \
    --workspace "$DEMO/workspace" --notebook "$DEMO/notebook.db"
echo
python -m opsagent.cli --trace-dir "$DEMO/traces" trace "$(ls "$DEMO/traces" | grep jsonl | tail -1 | sed 's/.jsonl//')"
