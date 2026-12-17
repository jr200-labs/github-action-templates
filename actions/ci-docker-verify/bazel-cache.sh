#!/usr/bin/env bash
# Transfer Bazel's disk cache to or from the per-job BuildKit builder.
set -euo pipefail

mode="$1"
directory="$2"
mount='type=cache,id=gat-bazel-disk-v1,target=/var/cache/gat-bazel'
mkdir -p "$directory"
context=$(mktemp -d)
trap 'rmdir "$context"' EXIT
# A new argument reruns the transfer without clearing the cache mount.
nonce="${context##*/}"

case "$mode" in
    restore)
        docker buildx build --builder "$BUILDER" --progress=plain \
            --build-arg "CACHE_TRANSFER_NONCE=$nonce" \
            --output type=cacheonly --file - "$directory" <<DOCKERFILE
FROM busybox:1.37
ARG CACHE_TRANSFER_NONCE
RUN --mount=$mount --mount=type=bind,target=/restored test -n "\$CACHE_TRANSFER_NONCE" && cp -a /restored/. /var/cache/gat-bazel/
DOCKERFILE
        ;;
    save)
        docker buildx build --builder "$BUILDER" --progress=plain \
            --build-arg "CACHE_TRANSFER_NONCE=$nonce" \
            --output "type=local,dest=$directory" --file - "$context" <<DOCKERFILE
FROM busybox:1.37 AS cache
ARG CACHE_TRANSFER_NONCE
RUN --mount=$mount test -n "\$CACHE_TRANSFER_NONCE" && mkdir /out && cp -a /var/cache/gat-bazel/. /out/
FROM scratch
COPY --from=cache /out/ /
DOCKERFILE
        ;;
    *)
        printf 'Expected restore or save, got %s\n' "$mode" >&2
        exit 2
        ;;
esac
