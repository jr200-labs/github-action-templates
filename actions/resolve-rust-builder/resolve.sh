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
if ! identity=$(curl --fail --silent --show-error --max-time 15 \
    --cacert /etc/release-staging-ca/ca.crt \
    "https://zot-ghcr.zot-cache.svc:5000/gat/releases/$tag") ||
   ! commit=$(jq -er --arg tag "$tag" 'select(.tag == $tag) | .commit | select(test("^[0-9a-f]{40}$"))' <<< "$identity"); then
  echo "::error::Zot could not establish the immutable GitHub release identity for $tag."
  exit 1
fi
repo=zot-ghcr.zot-cache.svc:5001/build-tools/gat/rust
if ! manifest=$(docker buildx imagetools inspect "$repo:release-$commit"); then
  echo "::error::The Rust builder for $tag ($commit) has not been published to Zot."
  exit 1
fi
digest=$(awk '$1 == "Digest:" {print $2}' <<< "$manifest")
[[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]]
echo "image=$repo@$digest" >> "$GITHUB_OUTPUT"
