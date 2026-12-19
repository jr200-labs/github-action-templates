# Rust image verification

Use the [shared contract](../README.md#build-rust-once-for-ci-and-release)
when changing Rust workflows, cache settings or release promotion.

Run the following from GAT. The final command needs a Docker daemon.

```bash
python3 scripts/test-docker-ci.py
bash scripts/test-shared-sync.sh
bash scripts/test-docker-image-platform-toggle.sh
bash scripts/test-docker-ci-integration.sh
```

To try the example without publishing it, copy examples/rust-image to a
temporary directory. Install the contents of consumers/files/.shared under
.shared there. Use the pinned Bazel version to create MODULE.bazel.lock with
`bazel build --nobuild --lockfile_mode=update //:example //:unit` if absent.
Initialize Git, commit the files and run `python3 .shared/check-docker-images.py`.

On Rust pull requests, formatting runs on the default runner alongside the
image job. Protected branch builds check formatting before producing a release
candidate. The prebuilt Rust test runner logs each target's start and duration.
Use the Bazel tag `gat-test-priority` for a measured slow target that should
start early. The runner keeps two workers and runs every target. Each test
binary runs its cases serially by default. Use `gat-test-threads-2` when
repeated benchmarks show that isolated cases benefit from two threads.

Rust CI prints a bounded summary from Bazel's usual trace, including the
five slowest Rust compiler actions. Those durations include linking when an
action produces an executable. The summary does not print command lines or
publish a trace artifact.

On managed runners compare the same SHA on an isolated builder and a warm
builder, then a fresh builder with the populated remote cache. Repeat each
case three times and record runner profile, queue, checkout, builder setup,
compile, test, export and promotion timings. Keep overlapping times separate.
Report remote hits and locally executed compiler actions. An unchanged warm
run should execute tests again with no compiler work. A UI edit should leave
Rust dependencies untouched. Check a single Rust edit and a lockfile change.

Run two PRs together and verify each binary and receipt against its own
checkout. Compare the binary hash across runtime images that ship it. Inspect runtime
layers for test outputs and secrets. Break a unit test, smoke check and
staging configuration separately. Each must block promotion. Confirm that
a release rerun copies the same digest without invoking a compiler.

Shared releases create a child commit solely for the tag. Its Docker workflows
and composite actions reference the same shared tag as the generated Rust
callers. The parent is the reviewed source commit. Repeating publication at
that source reuses its tag. When adding nested GAT actions, extend
`scripts/pin-image-actions.sh` and the release workflow path filters.
