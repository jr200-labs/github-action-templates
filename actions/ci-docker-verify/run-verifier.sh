#!/usr/bin/env bash
set -euo pipefail

if [[ "${GAT_HOSTED_ARTIFACT:-}" == true ]]; then
    export GAT_BAZEL_CACHE_WRITE_POLICY=false GAT_BAZEL_REMOTE_CACHE=false
    unset GAT_BAZEL_CACHE_READ_RC BAZEL_CACHE_AUTHORIZATION GAT_DOCKER_STAGING_REGISTRY
fi
if [[ "${GAT_RUST_CI:-}" == true && "${GITHUB_REF:-}" == "${GAT_DEFAULT_BRANCH_REF:-}" &&
      ( "${GITHUB_EVENT_NAME:-}" == push || "${GITHUB_EVENT_NAME:-}" == workflow_dispatch ) &&
      "${GAT_BAZEL_CACHE_WRITE_POLICY:-}" != false &&
      ( "${GAT_BAZEL_REMOTE_CACHE:-}" != true || -z "${BAZEL_CACHE_AUTHORIZATION:-}" ) ]]; then
    echo "::error::Rust cache writer requires the runner cache config and protected writer authorization."
    exit 1
fi
unset GAT_BAZEL_CACHE_WRITE_RC
if [[ -n "${BAZEL_CACHE_AUTHORIZATION:-}" &&
      "${GAT_BAZEL_REMOTE_CACHE:-}" == true &&
      "${GAT_BAZEL_CACHE_WRITE_POLICY:-}" != false &&
      "${GITHUB_REF:-}" == "${GAT_DEFAULT_BRANCH_REF:-}" &&
      ( "${GITHUB_EVENT_NAME:-}" == push || "${GITHUB_EVENT_NAME:-}" == workflow_dispatch ) ]]; then
    # Limit the header to tokens and spaces so it cannot add bazelrc options.
    if [[ ! "$BAZEL_CACHE_AUTHORIZATION" =~ ^[A-Za-z0-9._~+/=-]+(\ [A-Za-z0-9._~+/=-]+)*$ ]]; then
        echo "::error::Invalid Bazel cache authorization header"
        exit 1
    fi
    GAT_BAZEL_CACHE_WRITE_RC=$(mktemp "${RUNNER_TEMP:?}/gat-bazel-cache-writer.XXXXXXXX")
    trap 'rm -f -- "$GAT_BAZEL_CACHE_WRITE_RC"' EXIT
    cat "${GAT_BAZEL_CACHE_READ_RC:-/etc/bazel-cache/remote.bazelrc}" > "$GAT_BAZEL_CACHE_WRITE_RC"
    printf '\nbuild --remote_cache_header="Authorization=%s"\nbuild --remote_upload_local_results=true\n' \
        "$BAZEL_CACHE_AUTHORIZATION" >> "$GAT_BAZEL_CACHE_WRITE_RC"
    export GAT_BAZEL_CACHE_WRITE_RC
    echo 'Bazel cache policy: remote read/write for protected default-branch build.' >&2
elif [[ "${GAT_BAZEL_REMOTE_CACHE:-}" == true ]]; then
    if [[ "${GITHUB_REF:-}" != "${GAT_DEFAULT_BRANCH_REF:-}" ||
            ( "${GITHUB_EVENT_NAME:-}" != push && "${GITHUB_EVENT_NAME:-}" != workflow_dispatch ) ]]; then
        reason='outside protected default-branch build'
    elif [[ "${GAT_BAZEL_CACHE_WRITE_POLICY:-}" == false ]]; then
        reason='uploads disabled by BAZEL_CACHE_WRITE'
    else
        reason='protected writer credential unavailable'
    fi
    printf 'Bazel cache policy: remote read-only (%s).\n' "$reason" >&2
elif [[ "${GAT_BAZEL_DISK_CACHE:-}" == true ]]; then
    echo 'Bazel cache policy: Docker disk cache; runner remote cache unavailable.' >&2
else
    echo 'Bazel cache policy: no runner remote or Docker disk cache selected.' >&2
fi

unset BAZEL_CACHE_AUTHORIZATION
python3 .shared/check-docker-images.py
