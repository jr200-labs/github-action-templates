# Actions storage

Commit exceptions to `.github/.shared-config.yaml` on the protected default branch. Require review for that file, workflows, actions and CI scripts. An absent policy denies all transfers. Invalid settings and lookup failures stop the resolver. Both runner profiles use the same policy. Python 3.10+ and Mike Farah yq v4 must be available on the runner.

For example, allow small screenshots and test reports only.

```yaml
storage:
  artifacts:
    enabled: true
    allow: [screenshots, test-reports]
    max-size-mib: 10
    retention-days: 1
```

| Key under storage | Effect of enabled being true |
|---|---|
| artifacts | Permits selected categories. Omitting allow permits all ordinary categories. |
| docker-images | Permits verified OCI image handoff independently of ordinary artifacts. |
| docker-build-records | Permits bounded build timing reports. Native Buildx uploads stay disabled. |
| cache | Permits supported cache transfers. A local-only policy or configured Zot staging registry can still disable them. |

The first three keys accept an integer max-size-mib from 1 through 5120 (default 50) and retention-days from 1 through 5 (default 1). These limits apply per upload. Cache accepts only enabled. Ordinary categories are test-reports, screenshots, release-candidates, diagnostics, wheels, docs, benchmarks, verification and appcasts.

Use the shared upload action with a literal file or directory per line under the workspace or runner temporary directory. Give custom artifacts a category prefix for the audit. Use the matching shared download action for handoffs. Pin actions through the shared release process.

```yaml
- uses: jr200-labs/github-action-templates/actions/upload-artifact@master
  with:
    category: screenshots
    name: screenshots-example
    path: reports/screenshots
    required: 'false'
```

Uploads recheck default-branch permission and stage up to 10,000 regular files within the uncompressed size cap. The action rejects hidden files and symlink entries. A required transfer fails when denied. An optional transfer skips when denied. The shorter of requested and approved retention wins. GitHub's stored archive size may differ from the staged bytes.

Use Zot for local verified image promotion. Hosted Rust image releases require docker-images. Cross-run macOS signing uses the [private handoff](private-macos.md) when configured. Otherwise it requires release-candidates. Set a suitable size limit before enabling those releases. Missing required proof stops publication. Keep trusted release checks intact when moving to private handoffs. No automatic fallback to GitHub storage is permitted.

Require the runner lint check and restrict actions to reviewed implementations. Lint detects known direct actions, implicit caches and common direct calls in workflow steps and CI script directories. It cannot sandbox arbitrary code, inspect remote actions or prevent an unreviewed workflow from running before review. Protect the default branch, review changes to trust boundaries and configure spending limits separately. Existing stored data expires independently.

## Organization audit

Schedule the shared audit action every six hours in each organization's defaults repository. Use an installation token with read-only Actions and Contents access to all repositories. Set minimum-repositories from an independent inventory and ACTIONS_STORAGE_QUOTA_MIB from the organization's plan. A count floor cannot detect every substitution in the first scan. Subsequent scans also compare names against previous coverage. Review legitimate removals when reconciling history.

Private summaries list visible artifacts with source runs, sizes, expiry, exceptions, violations and separate cache totals. Public summaries show counts only. Unknown names need review. Current policy is compared with today's inventory. Earlier grants may have changed. The report estimates UTC month-to-date private artifact GiB-hours and projects existing files through expiry. It misses uploads deleted between scans, time after the last observation of a vanished file and earlier data unavailable at onboarding. Verify billing separately.

The workflow signals incomplete coverage, missing quota or delivery, invalid policy, violations, threshold crossings at 50%, 75% and 90%, and projected exhaustion. New alerts are delivered at detection and a daily report is due on the first successful scan of each UTC day. Audit runs never upload Actions artifacts.

## Private delivery

Deploy scripts/storage-collector.py as a WSGI application behind authenticated HTTPS on owned infrastructure. Use a separate service account, database and secret per organization. Restrict access to the runner network and the private report destination. Enforce HTTPS at the proxy, provide the correct WSGI scheme, limit request bodies to 16 MiB and disable request body logging. Keep the database directory private and manage retention and backups locally.

* Set STORAGE_OWNER to the organization and STORAGE_DATABASE to an absolute SQLite path.
* Configure STORAGE_AUDIT_TOKEN on the collector and as a repository secret. Set the repository secret STORAGE_AUDIT_URL to the HTTPS base URL without the organization suffix.
* Set STORAGE_NOTIFY to an absolute executable for the private Padd delivery adapter. It receives the report JSON on stdin with a minimal environment. Read adapter configuration from protected local files. Send the daily summary when daily is true and the new alerts in notify. Deduplicate on organization and observed time. Return success within ten seconds after durable acceptance. The supervisor storage-audit command implements this interface via a protected wrapper. Configure the destination outside the workflow.
* Authenticated GET /<organization> returns the latest accepted state or an empty object. POST to the same path persists the report after required delivery succeeds. Failure returns an error and leaves the previous cursor in place for retry. Verify the first private report and a failed delivery before retiring existing cleanup jobs.

See [the rollout checklist](storage-plan.md) for the remaining administrative controls.
