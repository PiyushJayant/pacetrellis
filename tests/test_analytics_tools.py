from __future__ import annotations

import json
import uuid
from dataclasses import replace
from datetime import UTC, date, datetime

import pytest
from google.api_core.exceptions import BadRequest, ServiceUnavailable
from google.auth.exceptions import DefaultCredentialsError

from productivity_intelligence import analytics_contract, analytics_tools
from productivity_intelligence.identity import RequestIdentity, identity_scope
from productivity_intelligence.tokenization import subject_token, tenant_token

EVENTS = {
    "period": "2026-07", "tasks_created": 3, "tasks_completed": 6,
    "notes_created": 1, "events_scheduled": 0,
}
CONTRACT = {"reporting_contract": "personal_v1:Asia/Kolkata"}
COHORT = {
    "total_tasks": 3, "completed_tasks": 2, "pending_tasks": 1,
    "in_progress_tasks": 0, "completion_rate": 2 / 3,
}


@pytest.fixture(autouse=True)
def fixed_analytics_time(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 8, 1, 20, tzinfo=UTC).astimezone(tz)

    monkeypatch.setattr(analytics_contract, "datetime", Clock)


class FakeQuery:
    def __init__(self, native):
        self.native = native

    def result(self, *, timeout, max_results):
        assert timeout == 30
        assert max_results == 32
        return [CONTRACT | EVENTS if self.native else CONTRACT | EVENTS | COHORT]


class FakeClient:
    calls = []

    def __init__(self, *, project):
        self.project = project

    def query(self, query, *, job_config, location, job_retry):
        assert job_retry is None
        self.calls.append((query, job_config, location))
        return FakeQuery(query.startswith("SELECT"))


class TimeoutQuery:
    def result(self, *, timeout, max_results):
        raise TimeoutError


class TimeoutClient:
    def __init__(self, *, project):
        self.project = project

    def query(self, query, *, job_config, location, job_retry):
        assert job_retry is None
        return TimeoutQuery()


@pytest.mark.parametrize("backend", ["federated", "native"])
def test_over_budget_month_is_refused_before_client_construction(backend, monkeypatch):
    monkeypatch.setattr(
        analytics_tools, "settings",
        replace(analytics_tools.settings, analytics_backend=backend,
                analytics_max_bytes_billed=30_999, analytics_scan_bytes_per_day=1000),
    )
    monkeypatch.setattr(analytics_tools.bigquery, "Client", lambda **_: pytest.fail("provider I/O"))
    with pytest.raises(ValueError, match="byte budget"):
        analytics_tools.get_productivity_trends("2026-07-01", "2026-07-31", "month")


def test_exact_local_budget_matches_the_provider_ceiling(monkeypatch):
    FakeClient.calls.clear()
    monkeypatch.setattr(analytics_tools.bigquery, "Client", FakeClient)
    monkeypatch.setattr(
        analytics_tools, "settings",
        replace(analytics_tools.settings, analytics_max_bytes_billed=31_000,
                analytics_scan_bytes_per_day=1000),
    )
    monkeypatch.setattr(analytics_tools, "current_tenant_id", lambda: str(uuid.uuid4()))
    monkeypatch.setattr(analytics_tools, "current_subject_id", lambda: str(uuid.uuid4()))
    analytics_tools.get_productivity_trends("2026-07-01", "2026-07-31", "month")
    assert len(FakeClient.calls) == 1
    assert FakeClient.calls[0][1].maximum_bytes_billed == 31_000


