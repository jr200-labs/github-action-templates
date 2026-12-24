#!/usr/bin/env bash
set -euo pipefail
args=(.github/workflows)
if [ -f .github/runner-policy.json ]; then
  args+=(--policy .github/runner-policy.json)
fi
./_gha_templates/scripts/lint-workflow-runners.sh "${args[@]}"
