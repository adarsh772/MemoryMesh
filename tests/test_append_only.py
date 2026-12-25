"""Append-only guarantees for facts, decisions, and relations."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.db.models import Fact
from app.db.session import apply_scope
from helpers import seed_tenant

APP_ROLE = "memorymesh_app"


async def _insert_decision(
    admin_engine: AsyncEngine, tenant_id: uuid.UUID, fact_id: uuid.UUID
) -> uuid.UUID:
    async with admin_engine.begin() as connection:
        return await connection.scalar(
            text(
                "INSERT INTO decisions (tenant_id, fact_id, action, reason, method) "
                "VALUES (:tenant_id, :fact_id, 'replace', 'newer observation', 'rule') "
                "RETURNING id"
            ),
            {"tenant_id": tenant_id, "fact_id": fact_id},
        )


async def test_app_role_cannot_update_fact_value(
    app: object,
    admin_engine: AsyncEngine,
) -> None:
    tenant = uuid.uuid4()
    _, fact_id = await seed_tenant(admin_engine, tenant)
    session_factory = app.state.session_factory  # type: ignore[attr-defined]

    with pytest.raises(DBAPIError) as raised:
        async with session_factory() as session:
            async with session.begin():
                await apply_scope(session, role=APP_ROLE, tenant_id=tenant)
                await session.execute(
                    text(
                        "UPDATE facts SET value = CAST(:value AS jsonb) WHERE id = :fact_id"
                    ),
                    {"value": '{"value": "9.9"}', "fact_id": fact_id},
                )

    assert "permission denied" in str(raised.value).lower()


async def test_orm_code_path_cannot_persist_value_change(
    app: object,
    admin_engine: AsyncEngine,
) -> None:
    tenant = uuid.uuid4()
    _, fact_id = await seed_tenant(admin_engine, tenant)
    session_factory = app.state.session_factory  # type: ignore[attr-defined]

    with pytest.raises(DBAPIError):
        async with session_factory() as session:
            async with session.begin():
                await apply_scope(session, role=APP_ROLE, tenant_id=tenant)
                fact = await session.get(Fact, fact_id)
                assert fact is not None
                fact.value = {"value": "9.9"}
                await session.flush()


async def test_trigger_blocks_value_update_even_for_admin(
    admin_engine: AsyncEngine,
) -> None:
    tenant = uuid.uuid4()
    _, fact_id = await seed_tenant(admin_engine, tenant)

    with pytest.raises(DBAPIError) as raised:
        async with admin_engine.begin() as connection:
            await connection.execute(
                text("UPDATE facts SET value = CAST(:value AS jsonb) WHERE id = :fact_id"),
                {"value": '{"value": "9.9"}', "fact_id": fact_id},
            )

    assert "append-only" in str(raised.value).lower()

    # Unchanged value: the trigger allows the status/window update.
    async with admin_engine.begin() as connection:
        await connection.execute(
            text("UPDATE facts SET status = 'active', valid_to = now() WHERE id = :fact_id"),
            {"fact_id": fact_id},
        )


async def test_closing_validity_window_is_allowed_for_app_role(
    app: object,
    admin_engine: AsyncEngine,
) -> None:
    tenant = uuid.uuid4()
    _, fact_id = await seed_tenant(admin_engine, tenant)
    session_factory = app.state.session_factory  # type: ignore[attr-defined]

    async with session_factory() as session:
        async with session.begin():
            await apply_scope(session, role=APP_ROLE, tenant_id=tenant)
            await session.execute(
                text(
                    "UPDATE facts SET valid_to = now(), status = 'historical', "
                    "version = version + 1 WHERE id = :fact_id"
                ),
                {"fact_id": fact_id},
            )

    async with admin_engine.begin() as connection:
        row = (
            await connection.execute(
                text("SELECT valid_to, status, version FROM facts WHERE id = :fact_id"),
                {"fact_id": fact_id},
            )
        ).one()
    assert row.valid_to is not None
    assert row.status == "historical"
    assert row.version == 2


async def test_facts_cannot_be_deleted(
    app: object,
    admin_engine: AsyncEngine,
) -> None:
    tenant = uuid.uuid4()
    _, fact_id = await seed_tenant(admin_engine, tenant)
    session_factory = app.state.session_factory  # type: ignore[attr-defined]

    # The app role has no DELETE privilege at all.
    with pytest.raises(DBAPIError) as raised:
        async with session_factory() as session:
            async with session.begin():
                await apply_scope(session, role=APP_ROLE, tenant_id=tenant)
                await session.execute(
                    text("DELETE FROM facts WHERE id = :fact_id"), {"fact_id": fact_id}
                )
    assert "permission denied" in str(raised.value).lower()

    # The owner is stopped by the append-only trigger.
    with pytest.raises(DBAPIError) as trigger_raised:
        async with admin_engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM facts WHERE id = :fact_id"), {"fact_id": fact_id}
            )
    assert "append-only" in str(trigger_raised.value).lower()


async def test_decisions_are_append_only(admin_engine: AsyncEngine) -> None:
    tenant = uuid.uuid4()
    _, fact_id = await seed_tenant(admin_engine, tenant)
    decision_id = await _insert_decision(admin_engine, tenant, fact_id)

    with pytest.raises(DBAPIError) as updated:
        async with admin_engine.begin() as connection:
            await connection.execute(
                text("UPDATE decisions SET reason = 'rewritten' WHERE id = :id"),
                {"id": decision_id},
            )
    assert "append-only" in str(updated.value).lower()

    with pytest.raises(DBAPIError) as deleted:
        async with admin_engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM decisions WHERE id = :id"), {"id": decision_id}
            )
    assert "append-only" in str(deleted.value).lower()


async def test_privileges_are_least_privilege(admin_engine: AsyncEngine) -> None:
    async with admin_engine.connect() as connection:
        value_update = await connection.scalar(
            text("SELECT has_column_privilege('memorymesh_app', 'facts', 'value', 'UPDATE')")
        )
        valid_to_update = await connection.scalar(
            text("SELECT has_column_privilege('memorymesh_app', 'facts', 'valid_to', 'UPDATE')")
        )
        facts_delete = await connection.scalar(
            text("SELECT has_table_privilege('memorymesh_app', 'facts', 'DELETE')")
        )
        decisions_update = await connection.scalar(
            text("SELECT has_table_privilege('memorymesh_app', 'decisions', 'UPDATE')")
        )

    assert value_update is False
    assert valid_to_update is True
    assert facts_delete is False
    assert decisions_update is False


async def test_fact_value_is_untouched_after_failed_updates(
    app: object,
    admin_engine: AsyncEngine,
) -> None:
    tenant = uuid.uuid4()
    _, fact_id = await seed_tenant(admin_engine, tenant, value="3.12")
    session_factory = app.state.session_factory  # type: ignore[attr-defined]

    with pytest.raises(DBAPIError):
        async with session_factory() as session:
            async with session.begin():
                await apply_scope(session, role=APP_ROLE, tenant_id=tenant)
                await session.execute(
                    text("UPDATE facts SET value = CAST(:value AS jsonb) WHERE id = :fact_id"),
                    {"value": '{"value": "3.99"}', "fact_id": fact_id},
                )

    async with admin_engine.begin() as connection:
        value = await connection.scalar(
            text("SELECT value FROM facts WHERE id = :fact_id"), {"fact_id": fact_id}
        )
    assert value == {"value": "3.12"}

    async with admin_engine.connect() as connection:
        count = await connection.scalar(select(Fact.id).where(Fact.id == fact_id))
    assert count == fact_id
