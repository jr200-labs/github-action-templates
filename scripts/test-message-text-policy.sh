#!/usr/bin/env bash
set -euo pipefail

ROOT=$(git rev-parse --show-toplevel)
TMPDIR=$(mktemp -d)
trap 'rm -rf "$TMPDIR"' EXIT

policy="$ROOT/shared/.githooks/lint-message-text.sh"

good="$TMPDIR/good-message"
bad="$TMPDIR/bad-message"
custom="$TMPDIR/custom-message"
identifier="$TMPDIR/identifier-message"

printf '%s\n' "fix: update shared workflow sync" > "$good"
"$policy" "commit message" "$good"

printf '%s\n' "fix: update generated text from codex" > "$bad"
if "$policy" "commit message" "$bad" >/tmp/message-policy.out 2>/tmp/message-policy.err; then
    echo "expected default blocked term to fail" >&2
    exit 1
fi
grep -q "blocked attribution term" /tmp/message-policy.err

printf '%s\n' "fix: update forbidden marker" > "$custom"
if BANNED_COMMIT_WORDS=forbidden "$policy" "commit message" "$custom" >/tmp/message-policy-custom.out 2>/tmp/message-policy-custom.err; then
    echo "expected custom blocked term to fail" >&2
    exit 1
fi
grep -q "blocked attribution term" /tmp/message-policy-custom.err

configured_terms=" CaRgO ,cargos"
printf '%s\n' 'ci: run cargo fmt' > "$good"
BANNED_COMMIT_WORDS="$configured_terms" "$policy" "commit message" "$good"
printf '%s\n' 'fix: update cargos' > "$bad"
if BANNED_COMMIT_WORDS="$configured_terms" "$policy" "commit message" "$bad" 2>"$TMPDIR/blocked-cargos"; then
    echo "expected cargos to remain blocked in commit text" >&2
    exit 1
fi
grep -Fq "blocked attribution term(s): cargos" "$TMPDIR/blocked-cargos"

for message in \
    "fix(openhands-standard): refresh codex-acp patch" \
    "fix(deps): update @openai/codex" \
    "fix: update codex_adapter"; do
    printf '%s\n' "$message" > "$identifier"
    "$policy" "commit message" "$identifier"
done

printf '%s\n' "fix: update generated text from codex." > "$bad"
if "$policy" "commit message" "$bad" >/tmp/message-policy.out 2>/tmp/message-policy.err; then
    echo "expected punctuated standalone blocked term to fail" >&2
    exit 1
fi

scan_metadata="$ROOT/actions/lint-pr-metadata/scan.sh"
commit_workflow="$ROOT/actions/lint-commits/action.yml"
title_action="$ROOT/actions/lint-pr-title/action.yml"

PR_TITLE='ci: run cargo fmt' PR_BODY='Verified with Cargo.' \
    BANNED_COMMIT_WORDS="$configured_terms" bash "$scan_metadata" > "$TMPDIR/metadata-allowed"
if PR_TITLE='fix: update cargos' BANNED_COMMIT_WORDS="$configured_terms" \
    bash "$scan_metadata" > "$TMPDIR/metadata-blocked"; then
    echo "expected cargos to remain blocked in PR metadata" >&2
    exit 1
fi
grep -Fq "PR title contains banned word(s): cargos" "$TMPDIR/metadata-blocked"

# Renovate can truncate release notes before the debug marker. The GitHub
# event still identifies the bot, its branch, the PR label and the repository.
event="$TMPDIR/pr-event.json"
cat > "$event" <<'EOF'
{
  "pull_request": {
    "user": {"type": "Bot"},
    "head": {"ref": "renovate/all-minor-patch", "repo": {"id": 123}},
    "base": {"repo": {"id": 123}},
    "labels": [{"name": "dependencies"}, {"name": "renovate"}]
  }
}
EOF
long_body='Generated release notes exceed the test limit.'
metadata_length() {
    GITHUB_EVENT_PATH="$1" PR_BRANCH=renovate/all-minor-patch \
        PR_AUTHOR='whengas-ci-integration[bot]' PR_BODY="$long_body" \
        MAX_PR_BODY_WORDS=2 bash "$scan_metadata"
}
metadata_length "$event" > "$TMPDIR/metadata-renovate-long"
grep -Fq 'PR body length: skipped (Renovate)' "$TMPDIR/metadata-renovate-long"

