"""The initial migration applies, rolls back, and re-applies cleanly."""

from __future__ import annotations

import asyncio
import uuid

import asyncpg

from helpers import (
    ROOT,
    admin_dsn,
    async_url,
    create_database,
    drop_database,
    run_alembic,
)

TENANT_TABLES = {
    "sources",
    "entities",
    "facts",
    "relations",
    "decisions",
    "fact_provenance",
    "conflicts",
    "api_keys",
    "usage_events",
}

EXPECTED_TRIGGERS = {
    "trg_facts_immutable_update",
    "trg_facts_no_delete",
    "trg_relations_no_update",
    "trg_relations_no_delete",
    "trg_decisions_no_update",
    "trg_decisions_no_delete",
    "trg_fact_provenance_no_update",
    "trg_fact_provenance_no_delete",
}

EXPECTED_FUNCTIONS = {
    "current_tenant_id",
    "facts_forbid_immutable_update",
    "forbid_row_delete",
    "forbid_row_update",
}


async def _inspect(url: str) -> dict[str, object]:
    connection = await asyncpg.connect(admin_dsn(url))
    try:
        tables = {
            row["tablename"]
            for row in await connection.fetch(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
            )
        }
        rls = {
            row["relname"]: (row["relrowsecurity"], row["relforcerowsecurity"])
            for row in await connection.fetch(
                "SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class "
                "WHERE relkind = 'r' AND relnamespace = 'public'::regnamespace"
            )
        }
        policies = {
            row["tablename"]
            for row in await connection.fetch(
                "SELECT tablename FROM pg_policies WHERE schemaname = 'public'"
            )
        }
        indexes = {
            row["indexname"]
            for row in await connection.fetch(
                "SELECT indexname FROM pg_indexes WHERE schemaname = 'public'"
            )
        }
        triggers = {
            row["tgname"]
            for row in await connection.fetch(
                "SELECT t.tgname FROM pg_trigger t "
                "JOIN pg_class c ON c.oid = t.tgrelid "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE NOT t.tgisinternal AND n.nspname = 'public'"
            )
        }
        functions = {
            row["proname"]
            for row in await connection.fetch(
                "SELECT p.proname FROM pg_proc p "
                "JOIN pg_namespace n ON n.oid = p.pronamespace "
                "WHERE n.nspname = 'public'"
            )
        }
        vector_version = await connection.fetchval(
            "SELECT extversion FROM pg_extension WHERE extname = 'vector'"
        )
        revision = await connection.fetchval("SELECT version_num FROM alembic_version")
        fact_columns = {
            row["column_name"]
            for row in await connection.fetch(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = 'facts'"
            )
        }
        privileges = None
        if "facts" in tables:
            privileges = {
                "value_update": await connection.fetchval(
                    "SELECT has_column_privilege('memorymesh_app','facts','value','UPDATE')"
                ),
                "valid_to_update": await connection.fetchval(
                    "SELECT has_column_privilege('memorymesh_app','facts','valid_to','UPDATE')"
                ),
                "facts_delete": await connection.fetchval(
                    "SELECT has_table_privilege('memorymesh_app','facts','DELETE')"
                ),
                "decisions_update": await connection.fetchval(
                    "SELECT has_table_privilege('memorymesh_app','decisions','UPDATE')"
                ),
                "attribute_embedding_update": await connection.fetchval(
                    "SELECT has_column_privilege("
                    "'memorymesh_app','facts','attribute_embedding','UPDATE')"
                ),
                "provenance_update": await connection.fetchval(
                    "SELECT has_table_privilege("
                    "'memorymesh_app','fact_provenance','UPDATE')"
                ),
                "conflicts_update": await connection.fetchval(
                    "SELECT has_column_privilege('memorymesh_app','conflicts','status','UPDATE')"
                ),
                "conflicts_tenant_update": await connection.fetchval(
                    "SELECT has_column_privilege("
                    "'memorymesh_app','conflicts','tenant_id','UPDATE')"
                ),
            }
        role_exists = await connection.fetchval(
            "SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'memorymesh_app')"
        )
        return {
            "tables": tables,
            "rls": rls,
            "policies": policies,
            "indexes": indexes,
            "triggers": triggers,
            "functions": functions,
            "vector_version": vector_version,
            "revision": revision,
            "fact_columns": fact_columns,
            "privileges": privileges,
            "role_exists": role_exists,
        }
    finally:
        await connection.close()


