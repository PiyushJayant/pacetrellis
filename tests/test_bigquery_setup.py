from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from google.api_core.exceptions import NotFound
from test_release_postgres import OWNER, TENANT, operational_database

from setup import bigquery_setup, load_test


@pytest.fixture(autouse=True)
def simulated_phase5(monkeypatch, approved_operation, tmp_path):
    FakeClient.queries.clear()
    FakeClient.routines.clear()
    for name, value in {
        "ANALYTICS_SNAPSHOT_DIR": str(tmp_path / "release"),
        "ANALYTICS_OPERATION": "shadow", "BIGQUERY_CONNECTION_ID": "productivity_alloydb",
        "PHASE5_ACTIVE": "true", "ENABLE_BILLABLE_PHASE": "true",
        "BILLING_ACK": "I_ACKNOWLEDGE_GCP_CHARGES",
        "PHASE5_APPROVED_PROJECT": "test-project", "PHASE5_APPROVED_ACTION": "analytics",
    }.items():
        monkeypatch.setenv(name, value)


class CompletedQuery:
    def result(self):
        return []


class FakeClient:
    routines: dict[str, str] = {}
    queries: list[tuple[str, str]] = []

    def __init__(self, *, project: str):
        self.project = project

    def get_dataset(self, reference):
        raise NotFound("missing")

    def create_dataset(self, dataset):
        return dataset

    def update_dataset(self, dataset, fields):
        raise AssertionError("missing dataset should be created, not updated")

    def get_routine(self, target):
        if target not in self.routines:
            raise NotFound("routine missing")
        project, dataset_id, procedure_id = target.split(".")
        sql = self.routines[target]
        return bigquery_setup.bigquery.Routine.from_api_repr({
            "routineType": "PROCEDURE",
            "routineReference": {
                "projectId": project, "datasetId": dataset_id, "routineId": procedure_id,
            },
            "arguments": [
                {"name": name, "mode": "IN", "dataType": {"typeKind": kind}}
                for name, kind in re.findall(r"(p_\w+) (DATE|STRING)", sql.split("BEGIN")[0])
            ],
            "definitionBody": sql[sql.index("BEGIN"):].strip(),
        })

    def query(self, query: str, *, location: str):
        if query.lstrip().startswith("CREATE"):
            target = query.split("`")[1]
            if "OR REPLACE" not in query:
                assert target not in self.routines
            self.routines[target] = query
        elif query.lstrip().startswith("DROP PROCEDURE"):
            del self.routines[query.split("`")[1]]

        self.queries.append((query, location))
        return CompletedQuery()


ARGS = (
    "test-project", "us-central1", "productivity_analytics", "productivity_alloydb",
    "get_productivity_trends_v2", "Asia/Kolkata", 730,
)
TARGET = "test-project.productivity_analytics.get_productivity_trends_v2"
PRIOR = bigquery_setup.render_procedure_sql(
    "test-project", "productivity_analytics", "us-central1.previous_connection",
    "get_productivity_trends_v2", "Asia/Kolkata", 730, 90,
).rstrip() + "\n"


def _shadow(monkeypatch, *, prior=PRIOR):
    monkeypatch.setattr(bigquery_setup.bigquery, "Client", FakeClient)
    if prior:
        FakeClient.routines[TARGET] = prior
    bigquery_setup.create_analytics_contracts(*ARGS)
    bundle = Path(os.environ["ANALYTICS_SNAPSHOT_DIR"])
    manifest = (bundle / "prior.json").read_bytes()
    monkeypatch.setenv("ANALYTICS_APPROVAL_SHA256", hashlib.sha256(manifest).hexdigest())
    return bundle, json.loads(manifest)


def test_bounded_tenant_procedure_retires_unscoped_views(monkeypatch):
    _shadow(monkeypatch)
    monkeypatch.setenv("ANALYTICS_OPERATION", "promote")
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
    procedure = bigquery_setup.render_procedure_sql(
        "test-project", "analytics", "us-central1.alloydb", "report", "Asia/Kolkata", 730, 90
    )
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
    monkeypatch.setattr(load_test, "seed_inventory", lambda *_: (
        "a" * 64, dict.fromkeys(load_test.EVENT_COUNTS, 250_000), "run"
    ))
    client = Mock()
    client.query.return_value.result.return_value = []
    monkeypatch.setattr("google.cloud.bigquery.Client", lambda project: client)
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


