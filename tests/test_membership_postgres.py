"""Exercise the real, permissioned membership functions on disposable PostgreSQL."""

import os
from contextlib import closing

import pg8000.dbapi
import pytest
from test_release_postgres import OWNER, TENANT, connect, operational_database

pytestmark = pytest.mark.skipif(
    not os.getenv("TEST_POSTGRES_HOST"), reason="requires disposable PostgreSQL"
)

ADMIN = "33333333-3333-4333-8333-333333333333"
MEMBER = "44444444-4444-4444-8444-444444444444"
OTHER = "55555555-5555-4555-8555-555555555555"
PROVISION = "SELECT * FROM provision_tenant_member(%s, %s, %s, 'test', %s, %s)"
UPDATE = "SELECT * FROM update_tenant_member_role(%s, %s, %s, %s)"
REVOKE = "SELECT * FROM revoke_tenant_member(%s, %s, %s)"
REQUEST = "SELECT * FROM request_subject_erasure(%s, %s, %s)"
ERASE = "SELECT erase_subject_data(%s)"


def rejected(cursor, statement, params, code="42501"):
    cursor.execute("SAVEPOINT policy_check")
    with pytest.raises(pg8000.dbapi.DatabaseError) as error:
        cursor.execute(statement, params)
    assert error.value.args[0]["C"] == code
    cursor.execute("ROLLBACK TO SAVEPOINT policy_check")
    cursor.execute("RELEASE SAVEPOINT policy_check")


def app_cursor(connection):
    cursor = connection.cursor()
    cursor.execute("SET LOCAL ROLE productivity_app")
    cursor.execute(PROVISION, (TENANT, OWNER, ADMIN, "admin", "admin"))
    assert cursor.fetchone()[2] == "admin"
    cursor.execute(PROVISION, (TENANT, ADMIN, MEMBER, "member", "member"))
    assert cursor.fetchone()[2] == "member"
    return cursor


def test_admin_functions_reject_missing_and_revoked_actors():
    with operational_database() as connection:
        cursor = app_cursor(connection)
        cursor.execute(REVOKE, (TENANT, OWNER, ADMIN))
        assert cursor.fetchone()[2] == "revoked"
        cursor.execute("RESET ROLE")
        cursor.execute("INSERT INTO tenants(id, name) VALUES (%s, 'other')", (OTHER,))
        cursor.execute(
            "INSERT INTO tenant_memberships(tenant_id, subject_id, role) VALUES (%s, %s, 'owner')",
            (OTHER, ADMIN),
        )
        cursor.execute("SET LOCAL ROLE productivity_app")
        cursor.execute("SELECT * FROM list_tenant_members(%s, %s)", (OTHER, ADMIN))
        assert len(cursor.fetchall()) == 1
        for actor in (OTHER, ADMIN):
            rejected(cursor, "SELECT * FROM list_tenant_members(%s, %s)", (TENANT, actor))
            rejected(cursor, PROVISION, (TENANT, actor, MEMBER, "member", "viewer"))
            rejected(cursor, UPDATE, (TENANT, actor, MEMBER, "viewer"))
            rejected(cursor, REVOKE, (TENANT, actor, MEMBER))
            rejected(cursor, REQUEST, (TENANT, actor, MEMBER))
        rejected(
            cursor,
            "SELECT guard_membership_change(%s, %s, %s, 'revoke', NULL)",
            (TENANT, OWNER, MEMBER),
        )


@pytest.mark.parametrize("disable", [True, False])
def test_privileged_erasure_never_requires_reinstating_a_revoked_member(disable):
    with operational_database() as connection:
        cursor = app_cursor(connection)
        cursor.execute("RESET ROLE")
        cursor.execute(
            "INSERT INTO notes(title, content, tenant_id, created_by_subject_id) "
            "VALUES ('private', 'lesson', %s, %s)", (TENANT, MEMBER)
        )
        cursor.execute("SET LOCAL ROLE productivity_app")
        cursor.execute(REVOKE, (TENANT, ADMIN, MEMBER))
        if disable:
            cursor.execute("RESET ROLE")
            cursor.execute("UPDATE subjects SET disabled_at=now() WHERE id=%s", (MEMBER,))
            cursor.execute("SET LOCAL ROLE productivity_app")
        rejected(cursor, REQUEST, (TENANT, MEMBER, MEMBER))
        rejected(cursor, REQUEST, (TENANT, ADMIN, OTHER))
        rejected(cursor, UPDATE, (TENANT, OWNER, MEMBER, "viewer"))
        cursor.execute(REQUEST, (TENANT, ADMIN, MEMBER))
        request = cursor.fetchone()[0]
        cursor.execute("SELECT tenant_actor_role(%s, %s)", (TENANT, MEMBER))
        assert cursor.fetchone()[0] is None
        cursor.execute("SET LOCAL ROLE productivity_privacy")
        cursor.execute(ERASE, (request,))
        cursor.execute("RESET ROLE")
        cursor.execute("SELECT count(*) FROM notes WHERE created_by_subject_id=%s", (MEMBER,))
        assert cursor.fetchone()[0] == 0
        cursor.execute("SELECT count(*) FROM tenant_memberships WHERE subject_id=%s", (MEMBER,))
        assert cursor.fetchone()[0] == 0
        cursor.execute("SELECT status FROM privacy_erasure_requests WHERE id=%s", (request,))
        assert cursor.fetchone()[0] == "completed"


