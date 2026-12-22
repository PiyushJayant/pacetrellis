"""Private quota operations as the actual application role on disposable PostgreSQL."""

import json
import multiprocessing
import os
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
from uuid import uuid4

import pytest
from test_release_postgres import OWNER, TENANT, connect, operational_database

pytestmark = pytest.mark.skipif(
    not os.getenv("TEST_POSTGRES_HOST"), reason="requires disposable PostgreSQL"
)


def query(db, sql, args=()):
    with closing(db.cursor()) as cur:
        cur.execute(sql, args)
        return cur.fetchone()[0]


def command(db, payload, op="quota_reserve", tenant=TENANT, owner=OWNER):
    db.cursor().execute("SET LOCAL ROLE productivity_app")
    result = query(db, "SELECT quota_command(%s,%s,%s,%s::jsonb)",
                   (tenant, owner, op, json.dumps(payload)))
    db.commit()
    return result


def model(tokens=100):
    return {"key": str(uuid4()), "kind": "model", "tokens": tokens}


def settle(db, data, tokens, final=True, **scope):
    payload = {"key": data["key"], "tokens": tokens, "final": final}
    return command(db, payload, "quota_settle", **scope)


def synchronize(barrier):
    global start
    start = barrier


def contend(database, owner):
    with closing(connect(database)) as db:
        db.cursor().execute("SET LOCAL statement_timeout='10s'")
        start.wait()
        return os.getpid(), command(db, model(), owner=owner)


def test_two_processes_and_subjects_compete_for_the_last_call():
    with operational_database() as db:
        database = query(db, "SELECT current_database()")
        member = str(uuid4())
        db.cursor().execute(
            "SELECT * FROM provision_tenant_member(%s,%s,%s,'test','learner','member')",
            (TENANT, OWNER, member),
        )
        db.cursor().execute(
            "INSERT INTO tenant_quotas(tenant_id,max_calls) VALUES (%s,1)", (TENANT,)
        )
        db.commit()
        ctx = multiprocessing.get_context("spawn")
        barrier = ctx.Barrier(2, timeout=60)
        with ProcessPoolExecutor(
            max_workers=2, mp_context=ctx, initializer=synchronize, initargs=(barrier,)
        ) as pool:
            results = list(pool.map(contend, [database, database], [OWNER, member]))
        assert len({pid for pid, _ in results}) == 2
        assert sorted(result["admitted"] for _, result in results) == [False, True]
        assert query(db, "SELECT calls FROM quota_days") == 1
        assert query(db, "SELECT tokens FROM quota_days") == 100
        assert query(db, "SELECT count(*) FROM quota_receipts") == 1


def test_uncertain_response_partial_usage_late_usage_and_replay():
    with operational_database() as db:
        db.cursor().execute(
            "INSERT INTO tenant_quotas(tenant_id,max_tokens) VALUES (%s,100)", (TENANT,)
        )
        data = model()
        assert command(db, data) == {"admitted": True}
        assert command(db, data) == {"admitted": False, "duplicate": True}
        assert command(db, dict(data, tokens=90)) == {"error": "conflict"}
        assert command(db, model(1)) == {"admitted": False}
        # Disconnection during streaming cannot free the outstanding reservation.
        assert settle(db, data, 37, False) == {"settled": False, "tokens": 37}
        assert query(db, "SELECT tokens FROM quota_days") == 100
        assert command(db, model(1)) == {"admitted": False}
        for report in (45, 45, 30):
            assert settle(db, data, report) == {"settled": True, "tokens": 45}
        assert command(db, model(55)) == {"admitted": True}
        # The late high-water mark can exceed quota. Never hide or double-count it.
        assert settle(db, data, 60) == {"settled": True, "tokens": 60}
        assert settle(db, data, 15, False) == {"settled": True, "tokens": 60}
        assert query(db, "SELECT tokens FROM quota_days") == 115
        assert query(db, "SELECT calls FROM quota_days") == 2
        assert command(db, model(1)) == {"admitted": False}


