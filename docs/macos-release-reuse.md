# Verify a macOS release once

A Release Please PR runs full verification and creates the signed app archive.
Publication promotes that immutable archive after the release tag is created.
Ordinary code PRs retain focused checks. A manual validation run can prepare an
exact tag when its proof is missing or expired.

## Preparation

The canonical caller recognizes a same-repository Release Please branch owned by
a bot. Preparation checks out that PR's head commit, runs portable checks on the
default fleet, then native verification and packaging on macOS. Native jobs have
contents-read permission and receive no release signing secret. Separate `verify`
and `build` argv in `.github/macos-app.json` keep tests out of packaging.

Verification and packaging share the existing 1200-second execution budget;
cooperative capacity waits remain outside execution time. Consumer fast-lane
budgets are unchanged. Verification inputs come from the argv in
`.github/macos-verification-inputs.json`. Simulator-free packaging inputs come
from `.github/macos-package-inputs.json`. Packaging checks the same source/run
receipt and build inputs without repeating verification.

Verification input declarations accept an argument array with a 60-second
timeout. A command that prepares a tool before reporting the inputs can use
`{"argv": ["python3", "scripts/verification-inputs.py"], "timeout-seconds": 480}`.
The maximum is 600 seconds. The packaging input probe keeps its 60-second limit.

After successful full verification and packaging, the provider retains the
archive, checksum and `candidate.json` as an immutable workflow artifact for five
days. Its name includes the complete Git tree, run and attempt. The receipt binds
repository, producer source/run, configuration, provider policy, verification
key, app version and both file digests. Focused PRs cannot produce release proof.

## Publication

The release workflow does not run portable checks, native verification or app
compilation. Its default-fleet resolver finds a successful preparation artifact
for the tagged Git tree, checks GitHub producer metadata, and validates the
receipt, archive version and hashes. An equivalent merge commit can reuse proof
when its entire Git tree is identical; no version files or other paths are
excluded from this comparison.

If the release tag arrives while matching preparation is queued or running, the
resolver waits for that existing run to finish verification and packaging. It
checks same-repository release-PR identity and the exact tree before waiting;
manual preparation must already have a scheduled portable job. Publication runs
and unrelated trees cannot keep it waiting. The default-fleet coordinator polls
every 30 seconds for at most 350 minutes inside its six-hour job watchdog, without
holding a macOS runner or changing verification/packaging execution budgets.
Failed or cancelled preparation leaves publication failed with the missing-proof
diagnostic. Only successful preparation with a validated artifact can proceed.

Discovery queries only active preparation events/statuses, in ten-run pages,
under the unchanged 1 MiB metadata limit. Completed workflow history does not
participate in readiness discovery. After binding an exact-tree producer, the
coordinator polls its run ID and reads only that run's artifacts on success;
it does not rescan repository artifact history every thirty seconds. Producer,
job-attempt, tree, policy and byte-integrity checks still apply at promotion.

Accepted producers are same-repository release PRs or explicit manual preparation
runs of the canonical workflow using the shared builder. Failed/incomplete runs,
forks, other workflows, incompatible policy/configuration, different trees,
expired artifacts and altered bytes fail validation. API permission failures are
reported directly. Publication never falls back to a build or a new test run.

The resolver passes the original candidate's artifact ID, producer run and file
digests to the publisher. When Sparkle signing is enabled, the resolver also
stages a same-run copy for the signing job, which has contents-read permission.
The signing job retains only the signed appcast and publication proof. The
publisher downloads the original candidate and, when applicable, the signed
feed and proof. It validates their provenance and file hashes before attaching
assets to the resolved draft release.

The canonical caller grants Actions read permission for cross-run artifact
metadata/downloads and Pull requests read permission for commit associations.
Existing native preparation jobs keep
contents-read permission. Release lookup/publication inherits contents-write
permission because private draft access requires it. No new secret is required;
Sparkle signing continues to use the selected-repository organization secret.

## Retries and missing proof

Re-run failed publication jobs to reuse the resolver outputs, original candidate
and any signed appcast. The signing job exposes its attempt-specific artifact
name so a publisher retry can retrieve it. The original candidate must still be
retained. Re-running the complete publication workflow reuses existing proof.
Conflicting release assets are never replaced.

A missing/expired artifact with no active matching preparation fails with an
instruction to prepare the release PR or exact tag first. A bounded wait that
expires also fails explicitly; retry publication after preparation succeeds.
Preparation is an explicit validation-only workflow run on
that source, with publication disabled. A changed source tree requires fresh
verification; passing checks from a different tree do not certify the release.
