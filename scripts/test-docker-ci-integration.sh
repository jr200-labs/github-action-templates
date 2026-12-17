#!/usr/bin/env bash
# Exercise the distributed verifier with a real Docker build and COPY failure.
set -euo pipefail
root=$(git rev-parse --show-toplevel)
fixture=$(mktemp -d)
builders=()
cleanup() {
  for builder in "${builders[@]}"; do
    docker buildx rm "$builder" >/dev/null || true
  done
  rm -rf "$fixture"
}
trap cleanup EXIT
mkdir -p "$fixture/.github"
cat > "$fixture/Dockerfile" <<'DOCKER'
FROM scratch
COPY marker /marker
DOCKER
printf 'image-ci-fixture\n' > "$fixture/marker"
printf 'cache/\n' > "$fixture/.dockerignore"
cat > "$fixture/.github/images.yaml" <<'YAML'
images:
  - dockerfile: Dockerfile
    smoke-test: [bash, smoke.sh]
YAML
cat > "$fixture/smoke.sh" <<'SMOKE'
set -euo pipefail
container=$(docker create --entrypoint /unused "$1")
trap 'docker rm "$container" >/dev/null' EXIT
docker cp "$container:/marker" copied-marker
cmp marker copied-marker
SMOKE
builder=$(docker buildx create --driver docker-container)
builders+=("$builder")
builder=$(docker buildx create --driver docker-container)
builders+=("$builder")
(
  cd "$fixture"
  export GAT_DOCKER_CACHE_DIR="$fixture/cache"
  export GAT_DOCKER_BUILDER="${builders[0]}" GAT_DOCKER_CACHE_EXPORT=true
  python3 "$root/consumers/files/.shared/check-docker-images.py"
  test -f "$GAT_DOCKER_CACHE_DIR/export/0/index.json"
  mv "$GAT_DOCKER_CACHE_DIR/export" "$GAT_DOCKER_CACHE_DIR/import"

  export GAT_DOCKER_BUILDER="${builders[1]}" GAT_DOCKER_CACHE_EXPORT=false
  python3 "$root/consumers/files/.shared/check-docker-images.py" >warm.log 2>&1 || { cat warm.log; exit 1; }
  grep -q 'CACHED' warm.log
  rm marker
  if python3 "$root/consumers/files/.shared/check-docker-images.py" >failure.log 2>&1; then
    echo 'missing Docker COPY input must fail shared CI' >&2
    exit 1
  fi
  grep -q 'CalledProcessError' failure.log
)
echo 'shared Docker CI restores layers on a fresh builder, smoke-tests, and rejects missing COPY inputs'

(
  cd "$fixture"
  cat > Dockerfile <<'DOCKER'
# syntax=docker/dockerfile:1
FROM busybox:1.37 AS ci-base-seed
RUN --mount=type=secret,id=gat_seed_writer,required=true touch /seed-ok
FROM gat-seed AS ci-seeded-image
COPY marker /marker
FROM gat-image AS ci-smoke
RUN --network=none test -f /seed-ok && grep -qx edited /marker && echo verified-edited-image
FROM busybox:1.37 AS production
COPY marker /marker
DOCKER
  cat > .github/images.yaml <<'YAML'
images:
  - ci-seed-inputs: [Cargo.lock]
    ci-seeded-smoke-target: ci-smoke
    smoke-test: [bash, smoke.sh]
YAML
  printf 'base\n' > marker
  touch Cargo.lock
  git init -q
  git add Dockerfile marker Cargo.lock .dockerignore .github smoke.sh
  git -c user.name=Fixture -c user.email=test@example.invalid commit -qm 'test: prepare base'
  export GAT_DOCKER_SEED_REVISION
  GAT_DOCKER_SEED_REVISION=$(git rev-parse HEAD)
  export GAT_DOCKER_SEED_BUILDER="${builders[0]}"
  verifier="$root/consumers/files/.shared/check-docker-images.py"
  GAT_DOCKER_SEED_MODE=write python3 "$verifier"
  printf 'edited\n' > marker
  git -c user.name=Fixture -c user.email=test@example.invalid commit -qam 'test: edit marker'
  python3 "$verifier" >builder-smoke.log 2>&1 || { cat builder-smoke.log; exit 1; }
  grep -q 'Image build and smoke test on builder:' builder-smoke.log
  printf 'wrong\n' > marker
  if python3 "$verifier" >failed-smoke.log 2>&1; then
    echo 'failed builder smoke must fail shared CI' >&2
    exit 1
  fi
  grep -q 'CalledProcessError' failed-smoke.log
)