for change in '.pull_request.user.type = "User"' \
    '.pull_request.head.repo.id = 456' \
    '.pull_request.head.ref = "agent/long-pr"' \
    '.pull_request.labels = [{"name": "dependencies"}]'; do
    jq "$change" "$event" > "$TMPDIR/non-renovate-event.json"
    if metadata_length "$TMPDIR/non-renovate-event.json" > "$TMPDIR/metadata-length-failure"; then
        echo "expected body length cap to apply when $change" >&2
        exit 1
    fi
    grep -Fq 'PR body too long' "$TMPDIR/metadata-length-failure"
done

# Renovate derives generated metadata and commit subjects from dependency
# names. Both workflows must recognize the same trusted generated-PR shape and
# must retain Conventional Commit validation after bypassing attribution scans.
for workflow in "$scan_metadata" "$commit_workflow" "$title_action"; do
    grep -Fq '"${PR_BRANCH:-}" == renovate/*' "$workflow"
    grep -Fq "\"\${PR_AUTHOR:-}\" == *'[bot]'" "$workflow"
    grep -Fq '"${PR_BODY:-}" == *'"'"'<!--renovate-debug:'"'"'*' "$workflow"
done

grep -Fq 'PR metadata attribution checks: skipped (Renovate)' "$scan_metadata"
grep -Fq 'PR title attribution check: skipped (Renovate)' "$title_action"
grep -Fq 'Commit attribution checks: skipped (Renovate)' "$commit_workflow"
grep -Fq 'cog verify --file "${title_file}"' "$title_action"
grep -Fq 'cog check "${range}"' "$commit_workflow"

# Run the actual PR branch against a repository with a nonconventional root.
# A recording verifier keeps this test independent of the runner's Cog install.
(
    git init -q "$TMPDIR/history"
    cd "$TMPDIR/history"
    git config user.name 'Test Author'
    git config user.email 'test@example.org'
    git commit -qm 'first commit' --allow-empty
    git branch -M master
    git switch -qc topic
    base=$(git rev-parse HEAD)
    git commit -qm 'feat: add example' --allow-empty
    check_pr() {
        yq -r '.runs.steps[0].run' "$commit_workflow" |
            sed "s/\${{ github.event_name }}/pull_request/g; s/\${{ github.event.pull_request.base.sha }}/$base/g; s/\${{ github.event.pull_request.head.sha }}/$(git rev-parse HEAD)/g" |
            PR_BASE_REF=master PR_HEAD_REF=topic bash
    }
    cog() {
        [[ "$1" == verify && "$2" == --file ]] || return 1
        cat "$3" >> "$TMPDIR/checked"
        grep -q '^feat: ' "$3"
    }
    export -f cog
    export TMPDIR
    check_pr
    test "$(cat "$TMPDIR/checked")" = 'feat: add example'
    topic=$(git rev-parse HEAD)
    git switch -q master
    git commit -qm 'feat: advance base' --allow-empty
    merged_base=$(git rev-parse HEAD)
    git commit -qm 'feat: advance base again' --allow-empty
    base=$(git rev-parse HEAD)
    git switch -q topic
    merge_subject="Merge branch 'master' into topic"
    git merge -q --no-ff -m "$merge_subject" "$merged_base"
    check_pr

    expect_invalid_pr() {
        if check_pr > "$TMPDIR/invalid-result" 2>&1; then
            echo "Expected commit to fail lint: $1" >&2
            exit 1
        fi
        grep -Fq "Invalid commit message in $2" "$TMPDIR/invalid-result"
    }

    git reset -q --hard "$topic"
    git commit -qm 'invalid subject' --allow-empty
    invalid=$(git rev-parse HEAD)
    git merge -q --no-ff -m "$merge_subject" "$merged_base"
    expect_invalid_pr 'ordinary commit before a base merge' "$invalid"

    git reset -q --hard "$topic"
    git commit -qm "$merge_subject" --allow-empty
    expect_invalid_pr 'ordinary commit with a merge subject' "$(git rev-parse HEAD)"

    git reset -q --hard "$topic"
    git merge -q --no-ff --no-commit "$merged_base"
    printf 'extra change\n' > extra
    git add extra
    git commit -qm "$merge_subject"
    expect_invalid_pr 'base merge with extra changes' "$(git rev-parse HEAD)"

    git reset -q --hard "$topic"
    git switch -qc unrelated "$merged_base"
    git commit -qm 'feat: unrelated change' --allow-empty
    git switch -q topic
    git merge -q --no-ff -m "$merge_subject" unrelated
    expect_invalid_pr 'merge of a non-base branch' "$(git rev-parse HEAD)"
)
