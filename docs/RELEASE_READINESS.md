# Release readiness

**Live release on hold.** Keep GCP services suspended and billing disabled.
Service and billing state are unverified. No provider reads, authenticated
operations, hosted workflows, paid activity or deployment are authorized.

## Conditions for release

- **Offline qualification.** Release engineering must reproduce the exact
  candidate using the [local acceptance sequence](RELEASE_ACCEPTANCE.md#local-acceptance-sequence).
  Independent reviewers check the domain, database, reliability and change
  criteria. Any missing check, unresolved blocker or unverified cleanup
  keeps the candidate on hold.
- **Live validation.** A successful offline review grants no cloud access.
  Independent review and written project owner and FinOps approval are
  required for each action under the [operator checklist](OPERATOR_CHECKLIST.md).
  Billing activation requires a separate decision.
- **Production traffic.** Require verified staging cleanup, explicit release
  from suspension, fresh production evidence and a separate decision for each
  [traffic change](ROLLOUT.md). Follow [verified suspension](SHUTDOWN.md)
  on completion, interruption or failure.

Keep candidate-specific test outputs, input checksums and decisions in the
restricted review system outside this repository. Do not use a prior run to
approve changed inputs.