def test_ambiguous_submission_does_not_start_a_second_paid_job(monkeypatch):
    submitted = []

    def submit(*args, **kwargs):
        submitted.append(kwargs)
        raise ServiceUnavailable("sensitive dependency details")

    monkeypatch.setattr(FakeClient, "query", submit)
    monkeypatch.setattr(analytics_tools.bigquery, "Client", FakeClient)
    monkeypatch.setattr(analytics_tools, "current_tenant_id", lambda: str(uuid.uuid4()))
    monkeypatch.setattr(analytics_tools, "current_subject_id", lambda: str(uuid.uuid4()))
    with pytest.raises(analytics_tools.AnalyticsUnavailableError) as error:
        analytics_tools.get_productivity_trends("2026-07-01", "2026-07-31", "month")
    assert len(submitted) == 1
    assert submitted[0]["job_retry"] is None
    assert "sensitive" not in str(error.value)


def test_client_initialization_error_never_reaches_the_model(monkeypatch):
    def unavailable(**kwargs):
        raise DefaultCredentialsError("sensitive dependency details")

    monkeypatch.setattr(analytics_tools.bigquery, "Client", unavailable)
    monkeypatch.setattr(analytics_tools, "current_tenant_id", lambda: str(uuid.uuid4()))
    monkeypatch.setattr(analytics_tools, "current_subject_id", lambda: str(uuid.uuid4()))
    with pytest.raises(analytics_tools.AnalyticsUnavailableError) as error:
        analytics_tools.get_productivity_trends("2026-07-01", "2026-07-31", "month")
    assert "sensitive" not in str(error.value) and error.value.__suppress_context__


def test_productivity_trends_call_one_parameterized_bounded_procedure(monkeypatch):
    FakeClient.calls.clear()
    monkeypatch.setattr(analytics_tools.bigquery, "Client", FakeClient)
    monkeypatch.setattr(
        analytics_tools,
        "current_tenant_id",
        lambda: "11111111-1111-4111-8111-111111111111",
    )
    monkeypatch.setattr(
        analytics_tools,
        "current_subject_id",
        lambda: "22222222-2222-4222-8222-222222222222",
    )

    result = json.loads(
        analytics_tools.get_productivity_trends(
            "2026-07-01", "2026-07-31", "month"
        )
    )

    assert len(FakeClient.calls) == 1
    query, job_config, location = FakeClient.calls[0]
    assert (
        query
        == "CALL `test-project.productivity_analytics."
        "get_productivity_trends_v2`"
        "(@start_date, @end_date, @grain, @tenant_id, @subject_id)"
    )
    assert "@start_date" in query and "@end_date" in query
    assert len(job_config.query_parameters) == 5
    assert job_config.query_parameters[-2].value == (
        "11111111-1111-4111-8111-111111111111"
    )
    assert job_config.query_parameters[-1].value == (
        "22222222-2222-4222-8222-222222222222"
    )
    assert int(job_config.job_timeout_ms) == 30_000
    assert job_config.maximum_bytes_billed == 1_073_741_824
    assert job_config.labels["contract"] == "v2"
    assert job_config.use_query_cache is False
    assert location == "us-central1"
    assert result["contract_version"] == "v2"
    assert result["rows"][0]["completion_rate"] == 0.6667
    assert result["rows"][0]["tasks_completed"] == 6
    assert result["task_cohorts_available"] is True
    assert result["reporting_timezone"] == "Asia/Kolkata"
    assert result["scope"] == "own_activity"


def test_native_analytics_uses_only_server_derived_tokens(monkeypatch):
    FakeClient.calls.clear()
    monkeypatch.setattr(analytics_tools.bigquery, "Client", FakeClient)
    monkeypatch.setattr(
        analytics_tools,
        "settings",
        replace(analytics_tools.settings, analytics_backend="native"),
    )
    monkeypatch.setattr(analytics_tools, "current_tenant_token", lambda: "a" * 64)
    monkeypatch.setattr(analytics_tools, "current_subject_token", lambda: "b" * 64)

    result = json.loads(
        analytics_tools.get_productivity_trends("2026-07-01", "2026-07-31", "month")
    )

    query, job_config, _ = FakeClient.calls[0]
    assert "@tenant_token" in query and "@subject_token" in query
    assert "@tenant_id" not in query and "@subject_id" not in query
    assert job_config.query_parameters[-2].value == "a" * 64
    assert job_config.query_parameters[-1].value == "b" * 64
    assert result["contract_version"] == "v3"
    assert result["rows"] == [EVENTS]
    assert result["task_cohorts_available"] is False


