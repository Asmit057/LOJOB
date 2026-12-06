"""Admin page API: only ADMIN_EMAILS accounts, counts and errors only."""

import pytest
from httpx import AsyncClient

from app.core.config import get_settings
from tests.conftest import API, register_and_login


@pytest.fixture
def admin_email(monkeypatch):  # noqa: ANN001, ANN201
    monkeypatch.setattr(get_settings(), "ADMIN_EMAILS", "boss@example.com")
    return "boss@example.com"


async def test_admin_only(client: AsyncClient, admin_email: str) -> None:
    user = await register_and_login(client)
    assert (await client.get(f"{API}/admin/overview", headers=user)).status_code == 403
    boss = await register_and_login(client, email=admin_email, full_name="Boss")
    assert (await client.get(f"{API}/users/me", headers=boss)).json()["is_admin"] is True

    o = (await client.get(f"{API}/admin/overview", headers=boss)).json()
    assert o["users"]["total"] == 2 and o["users"]["new_7d"] == 2 and "sources" in o
    rows = (await client.get(f"{API}/admin/users", headers=boss, params={"q": "asha"})).json()
    assert [r["email"] for r in rows] == ["asha@example.com"] and "hashed_password" not in rows[0]

    r = await client.patch(f"{API}/admin/users/{rows[0]['id']}", headers=boss, json={"is_active": False})
    assert r.status_code == 200 and r.json()["is_active"] is False
    assert (await client.get(f"{API}/users/me", headers=user)).status_code == 401   # deactivated
    me = (await client.get(f"{API}/users/me", headers=boss)).json()
    assert (await client.patch(f"{API}/admin/users/{me['id']}", headers=boss,
                               json={"is_active": False})).status_code == 400
    errors = (await client.get(f"{API}/admin/errors", headers=boss)).json()
    assert set(errors) == {"applications", "searches", "background_tasks"}
