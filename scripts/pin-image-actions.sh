#!/usr/bin/env bash
# Run in the release checkout before tagging. Keep the source branch untouched.
set -euo pipefail
ref=${1:?Expected shared release tag}
[[ $ref =~ ^shared-v[0-9]+\.[0-9]+\.[0-9]+$ ]] || exit 1
files=(
  .github/workflows/{ci_docker,ci_docker_ghcr,build_docker_image_multiplatform}.yaml
  actions/{ci-docker-verify,ci-rust-format,promote-docker-candidate}/action.yml
)
sed -i -E "s|(uses: jr200-labs/github-action-templates/[^@ ]+)@master$|\\1@$ref|" "${files[@]}"
if grep -Eh 'uses: jr200-labs/github-action-templates/' "${files[@]}" | grep -Fv "@$ref"; then
  echo 'Unexpected GAT action revision in image workflows' >&2
  exit 1
fi
git add -- "${files[@]}"