def test_tools_share_the_call_cap_and_privileged_settings_are_private():
    with operational_database() as db:
        for table in ("tenant_quotas", "quota_receipts", "quota_days"):
            assert not query(db, "SELECT has_table_privilege("
                             "'productivity_app',%s,'SELECT,UPDATE,DELETE')", (table,))
        assert not query(db, "SELECT has_function_privilege('productivity_dispatch',"
                         "'quota_command(uuid,uuid,text,jsonb)','EXECUTE')")
        data = {"key": str(uuid4()), "kind": "tool", "tokens": 0}
        db.cursor().execute(
            "INSERT INTO tenant_quotas(tenant_id,max_calls) VALUES (%s,2)", (TENANT,)
        )
        for invalid in (
            dict(data, key="bad"), dict(data, kind=None), dict(data, kind="model"),
            dict(data, tokens="0"), dict(data, tokens=False), dict(data, tokens=1),
            dict(data, owner_id=OWNER), dict(model(), tokens=1.2), model(-1),
        ):
            assert command(db, invalid) == {"error": "invalid"}
        assert command(db, data) == {"admitted": True}
        assert command(db, data) == {"admitted": False, "duplicate": True}
        assert settle(db, data, 0) == {"error": "invalid"}
        assert command(db, model()) == {"admitted": True}
        assert command(db, dict(data, key=str(uuid4()))) == {"admitted": False}
        assert query(db, "SELECT calls FROM quota_days") == 2
        assert query(db, "SELECT tokens FROM quota_days") == 100


def test_isolation_revocation_erasure_and_cross_midnight_settlement():
    with operational_database() as db:
        member, other = str(uuid4()), str(uuid4())
        cursor = db.cursor()
        cursor.execute(
            "SELECT * FROM provision_tenant_member(%s,%s,%s,'test','student','member')",
            (TENANT, OWNER, member),
        )
        cursor.execute("INSERT INTO tenants(id,name) VALUES(%s,'other')", (other,))
        cursor.execute(
            "INSERT INTO tenant_memberships(tenant_id,subject_id,role) VALUES(%s,%s,'owner')",
            (other, member),
        )
        data = model()
        assert command(db, data, owner=member) == {"admitted": True}
        assert settle(db, data, 1) == {"error": "not_found"}
        assert settle(db, data, 1, tenant=other, owner=member) == {"error": "not_found"}
        assert command(db, data, tenant=other, owner=member) == {"admitted": True}
        cursor.execute(
            "INSERT INTO quota_days(tenant_id,day_utc,calls,tokens)"
            " SELECT tenant_id,day_utc-1,calls,tokens FROM quota_days WHERE tenant_id=%s",
            (TENANT,),
        )
        cursor.execute("UPDATE quota_receipts SET day_utc=day_utc-1 WHERE tenant_id=%s", (TENANT,))
        assert settle(db, data, 10, owner=member) == {"settled": True, "tokens": 10}
        assert query(db, "SELECT array_agg(tokens ORDER BY day_utc) FROM quota_days "
                     "WHERE tenant_id=%s", (TENANT,)) == [10, 100]
        cursor.execute("SELECT * FROM revoke_tenant_member(%s,%s,%s)", (TENANT, OWNER, member))
        assert command(db, data, owner=member) == {"error": "forbidden"}
        assert settle(db, data, 5, owner=member) == {"error": "forbidden"}
        erasure = query(db, "SELECT request_id FROM request_subject_erasure(%s,%s,%s)",
                        (TENANT, OWNER, member))
        cursor.execute("SELECT erase_subject_data(%s)", (erasure,))
        assert query(db, "SELECT count(*) FROM quota_receipts WHERE tenant_id=%s", (TENANT,)) == 0
        assert settle(db, data, 20, tenant=other, owner=member) == {"settled": True, "tokens": 20}


