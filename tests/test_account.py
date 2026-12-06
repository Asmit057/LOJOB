"""Account basics: terms consent, email verification, forgot/reset/change password, export and delete."""

import io
import json
import re
import zipfile

from httpx import AsyncClient

from app.auth.account_mail import set_account_mailer_override
from tests.conftest import API, register_and_login
from tests.test_resumes import PDF_BYTES


class Outbox(list):
    def __call__(self, to: str, subject: str, body: str) -> None:
        self.append((to, subject, body))

    def token(self, path: str) -> str:
        m = re.search(rf"/{path}\?token=([\w.-]+)", self[-1][2])
        assert m, self[-1][2]
        return m.group(1)


def outbox() -> Outbox:
    box = Outbox()
    set_account_mailer_override(box)
    return box


async def test_terms_must_be_accepted(client: AsyncClient) -> None:
    r = await client.post(f"{API}/auth/register", json={"email": "t@example.com", "password": "Secret123",
                                                         "full_name": "T"})
    assert r.status_code == 422 and "Terms" in r.text


async def test_email_verification(client: AsyncClient) -> None:
    box = outbox()
    try:
        headers = await register_and_login(client)
        me = (await client.get(f"{API}/users/me", headers=headers)).json()
        assert me["email_verified"] is False and me["terms_accepted_at"] and me["is_admin"] is False
        assert box[0][0] == "asha@example.com" and "Confirm your email" in box[0][1]
        token = box.token("verify-email")
        r = await client.post(f"{API}/auth/verify-email", json={"token": token})
        assert r.status_code == 200 and r.json()["email_verified"] is True
        assert (await client.post(f"{API}/auth/verify-email", json={"token": "x" * 40})).status_code == 400
        again = (await client.post(f"{API}/auth/resend-verification", headers=headers)).json()
        assert "already confirmed" in again["message"]
    finally:
        set_account_mailer_override(None)


async def test_forgot_and_reset_password_once(client: AsyncClient) -> None:
    box = outbox()
    try:
        old_headers = await register_and_login(client)
        box.clear()
        unknown = await client.post(f"{API}/auth/forgot-password", json={"email": "nobody@example.com"})
        known = await client.post(f"{API}/auth/forgot-password", json={"email": "Asha@Example.com"})
        assert unknown.status_code == known.status_code == 202 and unknown.json() == known.json()
        assert len(box) == 1   # only the real account got an email
        token = box.token("reset-password")
        assert (await client.post(f"{API}/auth/reset-password",
                                  json={"token": token, "new_password": "weak"})).status_code == 422
        r = await client.post(f"{API}/auth/reset-password", json={"token": token, "new_password": "NewSecret456"})
        assert r.status_code == 200
        # The link works once, the old session is signed out, and the new password works.
        assert (await client.post(f"{API}/auth/reset-password",
                                  json={"token": token, "new_password": "Other789xyz"})).status_code == 400
        assert (await client.get(f"{API}/users/me", headers=old_headers)).status_code == 401
        assert (await client.post(f"{API}/auth/login", json={"email": "asha@example.com",
                                                             "password": "Secret123"})).status_code == 401
        login = await client.post(f"{API}/auth/login", json={"email": "asha@example.com", "password": "NewSecret456"})
        assert login.status_code == 200
        me = (await client.get(f"{API}/users/me",
                               headers={"Authorization": f"Bearer {login.json()['access_token']}"})).json()
        assert me["email_verified"] is True   # the reset link proved the inbox is yours
    finally:
        set_account_mailer_override(None)


async def test_change_password_signs_out_other_sessions(client: AsyncClient) -> None:
    first = await register_and_login(client)
    other = await client.post(f"{API}/auth/login", json={"email": "asha@example.com", "password": "Secret123"})
    other_refresh = other.json()["refresh_token"]
    bad = await client.post(f"{API}/users/me/change-password", headers=first,
                            json={"current_password": "wrong", "new_password": "NewSecret456"})
    assert bad.status_code == 400
    r = await client.post(f"{API}/users/me/change-password", headers=first,
                          json={"current_password": "Secret123", "new_password": "NewSecret456"})
    assert r.status_code == 200
    fresh = {"Authorization": f"Bearer {r.json()['access_token']}"}
    assert (await client.get(f"{API}/users/me", headers=fresh)).status_code == 200
    assert (await client.get(f"{API}/users/me", headers=first)).status_code == 401
    assert (await client.post(f"{API}/auth/refresh", json={"refresh_token": other_refresh})).status_code == 401


async def test_export_and_delete_account(client: AsyncClient) -> None:
    headers = await register_and_login(client)
    await client.post(f"{API}/resumes", headers=headers, files={"file": ("cv.pdf", PDF_BYTES)})
    await client.put(f"{API}/integrations/whatsapp", headers=headers,
                     json={"phone": "+919876543210", "api_key": "secret-key-123"})
    r = await client.get(f"{API}/users/me/export", headers=headers)
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    z = zipfile.ZipFile(io.BytesIO(r.content))
    data = json.loads(z.read("lojob-data.json"))
    assert data["user"]["email"] == "asha@example.com" and "hashed_password" not in data["user"]
    assert data["candidate_profiles"][0]["full_name"] == "Asha Rao"
    assert data["whatsapp_integrations"][0]["phone"] == "+919876543210"
    assert "secret-key-123" not in r.content.decode("latin-1")   # keys are never exported
    assert any(n.startswith("files/resumes/") for n in z.namelist())

    bob = await register_and_login(client, email="bob@example.com", full_name="Bob")
    bad = await client.request("DELETE", f"{API}/users/me", headers=headers,
                               json={"password": "wrong", "confirm": "DELETE"})
    assert bad.status_code == 400
    assert (await client.request("DELETE", f"{API}/users/me", headers=headers,
                                 json={"password": "Secret123", "confirm": "yes"})).status_code == 422
    r = await client.request("DELETE", f"{API}/users/me", headers=headers,
                             json={"password": "Secret123", "confirm": "DELETE"})
    assert r.status_code == 204
    assert (await client.get(f"{API}/users/me", headers=headers)).status_code == 401
    assert (await client.post(f"{API}/auth/login", json={"email": "asha@example.com",
                                                         "password": "Secret123"})).status_code == 401
    assert (await client.get(f"{API}/users/me", headers=bob)).status_code == 200   # others are untouched
    # The email can be used again for a new account.
    assert (await client.post(f"{API}/auth/register", json={"email": "asha@example.com", "password": "Secret123",
                                                             "full_name": "Asha", "accept_terms": True})).status_code == 201
