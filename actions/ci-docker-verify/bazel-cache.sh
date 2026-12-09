#!/usr/bin/env bash
# Transfer Bazel's disk cache to or from the per-job BuildKit builder.
set -euo pipefail

mode="$1"
directory="$2"
mount='type=cache,id=gat-bazel-disk-v1,target=/var/cache/gat-bazel'
mkdir -p "$directory"

case "$mode" in
    restore)
        docker buildx build --builder "$BUILDER" --progress=plain --no-cache \
            --output type=cacheonly --file - "$directory" <<DOCKERFILE
FROM busybox:1.37
RUN --mount=$mount --mount=type=bind,target=/seed cp -a /seed/. /var/cache/gat-bazel/
DOCKERFILE
        ;;
    save)
        context=$(mktemp -d)
        trap 'rmdir "$context"' EXIT
        docker buildx build --builder "$BUILDER" --progress=plain --no-cache \
            --output "type=local,dest=$directory" --file - "$context" <<DOCKERFILE
FROM busybox:1.37 AS cache
RUN --mount=$mount mkdir /out && cp -a /var/cache/gat-bazel/. /out/
FROM scratch
COPY --from=cache /out/ /
DOCKERFILE
        ;;
    *)
        printf 'Expected restore or save, got %s\n' "$mode" >&2
        exit 2
        ;;
esac
