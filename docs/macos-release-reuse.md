# One-runner macOS releases

PR validation uses one read-only macOS job with no publish credentials.
Release runs rebuild the tagged source on a trusted, isolated Mac. Use
ephemeral machines or separate trusted release runners where PR code can
leave persistent state. Never run an untrusted PR with signing credentials.

The release job resolves the exact draft and checks ancestry on the default
branch before running consumer code. The shared preparation action runs
portable checks before Metal setup, verifies toolchain inputs and packages
once. Only the feed step receives the Sparkle secret. Archive hashes must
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