def test_revoked_admin_still_requires_an_owner_for_erasure():
    with operational_database() as connection:
        cursor = app_cursor(connection)
        cursor.execute(UPDATE, (TENANT, OWNER, MEMBER, "admin"))
        cursor.execute(REVOKE, (TENANT, OWNER, ADMIN))
        rejected(cursor, REQUEST, (TENANT, MEMBER, ADMIN))
        cursor.execute(REQUEST, (TENANT, OWNER, ADMIN))
        assert cursor.fetchone()[2] == "pending"


def test_provisioning_preserves_owner_and_global_disablement():
    with operational_database() as connection:
        cursor = app_cursor(connection)
        rejected(cursor, PROVISION, (TENANT, ADMIN, OWNER, "owner", "member"))
        rejected(cursor, PROVISION, (TENANT, ADMIN, MEMBER, "member", "admin"))
        rejected(cursor, PROVISION, (TENANT, OWNER, OWNER, "owner", "member"), "23514")
        rejected(cursor, PROVISION, (TENANT, OWNER, MEMBER, "different", "member"), "23514")
        rejected(cursor, UPDATE, (TENANT, OWNER, MEMBER, None), "22023")
        rejected(cursor, REQUEST, (TENANT, OWNER, OWNER), "23514")
        cursor.execute(REVOKE, (TENANT, ADMIN, MEMBER))
        cursor.execute(PROVISION, (TENANT, ADMIN, MEMBER, "member", "viewer"))
        assert tuple(cursor.fetchone()[2:]) == ("viewer", "active")
        cursor.execute(UPDATE, (TENANT, OWNER, MEMBER, "owner"))
        cursor.execute("RESET ROLE")
        cursor.execute("UPDATE subjects SET disabled_at = now() WHERE id = %s", (MEMBER,))
        cursor.execute("SET LOCAL ROLE productivity_app")
        rejected(cursor, PROVISION, (TENANT, OWNER, MEMBER, "member", "member"))
        rejected(cursor, UPDATE, (TENANT, MEMBER, ADMIN, "member"))
        rejected(cursor, REVOKE, (TENANT, OWNER, OWNER), "23514")
        cursor.execute("SELECT tenant_actor_role(%s, %s)", (TENANT, MEMBER))
        assert cursor.fetchone()[0] is None


def test_privacy_worker_rechecks_actor_and_current_target_role():
    with operational_database() as connection:
        cursor = app_cursor(connection)
        cursor.execute(REQUEST, (TENANT, ADMIN, MEMBER))
        pending = cursor.fetchone()[0]
        cursor.execute(REQUEST, (TENANT, ADMIN, MEMBER))
        assert pending == cursor.fetchone()[0]
        rejected(cursor, ERASE, (pending,))
        cursor.execute(REVOKE, (TENANT, OWNER, ADMIN))
        cursor.execute("SET LOCAL ROLE productivity_privacy")
        rejected(cursor, ERASE, (pending,))
        cursor.execute("SET LOCAL ROLE productivity_app")
        cursor.execute(PROVISION, (TENANT, OWNER, ADMIN, "admin", "admin"))
        cursor.execute(UPDATE, (TENANT, OWNER, MEMBER, "admin"))
        cursor.execute("SET LOCAL ROLE productivity_privacy")
        rejected(cursor, ERASE, (pending,))
        cursor.execute("SET LOCAL ROLE productivity_app")
        cursor.execute(UPDATE, (TENANT, OWNER, MEMBER, "member"))
        cursor.execute("SET LOCAL ROLE productivity_privacy")
        cursor.execute(ERASE, (pending,))
        rejected(cursor, ERASE, (pending,), "22023")
        cursor.execute("RESET ROLE")
        cursor.execute("SELECT disabled_at IS NOT NULL FROM subjects WHERE id = %s", (MEMBER,))
        assert cursor.fetchone()[0]


