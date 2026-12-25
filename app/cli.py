"""Small operational CLI.

The first API key must be created out-of-band. Run this with the database owner
or a role that can insert into ``api_keys`` (the migration role), not with the
least-privilege app role when RLS is active.

Examples:
    python -m app.cli create-key --name local-admin --scopes read,write,admin
    python -m app.cli create-key --tenant <uuid> --output .memorymesh/api_key.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import uuid
from pathlib import Path

from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.core.security import generate_api_key, hash_api_key
from app.db.models import SCOPES, ApiKey, Fact
from app.db.session import create_engine, create_session_factory
from app.queue.streams import FactQueue


def _parse_scopes(raw: str) -> list[str]:
    scopes = [item.strip() for item in raw.split(",") if item.strip()]
    if not scopes:
        raise argparse.ArgumentTypeError("at least one scope is required")
    unknown = [scope for scope in scopes if scope not in SCOPES]
    if unknown:
        raise argparse.ArgumentTypeError(
            f"unknown scope(s) {unknown}; choose from {list(SCOPES)}"
        )
    return scopes


async def _create_key(
    settings: Settings,
    *,
    tenant_id: uuid.UUID,
    name: str,
    scopes: list[str],
) -> tuple[str, uuid.UUID]:
    engine = create_engine(settings)
    session_factory: async_sessionmaker[AsyncSession] = create_session_factory(engine)
    plaintext, prefix = generate_api_key()
    digest = hash_api_key(settings.secret_key.get_secret_value(), plaintext)
    try:
        async with session_factory() as session:
            async with session.begin():
                api_key = ApiKey(
                    tenant_id=tenant_id,
                    name=name,
                    key_prefix=prefix,
                    key_hash=digest,
                    scopes=scopes,
                )
                session.add(api_key)
                await session.flush()
                key_id = api_key.id
    finally:
        await engine.dispose()
    return plaintext, key_id


async def _requeue_pending(
    settings: Settings,
    *,
    limit: int,
    tenant_id: uuid.UUID | None,
) -> int:
    engine = create_engine(settings)
    session_factory = create_session_factory(engine)
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    queue = FactQueue(redis, settings)
    try:
        async with session_factory() as session:
            statement = (
                select(Fact.tenant_id, Fact.entity_id, Fact.id)
                .where(Fact.status == "pending")
                .order_by(Fact.created_at)
                .limit(limit)
            )
            if tenant_id is not None:
                statement = statement.where(Fact.tenant_id == tenant_id)
            rows = (await session.execute(statement)).all()
        for row in rows:
            await queue.publish(
                tenant_id=row.tenant_id,
                entity_id=row.entity_id,
                fact_id=row.id,
                request_id=f"cli:requeue:{row.id}",
            )
        return len(rows)
    finally:
        await redis.aclose()
        await engine.dispose()


def _write_output(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    if os.name == "posix":
        path.chmod(0o600)


def _cmd_create_key(args: argparse.Namespace) -> int:
    settings = get_settings()
    tenant_id = args.tenant or uuid.uuid4()
    plaintext, key_id = asyncio.run(
        _create_key(settings, tenant_id=tenant_id, name=args.name, scopes=args.scopes)
    )
    payload: dict[str, object] = {
        "tenant_id": str(tenant_id),
        "api_key": plaintext,
        "api_key_id": str(key_id),
        "name": args.name,
        "scopes": args.scopes,
        "base_url": args.base_url,
    }
    if args.output:
        path = Path(args.output)
        if path.exists() and not args.force:
            print(f"{path} already exists; use --force to overwrite", file=sys.stderr)
            return 1
        _write_output(path, payload)
        print(f"wrote {path} (tenant {tenant_id})")
    else:
        print(json.dumps(payload, indent=2))
    return 0


def _cmd_requeue_pending(args: argparse.Namespace) -> int:
    settings = get_settings()
    count = asyncio.run(
        _requeue_pending(settings, limit=args.limit, tenant_id=args.tenant)
    )
    print(f"requeued {count} pending fact(s)")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    create = subparsers.add_parser("create-key", help="create a tenant API key")
    create.add_argument("--tenant", type=uuid.UUID, default=None)
    create.add_argument("--name", default="admin")
    create.add_argument("--scopes", type=_parse_scopes, default=["read", "write", "admin"])
    create.add_argument("--output", default=None, help="write a JSON file instead of stdout")
    create.add_argument("--base-url", default="http://localhost:8000")
    create.add_argument("--force", action="store_true")
    create.set_defaults(func=_cmd_create_key)

    requeue = subparsers.add_parser(
        "requeue-pending",
        help="republish pending facts after Redis queue loss",
    )
    requeue.add_argument("--tenant", type=uuid.UUID, default=None)
    requeue.add_argument("--limit", type=int, default=10000)
    requeue.set_defaults(func=_cmd_requeue_pending)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
