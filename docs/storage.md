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

Use the shared upload action with a literal file or directory per line under the workspace or runner temporary directory. Use the logical name for upload and download. The wrappers encode the resolved category in a versioned label such as gat-v1-screenshots--example. Existing release protocol names stay unchanged. The audit reads the stored label and compares the category to the approved policy. A label alone cannot prove the identity of the uploading workflow. Use the matching shared download action for handoffs. Pin actions through the shared release process.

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

Schedule the shared audit action every six hours in each organization's defaults repository. Use an installation token with read-only Actions and Contents access to all repositories. Set minimum-repositories from an independent inventory and ACTIONS_STORAGE_QUOTA_MIB from the organization's plan. A count floor cannot detect every substitution in the first scan. Store an independent list of expected repository basenames in the protected STORAGE_EXPECTED_REPOSITORIES secret. Separate names with commas or spaces. Subsequent scans compare against previous coverage too. After reviewing a rename or deletion, update the expected list and count floor and add the old basename to the STORAGE_RETIRED_REPOSITORIES variable for one successful scan. Current or required names cannot be retired. Removal preserves historical usage.

Private summaries list visible artifacts with source runs, sizes, expiry, exceptions, violations and separate cache totals. Public summaries show counts only. Unknown names need review. Current policy is compared with today's inventory. Earlier grants may have changed. The report estimates UTC month-to-date private artifact GiB-hours and projects existing files through expiry. It estimates natural expiry through the scheduled expiration and shows an uncertainty range for early deletions. Uploads deleted between observations and data unavailable at onboarding can still be missed. Verify billing separately.

The workflow signals incomplete coverage, missing quota or delivery, invalid policy, violations, threshold crossings at 50%, 75% and 90%, and projected exhaustion. New alerts are delivered at detection and a daily report is due on the first successful scan of each UTC day. Audit runs never upload Actions artifacts.

## Private delivery

Deploy scripts/storage-collector.py as a WSGI application behind authenticated HTTPS on owned infrastructure. Use a separate service account, database and secret per organization. Restrict inventory access to the runner network. Expose the signed event route separately to the webhook sender. Enforce HTTPS at the proxy, provide the correct WSGI scheme, limit request bodies to 16 MiB and disable request body logging. Keep the database directory private and manage retention and backups locally.

* Set STORAGE_OWNER to the organization and STORAGE_DATABASE to an absolute SQLite path.
* Configure STORAGE_AUDIT_TOKEN on the collector and as a repository secret. Set the repository secret STORAGE_AUDIT_URL to the HTTPS base URL without the organization suffix.
* Set STORAGE_NOTIFY to an absolute executable for the private Padd delivery adapter. It receives the report JSON on stdin with a minimal environment. Read adapter configuration from protected local files. Send the daily summary when daily is true and the new alerts in notify. Use delivery_id as the stable key for a notification batch. Return success within ten seconds after durable acceptance. The supervisor storage-audit command implements this interface via a protected wrapper. Configure the destination outside the workflow.
* Authenticated GET /<organization> returns the latest accepted state or an empty object. POST saves the observation and pending notifications in one transaction. A send failure leaves the alert queued for retry without losing history. Each message contains up to 12 new alerts with critical usage alerts first. Delivery is at least once. The database retains snapshots for 62 days on new writes, with pending deliveries retained separately. Verify the first private report and a failed delivery before retiring existing cleanup jobs.

See [the rollout checklist](storage-plan.md) for the remaining administrative controls.

## Event processing

Run one supervised process per organization with python3 scripts/storage-collector.py --worker alongside the WSGI application. Both processes need the same private database and STORAGE_OWNER. Only the worker needs the notification adapter and STORAGE_READ_TOKEN_FILE, a file mounted by the installation token rotator with read-only Actions and Contents access. Supply STORAGE_WEBHOOK_SECRET to the HTTPS receiver. Register workflow_run and workflow_job webhooks at the HTTPS base URL plus /<organization>/events using that secret. Subscribe only trusted organizations. Ensure the proxy preserves the exact signed body, limits request sizes and never logs payloads.

Completed jobs and runs queue a scan of the affected repository. The worker coalesces overlapping scans, checks the current default-branch policy and sends new alerts without allocating another Actions runner. Missing permissions are reported and retried. Run python3 scripts/storage-collector.py --health from the service monitor. It exits unsuccessfully for a missing worker heartbeat, a full inventory older than seven hours or a queued task older than five minutes. The scheduled full scan remains necessary for outages, inaccessible repositories and coverage checks. A job finishing triggers observation. No system that polls after completion can guarantee detection of a file created and deleted within the same job.
