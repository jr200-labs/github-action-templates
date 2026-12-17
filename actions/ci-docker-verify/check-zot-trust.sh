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

# A registry ping normally returns an authentication challenge. No credentials
# or OIDC token are needed. Never follow redirects or disable TLS verification.
response=$(curl --silent --show-error --max-time 10 --retry 2 --cacert /etc/release-staging-ca/ca.crt \
  --output /dev/null --write-out '%{http_code} %{header_json}' \
  --header "X-GAT-Ref: $tag" https://zot-ghcr.zot-cache.svc:5000/v2/)
case "${response%% *}" in
  200|401) ;;
  *) echo "::error::Zot mirror returned HTTP ${response%% *} during GAT verification."; exit 1 ;;
esac
if ! jq -e --arg pair "$object $commit" '.["x-zot-gat-identity"] == [$pair]' <<< "${response#* }" >/dev/null; then
  echo "::error::Zot has not confirmed $tag ($object / $commit). Run bespoke_zot-trust.yaml in whengas/whengas-iac for $tag, review the policy PR, wait for Flux and rerun this check."
  exit 1
fi
echo "Zot staging policy matches $tag ($commit)." >> "$GITHUB_STEP_SUMMARY"