def test_expired_and_purged_usage_reports_cannot_reopen_a_reservation():
    with operational_database() as db:
        cur = db.cursor()
        data = model()
        assert command(db, data) == {"admitted": True}
        cur.execute(
            "INSERT INTO quota_days(tenant_id,day_utc,calls,tokens)"
            " SELECT tenant_id,day_utc-8,calls,tokens FROM quota_days"
        )
        cur.execute("UPDATE quota_receipts SET day_utc=day_utc-8")
        assert settle(db, data, 1) == {"error": "expired"}
        assert command(db, model()) == {"admitted": True}
        assert settle(db, data, 1) == {"error": "not_found"}
        assert query(db, "SELECT count(*) FROM quota_days") == 1
        assert query(db, "SELECT tokens FROM quota_days") == 200


def test_intercepted_hold_releases_tokens_but_not_admission_or_late_corrections():
    with operational_database() as db:
        hold = model(80)
        assert command(db, hold) == {"admitted": True}
        for _ in range(2):
            assert settle(db, hold, 0) == {"settled": True, "tokens": 0}
        assert query(db, "SELECT calls FROM quota_days") == 1
        assert query(db, "SELECT tokens FROM quota_days") == 0
        assert settle(db, hold, 3) == {"settled": True, "tokens": 3}
        assert settle(db, hold, 0) == {"settled": True, "tokens": 3}
        assert query(db, "SELECT tokens FROM quota_days") == 3


def test_two_processes_compete_for_the_last_token_unit():
    with operational_database() as db:
        database = query(db, "SELECT current_database()")
        member = str(uuid4())
        db.cursor().execute(
            "SELECT * FROM provision_tenant_member(%s,%s,%s,'test','peer','member')",
            (TENANT, OWNER, member),
        )
        db.cursor().execute(
            "INSERT INTO tenant_quotas(tenant_id,max_calls,max_tokens) VALUES (%s,10,100)",
            (TENANT,),
        )
        db.commit()
        ctx = multiprocessing.get_context("spawn")
        barrier = ctx.Barrier(2, timeout=60)
        with ProcessPoolExecutor(
            max_workers=2, mp_context=ctx, initializer=synchronize, initargs=(barrier,)
        ) as pool:
            results = list(pool.map(contend, [database, database], [OWNER, member]))
        assert len({pid for pid, _ in results}) == 2
        assert sorted(result["admitted"] for _, result in results) == [False, True]
        assert query(db, "SELECT calls FROM quota_days") == 1
        assert query(db, "SELECT tokens FROM quota_days") == 100
        assert query(db, "SELECT count(*) FROM quota_receipts") == 1


def test_utc_day_rollover_opens_a_fresh_bucket_without_erasing_prior_day():
    with operational_database() as db:
        cur = db.cursor()
        cur.execute(
            "INSERT INTO tenant_quotas(tenant_id,max_calls,max_tokens) VALUES (%s,1,100)",
            (TENANT,),
        )
        yesterday = model(100)
        assert command(db, yesterday) == {"admitted": True}
        assert command(db, model(1)) == {"admitted": False}
        cur.execute(
            "INSERT INTO quota_days(tenant_id,day_utc,calls,tokens)"
            " SELECT tenant_id,day_utc-1,calls,tokens FROM quota_days"
        )
        cur.execute("UPDATE quota_receipts SET day_utc=day_utc-1")
        cur.execute(
            "DELETE FROM quota_days WHERE day_utc=(clock_timestamp() AT TIME ZONE 'UTC')::date"
        )
        db.commit()
        today = model(50)
        assert command(db, today) == {"admitted": True}
        assert command(db, model(1)) == {"admitted": False}
        assert query(db, "SELECT array_agg(calls ORDER BY day_utc) FROM quota_days") == [1, 1]
        assert query(db, "SELECT array_agg(tokens ORDER BY day_utc) FROM quota_days") == [100, 50]