@pytest.mark.parametrize("backend", ["federated", "native"])
def test_verified_identity_binds_each_report_even_with_a_shared_client(monkeypatch, backend):
    FakeClient.calls.clear()
    client = FakeClient(project="test-project")
    monkeypatch.setattr(analytics_tools.bigquery, "Client", lambda **_: client)
    monkeypatch.setattr(
        analytics_tools, "settings", replace(analytics_tools.settings, analytics_backend=backend)
    )
    tenant, subject = uuid.uuid4(), uuid.uuid4()
    principals = ((tenant, subject), (tenant, uuid.uuid4()), (uuid.uuid4(), subject))
    for t, u in principals:
        with identity_scope(RequestIdentity(t, u, "actor", "issuer", "member")):
            result = analytics_tools.get_productivity_trends("2026-07-01", "2026-07-31", "month")
        params = FakeClient.calls[-1][1].query_parameters
        expected = [str(t), str(u)]
        if backend == "native":
            key = analytics_tools.settings.pseudonymization_key
            expected = [tenant_token(key, t), subject_token(key, t, u)]
        assert [p.value for p in params[-2:]] == expected
        assert all(value not in result for value in expected)
    assert len(FakeClient.calls) == len(principals)


@pytest.mark.parametrize(
    ("start", "end", "grain", "message"),
    [
        ("bad", "2026-07-31", "month", "YYYY-MM-DD"),
        ("20260701", "2026-07-31", "month", "YYYY-MM-DD"),
        ("2026-08-01", "2026-07-31", "month", "before"),
        ("2026-07-01", "2026-07-31", "year", "grain"),
        ("2020-01-01", "2026-07-31", "month", "configured maximum"),
        ("2026-01-01", "2026-01-02", "day", "retention"),
    ],
)
def test_productivity_trends_reject_invalid_parameters(start, end, grain, message):
    with pytest.raises(ValueError, match=message):
        analytics_tools.get_productivity_trends(start, end, grain)


def test_retention_excludes_a_partial_day_in_the_reporting_timezone():
    # The cutoff is July 31 at 20:00 UTC, August 1 at 01:30 in Kolkata.
    analytics_contract.require_retained_start(date(2026, 8, 1), "UTC", 1)
    with pytest.raises(ValueError, match="retention"):
        analytics_contract.require_retained_start(date(2026, 8, 1), "Asia/Kolkata", 1)
    analytics_contract.require_retained_start(date(2026, 8, 2), "Asia/Kolkata", 1)


@pytest.mark.parametrize("rows", [
    [EVENTS | {"subject_id": "private"}], [EVENTS | {"completion_rate": 2.0}],
    [EVENTS, EVENTS], [EVENTS | {"period": "2026-06"}],
    [EVENTS | {"tasks_completed": -1}], [EVENTS | {"notes_created": True}],
])
def test_model_never_receives_invalid_or_stale_native_rows(monkeypatch, rows):
    monkeypatch.setattr(analytics_tools.bigquery, "Client", FakeClient)
    monkeypatch.setattr(
        FakeQuery, "result", lambda self, **kwargs: [CONTRACT | row for row in rows]
    )
    monkeypatch.setattr(
        analytics_tools, "settings", replace(analytics_tools.settings, analytics_backend="native")
    )
    monkeypatch.setattr(analytics_tools, "current_tenant_token", lambda: "a" * 64)
    monkeypatch.setattr(analytics_tools, "current_subject_token", lambda: "b" * 64)
    with pytest.raises(analytics_tools.AnalyticsUnavailableError, match="invalid result shape"):
        analytics_tools.get_productivity_trends("2026-07-01", "2026-07-31", "month")


