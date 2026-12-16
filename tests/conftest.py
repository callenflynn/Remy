from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator
from types import SimpleNamespace

import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from src.api.config import Settings, get_settings
from src.api.db import get_session
from src.api.main import app
from src.api.migrations import apply_migrations
from src.api.models import Person, new_id, utc_now


@pytest_asyncio.fixture
async def database(tmp_path) -> AsyncIterator[SimpleNamespace]:
    configured_url = os.environ.get("REMY_TEST_DATABASE_URL")
    if configured_url:
        url = configured_url
        engine = create_async_engine(url)
        if engine.dialect.name == "postgresql":
            async with engine.begin() as connection:
                await connection.exec_driver_sql("DROP SCHEMA IF EXISTS public CASCADE")
                await connection.exec_driver_sql("CREATE SCHEMA public")
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'remy-test.db'}"
        engine = create_async_engine(url)

        @event.listens_for(engine.sync_engine, "connect")
        def _enable_foreign_keys(dbapi_connection, connection_record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    await apply_migrations(engine)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield SimpleNamespace(engine=engine, Session=session_factory, url=url)
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def seeded(database: SimpleNamespace, tmp_path) -> SimpleNamespace:
    owner_id = new_id()
    trusted_id = new_id()
    public_id = new_id()
    now = utc_now()
    async with database.Session() as session:
        session.add_all(
            [
                Person(
                    id=owner_id,
                    subject_id="owner",
                    trust_rank=0,
                    is_active=True,
                    created_at=now,
                    updated_at=now,
                ),
                Person(
                    id=trusted_id,
                    subject_id="friend",
                    trust_rank=1,
                    is_active=True,
                    created_at=now,
                    updated_at=now,
                ),
                Person(
                    id=public_id,
                    subject_id="public",
                    trust_rank=2,
                    is_active=True,
                    created_at=now,
                    updated_at=now,
                ),
            ]
        )
        await session.commit()

    settings = Settings(
        _env_file=None,
        remy_owner_subject_id="owner",
        remy_owner_token="owner-secret",
        remy_public_subject_id="public",
        remy_public_token="public-secret",
        remy_trusted_tokens_json=json.dumps(
            [{"token": "friend-secret", "subject_id": "friend"}]
        ),
        provider_api_key=None,
        provider_model=None,
        image_provider_api_key=None,
        image_provider_model=None,
        artifact_storage_dir=str(tmp_path / "artifacts"),
    )
    return SimpleNamespace(
        database=database,
        settings=settings,
        owner_id=owner_id,
        trusted_id=trusted_id,
        public_id=public_id,
    )


@pytest_asyncio.fixture
async def client(seeded: SimpleNamespace) -> AsyncIterator[AsyncClient]:
    async def override_get_session() -> AsyncIterator[AsyncSession]:
        async with seeded.database.Session() as session:
            yield session

    app.dependency_overrides[get_session] = override_get_session
    app.dependency_overrides[get_settings] = lambda: seeded.settings
    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as http_client:
            yield http_client
    finally:
        app.dependency_overrides.clear()
