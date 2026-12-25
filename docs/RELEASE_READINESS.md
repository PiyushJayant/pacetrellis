# Release readiness

**Phase 11 remains on hold.** Keep GCP services suspended and billing disabled. Actual service and billing state are unverified. No authentication, provider reads, hosted jobs, spending, deployment or traffic changes are authorized.

## Candidate boundary

The [implementation plan](RELEASE_ACCEPTANCE.md#acceptance-by-capability) covers Phases 0–10, including privacy and reporting. The sole maintainer's offline acceptance applies to the frozen tag `rc-c66c3e8` only. Preserve the tag and its original approval. A successor containing the new controls needs a clean commit, fresh qualification and a separate decision. Keep release evidence in restricted storage outside Git.

## Conditions for reconsidering Phase 11

1. Review the exact candidate, proposed staging actions, costs, recovery and cleanup. Follow the [single-maintainer process](MAINTAINER_APPROVAL.md) only for eligible isolated staging work with documented authority and explicit acceptance of the risks. Otherwise use [independent approval](CLOUD_AUTHORIZATION.md#operation-records).
2. Require written authorization for a bounded window, separate project owner and cost decisions for each operation, and a separate decision for billing activation. Establish a stop threshold, recovery reserve, alternate recovery access and follow-up for residual charges under the [operator checklist](OPERATOR_CHECKLIST.md#before-opening-a-window).
3. Keep hosted CI and protected builds on hold. A future successor can use [reviewed manual CI](MAINTAINER_APPROVAL.md#hosted-checks) after separate authorization. Before deployment, require a successful result at the exact commit, a protected build and independently verified digests for all four images. Offline tests cannot supply hosted evidence.

Production requires verified staging cleanup, release from suspension, independent review and fresh authorization for each [traffic change](ROLLOUT.md). Follow [verified suspension](SHUTDOWN.md) on completion, interruption or failure.
