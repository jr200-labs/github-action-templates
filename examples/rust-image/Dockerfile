# syntax=docker/dockerfile:1
FROM debian:bookworm-slim AS ci-rust-inputs
WORKDIR /src
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential ca-certificates curl python3 xz-utils
COPY .bazelversion .bazel-checksums ./
COPY .shared/install-ci-bazel.sh /tmp/install.sh
RUN bash /tmp/install.sh /usr/local/bin/bazel
COPY .shared/build-bazel-release.sh .shared/
COPY .bazel-release BUILD.bazel MODULE.bazel MODULE.bazel.lock main.rs ./

FROM debian:bookworm-slim AS integration
RUN --network=none --mount=type=bind,from=gat-rust-bundle,source=/out,target=/built \
    test "$(/built/example)" = ready && touch /passed

FROM debian:bookworm-slim AS runtime
COPY --from=gat-rust-bundle /out/example /usr/local/bin/example
RUN --mount=type=bind,from=integration,source=/passed,target=/passed test -f /passed
USER 65534:65534
ENTRYPOINT ["example"]

FROM gat-image AS smoke
RUN --network=none test "$(example)" = ready && test ! -e /out && test ! -e /src
