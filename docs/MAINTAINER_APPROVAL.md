# Single-maintainer staging approval

**Phase 11 is on hold.** These instructions define a future review. They do not authorize sign-in, hosted runs, provider reads, billing, deployment or spend. Preserve both frozen release tags unchanged. A successor needs its own clean commit, offline evidence and decision.

## What one maintainer can approve

One maintainer can prepare a request and later decide whether to execute that **one staging operation**. Use this path only when the maintainer has documented project and spending authority and no external requirement demands a separate reviewer. Keep the [independent process](CLOUD_AUTHORIZATION.md#operation-records) for other profiles and any required separation of duties. Production, traffic promotion, combined `full`, native reporting and CDC are outside this path.

Record the risk that one person controls preparation, review and execution. A second account cannot provide independence. Automated tests and any AI review are supporting evidence. A maintainer with administrative access can change systems, secrets or records. Restrict routine access, keep administrative and recovery credentials separate, and retain audit evidence outside the operator machine. A solo process cannot protect against deliberate changes by the same administrator.

## Two decisions in separate sessions

1. **Prepare the request.** On a clean, reviewed release, confirm the [staging constraints](CLOUD_AUTHORIZATION.md#operation-records), exact target, protected configuration and rollback baseline. Record every effect, prior state, test result, pricing source, cleanup step, deadline and emergency access path. Keep credentials, raw tokens and user data out of the request. Preserve the exact UTF-8 bytes and their SHA-256 in restricted storage. End the preparation session.
2. **Review and decide.** Reopen those bytes in a separate session. Verify the release evidence, CI and build records where required, exposure, authority, rollback, shutdown readiness and remaining time. Record separate project owner and cost decisions even when one person holds both responsibilities. Require explicit acceptance of sole-control risk and a separate billing decision. Refuse any missing, stale or inconsistent evidence. Preserve a distinct final decision referencing the prepared digest. The software compares the identifiers, timestamps and digests. It cannot establish that a person performed the review or held the stated authority.
3. **Execute only after authorization.** Verify protected copies of both documents and the one-use permit. A new operator, cloud operation, host, release, target, configuration, inventory, amount or expiry needs a new preparation and decision. Stop on uncertainty. Never treat a failed or interrupted run as permission to retry.

## Record format

Both documents are strict JSON objects with unique keys. Use lowercase SHA-256 hex, positive decimal strings for run IDs and ISO 8601 UTC timestamps. Keep each document within 64 KiB. Install the exact bytes without reformatting or adding a newline.

| Prepared request field | Required value |
|---|---|
| `schema` | `request/sole-v1` |
| `operator`, `action`, `target`, `release`, `config_sha256`, `resources` | Same exact matching rules as the [operation record](CLOUD_AUTHORIZATION.md#operation-records). Both profiles must be `staging`. Billable requests require `ANALYTICS_BACKEND=federated` and `ENABLE_DATASTREAM=false`, including general deployments. The zero-spend emergency path stays available if those settings drift, with its own exact configuration approval. Use the actual local login or hosted `login+actor`. Omit `reviewer` and `issued_at`. |
| `host` | Local Linux uses `linux:` followed by SHA-256 of the stripped, 32-character machine ID. Hosted execution uses the exact workflow reference `PiyushJayant/pacetrellis/.github/workflows/cloud-validation.yml@refs/heads/main` followed by `#` and the reserved workflow run number. Never clone a machine identity or reset the journal. |
| `prepared_at`, `cutoff_at`, `expires_at` | Preparation precedes final issue. Issue must be no later than now. The cutoff is exclusive, before expiry for billable actions. Leave enough time for recovery. Expiry is at most 24 hours after preparation. |
| `currency`, `spend_cap_minor`, `stop_at_minor`, `exposure` | Use the budget currency and integer minor units. Include exactly `accrued_minor`, `pending_minor`, `estimate_minor`, `reserve_minor` inside exposure. Follow the rules below. |
| `observed_at` | Billable requests only. Time of the cost observation, no later than preparation and at most five minutes old at review and launch. |
| `rollback_target`, `cleanup_owner`, `cleanup_authority`, `billing_disablement_owner` | Real, verified accountability and recovery target. The same maintainer may cover these responsibilities with working access outside the runner. |
| `ci_run_id`, `build_run_id` | Hosted `build` requires the CI ID. Hosted `migrate`, `deploy` and `verify` require both IDs. Omit both fields in every other case. These IDs differ from the reserved run number. |

| Final decision field | Required value |
|---|---|
| `schema`, `request_sha256` | `operation/sole-v1` and the SHA-256 of the exact prepared request bytes. |
| `approver`, `issued_at` | Same identity as the operator and a later UTC review time. |
| `decision` | `APPROVE_STAGING_AND_ACCEPT_SINGLE_MAINTAINER_RISK` only after an explicit written decision. |
| `evidence` | Distinct SHA-256 references for `offline`, `window`, `owner`, `finops`, `recovery`. Add `billing` for billable actions and `ci` for build. For `migrate`, `deploy`, `bootstrap-assistant`, `assistant`, `toolbox`, `verify`, `lifecycle`, `privacy`, `staging-probe` and `resume`, add both `ci` and `protected_build`. Use the exact five-line release manifest digest for `protected_build`. |

Compare every reference against its actual restricted record before approval. A correctly formatted digest alone cannot establish external evidence. The hosted release checks additionally verify GitHub records and the installed manifest where applicable. Local execution needs a manual provenance check.

## Spending and recovery

Include activity since the window opened, delayed and in-flight costs, retained resources, retries and shutdown. Allow for the maximum exposure of the proposed action. All quantities must be nonnegative integers. For billable work the estimate and reserve are positive. Accrued plus pending plus estimated cost must be strictly below the stop threshold. The stop threshold plus reserve must fit within the cap. Allocate the whole window across actions. Never overlap local and hosted work against the same budget.

The [supervisor](../setup/maintainer.py) checks this estimate and stops the local process group at cutoff. A billable run locks the local journal directory. These controls cannot meter provider usage, cancel remotely submitted jobs or enforce a hard invoice limit. Monitor time, actual costs, outstanding work and alerts throughout. Halt on missing observations, imminent threshold breach, failed tests, expired evidence, loss of visibility or inability to recover.

Before opening a window, arrange a separate recovery login and device, plus distinct zero-spend decisions and permits for `suspend` and `cost-status`. For a fresh staging installation, also prepare the separately scoped [first-install suspension](SHUTDOWN.md#interrupted-first-installation). Set both thresholds and all four exposure values to zero. Omit billing evidence and observation time. Keep billable operations disabled, billing acknowledgment unset at `NOT_ACKNOWLEDGED` and activation at `NEVER`. Follow [verified suspension](SHUTDOWN.md), including fresh drain evidence and a new authorization for each retry. Confirm billing disablement through a separate readback and reconcile delayed charges. Keep unknown outcomes open.

## Protected Linux execution

Run the supervisor as an ordinary nonroot process, never as the system or container init process (PID 1). Its children must be able to inspect their own parent process metadata and the consumed permit through `/proc`. Use a trusted Linux host with a stable machine ID, local filesystem, reliable clock, Git, Bash, the audited interpreter and required deployment tools. Separate administrative provisioning from nonroot execution. Never put approval material in Git, deployment configuration, application images or release artifacts.

- Install both documents at `/etc/pacetrellis/approvals/<sha256>.json` under the [protected store rules](CLOUD_AUTHORIZATION.md#operation-records). Supply only the final digest as `CLOUD_APPROVAL_SHA256` through the protected operator environment.
- Under root-owned `/var/lib/pacetrellis` with no group or other write access, provision `operations` owned by the operator with mode `0700`, and `permits` owned by root with mode `0770` and a dedicated operator group. Keep all parents real root-owned directories without group or other writes.
- After approval, install one regular root-owned, single-link file `permits/<request_sha256>` with mode `0440` and the same group. Its content is exactly the 64 ASCII characters of the request digest. Never reissue a spent permit. Protect issuance history outside the host.
- The sole entry point for this mode is `python -I -B setup/maintainer.py ACTION [ARGUMENTS]`. It routes emergency actions to the shutdown path and other actions through the billing wrapper. The child repeats the exact scope checks before provider access. Direct wrapper calls with a solo record fail.
- The supervisor exclusively creates `operations/<request_sha256>.jsonl`, records the claim, consumes the permit and holds its open file descriptor. Repeated checks must come from descendants of the live supervisor with the locked claim and consumed root-owned permit. Archive the journal, both records, redacted logs, actual effects and closure separately. Missing completion requires investigation. Cancellation, a failed launch or a timeout never grants a retry.

## Hosted checks

The [CI workflow](../.github/workflows/ci.yml) keeps push and pull request checks. Publishing can trigger hosted work including Google registry reads. During the hold, publish only with explicit permission and `[skip ci]` on each push and merge commit. Publication does not authorize a hosted run. Manual CI is only for a separately authorized successor on `main`. Set protected repository variables `CI_REVIEWED_COMMIT`, `CI_REVIEWED_TREE`, `CI_REVIEWED_ACTOR`, `CI_REVIEWED_RUN_NUMBER`, `CI_REVIEWED_START_EPOCH` and `CI_REVIEWED_END_EPOCH`. Supply the same full SHA as `expected_commit`. Reserve a single first attempt within a UTC interval of at most 24 hours. Verify the exact commit, tree, workflow, actor, protected variables and final successful job. Retire the variables after use. Runner and database allocation can precede rejection. CI grants no deployment authority.

The [cloud workflow](../.github/workflows/cloud-validation.yml) remains a separate protected dispatch. For a solo run, install the prepared bytes as `CLOUD_REQUEST_JSON`, the decision as `CLOUD_APPROVAL_JSON` and its independently computed digest as `CLOUD_APPROVAL_SHA256`. Use first attempt only. Never set the request secret for an independent record. Reserve the exact workflow run number on `main`. A new dispatch or rerun cannot reuse that identity. Remove the secrets after the attempt. Preserve the protected logs outside the ephemeral runner.

Before cloud authentication, hosted build, migration, deployment and verification require a successful push or manual CI run for the exact commit on `main` and successful required test steps. Migration, deployment and verification also require a separate successful protected build, matching manifest bytes and four immutable image references. Verify attestations separately. See [hosted evidence checks](../setup/hosted_evidence.py). Neither a prior tag nor a different commit with an identical tree supplies these results.
