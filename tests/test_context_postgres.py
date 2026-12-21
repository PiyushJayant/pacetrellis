"""Exercise note retrieval and rank fusion using isolated PostgreSQL fixtures."""

import json
import os

import pytest
from test_release_postgres import OWNER, TENANT, operational_database
from test_task_goal_postgres import key, scalar

pytestmark = pytest.mark.skipif(
    not os.getenv("TEST_POSTGRES_HOST"), reason="requires disposable PostgreSQL"
)


@pytest.fixture
def db():
    with operational_database() as connection:
        yield connection


def search(db, *, owner=OWNER, tenant=TENANT, **fields):
    db.cursor().execute("SET LOCAL ROLE productivity_app")
    request = {"query": "joins", "limit": 10, "semantic": False} | fields
    value = scalar(
        db, "SELECT context_command(%s,%s,'context_search',%s::jsonb)",
        (tenant, owner, json.dumps(request)),
    )
    db.commit()
    return value


def note(db, title, content="Study SQL", *, owner=OWNER, embedding=None):
    return scalar(
        db,
        "INSERT INTO notes(tenant_id,created_by_subject_id,title,content,embedding,created_at)"
        " VALUES(%s,%s,%s,%s,%s,'2026-01-01T00:00:00Z') RETURNING id",
        (TENANT, owner, title, content, embedding),
    )


def test_lexical_results_are_scoped_bounded_and_stable(db):
    member = key()
    db.cursor().execute(
        "SELECT * FROM provision_tenant_member(%s,%s,%s,'test','notes','member')",
        (TENANT, OWNER, member),
    )
    title, content = "Joins " + "x" * 222, "a" * 320 + "private-tail"
    a = note(db, title, content, owner=member)
    b = note(db, title, content, owner=member)
    note(db, "Joins for a different owner")
    result = search(db, owner=member)["matches"]
    assert [m["note_id"] for m in result] == [b, a]
    assert all(m["source"] == "lexical" and 0 < m["score"] <= 1 for m in result)
    assert result[0]["title"] == title[:180] and result[0]["excerpt"] == content[:300]
    assert "private-tail" not in str(result)
    assert search(db, owner=member, limit=1)["matches"] == result[:1]
    assert search(db, owner=member, query="irrelevant") == {"matches": []}
    assert search(db, tenant=key()) == {"error": "forbidden"}
    assert scalar(db, "SELECT count(*) FROM scoped_memories") == 0
    for malformed in (
        {"query": "  "}, {"query": "x" * 257}, {"query": True}, {"semantic": "true"},
        {"limit": 0}, {"limit": 11}, {"limit": "1"}, {"subject_id": member}, {"tenant_id": key()},
    ):
        assert search(db, **malformed) == {"error": "invalid"}
    db.cursor().execute("SELECT * FROM revoke_tenant_member(%s,%s,%s)", (TENANT, OWNER, member))
    db.commit()
    assert search(db, owner=member) == {"error": "forbidden"}


def test_embedding_is_explicit_computed_once_and_thresholded(db):
    # The stock PostgreSQL fixture defines vector as a text domain. Treat an
    # embedding as a known cosine distance and count query embedding calls.
    cursor = db.cursor()
    cursor.execute("CREATE SEQUENCE embedding_calls")
    cursor.execute("""
        CREATE OR REPLACE FUNCTION google_ml.embedding(text,text) RETURNS vector
        LANGUAGE plpgsql AS $$
        BEGIN
          IF $1<>'test-model' OR $2<>'joins' THEN RAISE EXCEPTION 'wrong embedding input'; END IF;
          PERFORM nextval('embedding_calls');
          RETURN 'test-vector'::vector;
        END $$
    """)
    cursor.execute("""
        CREATE FUNCTION test_distance(vector,vector) RETURNS double precision LANGUAGE sql
        AS $$ SELECT $1::text::double precision $$
    """)
    cursor.execute(
        "CREATE OPERATOR public.<=> (LEFTARG=vector,RIGHTARG=vector,FUNCTION=test_distance)"
    )
    assert search(db, semantic=True) == {"matches": []}
    hybrid = note(db, "Joins", embedding="0.1")
    concept = note(db, "Related tables", embedding="0.2")
    word = note(db, "Joins", embedding="0.8")
    note(db, "Weak match", embedding="0.31")
    assert len(search(db)["matches"]) == 2
    assert not scalar(db, "SELECT is_called FROM embedding_calls")
    result = search(db, semantic=True)["matches"]
    assert [(m["note_id"], m["source"]) for m in result] == [
        (hybrid, "hybrid"), (concept, "semantic"), (word, "lexical"),
    ]
    assert scalar(db, "SELECT last_value FROM embedding_calls") == 1
