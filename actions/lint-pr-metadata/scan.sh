#!/usr/bin/env bash
set -euo pipefail

fail=0
default_blocked_terms="claude,codex,kilo,grok"
if [ -n "${BANNED_COMMIT_WORDS:-}" ]; then
  banned_words="${default_blocked_terms},${BANNED_COMMIT_WORDS}"
else
  banned_words="${default_blocked_terms}"
fi

scan() {
  local label="$1"
  local text="$2"
  local hits=()
  local IFS=','
  for raw in $banned_words; do
    local w
    w="$(echo "$raw" | xargs)"
    [ -z "$w" ] && continue
    # Allow the Rust tool name even when a legacy CSV lists it.
    case "$w" in [Cc][Aa][Rr][Gg][Oo]) continue ;; esac
    if printf '%s' "$text" | grep -iEqw -- "$w"; then
      hits+=("$w")
    fi
  done
  if [ ${#hits[@]} -gt 0 ]; then
    local joined
    joined="$(IFS=','; echo "${hits[*]}")"
    echo "::error title=Banned word in ${label}::${label} contains banned word(s): ${joined}"
    fail=1
  else
    echo "${label}: ok"
  fi
}

# Renovate PR bodies embed upstream release notes. Self-hosted
# Renovate may use an App bot instead.
if [[ "${PR_BRANCH:-}" == renovate/* && "${PR_AUTHOR:-}" == *'[bot]' && "${PR_BODY:-}" == *'<!--renovate-debug:'* ]]; then
  is_renovate=true
else
  is_renovate=false
fi

# The largest Renovate bodies lose their debug marker when release notes are
# truncated. Use GitHub's event metadata for the length exemption in that case.
generated_renovate_body() {
  [[ -r "${GITHUB_EVENT_PATH:-}" ]] &&
    jq -e '
      .pull_request
      | .user.type == "Bot"
        and ((.head.ref // "") | startswith("renovate/"))
        and (.head.repo.id != null and .head.repo.id == .base.repo.id)
        and any(.labels[]?; .name == "renovate")
    ' "$GITHUB_EVENT_PATH" >/dev/null
}

if "$is_renovate"; then
  # The branch, title, and body are generated from dependency data.
  # A package name may legitimately equal a blocked attribution term
  # (for example @openai/codex), so none of that generated metadata is
  # evidence of human-authored attribution.
  echo "PR metadata attribution checks: skipped (Renovate)"
else
  scan "branch name" "${PR_BRANCH:-}"
  scan "PR title"    "${PR_TITLE:-}"
  scan "PR body" "${PR_BODY:-}"
fi

if "$is_renovate" || generated_renovate_body; then
  echo "PR body length: skipped (Renovate)"
else
  # Cap PR body length. Long-form context belongs in the Linear
  # ticket, not the PR. MAX_PR_BODY_WORDS overrides via org var.
  max_words="${MAX_PR_BODY_WORDS:-500}"
  words=$(printf '%s' "${PR_BODY:-}" | wc -w | xargs)
  if [ "$words" -gt "$max_words" ]; then
    echo "::error title=PR body too long::PR body has ${words} words; cap is ${max_words}. Move long-form context (test plan, follow-ups, deep narrative) to the Linear ticket."
    fail=1
  else
    echo "PR body length: ok (${words}/${max_words} words)"
  fi
fi

exit "$fail"
