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

## Adoption

1. Roll out draft releases and the one-runner trusted Mac workflow. Validate a real release and failure retry before relying on it.
2. Require workflow lint and sync managed storage controls on both runner profiles. Verify custom uploaders and exceptions against the storage contract.
3. Use the existing private status relay for periodic inventory. Review coverage, alert delivery and live budget thresholds. Compare with billing separately.
4. Keep legacy cleanup until expiry and enforcement are proven. Measure queue time and job counts before retiring redundant checks.
