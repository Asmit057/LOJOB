from httpx import AsyncClient

from app.core.rate_limit import limiter
from tests.conftest import API, register_and_login


async def test_register_returns_user_without_password(client: AsyncClient) -> None:
    r = await client.post(f"{API}/auth/register",
                          json={"email": "New@Example.com", "password": "Secret123", "full_name": "New User", "accept_terms": True})
    assert r.status_code == 201
    body = r.json()
    assert body["email"] == "new@example.com"
    assert "password" not in str(body).lower()


async def test_duplicate_email_is_rejected_case_insensitively(client: AsyncClient) -> None:
    await register_and_login(client, email="dup@example.com")
    r = await client.post(f"{API}/auth/register",
                          json={"email": "DUP@example.com", "password": "Secret123", "full_name": "X", "accept_terms": True})
    assert r.status_code == 409


async def test_weak_password_is_rejected(client: AsyncClient) -> None:
    r = await client.post(f"{API}/auth/register",
                          json={"email": "a@example.com", "password": "onlyletters", "full_name": "A", "accept_terms": True})
    assert r.status_code == 422


async def test_login_and_me(client: AsyncClient, auth_headers: dict[str, str]) -> None:
    r = await client.get(f"{API}/users/me", headers=auth_headers)
    assert r.status_code == 200
    assert r.json()["email"] == "asha@example.com"
    assert r.json()["last_login_at"] is not None


async def test_wrong_password_and_unknown_email_get_same_error(client: AsyncClient) -> None:
    await register_and_login(client)
    bad_pw = await client.post(f"{API}/auth/login", json={"email": "asha@example.com", "password": "Wrong123"})
    unknown = await client.post(f"{API}/auth/login", json={"email": "nobody@example.com", "password": "Wrong123"})
    assert bad_pw.status_code == unknown.status_code == 401
    assert bad_pw.json() == unknown.json()


async def test_protected_route_requires_token(client: AsyncClient) -> None:
    assert (await client.get(f"{API}/users/me")).status_code == 401
    r = await client.get(f"{API}/users/me", headers={"Authorization": "Bearer not-a-token"})
    assert r.status_code == 401


async def test_refresh_flow_and_token_types_are_not_interchangeable(client: AsyncClient) -> None:
    await register_and_login(client)
    tokens = (await client.post(f"{API}/auth/login",
                                json={"email": "asha@example.com", "password": "Secret123"})).json()

    r = await client.post(f"{API}/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert r.status_code == 200
    assert r.json()["access_token"]

    # An access token cannot be used to refresh ...
    r = await client.post(f"{API}/auth/refresh", json={"refresh_token": tokens["access_token"]})
    assert r.status_code == 401
    # ... and a refresh token cannot be used as an access token.
    r = await client.get(f"{API}/users/me", headers={"Authorization": f"Bearer {tokens['refresh_token']}"})
    assert r.status_code == 401


async def test_oauth2_token_endpoint_for_swagger(client: AsyncClient) -> None:
    await register_and_login(client)
    r = await client.post(f"{API}/auth/token", data={"username": "ASHA@example.com", "password": "Secret123"})
    assert r.status_code == 200
    assert r.json()["token_type"] == "bearer"


async def test_login_is_rate_limited(client: AsyncClient) -> None:
    limiter.reset()
    limiter.enabled = True
    try:
        statuses = [
            (await client.post(f"{API}/auth/login", json={"email": "x@example.com", "password": "Wrong123"}))
            .status_code
            for _ in range(12)
        ]
    finally:
        limiter.enabled = False
        limiter.reset()
    assert statuses[:10] == [401] * 10
    assert 429 in statuses[10:]
