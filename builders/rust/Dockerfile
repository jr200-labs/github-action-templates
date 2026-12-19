# syntax=docker/dockerfile:1.29
FROM docker.io/library/rust:1.100.1-slim-bookworm@sha256:e3036f29d25b7c8ff3f27766a8cf672ccb288e352a830952b027cd8bd929476e AS toolchains
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential python3 ca-certificates cmake curl git perl rsync tzdata xz-utils \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/gat/rust-builder
COPY builders/rust/.bazelversion builders/rust/.bazel-checksums builders/rust/MODULE.bazel builders/rust/BUILD.bazel builders/rust/probe.rs ./
COPY consumers/files/.shared/rust-toolchain.MODULE.bazel .shared/rust-toolchain.MODULE.bazel
COPY consumers/files/.shared/install-ci-bazel.sh /tmp/install-ci-bazel.sh
RUN rustup default | cut -d ' ' -f 1 > rustup-toolchain \
    && rustup component add --toolchain "$(cat rustup-toolchain)" rustfmt \
    && bash /tmp/install-ci-bazel.sh /usr/local/bin/bazel \
    && bazel --batch --output_base=/tmp/gat-seed build -c opt --lockfile_mode=update \
        --repository_cache=/opt/gat/toolchain-cache --symlink_prefix=/tmp/gat-seed- \
        --aspects=@rules_rust//rust:defs.bzl%rust_clippy_aspect --output_groups=+clippy_checks //:probe \
    && rm -rf /tmp/gat-seed /tmp/gat-seed-* /tmp/install-ci-bazel.sh
RUN --network=none bazel --batch --output_base=/tmp/gat-probe build -c opt --lockfile_mode=error \
        --repository_cache=/opt/gat/toolchain-cache --symlink_prefix=/tmp/gat-probe- \
        --repository_disable_download --noexperimental_collect_system_network_usage --aspects=@rules_rust//rust:defs.bzl%rust_clippy_aspect \
        --output_groups=+clippy_checks //:probe \
    && /tmp/gat-probe-bin/probe \
    && rm -rf /tmp/gat-probe /tmp/gat-probe-*
WORKDIR /src
