#!/usr/bin/env bash
set -euo pipefail

registry=${STAGING_REGISTRY:?Expected the staging registry host}
if [[ ! $registry =~ ^[a-z0-9]+([.-][a-z0-9]+)*(:[0-9]{1,5})?$ ]]; then
  echo '::error::The Zot registry must be a hostname with an optional port.' >&2
  exit 1
fi
if [[ -z ${ACTIONS_ID_TOKEN_REQUEST_URL:-} || -z ${ACTIONS_ID_TOKEN_REQUEST_TOKEN:-} ]]; then
  echo '::error::Zot staging requires id-token: write. Sync the shared Docker workflows.' >&2
  exit 1
fi

helper_dir=$(mktemp -d "$RUNNER_TEMP/zot-login.XXXXXXXX")
install -m 0700 "$(dirname "$0")/docker-credential-gat-zot" "$helper_dir/docker-credential-gat-zot"
printf '%s\n' "$registry" > "$helper_dir/registry"
printf '%s\n' "$helper_dir" >> "$GITHUB_PATH"

config_dir=${DOCKER_CONFIG:-"$HOME/.docker"}
mkdir -p "$config_dir"
config="$config_dir/config.json"
updated=$(mktemp "$config_dir/zot-config.XXXXXXXX")
trap 'rm -f "$updated"' EXIT
[[ -f "$config" ]] || printf '{}\n' > "$config"
jq --arg registry "$registry" '
  .credHelpers[$registry] = "gat-zot" |
  .auths[$registry] //= {}
' "$config" > "$updated"
mv "$updated" "$config"
