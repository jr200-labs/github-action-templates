#!/usr/bin/env bash
set -euo pipefail

api() {
    curl --fail --silent --show-error --connect-timeout 3 --max-time 8 \
        --header "Authorization: Bearer $GH_TOKEN" \
        --header 'Accept: application/vnd.github+json' \
        "$GITHUB_API_URL/repos/$GITHUB_REPOSITORY/$1"
}

# When evidence is unavailable, the caller executes the normal verification.
[[ "$RUNNER_OS" == Linux && "$(git rev-parse 'HEAD^{tree}')" == "$EXPECTED_TREE" ]] || exit 0
current=$(api "actions/runs/$GITHUB_RUN_ID/attempts/$GITHUB_RUN_ATTEMPT") || exit 0
workflow=$(jq -er '.workflow_id | select(type == "number")' <<<"$current") || exit 0
references=$(jq -ce '
    .referenced_workflows
    | select(type == "array" and length > 0)
    | sort_by(.path)
' <<<"$current") || exit 0

# Include host packages and resolved toolchain versions. Repositories opt in
# only when checks depend on the tree and these inputs rather than commit history.
if ! tools=$(
    set -euo pipefail
    dpkg-query -W -f='${Package} ${Architecture} ${Version}\n' | LC_ALL=C sort
    uname -sm
    rustc -vV
    rustfmt --version
    bazel --version
); then
    exit 0
fi
identity=$(printf '%s\0' "$EXPECTED_TREE" "$references" "$BAZEL_TARGETS" \
    "$RUNNER_LABEL" "$BAZEL_CACHE_WRITER" "$tools" | sha256sum)
identity=${identity%% *}
echo "identity=$identity" >> "$GITHUB_OUTPUT"

branch=$(jq -rn --arg branch "$DEFAULT_BRANCH" '$branch | @uri')
runs=$(api "actions/workflows/$workflow/runs?branch=$branch&event=push&per_page=8") || exit 0
candidates=$(jq -r --arg current "$GITHUB_RUN_ID" --arg tree "$EXPECTED_TREE" '
    .workflow_runs[]
    | select(.head_commit.tree_id == $tree and (.head_sha | test("^[0-9a-f]{40}$")))
    | select((.id | tostring) != $current and .event == "push")
    | select((.id | type) == "number" and (.run_attempt | type) == "number")
    | [.id, .run_attempt, .head_sha] | @tsv
' <<<"$runs") || exit 0
while IFS=$'\t' read -r id attempt commit; do
    [[ -n "$id" ]] || continue
    jobs=$(api "actions/runs/$id/attempts/$attempt/jobs") || continue
    jq -e --arg name "Verified Rust tree $identity" --arg run "$id" --arg commit "$commit" '
        any(.jobs[]; ((.run_id | tostring) == $run) and .head_sha == $commit
            and (.name | split(" / ") | last | IN("check", "check-cache-writer"))
            and .conclusion == "success"
            and any(.steps[]; .name == $name and .conclusion == "success"))
    ' <<<"$jobs" >/dev/null || continue
    prior=$(api "actions/runs/$id/attempts/$attempt") || continue
    jq -e --argjson refs "$references" --arg branch "$DEFAULT_BRANCH" \
        --arg repository "$GITHUB_REPOSITORY" --arg commit "$commit" --argjson workflow "$workflow" '
        .event == "push" and .head_branch == $branch and .head_repository.full_name == $repository
        and .head_sha == $commit and .workflow_id == $workflow
        and ((.referenced_workflows | sort_by(.path)) == $refs)
    ' <<<"$prior" >/dev/null || continue
    source=$(api "git/commits/$commit") || continue
    jq -e --arg tree "$EXPECTED_TREE" '.tree.sha == $tree' <<<"$source" >/dev/null || continue
    echo "result=$id" >> "$GITHUB_OUTPUT"
    echo "Reused equivalent Rust verification from Actions run $id."
    exit 0
done <<<"$candidates"