# Exercise the cache transfer with two fresh builders and a changed source file.
(
  cd "$fixture"
  transfer="$root/actions/ci-docker-verify/bazel-cache.sh"
  mkdir -p cache-input
  printf 'compiled dependencies\n' > cache-input/dependency
  BUILDER="${builders[0]}" bash "$transfer" restore "$fixture/cache-input"
  BUILDER="${builders[0]}" bash "$transfer" save "$fixture/cache-output"
  cmp cache-input/dependency cache-output/dependency

  BUILDER="${builders[1]}" bash "$transfer" restore "$fixture/cache-output"
  printf 'changed application\n' > marker
  docker buildx build --builder "${builders[1]}" --output type=cacheonly \
    --file - . <<'DOCKER'
FROM busybox:1.37
COPY marker /marker
RUN --mount=type=cache,id=gat-bazel-disk-v1,target=/var/cache/gat-bazel \
    grep -qx 'compiled dependencies' /var/cache/gat-bazel/dependency \
    && grep -qx 'changed application' /marker
DOCKER
)

# Verify the actual Rust Bake graph with a tiny stand-in for Bazel. Keep the
# build and test artifacts distinct so smoke checks catch accidental leakage.
(
  cd "$fixture"
  mkdir -p .shared
  cp "$root"/consumers/files/.shared/{Dockerfile.rust,build-bazel-release.sh} .shared/
  cat > Dockerfile <<'DOCKER'
# syntax=docker/dockerfile:1
FROM debian:bookworm-slim AS ci-rust-inputs
WORKDIR /src
COPY .shared/build-bazel-release.sh .shared/
COPY .bazel-release .bazel-ci-artifacts marker ./
COPY --chmod=755 bazel /usr/local/bin/bazel
FROM busybox:1.37 AS ci-runtime-tests
COPY --from=gat-rust-bundle /out/service /service
RUN --network=none --mount=type=bind,from=gat-rust-bundle,source=/out,target=/built \
    /built/ci/check && cmp /service /built/service
FROM gat-image AS ci-smoke
RUN --network=none test ! -e /ci && test ! -e /out && test ! -e /usr/local/bin/bazel && /service
DOCKER
  cat > bazel <<'BAZEL'
#!/bin/bash
set -eu
[[ " $* " == *" test "* && " $* " == *" //:app //:check //:unit "* ]]
[[ " $* " == *" --repository_cache=/var/cache/gat-downloads "* ]]
mkdir bazel-bin
printf '#!/bin/sh\nexit 0\n' > bazel-bin/app
printf '#!/bin/sh\nexit %s\n' "$(cat marker)" > bazel-bin/check
chmod +x bazel-bin/*
echo executed-rust-fixture
BAZEL
  echo '//:app app service' > .bazel-release
  echo '//:check check check' > .bazel-ci-artifacts
  echo 0 > marker
  cat > .github/images.yaml <<'YAML'
images:
  - name: fixture
    ci-rust-bundle: true
    ci-bazel-test-targets: ["//:unit"]
    ci-bazel-artifacts: true
    ci-build-target: ci-runtime-tests
    ci-seeded-smoke-target: ci-smoke
    smoke-test: [/bin/false]
YAML
  export GAT_DOCKER_BUILDER="${builders[0]}"
  verifier="$root/consumers/files/.shared/check-docker-images.py"
  verify_bundle() {
    python3 "$verifier" >"$1" 2>&1 || { cat "$1"; return 1; }
  }
  verify_bundle cold.log
  grep -q executed-rust-fixture cold.log
  verify_bundle warm.log
  if grep -q executed-rust-fixture warm.log; then
    echo 'Warm image verification rebuilt the Rust fixture' >&2
    exit 1
  fi
  echo 00 > marker
  verify_bundle concurrent-one.log &
  first=$!
  verify_bundle concurrent-two.log &
  second=$!
  wait "$first"
  wait "$second"
  echo 1 > marker
  if python3 "$verifier" >failed-integration.log 2>&1; then
    echo 'A failing prebuilt integration check must block publication' >&2
    exit 1
  fi
  grep -q 'CalledProcessError' failed-integration.log
)