def test_shadow_rejects_changed_dataset_cmek_without_mutating_it(monkeypatch):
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
    with pytest.raises(ValueError, match="CMEK"):
        bigquery_setup.create_analytics_contracts(*ARGS)
    assert ExistingClient.updated is None
    assert not ExistingClient.queries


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


def test_candidate_shadow_install_leaves_live_routine_and_views_untouched(monkeypatch):
    bundle, metadata = _shadow(monkeypatch)
    assert len(FakeClient.queries) == 1
    ddl, location = FakeClient.queries[0]
    assert location == "us-central1" and "DROP VIEW" not in ddl and "OR REPLACE" not in ddl
    assert metadata["shadow"] in ddl and metadata["shadow"] != TARGET
    assert metadata["target"] == TARGET
    assert metadata["ddl_sha256"] == bigquery_setup.routine_checksum(PRIOR)
    assert (bundle / "prior.sql").read_bytes() == PRIOR.encode()
    assert FakeClient.routines[TARGET] == PRIOR
    with pytest.raises(ValueError, match="fresh"):
        bigquery_setup.create_analytics_contracts(*ARGS)
    assert len(FakeClient.queries) == 1


@pytest.mark.parametrize("fault", [
    "approval", "bundle", "candidate", "prior", "view", "target", "live", "signature",
])
def test_snapshot_and_verified_rollback_refuse_tampering_and_views(monkeypatch, fault):
    bundle, metadata = _shadow(monkeypatch)
    monkeypatch.setenv("ANALYTICS_OPERATION", "promote")
    FakeClient.queries.clear()
    args = ARGS
    if fault == "approval":
        monkeypatch.setenv("ANALYTICS_APPROVAL_SHA256", "0" * 64)
    elif fault == "bundle":
        (bundle / "prior.json").write_text("{}")
    elif fault == "candidate":
        FakeClient.routines[metadata["shadow"]] = PRIOR
    elif fault == "prior":
        (bundle / "prior.sql").write_text(PRIOR.replace("previous_connection", "changed"))
    elif fault == "view":
        (bundle / "prior.sql").write_text("CREATE VIEW task_summary AS SELECT 1")
        monkeypatch.setenv("ANALYTICS_OPERATION", "rollback")
    elif fault == "target":
        args = (*ARGS[:4], "other", *ARGS[5:])
    elif fault == "live":
        FakeClient.routines[TARGET] = PRIOR.replace("previous_connection", "changed")
    elif fault == "signature":
        FakeClient.routines[TARGET] = PRIOR.replace("p_grain STRING", "p_grain DATE")
    with pytest.raises(ValueError):
        bigquery_setup.create_analytics_contracts(*args)
    assert not FakeClient.queries


def test_local_preflight_denies_unapproved_replacement_without_provider(monkeypatch):
    _shadow(monkeypatch)
    monkeypatch.setattr(sys, "argv", ["analytics", "--preflight-promotion"])
    provider = Mock(side_effect=AssertionError("provider contacted"))
    monkeypatch.setattr(bigquery_setup.bigquery, "Client", provider)
    with pytest.raises(ValueError, match="promotion"):
        bigquery_setup.main()
    monkeypatch.setenv("ANALYTICS_OPERATION", "promote")
    bigquery_setup.main()
    monkeypatch.setenv("PRIVACY_RETENTION_DAYS", "45")
    with pytest.raises(ValueError, match="checksum"):
        bigquery_setup.main()
    with pytest.raises(ValueError, match="checksum"):
        bigquery_setup.create_analytics_contracts(*ARGS)
    provider.assert_not_called()


def test_reviewed_reporting_bundle_can_move_between_runners(monkeypatch, tmp_path):
    bundle, metadata = _shadow(monkeypatch)
    assert metadata["shadow"].endswith("_shadow_" + metadata["run_id"])
    transferred = tmp_path / "approved"
    transferred.mkdir()
    for name in ("prior.sql", "prior.json"):
        (transferred / name).write_bytes((bundle / name).read_bytes())
    monkeypatch.setenv("ANALYTICS_SNAPSHOT_DIR", str(transferred))
    monkeypatch.setenv("ANALYTICS_OPERATION", "promote")
    monkeypatch.setattr(sys, "argv", ["analytics", "--preflight-promotion"])
    bigquery_setup.main()
    bigquery_setup.create_analytics_contracts(*ARGS)
    assert "productivity_alloydb" in FakeClient.routines[TARGET]
    monkeypatch.setenv("ANALYTICS_OPERATION", "rollback")
    bigquery_setup.create_analytics_contracts(*ARGS)
    assert FakeClient.routines[TARGET] == PRIOR
    metadata["run_id"] = "b" * 32
    (transferred / "prior.json").write_text(json.dumps(metadata))
    with pytest.raises(ValueError, match="approval checksum"):
        bigquery_setup.create_analytics_contracts(*ARGS)


