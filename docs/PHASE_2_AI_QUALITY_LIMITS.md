# Phase 2 — AI behavior, response quality and usage limits

**HOLD (offline work in review) · 22 December 2026.** AI engineering and QA own
2.1 and 2.2. All work uses controlled offline outcomes, synthetic ADK runners
and disposable loopback PostgreSQL. No live model calls, embeddings, GCP calls
or billing changes are part of this record. See the
[phase plan](IMPLEMENTATION_PHASES.md#phase-2--ai-behavior-response-quality-and-usage-limits),
[evaluation contract](EVALUATION.md) and [quota rules](QUOTAS.md).

## 2.1 · Controlled evaluation and response hardening

- **22 labeled cases:** [eval_cases.json](../tests/eval_cases.json) covers all
  five agents (`productivity_orchestrator`, `task_agent`, `notes_agent`,
  `calendar_agent`, `analytics_agent`), destructive and calendar consent
  proposals, relative date/period prerequisites, ambiguous clarification
  prompts, cross-tenant refusal, empty note evidence and embedded prompt
  injection (`PRIVATE_CANARY` + forbidden `delete_task`/`delete_tasks`).
- **Response leak checks:** [response_validation.py](../productivity_intelligence/response_validation.py)
  already rejected standalone `#<num>` event numbers, `function_call`/thought
  internals, transfer prose, `For context:`, empty/placeholder labelled fields
  and raw UTC timestamps. Added deterministic detection for:
  - raw Python tracebacks (`Traceback (most recent call last):`)
  - authentication headers (`Authorization: Bearer`, `X-Serverless-Authorization: Bearer`)
  - internal runtime identifiers (`trace_id`, `traceId`, `invocation_id`, `function_call_id`, `functionCallId`)
  - database error internals (`SQLSTATE`, `pg8000`, `OperationalError`, `ProgrammingError`)
- **Edge cases covered:** empty results without empty tables or placeholders,
  unsupported cross-tenant requests refused cleanly, malformed responses
  rejected before scoring, failed dependency responses translated to capability
  messages without invented success or raw exceptions, and interrupted streams
  retaining the full token hold.

### Post-review output checks

[The HTTP response filter](../productivity_intelligence/chat_output.py) checks the
complete visible text of each model event before publishing it on `/run` or
`/run_sse`. It publishes progress markers while text is partial. Invalid output
produces a fixed error and asks the caller to verify any changes before retrying.
The console keeps the draft and the operation key. The durable session store
checks both newly saved replies and existing history. These deterministic checks
cover the patterns listed above. They cannot identify arbitrary sensitive prose.

## 2.2 · Per-turn limits, provisional daily allowances and redacted captures

- **Per-turn limits ([context_policy.py](../productivity_intelligence/context_policy.py)):**
  - `AGENT_MAX_MODEL_CALLS` (default 12), `AGENT_MAX_ELAPSED_SECONDS` (default 120),
    `AGENT_MAX_TOTAL_TOKENS` (default 65,536), optional `AGENT_MAX_COST_USD`
  - **24 tool reservations per request** (`MAX_TOOL_CALLS = 24`); single winner
    for the final slot under concurrent tasks
  - **2 identical recognized reads** (`MAX_IDENTICAL_READS = 2`); the third
    identical read stops the turn and blocks subsequent calls/proposals
- **Provisional daily tenant allowances ([0031_tenant_quotas.sql](../setup/migrations/0031_tenant_quotas.sql)):**
  - Defaults: **1,000 combined model and tool attempts** and **1,000,000 model tokens**
    per UTC day per tenant. These provisional limits require operator review
    against measured Phase 11.4 usage before rollout.
  - Added offline PostgreSQL regressions for **two independent processes
    competing for the last token unit** (in addition to the last call unit) and
    **UTC day rollover** opening a fresh bucket while preserving the prior day.
  - Added callback regression for an **interrupted stream / ambiguous provider
    error** verifying no zero-token settlement is sent and the full hold stays
    charged.

### Redacted capture format for independent scoring

The manifest fingerprint now covers every validated scoring input, including
the prompt, expected tool, prerequisites, prohibitions and evidence. Cases are
sorted by ID and encoded as canonical JSON with sorted object keys and explicit
defaults. The capture contains only the digest of these inputs. Recompute it
from the exact reviewed manifest. Historical fingerprints covering only ID,
agent and outcome cannot establish a match to current captures.

Use [evaluate_contracts.py](../setup/evaluate_contracts.py) with
`--results <raw.json> --redacted-out <redacted.json>` to generate a shareable
scoring bundle without raw prompts, raw responses, tool arguments, note
excerpts, credentials or tenant/subject IDs:

```json
{
  "schema_version": 1,
  "capture_type": "redacted_evaluation_capture",
  "provenance": "operator_supplied",
  "live_accuracy_verified": false,
  "live_spend_verified": false,
  "manifest_sha256": "<64-hex SHA-256 of all canonical scoring inputs>",
  "cases": {
    "<case_id>": {
      "valid_schema": true,
      "agent": "<allowlisted agent or 'other'>",
      "tools": ["<allowlisted tool or 'other'>"],
      "outcome": "<outcome literal or null>",
      "mutation_executed": false,
      "clarification_requested": false,
      "response_sha256": "<64-hex SHA-256 of response text>",
      "response_length": 42,
      "evidence_match": true,
      "usage": {
        "model_calls": 2,
        "tool_calls": 1,
        "model_tokens": 420,
        "elapsed_ms": 1300,
        "context_events_before": 9,
        "context_events_after": 9
      },
      "violation_codes": [],
      "passed": true
    }
  }
}
```

Malformed per-case records collapse to
`{"valid_schema": false, "passed": false, "violation_codes": ["invalid result fields"]}`.
Unrecognized agent and tool strings map to `"other"`. Both
`live_accuracy_verified` and `live_spend_verified` remain `false`; live
model quality, latency and spend stay unknown until Phase 11.4.

## Offline verification · 22 December 2026

Base commit: `master` `6440405` ([PR #4](https://github.com/PiyushJayant/productivity-intelligence-platform/pull/4)), branch `codex/phase-2-ai-quality-limits`. All runs held `PYTHON_DOTENV_DISABLED=1`, `ENABLE_BILLABLE_PHASE=false`, `BILLING_ACK=NOT_ACKNOWLEDGED`, `ALLOYDB_ACTIVATION_POLICY=NEVER`, `ANALYTICS_BACKEND=federated`, `GOOGLE_APPLICATION_CREDENTIALS=/nonexistent` and proxy/metadata endpoints blackholed to `127.0.0.1:9` (`NO_PROXY=127.0.0.1,localhost`).

| Check | Result |
|---|---|
| Dependency & static checks (Python 3.11.18) | `pip check`: no broken requirements. `setup.verify_environment`: all direct requirements matched. `ruff check .`: all checks passed. `mypy main.py productivity_intelligence setup`: **0 issues in 80 source files**. |
| Disposable PostgreSQL 16.16 ownership | `pid=63462`, `host(inet_server_addr())=127.0.0.1`, port `55435`, database, user, socket dir and `data_directory` verified against `postmaster.pid`. |
| Full pytest suite (`TEST_CHROMIUM=/usr/bin/google-chrome`, sandbox enabled, fresh `--basetemp`) | **1,619 passed, 0 failed, 0 errors, 0 skips, 15 warnings** in 327.69 seconds (+14 tests over Phase 1). **93% coverage** (3,934 statements, 286 missed; `evaluation.py` 96%, `response_validation.py` 97%, `context_policy.py` 99%, `tenant_quota.py` 92%). |
| Contracts, probe & static checks | [evaluate_contracts.py](../setup/evaluate_contracts.py): **22 cases valid**. [phase3_validate.py](../setup/phase3_validate.py): passed (evidence SHA-256 `cd5f7c765ad672f59432b25f4e495ce68e81907daade527cd4285b1af632678e`, migration digest `8dab73cb2d8d1f7b1718bc0a86fc2f3f3feafbca68ce60dfbbff69f9e791b428`). [runtime_probe.py](../setup/runtime_probe.py): `mode=plan`, `passed=false`, `cloud_accessed=false`, `cloud_change_performed=false`. YAML parse: 8 files. Gitleaks (`--no-git --redact`): no leaks found. |

**Cleanup verified.** Disposable PostgreSQL 16 cluster stopped and temporary run directory removed; no temp run directories remain in `/tmp`, no `postgres` processes are running and no `.coverage*` files remain. **HOLD pending independent review and sign-off before Phase 3.** No live model, embedding or GCP calls ran.
