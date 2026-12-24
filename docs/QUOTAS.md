# Turn limits and shared tenant allowance

The orchestrator and four specialists apply [request limits](../productivity_intelligence/context_policy.py) before [shared admission](../productivity_intelligence/tenant_quota.py). Authenticated runs require a successful private Toolbox reservation. Local development with authentication disabled uses only the request limits.

## Demo model and cost estimates

The [demo template](../.env.example) selects `gemini-3.5-flash-lite` on the global
Vertex AI endpoint. The [standard global prices](https://cloud.google.com/vertex-ai/generative-ai/pricing)
reviewed on 25 December 2026 are **$0.30 per million input tokens** and **$2.50 per
million output tokens**. A turn with 10,000 input and 1,000 output tokens is
estimated at $0.0055. The estimate includes reasoning tokens and counts cached
input at full price. Database compute, embeddings and other services are separate.

The [Gemini Developer API free tier](https://ai.google.dev/gemini-api/docs/pricing)
is a separate offering. This configuration keeps the existing provider and leaves
billable operations disabled. No automatic provider fallback is configured.
When switching model, region or service tier, review both rates together.
Leave both blank to disable estimates only when no USD limit is configured.

The [3.5 Flash-Lite request format](https://docs.cloud.google.com/gemini/platform/models/guides/gemini-3-5-flash-lite)
uses thinking levels. The existing role settings select `MINIMAL` for zero and
`LOW` for a positive budget. The router and specialists use `MINIMAL`, while
analytics uses `LOW`. The SDK omits numeric thinking budgets and temperature
overrides for this model. Each role retains its output token limit.

Demo analytics uses the primary AlloyDB instance so a new demo does not provision
a separate read pool. A full demo deployment requests automatic suspension.
Demo data seeding and optional semantic context retrieval start disabled.

## Note embeddings on a fresh installation

[Gemini Embedding 2](https://docs.cloud.google.com/gemini/platform/models/gemini/embedding-2)
accepts up to 8,192 text tokens and returns 3,072 dimensions by default.
AlloyDB [pre-registers the model](https://docs.cloud.google.com/alloydb/docs/reference/supported-ai-models)
as a multimodal endpoint. The migration renderer binds the existing reviewed
SQL templates to `google_ml.text_embedding` before it substitutes the model ID.
The Toolbox, optional seed and migration health check use the same endpoint.
Use [the migration job](../setup/migrate.py) to render the schema. Raw historical
templates alone do not include the endpoint binding.

Creating a note embeds its title and content. An authorized semantic search
computes one query embedding for all of the caller's notes, and skips that call
when the caller has no searchable notes. These calls are billed separately from
generation and fall outside the agent's per-turn estimate. An existing database
with the wrong vector width requires a separate migration before it can be used.

## Per-turn limits

| Control | Default and behavior |
|---|---|
| `AGENT_MAX_MODEL_CALLS` | 12 model attempts. |
| `AGENT_MAX_ELAPSED_SECONDS` | 120 seconds. The remaining allowance limits each model request timeout. |
| `AGENT_MAX_TOTAL_TOKENS` | 65,536 tokens. This also sets the shared hold for each model attempt. |
| `AGENT_MAX_COST_USD` | The demo stops further calls at an estimated $0.01 per turn. An in-flight request can exceed the threshold. Both token rates must be set. |
| Tool and repeat limits | 24 tool reservations. A third identical recognized read stops the turn and blocks later calls and proposals. |

See [runtime configuration](../productivity_intelligence/config.py) for overrides and [evaluation](EVALUATION.md) for the fixed comparison profile.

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