@pytest.mark.parametrize("linked", ["prior.json", "prior.sql", ".", ".."])
def test_reporting_bundle_refuses_symlinks(monkeypatch, linked):
    bundle, _ = _shadow(monkeypatch)
    monkeypatch.setenv("ANALYTICS_OPERATION", "promote")
    selected = (bundle / linked).resolve()
    # Exercise path rejection on Windows runners without symlink privileges too.
    with monkeypatch.context() as scoped:
        scoped.setattr(Path, "is_symlink", lambda path: path == selected)
        provider = Mock(side_effect=AssertionError("provider contacted"))
        scoped.setattr(bigquery_setup.bigquery, "Client", provider)
        with pytest.raises(ValueError, match="snapshot"):
            bigquery_setup.create_analytics_contracts(*ARGS)
        provider.assert_not_called()


@pytest.mark.parametrize("prior", [None, PRIOR])
def test_switchback_after_interrupted_promotion_and_verified_retry(monkeypatch, prior):
    bundle, _ = _shadow(monkeypatch, prior=prior)

    class Interrupted(FakeClient):
        def query(self, query, *, location):
            completed = super().query(query, location=location)
            if query.lstrip().startswith("CREATE"):
                raise TimeoutError("operation interrupted after routine change")
            return completed

    monkeypatch.setattr(bigquery_setup.bigquery, "Client", Interrupted)
    monkeypatch.setenv("ANALYTICS_OPERATION", "promote")
    with pytest.raises(TimeoutError):
        bigquery_setup.create_analytics_contracts(*ARGS)
    assert "productivity_alloydb" in FakeClient.routines[TARGET]
    assert (bundle / "prior.sql").exists() == bool(prior)
    monkeypatch.setattr(bigquery_setup.bigquery, "Client", FakeClient)
    monkeypatch.setenv("ANALYTICS_OPERATION", "rollback")
    bigquery_setup.create_analytics_contracts(*ARGS)
    assert FakeClient.routines.get(TARGET) == prior
    assert all("CREATE VIEW" not in sql for sql, _ in FakeClient.queries)
    count = len(FakeClient.queries)
    bigquery_setup.create_analytics_contracts(*ARGS)
    assert len(FakeClient.queries) == count


def test_promotion_requires_verified_readback(monkeypatch):
    _shadow(monkeypatch)
    monkeypatch.setenv("ANALYTICS_OPERATION", "promote")

    class FailedApply(FakeClient):
        def query(self, query, *, location):
            return CompletedQuery()

    monkeypatch.setattr(bigquery_setup.bigquery, "Client", FailedApply)
    with pytest.raises(ValueError, match="readback"):
        bigquery_setup.create_analytics_contracts(*ARGS)


