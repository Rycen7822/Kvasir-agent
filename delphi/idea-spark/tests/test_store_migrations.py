import sqlite3


EXPECTED_TABLES = {
    "rooms",
    "participants",
    "messages",
    "artifacts",
    "artifact_links",
    "gates",
    "open_needs",
    "schema_migrations",
}


def _tables(db_path):
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            "select name from sqlite_master where type='table' and name not like 'sqlite_%'"
        ).fetchall()
    return {row[0] for row in rows}


def test_store_creates_mvp_tables_in_temp_db(temp_idea_spark_db):
    from idea_spark.store import IdeaSparkStore

    store = IdeaSparkStore(temp_idea_spark_db)
    store.initialize()

    assert _tables(temp_idea_spark_db) == EXPECTED_TABLES


def test_migrations_are_idempotent(temp_idea_spark_db):
    from idea_spark.store import IdeaSparkStore

    IdeaSparkStore(temp_idea_spark_db).initialize()
    IdeaSparkStore(temp_idea_spark_db).initialize()

    with sqlite3.connect(temp_idea_spark_db) as conn:
        rows = conn.execute("select version from schema_migrations order by version").fetchall()

    assert rows == [("0001_init",), ("0002_file_artifacts",)]


def test_default_db_path_uses_env_override(temp_idea_spark_db):
    from idea_spark.store import default_db_path

    assert default_db_path() == temp_idea_spark_db


def test_store_connections_close_cleanly_and_reads_use_readonly(temp_idea_spark_db, monkeypatch):
    import json
    import pytest
    from idea_spark.store import IdeaSparkStore
    from idea_spark.tools import (
        idea_spark_artifact_read,
        idea_spark_message_read,
        idea_spark_room_create,
        idea_spark_room_export,
        idea_spark_room_status,
        idea_spark_round_wait,
    )

    assert json.loads(idea_spark_room_status({"room_id": "missing"}))["success"] is False
    assert not temp_idea_spark_db.exists()

    store = IdeaSparkStore(temp_idea_spark_db)
    store.initialize()

    with store.connect() as conn:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        assert str(mode).lower() == "wal"
        leaked = conn
    with pytest.raises(sqlite3.ProgrammingError):
        leaked.execute("select 1")

    with pytest.raises(RuntimeError):
        with store.connect() as conn:
            conn.execute(
                "insert into rooms(room_id, title, topic, protocol, status, created_at, metadata_json) "
                "values ('rollback-room', 't', 'x', 'p', 'open', 'now', '{}')"
            )
            failed_conn = conn
            raise RuntimeError("force rollback")
    with pytest.raises(sqlite3.ProgrammingError):
        failed_conn.execute("select 1")

    with store.connect_readonly() as ro_conn:
        assert ro_conn.execute("select count(*) from rooms where room_id = 'rollback-room'").fetchone()[0] == 0
        closed_ro = ro_conn
    with pytest.raises(sqlite3.ProgrammingError):
        closed_ro.execute("select 1")

    created = json.loads(idea_spark_room_create({"title": "RO check", "topic": "Avoid WAL on reads"}))
    assert created["success"] is True
    room_id = created["room_id"]

    def forbid_rw_connect(self):
        raise AssertionError("read-only tool must use connect_readonly()")

    monkeypatch.setattr(IdeaSparkStore, "connect", forbid_rw_connect)
    assert json.loads(idea_spark_room_status({"room_id": room_id}))["success"] is True
    assert json.loads(idea_spark_message_read({"room_id": room_id}))["success"] is True
    assert json.loads(idea_spark_artifact_read({"room_id": room_id}))["success"] is True
    assert json.loads(idea_spark_room_export({"room_id": room_id}))["success"] is True
    assert json.loads(idea_spark_round_wait({"room_id": room_id, "round_id": "r1", "timeout_s": 0}))["success"] is True
