"""Read-only productivity analytics agent backed by deterministic BigQuery queries."""

from google.adk.agents import LlmAgent

from productivity_intelligence.analytics_tools import get_productivity_trends
from productivity_intelligence.config import settings
from productivity_intelligence.context_policy import (
    check_tool_budget,
    compact_specialist_history,
    record_model_usage,
)
from productivity_intelligence.date_tools import resolve_reporting_period
from productivity_intelligence.model_config import gemini_generate_content_config
from productivity_intelligence.response_contract import ANALYTICS_RESPONSE_CONTRACT
from productivity_intelligence.status import capabilities
from productivity_intelligence.tenant_quota import reserve_model, reserve_tool, settle_model


def _build_analytics_agent() -> LlmAgent:
    # The domain tool creates its BigQuery SDK client at query time.
    routine = (
        settings.bigquery_analytics_procedure
        if settings.analytics_backend == "federated"
        else settings.bigquery_native_tvf
    )
    agent = LlmAgent(
        model=settings.model,
        generate_content_config=gemini_generate_content_config("analytics"),
        name="analytics_agent",
        description=(
            "Provides productivity analytics using the tenant-scoped BigQuery routine in "
            f"`{settings.bigquery_dataset}`."
        ),
        instruction=f"""You are a productivity analytics assistant.

BigQuery dataset: `{settings.google_cloud_project}.{settings.bigquery_dataset}`

Approved contract: the tenant-scoped `{routine}`
routine, exposed only through `get_productivity_trends`.

Use `resolve_reporting_period` before querying. The phrase "last year" is
ambiguous: ask whether the user means a rolling 12 months or the previous
calendar year. Pass the resolver's dates and grain to
`get_productivity_trends`, which is the only data-query tool you may use.
Offer only resolver-supported examples, such as "last month", "this quarter",
"rolling 12 months", or an explicit YYYY-MM-DD date range.

Never write or generate SQL and never modify datasets, tables, views,
connections, IAM policies, or rows. Present concise results, disclose the
interpreted period, and clearly identify periods with no activity.

{ANALYTICS_RESPONSE_CONTRACT}""",
        tools=[resolve_reporting_period, get_productivity_trends],
        before_tool_callback=[check_tool_budget, reserve_tool],
        before_model_callback=[compact_specialist_history, reserve_model],
        after_model_callback=[record_model_usage, settle_model],
    )
    capabilities.mark_loaded("analytics_agent")
    return agent


analytics_agent = _build_analytics_agent()
