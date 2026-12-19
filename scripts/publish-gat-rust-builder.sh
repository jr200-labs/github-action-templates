#!/usr/bin/env bash
set -euo pipefail

commit=${1:?Expected a release commit}
tag=${2:?Expected a release tag}
receipt=${3:?Expected a release asset path}
[[ "$commit" =~ ^[0-9a-f]{40}$ && "$tag" =~ ^shared-v[0-9]+\.[0-9]+\.[0-9]+$ ]]

repo=ghcr.io/jr200-labs/gat-rust-builder
platform=linux/amd64
inputs=(
  builders/rust
  consumers/files/.shared/install-ci-bazel.sh
  consumers/files/.shared/rust-toolchain.MODULE.bazel
)
# Hash only files available to the build. Workflow-only releases reuse the
# same image, including when the release commit has a different SHA.
tree=$(git ls-tree "$commit" -- "${inputs[@]}")
[[ $(wc -l <<< "$tree") -eq "${#inputs[@]}" ]]
key=$(printf '%s\n' builder-v1 "$platform" "$tree" | sha256sum)
key=${key%% *}
image="$repo:inputs-$key"

scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
if digest=$(docker buildx imagetools inspect --format '{{.Manifest.Digest}}' "$image" 2>"$scratch/inspect.err"); then
  echo "Reusing published builder for $platform at $digest." >&2
else
  if ! grep -Ei '(^|: )(manifest unknown|not found)([[:space:]]|$)' "$scratch/inspect.err" >/dev/null; then
    cat "$scratch/inspect.err" >&2
    exit 1
  fi
  context="$scratch/context"
  mkdir "$context"
  git archive "$commit" "${inputs[@]}" | tar -x -C "$context"
  docker buildx build --platform "$platform" --progress plain --push \
    --label org.opencontainers.image.source=https://github.com/jr200-labs/github-action-templates \
    --metadata-file "$scratch/metadata.json" --file "$context/builders/rust/Dockerfile" \
    --tag "$image" "$context"
  digest=$(jq -er '."containerimage.digest"' "$scratch/metadata.json")
fi
[[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]]

# A public repo can publish a private package on first push. Do not publish
# a release that carries a builder consumers cannot read through a mirror.
mkdir "$scratch/anonymous"
plugins="${DOCKER_CONFIG:-$HOME/.docker}/cli-plugins"
if [[ -d "$plugins" ]]; then
  ln -s -- "$plugins" "$scratch/anonymous/cli-plugins"
fi
if ! public_digest=$(DOCKER_CONFIG="$scratch/anonymous" docker buildx imagetools inspect \
    --format '{{.Manifest.Digest}}' "$repo@$digest"); then
  echo "::error::The builder must be publicly readable. Check package visibility at https://github.com/orgs/jr200-labs/packages/container/package/gat-rust-builder" >&2
  exit 1
fi
[[ "$public_digest" == "$digest" ]]
jq -n --arg tag "$tag" --arg commit "$commit" --arg platform "$platform" \
  --arg image "$repo@$digest" --arg inputs "$key" \
  '{tag: $tag, commit: $commit, platform: $platform, image: $image, inputs: $inputs}' > "$receipt"
