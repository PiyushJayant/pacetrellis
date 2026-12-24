# Release readiness

**Phases 0–10 are complete and approved offline under single-maintainer review.**
The candidate is ready for a Phase 11 entry review. **Phase 11 remains on hold.**
Keep GCP services suspended and billing disabled. Service and billing state are
unverified. No provider reads, authentication, hosted workflows, spending or
deployment are authorized.

## Scope of approval

The [implementation plan](RELEASE_ACCEPTANCE.md#acceptance-by-capability)
covers all offline phases, including privacy (4A) and reporting (4B).
The [offline decision](RELEASE_ACCEPTANCE.md#decision) applies only to the
candidate identified in the restricted review record. Keep the exact commit,
tree, checksums, test results and approval outside the repository. Approval does
not transfer to a later commit, even if only the documentation changed.

## Phase 11 entry and deployment requirements

1. Obtain independent sign-off on the exact candidate, proposed actions,
   scope and cleanup plan. Single-maintainer approval does not satisfy this step.
2. Obtain written authorization for the live window and separate project owner
   and FinOps approval for each operation. Document the deadline, spend limits,
   rollback, cleanup and independent verification in the
   [operator checklist](OPERATOR_CHECKLIST.md#before-opening-a-window).
   Billing activation requires its own decision.
3. Keep hosted CI and protected builds on hold. The offline run provides no
   hosted CI result or protected build record. Require both for the exact
   commit before deployment under the [release checks](OPERATOR_CHECKLIST.md#review-by-owner).

Production traffic requires verified staging cleanup, explicit release from
suspension, fresh production evidence and a separate decision for each
[traffic change](ROLLOUT.md). Follow [verified suspension](SHUTDOWN.md) on
completion, interruption or failure.
