# Actions storage

Commit exceptions to `.github/.shared-config.yaml` on the protected default branch. Require review for that file, workflows, actions and CI scripts. An absent policy denies all transfers. Invalid settings and lookup failures stop the resolver. Both runner profiles use the same policy. Python 3.10+ and Mike Farah yq v4 must be available on the runner.

Screenshots are image files captured by tests. Selecting `screenshots` permits
their upload when a workflow requests it. It does not capture any images.
For example, allow small screenshots and test reports only.

```yaml
storage:
  max-total-mib: 50
  artifacts:
    enabled: true
    allow: [screenshots, test-reports]
    max-size-mib: 10
    retention-days: 1
```

| Key under storage | Effect of enabled being true |
|---|---|
| artifacts | Permits selected categories. An explicit nonempty allow list is required. |
| docker-images | Permits verified OCI image handoff independently of ordinary artifacts. |
| docker-build-records | Permits bounded build timing reports. Native Buildx uploads stay disabled. |
| cache | Permits supported cache transfers. A local-only policy or configured Zot staging registry can still disable them. |

The first three keys accept an integer max-size-mib from 1 through 5120 (default 50) and retention-days from 1 through 5 (default 1). These limits apply per upload. Cache accepts only enabled. Ordinary categories are test-reports, screenshots, release-candidates, diagnostics, wheels, docs, benchmarks, verification and appcasts.

Use the shared upload action with a literal file or directory per line under the workspace or runner temporary directory. Use the logical name for upload and download. The wrappers encode the resolved category in a versioned label such as gat-v1-screenshots--example. Existing release protocol names stay unchanged. The audit reads the stored label and compares the category to the approved policy. A label alone cannot prove the identity of the uploading workflow. Use the matching shared download action for handoffs. Pin actions through the shared release process.

Replace `shared-v1.2.3` with the same published tag as the consumer configuration.

```yaml
- uses: jr200-labs/github-action-templates/actions/upload-artifact@shared-v1.2.3
  with:
    category: screenshots
    name: screenshots-example
    path: reports/screenshots
    required: 'false'
```

Uploads recheck default-branch permission and stage up to 10,000 regular files within the uncompressed size cap. The action rejects hidden files and symlink entries. A required transfer fails when denied. An optional transfer skips when denied. The shorter of requested and approved retention wins. GitHub's stored archive size may differ from the staged bytes.

Use Zot for local verified image promotion. Hosted Rust image releases require docker-images. Mac releases use a single trusted workspace.

Set storage.max-total-mib to the total live artifact allowance (1 through 5120 MiB, default 50).
Allow Actions read in both caller and reusable workflow for approved uploads.
Before staging a transfer, the wrapper subtracts all visible unexpired artifacts,
including bespoke uploads, from this allowance. It caps the uncompressed snapshot
at the smaller of this remainder and the per-upload cap. A partial inventory or
exhausted allowance blocks the upload. Simultaneous writes, archive overhead and
inventory lag can exceed this snapshot. This does not limit caches or accrued billing.

Require `commitlint / commitlint`, which includes the runner and storage checks, and restrict actions to reviewed implementations. Lint detects known direct actions, implicit caches and common direct calls in workflow steps and CI script directories. It cannot sandbox arbitrary code, inspect remote actions or prevent an unreviewed workflow from running before review. Protect the default branch, review changes to trust boundaries and configure spending limits separately. Existing stored data expires independently.

## Organization audit

Use the existing private status relay for read-only inventory outside Actions. Check coverage against an independent
list, compare live artifacts with the repository policy, report caches separately and
alert on new exceptions. No audit artifacts, callback service or runner job are required.