def test_rehearse_read_only_credential_rollover_and_switchback(monkeypatch, capsys):
    from dataclasses import replace

    from productivity_intelligence import analytics_tools

    _, metadata = _shadow(monkeypatch)
    connections = {
        "previous_connection": (7, "synthetic-old-password"),
        "productivity_alloydb": (8, "synthetic-new-password"),
    }

    today = datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat()
    versions = []
    monkeypatch.setattr(analytics_tools, "current_tenant_id", lambda: TENANT)
    monkeypatch.setattr(analytics_tools, "current_subject_id", lambda: OWNER)

    class ReadOnlyClient(FakeClient):
        def query(self, query, *, location, job_config, job_retry):
            assert job_retry is None and not job_config.use_query_cache
            assert 0 < int(job_config.job_timeout_ms) <= 30000
            assert 0 < int(job_config.maximum_bytes_billed) <= 1073741824
            assert query.startswith("CALL ") and location == "us-central1"
            routine = self.get_routine(query.split("`")[1])
            params = job_config.query_parameters
            assert [(arg.name, arg.data_type.type_kind.name) for arg in routine.arguments] == [
                ("p_" + param.name, param.type_) for param in params
            ]
            assert [p.value for p in params[3:]] == [TENANT, OWNER]
            assert "public.reporting_actor_active" in routine.body
            assert "AND NOT e.is_synthetic" in routine.body
            connection = routine.body.split("connection_name STRING DEFAULT '")[1].split("'")[0]
            versions.append(connections[connection.split(".")[-1]][0])
            job = Mock()
            job.result.return_value = [{
                "period": today, "tasks_created": 1, "tasks_completed": 0, "notes_created": 0,
                "events_scheduled": 0, "total_tasks": 1, "completed_tasks": 0,
                "pending_tasks": 1, "in_progress_tasks": 0, "completion_rate": 0.0,
                "reporting_contract": "personal_v1:Asia/Kolkata",
            }]
            return job

    def read_only_probe(target):
        with monkeypatch.context() as probe:
            probe.setattr(analytics_tools.bigquery, "Client", ReadOnlyClient)
            probe.setattr(
                analytics_tools, "settings",
                replace(
                    analytics_tools.settings, bigquery_analytics_procedure=target.split(".")[-1],
                ),
            )
            result = json.loads(analytics_tools.get_productivity_trends(today, today, "day"))
            assert result["scope"] == "own_activity" and result["rows"][0]["pending_tasks"] == 1
            return versions[-1]

    assert read_only_probe(TARGET) == 7
    assert read_only_probe(metadata["shadow"]) == 8
    monkeypatch.setenv("ANALYTICS_OPERATION", "promote")
    bigquery_setup.create_analytics_contracts(*ARGS)
    assert read_only_probe(TARGET) == 8
    monkeypatch.setenv("ANALYTICS_OPERATION", "rollback")
    bigquery_setup.create_analytics_contracts(*ARGS)
    assert read_only_probe(TARGET) == 7
    output = capsys.readouterr()
    for _, value in connections.values():
        assert value not in output.out + output.err


@pytest.mark.skipif(not os.getenv("TEST_POSTGRES_HOST"), reason="requires disposable PostgreSQL")
def test_federated_monthly_grain_and_empty_future_window(monkeypatch):
    procedure = bigquery_setup.render_procedure_sql(
        "test-project", "analytics", "us-central1.alloydb", "report", "Asia/Kolkata", 730, 90
    )
    template = procedure.split('SET remote_sql = FORMAT("""')[1].split('"""')[0]
    month_expr = "date_trunc('month', e.occurred_at AT TIME ZONE 'Asia/Kolkata')::date"
    assert "date_trunc('month', e.occurred_at AT TIME ZONE " in procedure
    with operational_database() as connection:
        cursor = connection.cursor()
        for task_id, kind, instant in (
            (10, "task_created", "2026-06-30 18:00Z"),    # 2026-06-30 23:30 IST -> June
            (10, "task_completed", "2026-07-02 04:00Z"),  # July completion of older task
            (11, "task_created", "2026-07-05 04:00Z"),    # July task completed
            (11, "task_completed", "2026-07-06 04:00Z"),
            (12, "task_created", "2026-07-10 04:00Z"),    # July task still pending
        ):
            cursor.execute(
                "INSERT INTO activity_events(entity_type,entity_id,event_type,occurred_at,"
                "tenant_id,subject_id,is_synthetic,topic_id) "
                "VALUES('task', %s, %s, %s, %s, %s, false, 'uncategorized')",
                (task_id, kind, instant, TENANT, OWNER),
            )
        cursor.execute("SET LOCAL ROLE productivity_analytics")
        query = template % ("2026-07-01", "2026-08-01", month_expr, TENANT, OWNER, "YYYY-MM")
        cursor.execute(query)
        rows = cursor.fetchall()
        assert len(rows) == 1
        assert tuple(rows[0]) == (
            "2026-07", 2, 1, 1, 0, 0.5, 2, 2, 0, 0, "personal_v1:Asia/Kolkata"
        )
        empty = template % ("2026-08-01", "2026-09-01", month_expr, TENANT, OWNER, "YYYY-MM")
        cursor.execute(empty)
        assert not cursor.fetchall()
