# GitHub Actions storage rollout

Scope covers all participating organizations. Keep incident evidence and billing records private.

## Contract

GitHub storage is off by default. Only reviewed .github/.shared-config.yaml in each consumer can grant an exception. Missing permissions deny writes. Malformed declarations fail validation. Feature branches and pull requests cannot grant themselves permission. RUNNER_PROFILE switches capacity independently of storage. Preserve existing required status names and use existing jobs. Summaries and local caches remain available. Final registries and GitHub Releases are distinct from temporary Actions artifacts.

Example opt-in, with each capability independently disabled unless explicitly enabled.

```yaml
storage:
  artifacts:
    enabled: true
    retention-days: 1
    max-size-mib: 50
    allow: [test-reports, screenshots, release-candidates]
  docker-images:
    enabled: false
  cache:
    enabled: false
  docker-build-records:
    enabled: false
```

## Work and rollout order

1. P0. Correct #619 so failover cannot activate storage. Cover caches, implicit tool caching, Docker build records, diagnostic archives, screenshots, test reports and image handoffs.
2. P0. Centralize policy resolution, upload, download and summary handling in GAT. Validate category, measure bytes before transfer, bound retention and report decisions. No automatic GitHub fallback. Integrate strict generation and mandatory lint into #618 and legacy checks. Detect direct actions, nested actions, scripts, implicit caches, storage overrides and unapproved third-party uploaders.
3. P1. Protect #617 release gates. Use Zot and digest verification for images, private storage or a single trusted runner for signed macOS archives, local caches and same-job wheel builds. Use summaries or private storage for diagnostics and benchmarks. Fail required handoffs closed and leave drafts unpublished.
4. P1. Run one audit every six hours per organization with bounded concurrency. Include all repos, even inaccessible ones. Record current artifacts, names, bytes, workflows, timestamps, expirations, exceptions, violations, source links and cache usage separately. Distinguish actual billing from estimated GiB-hours, quotas, projections and coverage gaps. Store history externally on owned infrastructure. Send Padd daily summaries and immediate alerts. Never upload audit artifacts.
5. Alert immediately on unauthorized, oversized or over-budget uploads, projected exhaustion and 90% usage. Warn at 50% and incomplete coverage, escalate at 75%. Do not assume a budget stops included usage.
6. P1. Inventory and migrate bespoke consumer workflows. Review exceptions via protected branch. Sync pinned shared refs after release, retain existing CI status names and check both runner profiles.
7. P2. Validate organization action restrictions against the guarded path, protect policy and workflow edits, require lint, configure hard spending limits where supported. No blanket ban that breaks approved exceptions. Keep existing expiry cleanup until centralized coverage and retention enforcement are verified. Then retire redundant cleanup jobs, targeting four scheduled starts per organization per day.
8. Verify default denial, per-capability opt-in, malformed policy, untrusted config, limits, both runner profiles, failure and skipped publishers, audit pagination, partial coverage, historical accounting, notification delivery and zero audit artifact writes. Confirm live rollout separately from code tests.
