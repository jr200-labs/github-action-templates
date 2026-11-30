# Rust build performance in GAT

For a new Rust service, start with the [managed seed setup and acceptance steps](../README.md#immutable-first-party-build-seeds). The service sections record separate measurements for each workload.

The shared Docker publisher passes `GAT_BUILD_TIMINGS=1` by default and
uploads any timing reports as short-lived job artifacts, one HTML file per
platform. The compiler runs inside the consumer's Dockerfile, so the stage that
invokes it declares `ARG GAT_BUILD_TIMINGS` and enables its native report flag
when the value is `1` (for Cargo, `--timings`). Emit the gzip-compressed report
as base64 split into lines of at most 768 characters, each prefixed with
`GAT_TIMING_HTML_V1 `. Emit one report per platform build and keep it out of the
runtime image. The publisher extracts it from the original BuildKit record.
A cached compiler step produces no fresh report. No extra build runs to
generate one. Other Dockerfiles can ignore the argument.

## Optimization tracker

| Optimization | Status | Evidence or next check |
| --- | --- | --- |
| Node runner reuse and Next.js cache opt-out | Merged | Spindle runs integration after unit checks in the same runner. Production assets are built with esbuild and the frontend uses Vite in development. Measure reuse of the already-built assets in browser acceptance separately. [GAT #507](https://github.com/jr200-labs/github-action-templates/pull/507) · [Spindle #250](https://github.com/whengas/spindle/pull/250) |
| Per-job Buildx archive cache | Earlier fallback measurement | An x64 default-branch seed uploaded 805 MB. The first release-branch run missed because GitHub includes the cached path in the cache version. After GAT aligned save and restore paths, the retry restored the existing seed in 2m 48s and reused both Rust release layers. Build and smoke took 43s, down from 19m 32s on the cold seed. The warm runner job took 5m 14s, plus 1m 29s queue. [Seed run](https://github.com/whengas/spindle/actions/runs/46105088625) · [Warm run](https://github.com/whengas/spindle/actions/runs/46111001475) · [GAT #511](https://github.com/jr200-labs/github-action-templates/pull/511) |
| Line tables and nightly Cranelift | Merged for dev, nightly opt-in | Spindle's dev profile uses line tables. An opt-in nightly config adds Cranelift and eight frontend threads. Stable tests and nightly health checks passed. A controlled speed comparison is pending. The Cargo manifest change affects the release dependency recipe. [Spindle #255](https://github.com/whengas/spindle/pull/255) · [Rust parallel frontend](https://blog.rust-lang.org/2026/11/16/enabling-parallel-frontend-on-nightly/) |
| Feldera-style crate boundaries | Five-library split merged | A stable warm release build on Linux with a two-CPU cgroup quota rebuilt the library and executable after a notebook edit in 5m 12s. Moving the attachment adapter into the executable crate cut the same attachment-only rebuild from 4m 58s to 2m 32s and build CPU from 161s to 85s. The backend contract passed. Spindle subsequently selected five libraries after runner trials and merged them in [#261](https://github.com/whengas/spindle/pull/261). The trial harness was retired in [#265](https://github.com/whengas/spindle/pull/265). [Feldera's case study](https://www.feldera.com/blog/cutting-down-rust-compile-times-from-30-to-2-minutes-with-one-thousand-crates) · [Cargo build timing report](https://doc.rust-lang.org/cargo/reference/timings.html) |
| Rayon inside procedural macros | Idea | A reported example improved from roughly 2.5m to 1.5m after parallelizing work within a generator. The report gives no phase breakdown. Profile macro expansion first. If a macro we own dominates, use Rayon for independent generation work and assemble deterministic output on the macro thread. Benchmark the macro phase and total build. [Rust procedural macros](https://doc.rust-lang.org/reference/procedural-macros.html) · [Rayon](https://docs.rs/rayon/latest/rayon/) |
| Runner capacity and setup | Measure | Record queue, runner readiness, Buildx setup and throttling separately from compiler work. The successful seed waited 4m 56s for a runner and spent 5m 29s in Buildx setup. [Seed job](https://github.com/whengas/spindle/actions/runs/46105088625/job/140855941519) |
| Production image promotion | Idea | Build and smoke-test each release-platform image, then promote its tested digest. Measure existing rebuilds and any emulation overhead before changing the publisher. [Docker multi-platform builds](https://docs.docker.com/build/building/multi-platform/) |

The open rollout question is how often ordinary PRs reuse each base before the default branch advances. Compare observed PR time saved with the cost of preparing those seeds when evaluating each additional service.

## Spindle immutable seed acceptance

Spindle enabled the default-branch seed after splitting its backend into five libraries. The seed writer completed for commit `6c80153`. Its release-build layer took 76.7 seconds on the managed builder. [Seed run](https://github.com/whengas/spindle/actions/runs/46216663254)

A draft PR changed the Rust executable to print a marker. One Linux runner built the same PR checkout twice, first against the prepared base and then against a synthetic base with a unique source file and no prepared seed. The shared verifier detected the miss and used the ordinary production build. Both images printed the marker, passed the production smoke test and produced the same binary SHA-256, `444d16f6053af5b17896b72c6f2d4b003f3e2337a3597572fdf92404120be82c`. [Acceptance job](https://github.com/whengas/spindle/actions/runs/46216823185/job/141202713098)

| Measurement | Seed hit | Forced miss |
| --- | ---: | ---: |
| Cargo release build | 32.33 s | 1m 02s |
| Production image build and load | 38.2 s | 78.5 s |

The hit saved 40.3 seconds (51%) on this edit. This was one ordered pair on a shared builder. The result measures PR latency. Overall runner savings also depend on seed preparation cost and how many PR builds reuse each base.

## Historical baseline before dependency layering

At revision `8e689b9`, the shared PR verifier invoked plain `docker build`. The Dockerfile copied the workspace before its single release build, so a Rust source edit invalidated the layer that compiled dependencies as well as application code. [Spindle Dockerfile](https://github.com/whengas/spindle/blob/8e689b9/Dockerfile) · [Spindle build wrapper](https://github.com/whengas/spindle/blob/8e689b9/.shared/check-docker-images.py) · [GAT Docker CI](https://github.com/jr200-labs/github-action-templates/blob/c962d88/.github/workflows/ci_docker.yaml) · [Docker layer invalidation](https://docs.docker.com/build/cache/optimize/#use-cache-mounts)

| Measure | Earlier PR | PR #249 |
| --- | ---: | ---: |
| Image build and smoke step | 5m 18s | Cancelled at the 10m limit |
| Rust release build layer | 2m 50s | Still running at 8m 19s |
| First dependency compile, from start of Cargo layer | 9.2s | 22.4s |
| `opentelemetry-otlp` compile start, from start of Cargo layer | 53.4s | 6m 26s |
| Spindle backend compile start, from start of Cargo layer | 1m 32s | No matching log before cancellation |

The PR heads have identical Dockerfile, Cargo manifests, lockfile and Rust source inputs. Both runs used the same Rust base image digest, logged 199 Cargo downloads and showed zero BuildKit cache hits. The spread was already visible during dependency compilation. The slow log contains no completed Cargo release build or smoke result and provides no evidence that final linking caused the timeout. Runner CPU contention, quota or I/O could explain slower cold builds. Historical resource metrics for those jobs were unavailable. [Successful job](https://github.com/whengas/spindle/actions/runs/46026413871/job/140598840732) · [Cancelled job](https://github.com/whengas/spindle/actions/runs/46094189690/job/140821689780)

The follow-up Docker job waited 8m 19s before a runner started. The active runner and its Docker-in-Docker sidecar had no resource requests or limits, and Kubernetes classified the pod as BestEffort. Its startup probes included transient Docker readiness failures before the job began. These observations warrant measuring scheduling, readiness and runtime separately. They do not establish the cause of earlier compile variance. [Follow-up Docker job](https://github.com/whengas/spindle/actions/runs/46096775501/job/140829825075)

The parallel host Rust job missed its cache and spent 2m 12s in the post-cache step saving a 338 MB archive. The following baseline should report cache transfer costs separately from compilation for both lanes. [Host Rust job](https://github.com/whengas/spindle/actions/runs/46094189680/job/140821689878)

## Implemented pilot

Spindle adopted cargo-chef dependency layers, then enabled managed BuildKit for PRs and automatic immutable base seeds. The per-job Buildx archive remains a fallback with its own manual refresh. The acceptance run above exercised both the seed hit and the ordinary build on one runner. For future measurements, record queue, setup, build/load and smoke separately. [Dependency layers](https://github.com/whengas/spindle/pull/251) · [Managed builder](https://github.com/whengas/spindle/pull/257) · [Seed opt-in](https://github.com/whengas/spindle/pull/263)

## GAT Rust lanes after the pilot

| Proposal | Where it fits |
| --- | --- |
| `Swatinem/rust-cache` | GAT already uses v2.9.3 for host Rust CI. It keys on compiler and dependency inputs, caches compiled dependencies and disables incremental compilation. It does not provide artifacts to the Alpine container build. Measure restore/save bytes and timings. Trial default-branch-only saves with `save-if` once a trusted default-branch build warms the cache, or registry-only Cargo caching where target archive transfer costs more than rebuilding. [rust-cache v2.9.3](https://github.com/Swatinem/rust-cache/tree/v2.9.3#cache-details) |
| `CARGO_INCREMENTAL=0` | Host CI already gets it from rust-cache. Cargo's default release profile also has incremental disabled. Keep it for an sccache lane. [Cargo profiles](https://doc.rust-lang.org/cargo/reference/profiles.html#release) · [sccache Rust support](https://github.com/mozilla/sccache/blob/main/docs/Rust.md) |
| sccache | Pilot a remote per-compilation cache when compiler timings show persistent work across images, lockfile updates or runners that cannot reuse an entire layer. Set `RUSTC_WRAPPER=sccache`, measure hits, misses, non-cacheable invocations and transfer overhead, and keep target/ABI/toolchain compatible. Final binary links and other crates that invoke the system linker are outside its Rust cache coverage. Avoid paying to move the same artifacts through multiple caching layers without measurements. [sccache Rust support](https://github.com/mozilla/sccache/blob/main/docs/Rust.md) |
| `cargo check`, Clippy and builds | Keep Clippy as GAT's fast check and keep tests and the production image smoke gate. Check skips final code generation, so it cannot provide a runnable binary or confirm codegen/link success. Review the standalone host `cargo build` per consumer for coverage that tests and production image builds already provide. Keep format, lint and test on one runner while they benefit from one toolchain setup and dependency cache. Split jobs when measurements show that parallelism outweighs runner queue, setup and retransfers. [GAT Rust CI](https://github.com/jr200-labs/github-action-templates/blob/c962d88/.github/workflows/ci_rust.yaml) · [Cargo check](https://doc.rust-lang.org/cargo/commands/cargo-check.html) |
| nextest | Pilot when execution of compiled tests dominates. It still builds test binaries and then schedules individual tests as processes. Preserve stable doctests with `cargo test --doc`. It has no effect on the release compiler stage in the image check. [nextest design](https://nexte.st/docs/design/how-it-works/) · [nextest doctest support](https://nexte.st/docs/running/) |
| lld, mold, nightly frontend and generic sharing | Measure linking on the real target first. Rust 1.90 already defaults to LLD on x86-64 GNU/Linux. Spindle's Alpine image uses a different target environment, so verify the actual linker, ABI and runtime output if testing a change. The Rust compiler team enabled the parallel frontend on nightly in November 2026 and replaced the old tuning guidance with `--jobs-frontend`. Gains vary with Cargo's existing parallelism, code generation and memory. Keep these as per-target experiments with a stable baseline. Generic sharing alters inlining and can change binary size, so assess runtime and size as well as build time if evaluating it. [Rust stable LLD rollout](https://blog.rust-lang.org/2025/09/01/rust-lld-on-1.90.0-stable/) · [November 2026 frontend update](https://blog.rust-lang.org/2026/11/16/enabling-parallel-frontend-on-nightly/) · [Rust compiler discussion on generic sharing](https://github.com/rust-lang/rust/issues/142164) |

GAT owns the cache contract, timing output and smoke invocation. Keep Rust-specific dependency layering in each Dockerfile, where workspace, target and release inputs can be reviewed. Use the repository's pinned stable compiler for production acceptance and align the host CI primary lane with that pin, with any latest-stable compatibility lane evaluated separately. Publish images by building each required platform under its own compatible cache scope, with native runners preferred when profiling finds emulation significant. GitHub Actions cache space and retention are finite, so compare build minutes saved with the storage and runner cost before expanding writes across repositories. [GitHub cache limits](https://docs.github.com/en/actions/reference/workflows-and-actions/dependency-caching#usage-limits-and-eviction-policy) · [Docker multi-platform builds](https://docs.docker.com/build/building/multi-platform/)

## Padd baseline

On the Canvas startup edit at `497da7e`, the main image finished last of
five parallel image checks on `arc-linux-whengas`. The image job queued for
8m 38s after inventory. Runner start through checkout took 18s. The build
step through image load took about 25m 41s, including 24m 08s in Cargo and
17.5s exporting and unpacking the image. Smoke and cleanup took about 78s
combined. Cargo began compiling padd-core 986s into its layer.
[Baseline image job](https://github.com/whengas/padd/actions/runs/46246786620/job/141295992738)

### Padd single-runner acceptance

On the merged workspace layout, the first single-runner PR image check built
and smoked four images in 13m 54s. The ordinary Padd build/load took 349.1s
and its smoke took 100.9s. The preview runtime finished last.
[Migration job](https://github.com/whengas/padd/actions/runs/46265513387/job/141354478455)

Padd's writer reused dependency layers and occupied one runner for 7m 39s
(2s queue, 37s setup, 6m 52s preparation step). On the same runner class,
a paired PR changed a padd-core configuration diagnostic. Both paths
recompiled padd-core. Cargo took 6m 17s on the hit and 5m 58s on the forced
miss. Build/load took **400.9s on the hit and 366.4s on the miss**. Both
executables emitted the new diagnostic, both production smokes passed
(58s and 4s), and all eight executable hashes matched.
[Seed writer](https://github.com/whengas/padd/actions/runs/46265929930/job/141355771905)
· [Paired PR job](https://github.com/whengas/padd/actions/runs/46266682477/job/141358106952)

The hit was 34.5s slower on this edit. It ran first and overlapped other
image checks. The miss retained dependency-layer reuse. This pair showed
no PR latency saving to offset seed preparation. For the next service,
record concurrent work and run order, distinguish a missing seed from an
empty builder, and measure the crate rebuilt by the typical edit.

### Padd unified runtime (1.3.0 layout)

One ARC runner exercised the same padd-core diagnostic edit twice. The seed
hit saved 61s in Cargo (315s vs 376s), but sending the image archive took
109.8s vs 33.0s. Build/load plus the common production smoke took about
473s vs 458s. Both images showed the edit and all eight Rust executables
matched by SHA-256. The base writer occupied a runner for 367s. This ordered
hit-then-miss pair reused dependency and runtime layers, and showed no PR
latency or total runner-time saving. Record archive transfer and the cost of
preparing each base alongside Cargo time when benchmarking a large image.
[Paired job](https://github.com/whengas/padd/actions/runs/46328215618/job/141551796180)
· [Seed writer](https://github.com/whengas/padd/actions/runs/46326243770/job/141545606226)

After Padd adopted the parallel workspace check and removed its duplicate
PR release compilation, a real padd-core edit took 8m 38s from PR creation
through all checks (target 2m). The seeded image build/load took 456.7s,
including 310s of Cargo and 32.3s sending the archive. Production smoke took
8s. The concurrent workspace checks finished about 3m 42s after submission.
The single-runner layout removed a duplicate build, but a seed hit still
recompiled the edited core crate and its application consumer.
[Combined CI benchmark](https://github.com/whengas/padd/actions/runs/46335758747/job/141575608949)

For the same real first-party diagnostic edit, Padd compared normal release
compilation to per-package incremental compilation for padd-core and padd.
Cargo took 238.59s normally, 43.59s with warmed incremental state, and
266.05s with clean candidate artifacts and warm dependencies. The warm and
clean candidate builds produced identical SHA-256 values for all eight
executables. This is a compiler-stage result. The end-to-end 120s target
requires a new default-branch seed and a timed PR through all checks.
[Controlled compiler experiment](https://github.com/whengas/padd/actions/runs/46337247044/job/141580311799)

A repeated run timed the actual linker invocation inside rustc. Final linking
took 1.52s in the control and 1.55s in the warm candidate, within respective
Cargo times of 241.05s and 43.61s. Measure the final linker separately from
the executable's rustc invocation before changing linkers.
[Linker timing run](https://github.com/whengas/padd/actions/runs/46339346170/job/141587038577)

With the profile deployed, the real Padd edit completed in 205s end to end,
down from 518s on the previous equivalent edit. The immutable seed hit was
confirmed. Cargo release took 102s; build/load took 152.7s including a
36.8s image transfer. Smoke took 7.9s. Workspace verification and image
smoke finished within a second of each other, 85s over the two-minute PR
budget by final check. Treat both parallel paths as constraints. The base
included a subsequent dependency update; these PR runs measure observed
feedback, while the controlled compiler run isolates the profile change.
[Post-rollout acceptance](https://github.com/whengas/padd/actions/runs/46348446722/job/141616178790)

With immutable test and lint artifacts and builder-side smoke enabled, the
same diagnostic edit took 173s to go green, down from 205s. Cargo spent
86s on release compilation and 31.62s on test compilation in parallel.
The image stayed on the builder. Its build took 88.9s, and the separate
smoke invocation took 34.4s including setup. The check finished 36s after
verification ended. Include queueing and final job cleanup in the feedback
budget. Workspace artifact preparation cost 116.4s on this base.
[Timed edit](https://github.com/whengas/padd/actions/runs/46356956326/job/141643167215)
· [Workspace preparation](https://github.com/whengas/padd/actions/runs/46356614438/job/141642093856)

A separate ordered run loaded both images on one runner for executable
inspection. The seed hit took 124.0s to build and load plus 6.6s to smoke.
The forced miss took 561.1s plus 8.9s. Both images exhibited the edited
behavior and all eight executable hashes matched. For comparable evidence,
use one checkout, probe an unseeded revision without the writer marker, and
keep this additional workload outside the timed feedback run.
[Paired image comparison](https://github.com/whengas/padd/actions/runs/46357297336/job/141644259159)

With build and smoke combined in one invocation, a subsequent edit took
489s end to end. Both caches hit. The combined build and smoke took 457.7s,
including a 445.9s release instruction. Cargo reported 81s. The first Cargo
compilation message arrived at 363.5s in a step that requests a locked cache
mount and synchronizes the source tree. Record timestamps around source
synchronization before attributing the delay to the lock. A default-branch
build overlapped this measurement and the base dependency manifests changed.
[Single-invocation edit](https://github.com/whengas/padd/actions/runs/46360937896/job/141655709030)

Combining seed preparation on one runner took 208s on a measured base.
The repeated edit took 140s to final green. Release compilation started
0.322s into the seeded instruction and took 83s. Image build and smoke took
96.3s. Workspace test compilation took 99s in parallel after its seed missed.
Check that a source archive has identical bytes when produced by separate
jobs at different times. An explicit UTC date fixed locally reproduced
timestamp drift in the archive. A same-second comparison can hide this bug.
[Timed edit](https://github.com/whengas/padd/actions/runs/46369046401/job/141681381485)
· [Combined seed preparation](https://github.com/whengas/padd/actions/runs/46368553087/job/141679828235)

The paired image check loaded each image on the same runner and revision.
Build/load plus smoke measured 77.8s + 20.2s with the seed and 340.0s + 8.3s
on forced fallback. Both passed the changed-behavior assertion and all eight
executable SHA-256 hashes matched.
[Paired image verification](https://github.com/whengas/padd/actions/runs/46369469738/job/141682702068)

After fixing source archive timestamps, a fresh PR confirmed both cross-job
seed hits. The repeated Rust edit passed in 87s end to end, including 7s
queueing and 8s of runner setup. Image build and smoke took 65.8s (58.72s
release compilation). Concurrent test compilation took 22.95s, down from
99s on the workspace miss. Default-branch seed preparation occupied one
runner for 187s. The edit finished 33s inside its two-minute target. This
single warm measurement leaves long-run latency and aggregate runner
savings dependent on cache reuse and queue conditions.
[Acceptance run](https://github.com/whengas/padd/actions/runs/46378589439/job/141711958785)
· [Seed job](https://github.com/whengas/padd/actions/runs/46375153018/job/141700825690)

A repeat on the 1.3.6 base with shared-v0.1.113 took **111s** from PR
creation to all seven checks passing against a 120s goal. Both seeds hit.
Job creation and queueing took 7s combined, runner setup took 15s, and
the image build and smoke took 83.7s, including 77s of release compilation.
Test compilation took 27.06s in parallel. Seed preparation occupied a runner
for 203s. A separate edit that overlapped preparation took 172s. Record
whether the writer had already finished when measuring warm feedback.
[Warm edit](https://github.com/whengas/padd/actions/runs/46400687898/job/141786071161)
· [Overlapping edit](https://github.com/whengas/padd/actions/runs/46400132477/job/141784141105)
· [Preparation](https://github.com/whengas/padd/actions/runs/46399990232/job/141783643664)
