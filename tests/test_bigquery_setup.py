from __future__ import annotations

import os
import sys
from datetime import datetime
from unittest.mock import Mock
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from google.api_core.exceptions import NotFound
from test_release_postgres import OWNER, TENANT, operational_database

from setup import bigquery_setup, load_test


@pytest.fixture(autouse=True)
def simulated_phase5(monkeypatch):
    for name, value in {
        "PHASE5_ACTIVE": "true", "ENABLE_BILLABLE_PHASE": "true",
        "BILLING_ACK": "I_ACKNOWLEDGE_GCP_CHARGES",
        "PHASE5_APPROVED_PROJECT": "test-project", "PHASE5_APPROVED_ACTION": "analytics",
    }.items():
        monkeypatch.setenv(name, value)


class CompletedQuery:
    def result(self):
        return []


class FakeClient:
    queries: list[tuple[str, str]] = []

    def __init__(self, *, project: str):
        self.project = project

    def get_dataset(self, reference):
        raise NotFound("missing")

    def create_dataset(self, dataset):
        return dataset

    def update_dataset(self, dataset, fields):
        raise AssertionError("missing dataset should be created, not updated")

    def query(self, query: str, *, location: str):
        self.queries.append((query, location))
        return CompletedQuery()


def test_bounded_tenant_procedure_retires_unscoped_views(monkeypatch):
    FakeClient.queries.clear()
    monkeypatch.setattr(bigquery_setup.bigquery, "Client", FakeClient)

    bigquery_setup.create_analytics_contracts(
        "test-project",
        "us-central1",
        "productivity_analytics",
        "productivity_alloydb",
        "get_productivity_trends_v2",
        "Asia/Kolkata",
        730,
    )

    assert len(FakeClient.queries) == 2
    retired_views, _ = FakeClient.queries[0]
    assert "DROP VIEW IF EXISTS" in retired_views
    assert "task_summary" in retired_views and "daily_activity" in retired_views
    procedure, location = FakeClient.queries[-1]
    assert location == "us-central1"
    assert "CREATE OR REPLACE PROCEDURE" in procedure
    assert "get_productivity_trends_v2" in procedure
    assert "DATE_DIFF(p_end_date, p_start_date, DAY) + 1 > 730" in procedure
    assert "e.occurred_at >= b.start_at" in procedure
    assert "e.occurred_at < b.end_at" in procedure
    assert "p_tenant_id STRING" in procedure
    assert "p_subject_id STRING" in procedure
    assert "e.tenant_id = '%s'::uuid" in procedure
    assert "e.subject_id = '%s'::uuid" in procedure
    assert "m.subject_id = e.subject_id" in procedure
    assert "INTERVAL 90 DAY" in procedure
    assert procedure.count("FROM activity_events") == 1
    assert "m.status = 'active'" in procedure
    assert '"SELECT * FROM EXTERNAL_QUERY(%T, %T)"' in procedure


@pytest.mark.skipif(not os.getenv("TEST_POSTGRES_HOST"), reason="requires disposable PostgreSQL")
def test_federated_payload_is_private_and_distinguishes_cohorts_from_activity(monkeypatch):
    FakeClient.queries.clear()
    monkeypatch.setattr(bigquery_setup.bigquery, "Client", FakeClient)
    bigquery_setup.create_analytics_contracts(
        "test-project", "us-central1", "analytics", "alloydb", "report", "Asia/Kolkata", 730
    )
    procedure = FakeClient.queries[-1][0]
    template = procedure.split('SET remote_sql = FORMAT("""')[1].split('"""')[0]
    period = procedure.split("SET period_expression =", 1)[1].split('"')[1]
    peer, other = str(uuid4()), str(uuid4())
    with operational_database() as connection:
        cursor = connection.cursor()
        cursor.execute(
            "SELECT * FROM provision_tenant_member(%s,%s,%s,'test','peer','member')",
            (TENANT, OWNER, peer),
        )
        cursor.execute("INSERT INTO tenants(id,name) VALUES(%s,'other')", (other,))
        cursor.execute(
            "INSERT INTO tenant_memberships(tenant_id,subject_id,role) VALUES(%s,%s,'owner')",
            (other, OWNER),
        )
        for task, kind, instant, tenant, actor, synthetic in (
            (1, "task_created", "2026-06-30 18:30Z", TENANT, OWNER, False),
            (2, "task_created", "2026-06-30 18:29Z", TENANT, OWNER, False),
            (2, "task_completed", "2026-07-01 04:00Z", TENANT, OWNER, False),
            (1, "task_completed", "2026-07-01 18:30Z", TENANT, OWNER, False),
            (3, "task_created", "2026-07-01 15:00Z", TENANT, peer, False),
            (4, "task_created", "2026-07-01 15:00Z", other, OWNER, False),
            (5, "task_created", "2026-07-01 15:00Z", TENANT, OWNER, True),
        ):
            cursor.execute(
                "INSERT INTO activity_events(entity_type,entity_id,event_type,occurred_at,"
                "tenant_id,subject_id,is_synthetic,topic_id) "
                "VALUES('task', %s, %s, %s, %s, %s, %s, 'uncategorized')",
                (task, kind, instant, tenant, actor, synthetic),
            )
        cursor.execute("SET LOCAL ROLE productivity_analytics")
        query = template % ("2026-07-01", "2026-07-02", period, TENANT, OWNER, "YYYY-MM-DD")
        cursor.execute(
            "SELECT has_table_privilege(current_user,'public.subjects','SELECT'), "
            "has_function_privilege(current_user,'public.tenant_actor_role(uuid,uuid)','EXECUTE'), "
            "has_function_privilege('productivity_app',"
            "'public.reporting_actor_active(uuid,uuid)','EXECUTE')"
        )
        assert not any(cursor.fetchone())
        cursor.execute(query)
        rows = cursor.fetchall()
        assert len(rows) == 1
        # One new task still pending at local day end. Another older task completed.
        assert tuple(rows[0]) == (
            "2026-07-01", 1, 0, 1, 0, 0.0, 1, 1, 0, 0, "personal_v1:Asia/Kolkata",
        )
        cursor.execute("RESET ROLE")
        cursor.execute("UPDATE subjects SET disabled_at=clock_timestamp() WHERE id=%s", (OWNER,))
        cursor.execute("SET LOCAL ROLE productivity_analytics")
        cursor.execute(query)
        assert not cursor.fetchall()
        cursor.execute("RESET ROLE")
        cursor.execute("UPDATE subjects SET disabled_at=NULL WHERE id=%s", (OWNER,))
        cursor.execute(query)
        assert cursor.fetchall() == rows
        cursor.execute("UPDATE tenant_memberships SET status = 'revoked' WHERE tenant_id=%s",
                       (TENANT,))
        cursor.execute("SET LOCAL ROLE productivity_analytics")
        cursor.execute(query)
        assert not cursor.fetchall()


