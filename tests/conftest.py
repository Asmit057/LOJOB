"""Test setup: in-memory SQLite, isolated storage dir, no external services."""

import os
import tempfile

from cryptography.fernet import Fernet

# Configure the app before anything imports it.
_TEST_ENV = (
    {
        "APP_ENV": "test",
        "DATABASE_URL": "sqlite+aiosqlite:///:memory:",
        "JWT_SECRET_KEY": "test-secret-key-that-is-long-enough-1234567890",
        "FIELD_ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "RATE_LIMIT_ENABLED": "false",
        "STORAGE_DIR": tempfile.mkdtemp(prefix="jobsearcher-test-"),
        "MAX_RESUME_SIZE_MB": "1",
        "CONNECTOR_BACKOFF_SECONDS": "0",
        "CONNECTOR_MIN_REQUEST_INTERVAL_SECONDS": "0",
        "ADZUNA_APP_ID": "test-id",
        "ADZUNA_APP_KEY": "test-key",
        # Never use the real keys from .env in tests: no real AI calls, emails or chat messages.
        "AI_PROVIDER": "",
        "AI_API_KEY": "",
        "OPENAI_API_KEY": "",
        "NOTIFY_SMTP_HOST": "",
        "NOTIFY_SMTP_USERNAME": "",
        "NOTIFY_SMTP_PASSWORD": "",
        "ADMIN_EMAILS": "",
        "CONTACT_EMAIL": "",
    }
)
os.environ.update(_TEST_ENV)
os.environ.pop("JOOBLE_API_KEY", None)

from collections.abc import AsyncIterator  # noqa: E402

import pytest  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine  # noqa: E402
from sqlalchemy.pool import NullPool, StaticPool  # noqa: E402

import app.database.models  # noqa: E402,F401
from app.database.base import Base  # noqa: E402
from app.database.session import get_db, get_session_factory  # noqa: E402
from app.main import app  # noqa: E402

# Set TEST_DATABASE_URL (e.g. postgresql+asyncpg://.../jobsearcher_test) to run the suite on PostgreSQL.
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")


@pytest.fixture
async def session_factory() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    if TEST_DATABASE_URL:
        engine = create_async_engine(TEST_DATABASE_URL, poolclass=NullPool)
    else:
        engine = create_async_engine(
            "sqlite+aiosqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )

        @event.listens_for(engine.sync_engine, "connect")
        def _fk_on(dbapi_conn, _record):  # noqa: ANN001
            dbapi_conn.execute("PRAGMA foreign_keys=ON")

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    if TEST_DATABASE_URL:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


@pytest.fixture(autouse=True)
def fast_pdf_renderer():
    """Tailored resumes use a fake PDF renderer in tests (one dedicated test renders a real PDF)."""
    from app.resumes import generated

    async def fake(page_html: str) -> bytes:
        return b"%PDF-1.4\n%tailored\n" + page_html.encode()[:200] + b"\n%%EOF\n"

    generated.set_renderer_override(fake)
    yield
    generated.set_renderer_override(None)


@pytest.fixture
async def client(session_factory) -> AsyncIterator[AsyncClient]:  # noqa: ANN001
    async def _get_db() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = _get_db
    app.dependency_overrides[get_session_factory] = lambda: session_factory
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()


API = "/api/v1"


async def register_and_login(client: AsyncClient, email: str = "asha@example.com",
                             password: str = "Secret123", full_name: str = "Asha Rao") -> dict[str, str]:
    r = await client.post(f"{API}/auth/register", json={"email": email, "password": password,
                                                         "full_name": full_name, "accept_terms": True})
    assert r.status_code == 201, r.text
    r = await client.post(f"{API}/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture
async def auth_headers(client: AsyncClient) -> dict[str, str]:
    return await register_and_login(client)
