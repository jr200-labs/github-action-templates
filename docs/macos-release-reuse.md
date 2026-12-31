# macOS release verification

PR and manual validation run configured portable checks on the default
runner first. A failure stops validation before requesting a Mac. The Mac
requires the checked commit to match HEAD before native work. Sync skips
the default runner for applications without portable checks. Neither job
receives publish credentials or transfers intermediate files.
With `rust-macos-portable: true`, PR validation runs the portable command
in the shared Bazel Rust check using the same checkout and build outputs.
The command can stage its required executables from `GAT_PORTABLE_BAZEL_BIN`.
The following Mac job receives the verified commit only. Manual validation
and trusted release runs retain their original verification paths.

Release runs rebuild the tagged source on a trusted, isolated Mac. Use
ephemeral machines or separate trusted release runners where PR code can
leave persistent state. Never run an untrusted PR with signing credentials.

The release job resolves the exact draft and checks ancestry on the default
branch before running consumer code. Repositories with platform-independent
portable checks can set `GAT_MACOS_RELEASE_PORTABLE=true` to run them on the
default runner. The read-only job validates the exact release source and
passes its verified commit to the Mac job, where a mismatch stops packaging.
The default release path runs portable checks on the Mac before Metal setup.
Native preparation verifies the toolchain inputs and packages once. Only the feed step receives the Sparkle secret. Archive hashes must
survive feed generation. Release publication checks the remote tag, upload
states and digests. No archive is retained in Actions storage.

A retry builds again. A mismatched file on a partially uploaded draft stops
publication. Inspect and remove stale draft assets before retrying in that case.
Use the release graph for final publication when other publishers are required.

Verification and packaging share the existing 1200-second execution budget;
cooperative capacity waits remain outside execution time. Consumer fast-lane
budgets are unchanged. The native job records a local receipt after confirming source and verification
inputs. Apps declare those inputs in `.github/macos-verification-inputs.json`.

Verification input declarations accept an argument array with a 60-second
timeout. A command that prepares a tool before reporting the inputs can use
`{"argv": ["python3", "scripts/verification-inputs.py"], "timeout-seconds": 480}`.
The maximum is 600 seconds.
