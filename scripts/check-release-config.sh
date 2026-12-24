#!/usr/bin/env bash
set -euo pipefail
test -f release-please-config.json
bash _gha_templates/shared/lint-release-please-config.sh release-please-config.json