def test_load_query_uses_an_inclusive_local_range_and_requires_activity(monkeypatch):
    client = Mock()
    client.query.return_value.result.return_value = []
    monkeypatch.setattr(load_test.bigquery, "Client", lambda project: client)
    monkeypatch.setattr(sys, "argv", ["load_test", "--execute"])
    for key, value in {
        "PHASE5_APPROVED_ACTION": "load", "LOAD_TEST_RANGE_DAYS": "1", "LOAD_TEST_SAMPLES": "1",
        "LOAD_TEST_SUBJECT_ID": str(uuid4()), "LOAD_TEST_TENANT_ID": str(uuid4()),
    }.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(SystemExit, match="1"):
        load_test.main()
    params = client.query.call_args.kwargs["job_config"].query_parameters
    assert params[0].value == params[1].value == datetime.now(ZoneInfo("Asia/Kolkata")).date()


def test_existing_dataset_cmek_is_reconciled(monkeypatch):
    class ExistingClient(FakeClient):
        updated = None

        def get_dataset(self, reference):
            dataset = bigquery_setup.bigquery.Dataset(reference)
            dataset.location = "us-central1"
            return dataset

        def create_dataset(self, dataset):
            raise AssertionError("existing dataset must not be recreated")

        def update_dataset(self, dataset, fields):
            assert fields == ["default_encryption_configuration"]
            self.__class__.updated = dataset.default_encryption_configuration
            return dataset

    monkeypatch.setattr(bigquery_setup.bigquery, "Client", ExistingClient)
    monkeypatch.setenv("ENABLE_CMEK", "true")
    monkeypatch.setenv("KMS_KEYRING", "ring")
    monkeypatch.setenv("KMS_BIGQUERY_KEY", "bq-key")
    bigquery_setup.create_analytics_contracts(
        "test-project",
        "us-central1",
        "productivity_analytics",
        "productivity_alloydb",
        "get_productivity_trends_v2",
        "Asia/Kolkata",
        730,
    )
    assert ExistingClient.updated.kms_key_name.endswith(
        "/keyRings/ring/cryptoKeys/bq-key"
    )


@pytest.mark.parametrize(
    ("procedure", "timezone", "max_days", "message"),
    [
        ("unsafe-name", "Asia/Kolkata", 730, "SQL identifier"),
        ("safe_name", "bad-timezone", 730, "IANA timezone"),
        ("safe_name", "Asia/Kolkata", 0, "greater than zero"),
    ],
)
def test_bounded_procedure_configuration_is_validated(
    monkeypatch,
    procedure: str,
    timezone: str,
    max_days: int,
    message: str,
):
    monkeypatch.setattr(bigquery_setup.bigquery, "Client", FakeClient)

    with pytest.raises(ValueError, match=message):
        bigquery_setup.create_analytics_contracts(
            "test-project",
            "us-central1",
            "productivity_analytics",
            "productivity_alloydb",
            procedure,
            timezone,
            max_days,
        )
