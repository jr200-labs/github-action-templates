#!/usr/bin/env bash
set -euo pipefail

if [[ ! -f Dockerfile ]] || ! grep -Fqx 'FROM ${GAT_RUST_BUILDER} AS ci-rust-inputs-prebuilt' Dockerfile; then
  exit 0
fi
if [[ "$RUNNER_ARCH" != X64 ]]; then
  echo "::error::The shared Rust builder requires an X64 runner."
  exit 1
fi
tag=$(yq -er .ref .github/.shared-config.yaml)
workflow_ref="$tag"
case "$tag" in
  org-channel-[123])
    tag=$(yq -er '."caller-ref"' .github/.shared-config.yaml)
    # The builder follows the generated toolchain snapshot even when Docker follows a channel.
    if ! yq -e '."docker-use-channel" == true' .github/.shared-config.yaml >/dev/null 2>&1; then
      workflow_ref="$tag"
    fi
    ;;
esac
if [[ ! "$tag" =~ ^shared-v[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  echo "::error::The shared Rust builder requires an annotated GAT release pin."
  exit 1
fi
ci=$(yq -er '.jobs.ci.uses' .github/workflows/ci-docker.yaml)
if [[ "${ci##*@}" != "$workflow_ref" ]]; then
  echo "::error::The Docker CI workflow must use $workflow_ref. Run scripts/sync-shared."
  exit 1
fi
publisher=.github/workflows/build-docker-image.yaml
if [[ -f "$publisher" ]]; then
  release=$(yq -er '.jobs.main.uses' "$publisher")
  if [[ "${release##*@}" != "$workflow_ref" ]]; then
    echo "::error::The Docker release workflow must use $workflow_ref. Run scripts/sync-shared."
    exit 1
  fi
fi
source=jr200-labs/github-action-templates
registry=${GAT_RUST_BUILDER_REGISTRY:-ghcr.io}
if [[ ! "$registry" =~ ^[a-z0-9]+([.-][a-z0-9]+)*(:[0-9]{1,5})?$ ]]; then
  echo "::error::The Rust builder registry must be a hostname with an optional port."
  exit 1
fi

auth=()
if [[ -n "${GAT_RELEASE_TOKEN:-}" ]]; then
  auth=(--header "Authorization: Bearer $GAT_RELEASE_TOKEN")
fi
api="https://api.github.com/repos/$source"
if ! release=$(curl -fsS --max-time 15 "${auth[@]}" "$api/releases/tags/$tag") ||
   ! jq -e --arg tag "$tag" '
      .tag_name == $tag and .immutable == true and .draft == false
      and .prerelease == false and .author.id == 273732104
      and any(.assets[]; .name == "rust-builder.json" and .state == "uploaded")
   ' <<< "$release" >/dev/null; then
  echo "::error::Cannot verify an immutable GAT release with a Rust builder for $tag."
  exit 1
fi

refs=$(timeout 20s git ls-remote --exit-code --tags "https://github.com/$source.git" "refs/tags/$tag^{}")
commit=$(awk '{print $1}' <<< "$refs")
[[ "$commit" =~ ^[0-9a-f]{40}$ ]]
receipt=$(curl --fail --silent --show-error --location --proto-redir '=https' --max-time 20 \
  "https://github.com/$source/releases/download/$tag/rust-builder.json")
repo=jr200-labs/gat-rust-builder
if ! image=$(jq -er --arg tag "$tag" --arg commit "$commit" --arg repo "ghcr.io/$repo@" '
    select(.tag == $tag and .commit == $commit and .platform == "linux/amd64")
    | .image | select(startswith($repo))
    | ltrimstr($repo) | select(test("^sha256:[0-9a-f]{64}$"))
  ' <<< "$receipt"); then
  echo "::error::Invalid Rust builder digest or release identity for $tag."
  exit 1
fi
echo "image=$registry/$repo@$image" >> "$GITHUB_OUTPUT"