def test_queued_self_erasure_cannot_remove_a_newly_sole_owner():
    with operational_database() as connection:
        cursor = app_cursor(connection)
        cursor.execute(UPDATE, (TENANT, OWNER, ADMIN, "owner"))
        cursor.execute(REQUEST, (TENANT, OWNER, OWNER))
        owner_request = cursor.fetchone()[0]
        cursor.execute(REVOKE, (TENANT, OWNER, ADMIN))
        cursor.execute(REQUEST, (TENANT, MEMBER, MEMBER))
        member_request = cursor.fetchone()[0]
        cursor.execute("SET LOCAL ROLE productivity_privacy")
        rejected(cursor, ERASE, (owner_request,), "23514")
        cursor.execute(ERASE, (member_request,))
        cursor.execute("SET LOCAL ROLE productivity_app")
        cursor.execute("SELECT tenant_actor_role(%s, %s)", (TENANT, OWNER))
        assert cursor.fetchone()[0] == "owner"
        cursor.execute("SELECT tenant_actor_role(%s, %s)", (TENANT, MEMBER))
        assert cursor.fetchone()[0] is None


def test_revoked_pending_self_erasure_requires_live_privileged_reconfirmation():
    with operational_database() as connection:
        cursor = app_cursor(connection)
        cursor.execute(REQUEST, (TENANT, MEMBER, MEMBER))
        request = cursor.fetchone()[0]
        cursor.execute(REVOKE, (TENANT, OWNER, MEMBER))
        rejected(cursor, REQUEST, (TENANT, MEMBER, MEMBER))
        cursor.execute("SET LOCAL ROLE productivity_privacy")
        rejected(cursor, ERASE, (request,))
        cursor.execute("SET LOCAL ROLE productivity_app")
        cursor.execute(REQUEST, (TENANT, ADMIN, MEMBER))
        assert cursor.fetchone()[0] == request
        cursor.execute(REVOKE, (TENANT, OWNER, ADMIN))
        cursor.execute("SET LOCAL ROLE productivity_privacy")
        rejected(cursor, ERASE, (request,))
        cursor.execute("SET LOCAL ROLE productivity_app")
        cursor.execute(REQUEST, (TENANT, OWNER, MEMBER))
        assert cursor.fetchone()[0] == request
        cursor.execute("SELECT tenant_actor_role(%s,%s)", (TENANT, MEMBER))
        assert cursor.fetchone()[0] is None
        cursor.execute("SET LOCAL ROLE productivity_privacy")
        cursor.execute(ERASE, (request,))
        cursor.execute("RESET ROLE")
        cursor.execute(
            "SELECT original_requester_id::text, requested_by_subject_id::text, "
            "reconfirmed_at IS NOT NULL, status FROM privacy_erasure_requests WHERE id=%s",
            (request,),
        )
        assert tuple(cursor.fetchone()) == (MEMBER, OWNER, True, "completed")
        cursor.execute("SELECT count(*) FROM tenant_memberships WHERE subject_id=%s", (MEMBER,))
        assert cursor.fetchone()[0] == 0


def test_concurrent_demotion_and_revocation_cannot_remove_both_owners():
    with operational_database() as first:
        actor = app_cursor(first)
        actor.execute(UPDATE, (TENANT, OWNER, ADMIN, "owner"))
        actor.execute("SELECT current_database()")
        database = actor.fetchone()[0]
        first.commit()
        with closing(connect(database)) as second:
            actor.execute("SET LOCAL ROLE productivity_app")
            actor.execute(UPDATE, (TENANT, OWNER, OWNER, "member"))
            competing = second.cursor()
            competing.execute("SET LOCAL ROLE productivity_app")
            competing.execute("SET LOCAL lock_timeout = '250ms'")
            # Hold the first write open. The second transaction must wait
            # even though it targets a different owner and uses a different API.
            rejected(competing, REVOKE, (TENANT, ADMIN, ADMIN), "55P03")
            first.commit()
            rejected(competing, REVOKE, (TENANT, ADMIN, ADMIN), "23514")
            competing.execute("SELECT tenant_actor_role(%s, %s)", (TENANT, ADMIN))
            assert competing.fetchone()[0] == "owner"
            second.rollback()


@pytest.mark.parametrize("actor_role", ["viewer", "member"])
def test_viewer_and_peer_member_cannot_administer_or_escalate(actor_role):
    with operational_database() as connection:
        cursor = app_cursor(connection)
        cursor.execute(PROVISION, (TENANT, OWNER, OTHER, "peer", actor_role))
        assert cursor.fetchone()[2] == actor_role
        rejected(cursor, "SELECT * FROM list_tenant_members(%s, %s)", (TENANT, OTHER))
        rejected(cursor, PROVISION, (TENANT, OTHER, OTHER, "peer", "owner"))
        rejected(cursor, PROVISION, (TENANT, OTHER, MEMBER, "member", "viewer"))
        rejected(cursor, UPDATE, (TENANT, OTHER, OTHER, "admin"))
        rejected(cursor, UPDATE, (TENANT, OTHER, MEMBER, "viewer"))
        rejected(cursor, REVOKE, (TENANT, OTHER, MEMBER))
        rejected(cursor, REQUEST, (TENANT, OTHER, MEMBER))
        cursor.execute("SELECT tenant_actor_role(%s, %s)", (TENANT, OTHER))
        assert cursor.fetchone()[0] == actor_role
