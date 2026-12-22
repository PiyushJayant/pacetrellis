# Shared tenant allowance

The root agent and four specialists use [request-local checks](../productivity_intelligence/context_policy.py) before [shared admission](../productivity_intelligence/tenant_quota.py). This keeps the existing limits on elapsed time, model calls, estimated cost, tokens, 24 tools and two identical reads per request. Authenticated runs require a successful private Toolbox reservation. A development run with authentication disabled uses only the request limits.

After shared admission, the callback checks elapsed time, token and cost totals and any concurrent stop again. It does not count the call twice. An intercepted tool consumes its attempt. A model intercepted before dispatch consumes its attempt and settles the unused token hold at zero. Uncertain outcomes retain the full hold. The SDK gets a single HTTP attempt with a timeout capped by the remaining turn allowance. This limits transport waits and avoids hidden retries. It is not proof of a provider-side cancellation or a wall-clock limit for a continuously active stream.

The specialist context window must contain a real user message when compacted. Without one, the callback stops and asks the user to restate the request before another model call.

## Accounting rules

[Migration 0031](../setup/migrations/0031_tenant_quotas.sql) creates one policy per tenant on first use. Its initial limits are **1,000 combined model and tool attempts and 1,000,000 model tokens per UTC day**. These provisional defaults need operator review before rollout. A database owner can configure the tenant row in `tenant_quotas`. The application role can execute `quota_command` and has no direct table privileges. Apply SQL before updating the private Toolbox manifest and then the assistant.

| Event | Charge and recovery |
|---|---|
| Admission | Check active membership and lock the tenant policy row. The database clock selects the UTC bucket. Each admitted attempt costs one call, including tools later intercepted for consent. A model also reserves `AGENT_MAX_TOTAL_TOKENS` for that call. Leave enough headroom for this hold. |
| Streaming | Track cumulative usage per ADK response event. Persist the first partial count, subsequent increases of at least 1,024 tokens, any overrun and the final count. The greater of the reservation and observed usage stays charged until the final report. |
| Final or corrected report | Only the increase or release relative to the existing charge changes the original day's bucket. A lower or repeated report cannot reduce previously observed usage. Actual usage can exceed a hold. The overrun blocks further admission that day while the account exceeds its limit. |
| Cancellation or unknown outcome | Do not assume zero usage. A lost admission reply cannot authorize an effect. A missing final count retains the hold. A transient settlement failure retries once with the same key. A failed retry stops new calls in the turn. |
| Duplicate delivery | A replayed reservation returns no new permission and costs no second unit. Changed kind or hold conflicts. Re-delivered tool call IDs within a turn use the same server-scoped key. A new HTTP request can incur new model usage even when the business operation replays a write receipt. |
| Late usage and deletion | A late report must identify an existing model reservation for the same tenant and active subject. The original UTC date and next seven UTC dates are eligible. Older reports fail even before physical cleanup. New admissions retire up to 16 expired receipts and 16 empty old buckets. Membership erasure cascades to receipts and leaves tenant totals in force. |

The shared guard covers ADK calls and tool attempts. It cannot prevent provider-side retries, cap a response already in flight, infer missing provider totals after a process crash, or measure unrelated embedding and database charges. Never treat the allowance as a provider billing guarantee. Review actual model usage, workload size, contention and cancellation rates in a separately authorized environment.

## Local verification

[Callback tests](../tests/test_quota_callbacks.py) exercise an offline ADK model, denied tool effects, retries, cancellation and late same-agent reports. [PostgreSQL tests](../tests/test_quota_postgres.py) use two independent processes and subjects for the last unit, then check role grants, cumulative settlement, tenant isolation, erasure and expiry. The [agent registration checks](../tests/test_model_budget.py) require both guard layers ahead of mutation and booking callbacks. See [Phase 2 AI quality and limits](PHASE_2_AI_QUALITY_LIMITS.md) for the offline review record, token contention, UTC day rollover and interrupted-stream checks.
