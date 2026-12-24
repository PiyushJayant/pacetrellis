# Release readiness

**Offline acceptance pending.** [PR #15](https://github.com/PiyushJayant/productivity-intelligence-platform/pull/15) follows the [single-maintainer process](IMPLEMENTATION_PHASES.md#single-maintainer-review-for-pr-15). Run the full [local acceptance sequence](IMPLEMENTATION_PHASES.md#local-acceptance-sequence) on the exact candidate with stable CPython 3.15. Record the results and confirm cleanup before merging.

**Phase 11 is locked.** Keep GCP services suspended and billing disabled. The offline checks involved no GCP access, hosted workflow, deployment or billing change. Live state remains unverified. [Entry to Phase 11](IMPLEMENTATION_PHASES.md#phase-11-all-billable-and-live-operations) requires independent review of the exact candidate and separate authorization for each live action.

## Audit against the implementation plan

Review every item in [Phases 0–10](IMPLEMENTATION_PHASES.md). Keep the candidate on hold until the domain, database, reliability and change checks pass.

## Offline inputs

Verify the archives below against their SHA-256 values before use. Both ZIPs and the Python base are retained outside Git. The Linux ZIP includes the Toolbox index, its platform image, the wheels and the reviewed hash list. Follow the [offline image instructions](../README.md#offline-image-checks) to restore the local bases when needed.

| Bundle | SHA-256 |
|---|---|
| `python-offline-windows-x64-315.zip` | `a76315a7b0b44063236dfb54cfcba06ec769f4bd78b22df4cd9a2b3f55304639` |
| `python-offline-linux-amd64-315.zip` | `bd19e3835710076efcacfa04cc5ce8ee067115f8a6865bb9f0ff68cac4d6db9e` |
| `python-base-315-linux-amd64.tar` | `e1f6cd39ef54f93f3c0fedfc00fa70d243afe170d7fd0e00b7030c21a361fe1c` |
