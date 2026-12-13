#!/usr/bin/env bash
set -euo pipefail

unset GAT_BAZEL_CACHE_WRITE_RC
if [[ -n "${BAZEL_CACHE_AUTHORIZATION:-}" &&
      "${GAT_BAZEL_REMOTE_CACHE:-}" == true &&
      "${GAT_DOCKER_SEED_MODE:-}" == read &&
      "${GITHUB_REF:-}" == "${GAT_DEFAULT_BRANCH_REF:-}" &&
      ( "${GITHUB_EVENT_NAME:-}" == push || "${GITHUB_EVENT_NAME:-}" == workflow_dispatch ) ]]; then
    # Limit the header to tokens and spaces so it cannot add bazelrc options.
    if [[ ! "$BAZEL_CACHE_AUTHORIZATION" =~ ^[A-Za-z0-9._~+/=-]+(\ [A-Za-z0-9._~+/=-]+)*$ ]]; then
        echo "::error::Invalid Bazel cache authorization header"
        exit 1
    fi
    GAT_BAZEL_CACHE_WRITE_RC=$(mktemp "${RUNNER_TEMP:?}/gat-bazel-cache-writer.XXXXXXXX")
    trap 'rm -f -- "$GAT_BAZEL_CACHE_WRITE_RC"' EXIT
    cat /etc/bazel-cache/remote.bazelrc > "$GAT_BAZEL_CACHE_WRITE_RC"
    printf '\nbuild --remote_cache_header="Authorization=%s"\nbuild --remote_upload_local_results=true\n' \
        "$BAZEL_CACHE_AUTHORIZATION" >> "$GAT_BAZEL_CACHE_WRITE_RC"
    export GAT_BAZEL_CACHE_WRITE_RC
fi

unset BAZEL_CACHE_AUTHORIZATION
python3 .shared/check-docker-images.py
