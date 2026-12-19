#!/usr/bin/env bash
# An internal PR has no staging credentials. Read only the mirror's public
# release identity and compare it with the annotated GAT tag before building.
set -euo pipefail

caller=.github/workflows/ci-docker.yaml
uses=$(yq -er '.jobs.ci.uses' "$caller")
tag=${uses##*@}
if [[ ! "$tag" =~ ^shared-v[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  echo "::error::Expected an annotated shared-vX.Y.Z release in $caller"
  exit 1
fi
# The standard merge checkout includes the base parent. If a shallow head
# checkout lacks it, run the check rather than assuming the pin is unchanged.
if [[ -n "${BASE_SHA:-}" ]] && git cat-file -e "$BASE_SHA:$caller" 2>/dev/null &&
   git diff --quiet "$BASE_SHA" HEAD -- "$caller" .github/.shared-config.yaml .github/workflows/build-docker-image.yaml; then
  exit 0
fi

publisher=.github/workflows/build-docker-image.yaml
if [[ -f "$publisher" ]]; then
  release=$(yq -er '.jobs.main.uses' "$publisher")
  if [[ ${release##*@} != "$tag" ]]; then
    echo "::error::Docker CI and release pins differ. Run scripts/sync-shared before upgrading."
    exit 1
  fi
fi
ref="refs/tags/$tag"
refs=$(timeout 20s git ls-remote --tags https://github.com/jr200-labs/github-action-templates.git "$ref" "$ref^{}")
object=$(awk -v name="$ref" '$2 == name { print $1 }' <<< "$refs")
commit=$(awk -v name="$ref^{}" '$2 == name { print $1 }' <<< "$refs")
if [[ ! "$object" =~ ^[0-9a-f]{40}$ || ! "$commit" =~ ^[0-9a-f]{40}$ || "$object" == "$commit" ]]; then
  echo "::error::Cannot verify the annotated GAT release $tag."
  exit 1
fi

# Query the deployed verifier over TLS. It checks GitHub's immutable
# release and exact tag object before returning the released commit.
if ! identity=$(curl --fail --silent --show-error --max-time 15 \
    --cacert /etc/release-staging-ca/ca.crt \
    "https://zot-ghcr.zot-cache.svc:5000/gat/releases/$tag") ||
   ! jq -e --arg tag "$tag" --arg object "$object" --arg commit "$commit" \
        '.tag == $tag and .tag_object == $object and .commit == $commit' <<< "$identity" >/dev/null; then
  echo "::error::Zot could not establish the immutable GitHub release identity for $tag."
  exit 1
fi
echo "Zot verified immutable GAT release $tag ($commit)." >> "$GITHUB_STEP_SUMMARY"