async def test_migration_upgrades_and_downgrades_cleanly(pg_uri: str) -> None:
    assert (ROOT / "alembic" / "versions" / "0001_initial.py").exists()
    assert (ROOT / "alembic" / "versions" / "0002_write_path.py").exists()
    assert (ROOT / "alembic" / "versions" / "0003_contradiction_engine.py").exists()
    assert (ROOT / "alembic" / "versions" / "0004_retrieval_integrations.py").exists()

    maintenance = admin_dsn(pg_uri)
    name = f"mm_migration_{uuid.uuid4().hex[:10]}"
    await create_database(maintenance, name)
    url = async_url(admin_dsn(pg_uri, database=name))

    try:
        await asyncio.to_thread(run_alembic, url, "upgrade")
        state = await _inspect(url)

        assert state["revision"] == "0004_retrieval_integrations"
        assert TENANT_TABLES <= state["tables"]  # type: ignore[operator]
        assert {
            "raw_text",
            "request_hash",
            "attribute_embedding",
        } <= state["fact_columns"]  # type: ignore[operator]
        assert state["vector_version"] is not None

        rls = state["rls"]
        assert isinstance(rls, dict)
        for table in TENANT_TABLES:
            assert rls[table] == (True, True), f"RLS not enabled+forced on {table}"

        assert set(state["policies"]) == TENANT_TABLES  # type: ignore[arg-type]

        indexes = state["indexes"]
        assert isinstance(indexes, set)
        for index in (
            "ix_facts_tenant_entity_attribute_window",
            "ix_facts_current",
            "ix_facts_embedding_hnsw",
            "ix_facts_attribute_embedding_hnsw",
            "ix_conflicts_tenant_status_created",
            "ix_fact_provenance_tenant_fact",
            "ix_entities_tenant_name",
            "ix_usage_events_tenant_endpoint_ts",
            "uq_facts_tenant_idempotency",
            "ix_api_keys_key_prefix",
        ):
            assert index in indexes

        assert set(state["triggers"]) == EXPECTED_TRIGGERS  # type: ignore[arg-type]
        assert EXPECTED_FUNCTIONS <= state["functions"]  # type: ignore[operator]

        assert state["privileges"] == {
            "value_update": False,
            "valid_to_update": True,
            "facts_delete": False,
            "decisions_update": False,
            "attribute_embedding_update": True,
            "provenance_update": False,
            "conflicts_update": True,
            "conflicts_tenant_update": False,
        }
        assert state["role_exists"] is True

        # Roll back to an empty schema.
        await asyncio.to_thread(run_alembic, url, "downgrade")
        after = await _inspect(url)

        assert TENANT_TABLES.isdisjoint(after["tables"])  # type: ignore[arg-type]
        assert after["triggers"] == set()
        assert EXPECTED_FUNCTIONS.isdisjoint(after["functions"])  # type: ignore[arg-type]
        assert after["revision"] is None
        assert after["vector_version"] is not None, "extension is shared and left in place"

        # Re-apply, proving the migration is repeatable in the same database.
        await asyncio.to_thread(run_alembic, url, "upgrade")
        reapplied = await _inspect(url)
        assert TENANT_TABLES <= reapplied["tables"]  # type: ignore[operator]
        assert reapplied["revision"] == "0004_retrieval_integrations"
    finally:
        await drop_database(maintenance, name)
