#!/usr/bin/env bash
set -euo pipefail

if [[ ! -f Dockerfile ]] || ! grep -Fqx 'FROM ${GAT_RUST_BUILDER} AS ci-rust-inputs-prebuilt' Dockerfile; then
  exit 0
fi
if [[ "$GITHUB_REPOSITORY_OWNER" != whengas || "$RUNNER_ARCH" != X64 ]]; then
  echo "::error::The Zot Rust builder requires a WhenGas X64 runner."
  exit 1
fi
tag=$(yq -er .ref .github/.shared-config.yaml)
if [[ ! "$tag" =~ ^shared-v[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  echo "::error::The shared Rust builder requires an annotated GAT release pin."
  exit 1
fi
ci=$(yq -er '.jobs.ci.uses' .github/workflows/ci-docker.yaml)
if [[ "${ci##*@}" != "$tag" ]]; then
  echo "::error::The Docker CI workflow differs from the configured GAT release. Run scripts/sync-shared."
  exit 1
fi
publisher=.github/workflows/build-docker-image.yaml
if [[ -f "$publisher" ]]; then
  release=$(yq -er '.jobs.main.uses' "$publisher")
  if [[ "${release##*@}" != "$tag" ]]; then
    echo "::error::The Docker release workflow differs from the configured GAT release. Run scripts/sync-shared."
    exit 1
  fi
fi
response=$(curl --silent --show-error --max-time 10 --retry 2 --cacert /etc/release-staging-ca/ca.crt \
  --output /dev/null --write-out '%{http_code} %{header_json}' \
  --header "X-GAT-Ref: $tag" https://zot-ghcr.zot-cache.svc:5000/v2/)
case "${response%% *}" in
  200|401) ;;
  *) echo "::error::Zot mirror returned HTTP ${response%% *} while resolving the Rust builder."; exit 1 ;;
esac
if ! digest=$(jq -er '.["x-zot-gat-builder"] | select(length == 1) | .[0] | select(test("^sha256:[0-9a-f]{64}$"))' <<< "${response#* }"); then
  echo "::error::Zot has no reviewed Rust builder for $tag. Run the GAT trust workflow and wait for Flux."
  exit 1
fi
echo "image=zot-ghcr.zot-cache.svc:5001/build-tools/gat/rust@$digest" >> "$GITHUB_OUTPUT"
