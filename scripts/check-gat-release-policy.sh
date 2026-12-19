#!/usr/bin/env bash
set -euo pipefail

repo=jr200-labs/github-action-templates
app_id=${RELEASE_APP_ID:?Set GAT_RELEASE_APP_ID to the release GitHub App ID}
[[ "$app_id" =~ ^[1-9][0-9]*$ ]]
gh api "repos/$repo/immutable-releases" | jq -e '.enabled == true' >/dev/null
rulesets=$(gh api --paginate "repos/$repo/rulesets?includes_parents=false" | jq -sc 'add')
# GitHub omits bypass actors for read-only tokens. The whengas-iac owner
# reconciler verifies the exact list without granting this App write access.
for name in gat-shared-release-creation gat-shared-release-integrity; do
  id=$(jq -er --arg name "$name" '.[] | select(.name == $name and .target == "tag") | .id' <<< "$rulesets")
  gh api "repos/$repo/rulesets/$id" | jq -e --arg name "$name" --argjson app "$app_id" '
    .enforcement == "active" and .target == "tag" and
    .conditions.ref_name.include == ["refs/tags/shared-v*"] and
    .conditions.ref_name.exclude == [] and
    (if $name == "gat-shared-release-creation" then
      [.rules[].type] == ["creation"] and
      (if has("bypass_actors") then
        .bypass_actors == [{"actor_id": $app, "actor_type": "Integration", "bypass_mode": "always"}]
      else true end)
    else
      ([.rules[].type] | sort) == ["deletion", "update"] and
      (if has("bypass_actors") then .bypass_actors == [] else true end)
    end)' >/dev/null
done
