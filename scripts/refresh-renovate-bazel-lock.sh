#!/usr/bin/env bash
set -euo pipefail

# The shared preset is also used by Cargo projects that do not use Bazel.
for input in Cargo.lock MODULE.bazel MODULE.bazel.lock .bazelversion .bazel-checksums; do
  [[ -f "$input" ]] || exit 0
done

templates=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT

bash "$templates/consumers/files/.shared/install-ci-bazel.sh" "$scratch/bazel"
"$scratch/bazel" --batch mod deps --lockfile_mode=update