def test_cohort_rate_cannot_be_derived_from_unrelated_completion_events():
    with pytest.raises(ValueError, match="completion rate"):
        analytics_contract.validate_rows(
            [CONTRACT | EVENTS | COHORT | {"completion_rate": 2.0}],
            date(2026, 7, 1), date(2026, 7, 31), "month", backend="federated",
            timezone="Asia/Kolkata",
        )


@pytest.mark.parametrize("contract", [{}, {"reporting_contract": "personal_v1:UTC"}])
def test_legacy_tenant_wide_and_wrong_zone_results_are_rejected(contract):
    with pytest.raises(ValueError, match="personal scope"):
        analytics_contract.validate_rows(
            [contract | EVENTS | COHORT],
            date(2026, 7, 1), date(2026, 7, 31), "month", backend="federated",
            timezone="Asia/Kolkata",
        )


def test_productivity_trends_hide_dependency_timeout(monkeypatch):
    monkeypatch.setattr(analytics_tools.bigquery, "Client", TimeoutClient)
    monkeypatch.setattr(
        analytics_tools,
        "current_tenant_id",
        lambda: "11111111-1111-4111-8111-111111111111",
    )
    monkeypatch.setattr(
        analytics_tools,
        "current_subject_id",
        lambda: "22222222-2222-4222-8222-222222222222",
    )

    with pytest.raises(
        analytics_tools.AnalyticsUnavailableError,
        match="temporarily unavailable",
    ) as failure:
        analytics_tools.get_productivity_trends(
            "2026-07-01", "2026-07-31", "month"
        )

    assert "Timeout" not in str(failure.value)


@pytest.mark.parametrize("failure", [BadRequest("invalid"), ServiceUnavailable("retry")])
def test_only_transient_bigquery_errors_are_retried(monkeypatch, failure):
    query_calls = 0
    result_calls = 0

    class FailedQuery:
        def result(self, **_kwargs):
            nonlocal result_calls
            result_calls += 1
            raise failure

    class FailedClient:
        def __init__(self, *, project):
            pass

        def query(self, *_args, **_kwargs):
            nonlocal query_calls
            query_calls += 1
            return FailedQuery()

    monkeypatch.setattr(analytics_tools.bigquery, "Client", FailedClient)
    monkeypatch.setattr(
        analytics_tools, "current_tenant_id", lambda: str(uuid.uuid4())
    )
    monkeypatch.setattr(
        analytics_tools, "current_subject_id", lambda: str(uuid.uuid4())
    )
    with pytest.raises(analytics_tools.AnalyticsUnavailableError):
        analytics_tools.get_productivity_trends(
            "2026-07-01", "2026-07-31", "month"
        )
    assert query_calls == 1
    assert result_calls == (1 if isinstance(failure, BadRequest) else 3)


@pytest.mark.parametrize("start,end", [("2026-07-10", "2026-07-12"), ("2026-08-03", "2026-08-05")])
def test_empty_and_future_ranges_return_empty_rows_without_invented_rates(monkeypatch, start, end):
    FakeClient.calls.clear()
    monkeypatch.setattr(analytics_tools.bigquery, "Client", FakeClient)
    monkeypatch.setattr(FakeQuery, "result", lambda self, **kwargs: [])
    monkeypatch.setattr(analytics_tools, "current_tenant_id", lambda: str(uuid.uuid4()))
    monkeypatch.setattr(analytics_tools, "current_subject_id", lambda: str(uuid.uuid4()))
    result = json.loads(analytics_tools.get_productivity_trends(start, end, "day"))
    assert result["rows"] == []
    assert result["task_cohorts_available"] is True


def test_native_mode_cannot_return_cohort_columns():
    with pytest.raises(ValueError, match="Unexpected analytics columns"):
        analytics_contract.validate_rows(
            [CONTRACT | EVENTS | COHORT],
            date(2026, 7, 1), date(2026, 7, 31), "month", backend="native",
            timezone="Asia/Kolkata",
        )
