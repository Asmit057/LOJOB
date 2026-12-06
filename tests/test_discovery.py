"""End-to-end discovery through the API, with every external call mocked (respx blocks real network)."""

import copy
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
import respx
from httpx import AsyncClient
from sqlalchemy import select, update

from app.database.models import DiscoveryRun, UserSourceConfig
from app.database.models.enums import RunStatus
from app.job_sources import email_alerts
from tests import job_fixtures as fx
from tests.conftest import API, register_and_login

GH = r"https://boards-api\.greenhouse\.io/v1/boards/(?P<token>[^/]+)/jobs"
LV = r"https://api\.lever\.co/v0/postings/(?P<token>[^/?]+)"


def mock_boards(gh: dict[str, Any] | None = None, lever: dict[str, Any] | None = None, gh_status: int = 200) -> None:
    """Greenhouse/Lever: given boards answer with data, every other board is 404 (like the real API)."""
    gh, lever = gh or {}, lever or {}

    def gh_handler(request: httpx.Request, token: str) -> httpx.Response:
        if gh_status != 200:
            return httpx.Response(gh_status)
        return httpx.Response(200, json=gh[token]) if token in gh else httpx.Response(404)

    def lv_handler(request: httpx.Request, token: str) -> httpx.Response:
        return httpx.Response(200, json=lever[token]) if token in lever else httpx.Response(404)

    respx.get(url__regex=GH).mock(side_effect=gh_handler)
    respx.get(url__regex=LV).mock(side_effect=lv_handler)


async def discover(client: AsyncClient, headers: dict[str, str], sources: str) -> dict[str, Any]:
    r = await client.post(f"{API}/jobs/discover", headers=headers, params={"wait": "true", "sources": sources})
    assert r.status_code == 202, r.text
    return r.json()


async def jobs(client: AsyncClient, headers: dict[str, str], **params: Any) -> dict[str, Any]:
    r = await client.get(f"{API}/jobs", headers=headers, params=params)
    assert r.status_code == 200, r.text
    return r.json()


async def test_new_user_gets_seeded_companies_and_source_list(client: AsyncClient, auth_headers: dict[str, str]) -> None:
    companies = (await client.get(f"{API}/companies", headers=auth_headers)).json()
    assert len(companies) >= 30 and all(c["is_seeded"] for c in companies)
    assert {c["ats_type"] for c in companies} >= {"greenhouse", "lever", "ashby", "smartrecruiters", "workable"}

    sources = {s["key"]: s for s in (await client.get(f"{API}/sources", headers=auth_headers)).json()}
    assert len(sources) == 15 and sources["workday"]["auto_apply_supported"] is False
    assert sources["greenhouse"]["configured"] and sources["greenhouse"]["auto_apply_supported"]
    assert sources["linkedin"]["auto_apply_supported"] is False
    assert "email" in sources["linkedin"]["configuration_hint"].lower()
    assert sources["adzuna"]["configured"] is False  # needs desired titles
    assert sources["jooble"]["configuration_hint"] == "Set JOOBLE_API_KEY"


@respx.mock
async def test_discovery_filters_market_dedups_and_prefers_ats(client: AsyncClient, auth_headers: dict[str, str]) -> None:
    await client.patch(f"{API}/preferences", headers=auth_headers,
                       json={"desired_titles": ["Backend Engineer"], "remote_countries": []})
    mock_boards(gh={"gitlab": fx.GREENHOUSE_GITLAB}, lever={"cred": fx.LEVER_CRED})
    respx.get("https://api.adzuna.com/v1/api/jobs/in/search/1").mock(
        return_value=httpx.Response(200, json=fx.ADZUNA_RESULTS))

    # Aggregator first: the GitLab role arrives via Adzuna (user-assisted)...
    run = await discover(client, auth_headers, "adzuna")
    assert run["status"] == "COMPLETED" and run["sources"]["adzuna"]["linked"] == 2
    page = await jobs(client, auth_headers, company="gitlab")
    assert page["items"][0]["source_key"] == "adzuna" and page["items"][0]["auto_apply_supported"] is False

    # ...then the same role arrives from GitLab's own Greenhouse board and becomes the canonical entry.
    run = await discover(client, auth_headers, "greenhouse,lever")
    assert run["status"] == "COMPLETED"
    gh = run["sources"]["greenhouse"]
    assert gh["fetched"] == 3 and gh["in_market"] == 2  # the Austin, US sales role is filtered out

    page = await jobs(client, auth_headers)
    titles = sorted(i["title"] for i in page["items"])
    assert titles == ["Backend Engineer", "Python Developer", "Senior Backend Engineer (Python)",
                      "Site Reliability Engineer"]
    gitlab = next(i for i in page["items"] if i["title"].startswith("Senior Backend"))
    assert gitlab["source_key"] == "greenhouse" and gitlab["auto_apply_supported"] is True
    assert gitlab["apply_channel"] == "ATS_FORM"
    assert [a["source_key"] for a in gitlab["also_on"]] == ["adzuna"]
    assert {"Python", "FastAPI", "PostgreSQL", "Docker"} <= set(gitlab["skills"])
    assert gitlab["experience_min"] == 3 and gitlab["experience_max"] == 5

    email_job = next(i for i in page["items"] if i["title"] == "Python Developer")
    assert email_job["apply_channel"] == "EMAIL" and email_job["auto_apply_supported"] is True

    detail = (await client.get(f"{API}/jobs/{gitlab['id']}", headers=auth_headers)).json()
    assert "alert(" not in detail["description"]
    assert detail["original_url"] == "https://job-boards.greenhouse.io/gitlab/jobs/111"

    # Filters
    assert {i["title"] for i in (await jobs(client, auth_headers, auto_apply="false"))["items"]} == set()
    assert len((await jobs(client, auth_headers, remote="true"))["items"]) == 1
    assert len((await jobs(client, auth_headers, q="reliability"))["items"]) == 1
    assert len((await jobs(client, auth_headers, source="lever"))["items"]) == 1

    # Companies record their board status.
    companies = {c["board_token"]: c for c in (await client.get(f"{API}/companies", headers=auth_headers)).json()}
    assert companies["gitlab"]["status"] == "OK" and companies["gitlab"]["last_job_count"] == 3
    assert companies["stripe"]["status"] == "NOT_FOUND"


@respx.mock
async def test_one_source_failing_does_not_stop_others(client: AsyncClient, auth_headers: dict[str, str]) -> None:
    mock_boards(lever={"cred": fx.LEVER_CRED}, gh_status=500)
    run = await discover(client, auth_headers, "greenhouse,lever")
    assert run["status"] == "PARTIAL"
    assert run["sources"]["greenhouse"]["status"] == "FAILED"
    assert run["sources"]["lever"]["status"] in ("OK", "PARTIAL") and run["sources"]["lever"]["linked"] == 1
    assert [i["title"] for i in (await jobs(client, auth_headers))["items"]] == ["Backend Engineer"]

    sources = {s["key"]: s for s in (await client.get(f"{API}/sources", headers=auth_headers)).json()}
    assert sources["greenhouse"]["health"] == "DEGRADED" and sources["lever"]["health"] in ("HEALTHY", "DEGRADED")


async def _allow_rerun(session_factory) -> None:  # noqa: ANN001
    """Pretend the last run was long ago (sources are paced to avoid hammering public APIs)."""
    async with session_factory() as s:
        await s.execute(update(UserSourceConfig).values(last_run_at=datetime.now(UTC) - timedelta(days=1)))
        await s.commit()


@respx.mock
async def test_jobs_removed_from_board_are_closed(client: AsyncClient, auth_headers: dict[str, str],
                                                  session_factory) -> None:  # noqa: ANN001
    mock_boards(gh={"gitlab": fx.GREENHOUSE_GITLAB})
    await discover(client, auth_headers, "greenhouse")
    assert (await jobs(client, auth_headers))["total"] == 2
    run = await discover(client, auth_headers, "greenhouse")
    assert run["sources"]["greenhouse"]["status"] == "SKIPPED_TOO_SOON"

    await _allow_rerun(session_factory)
    respx.reset()
    smaller = copy.deepcopy(fx.GREENHOUSE_GITLAB)
    smaller["jobs"] = [j for j in smaller["jobs"] if j["id"] != 113]
    mock_boards(gh={"gitlab": smaller})
    run = await discover(client, auth_headers, "greenhouse")
    assert run["sources"]["greenhouse"]["closed"] == 1
    assert [i["title"] for i in (await jobs(client, auth_headers))["items"]] == ["Senior Backend Engineer (Python)"]
    assert (await jobs(client, auth_headers, include_closed="true"))["total"] == 2


@respx.mock
async def test_exclusions_and_dismiss(client: AsyncClient, auth_headers: dict[str, str]) -> None:
    await client.patch(f"{API}/preferences", headers=auth_headers, json={"excluded_keywords": ["reliability"]})
    mock_boards(gh={"gitlab": fx.GREENHOUSE_GITLAB}, lever={"cred": fx.LEVER_CRED})
    await client.patch(f"{API}/preferences", headers=auth_headers, json={"excluded_companies": ["CRED"]})
    await discover(client, auth_headers, "greenhouse,lever")
    items = (await jobs(client, auth_headers))["items"]
    assert [i["title"] for i in items] == ["Senior Backend Engineer (Python)"]

    r = await client.patch(f"{API}/jobs/{items[0]['id']}/status", headers=auth_headers, json={"status": "DISMISSED"})
    assert r.status_code == 200 and r.json()["match_status"] == "DISMISSED"
    assert (await jobs(client, auth_headers))["total"] == 0
    assert (await client.patch(f"{API}/jobs/{items[0]['id']}/status", headers=auth_headers,
                               json={"status": "APPLIED"})).status_code == 422


@respx.mock
async def test_disabled_and_unconfigured_sources_are_skipped(client: AsyncClient, auth_headers: dict[str, str]) -> None:
    await client.patch(f"{API}/sources/greenhouse", headers=auth_headers, json={"enabled": False})
    run = await discover(client, auth_headers, "greenhouse,remotive,linkedin")
    assert run["sources"]["greenhouse"]["status"] == "DISABLED"
    assert run["sources"]["remotive"]["status"] == "NOT_CONFIGURED"   # no titles yet
    assert run["sources"]["linkedin"]["status"] == "NOT_CONFIGURED"   # no email connected
    assert respx.calls.call_count == 0


@respx.mock
async def test_remotive_is_paced_to_its_usage_guidance(client: AsyncClient, auth_headers: dict[str, str]) -> None:
    await client.patch(f"{API}/preferences", headers=auth_headers, json={"desired_titles": ["Python Engineer"]})
    route = respx.get("https://remotive.com/api/remote-jobs").mock(
        return_value=httpx.Response(200, json=fx.REMOTIVE_JOBS))
    run = await discover(client, auth_headers, "remotive")
    # Default remote_countries (US, GB, DE, FR) accepts the "USA Only" remote role as well.
    assert run["sources"]["remotive"]["linked"] == 2
    run = await discover(client, auth_headers, "remotive")
    assert run["sources"]["remotive"]["status"] == "SKIPPED_TOO_SOON"
    assert route.call_count == 1


@respx.mock
async def test_job_alert_emails(client: AsyncClient, auth_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    r = await client.put(f"{API}/integrations/email", headers=auth_headers, json={
        "imap_host": "imap.example.com", "username": "me@example.com", "password": "app-password-123"})
    assert r.status_code == 200 and "password" not in r.json() and r.json()["password_set"] is True

    async def fake_fetch(access, senders):  # noqa: ANN001
        assert access.password == "app-password-123"  # decrypted only in memory for the IMAP login
        return {"linkedin.com": [fx.LINKEDIN_ALERT], "naukri.com": [fx.NAUKRI_ALERT]}.get(senders[0], [])

    monkeypatch.setattr(email_alerts, "fetch_alert_emails", fake_fetch)
    run = await discover(client, auth_headers, "linkedin,naukri,indeed")
    assert run["sources"]["linkedin"]["fetched"] == 3 and run["sources"]["linkedin"]["linked"] == 2  # NY role out
    assert run["sources"]["naukri"]["linked"] == 1 and run["sources"]["indeed"]["fetched"] == 0

    items = (await jobs(client, auth_headers))["items"]
    assert {i["source_key"] for i in items} == {"linkedin", "naukri"}
    assert all(i["auto_apply_supported"] is False and i["apply_channel"] == "ASSIST" for i in items)
    assert all(i["original_url"].startswith(("https://www.linkedin.com/jobs/view/", "https://www.naukri.com/"))
               for i in items)


async def test_concurrent_runs_are_rejected(client: AsyncClient, auth_headers: dict[str, str], session_factory) -> None:  # noqa: ANN001
    me = (await client.get(f"{API}/users/me", headers=auth_headers)).json()
    async with session_factory() as s:
        import uuid

        s.add(DiscoveryRun(user_id=uuid.UUID(me["id"]), status=RunStatus.RUNNING))
        await s.commit()
    r = await client.post(f"{API}/jobs/discover", headers=auth_headers)
    assert r.status_code == 409
    assert (await client.post(f"{API}/jobs/discover", headers=auth_headers, params={"sources": "bogus"})).status_code == 422


@respx.mock
async def test_users_only_see_their_own_jobs_and_runs(client: AsyncClient, auth_headers: dict[str, str],
                                                      session_factory) -> None:  # noqa: ANN001
    mock_boards(gh={"gitlab": fx.GREENHOUSE_GITLAB})
    run = await discover(client, auth_headers, "greenhouse")
    job_id = (await jobs(client, auth_headers))["items"][0]["id"]

    bob = await register_and_login(client, email="bob@example.com", full_name="Bob")
    assert (await jobs(client, bob))["total"] == 0
    assert (await client.get(f"{API}/jobs/{job_id}", headers=bob)).status_code == 404
    assert (await client.get(f"{API}/jobs/runs/{run['id']}", headers=bob)).status_code == 404
    assert (await client.get(f"{API}/jobs/runs", headers=bob)).json() == []

    async with session_factory() as s:
        runs = (await s.scalars(select(DiscoveryRun))).all()
    assert len(runs) == 1


async def test_company_management(client: AsyncClient, auth_headers: dict[str, str]) -> None:
    r = await client.post(f"{API}/companies", headers=auth_headers,
                          json={"name": "Initrode", "ats_type": "lever", "board_token": "initrode"})
    assert r.status_code == 201
    dup = await client.post(f"{API}/companies", headers=auth_headers,
                            json={"name": "Initrode", "ats_type": "lever", "board_token": "initrode"})
    assert dup.status_code == 409
    assert (await client.post(f"{API}/companies", headers=auth_headers,
                              json={"name": "X", "ats_type": "careers_page"})).status_code == 422
    assert (await client.post(f"{API}/companies", headers=auth_headers,
                              json={"name": "X", "ats_type": "greenhouse"})).status_code == 422
    wrong = await client.post(f"{API}/companies", headers=auth_headers, json={
        "name": "X", "ats_type": "careers_page", "careers_url": "https://jobs.lever.co/initrode"})
    assert wrong.status_code == 422 and wrong.json()["detail"]["ats_type"] == "lever"

    r = await client.patch(f"{API}/companies/{r.json()['id']}", headers=auth_headers, json={"enabled": False})
    assert r.json()["enabled"] is False
    assert (await client.delete(f"{API}/companies/{r.json()['id']}", headers=auth_headers)).status_code == 204

    detected = (await client.post(f"{API}/companies/detect", headers=auth_headers,
                                  json={"careers_url": "https://job-boards.greenhouse.io/gitlab"})).json()
    assert detected["boards"] == [{"ats_type": "greenhouse", "board_token": "gitlab"}]

    seeded = (await client.post(f"{API}/companies/seed", headers=auth_headers)).json()
    assert len(seeded) == len((await client.get(f"{API}/companies", headers=auth_headers)).json())


async def test_email_integration_test_endpoint(client: AsyncClient, auth_headers: dict[str, str],
                                               monkeypatch: pytest.MonkeyPatch) -> None:
    from app.job_sources import router as sources_router
    from app.job_sources.base import ConnectorError

    assert (await client.post(f"{API}/integrations/email/test", headers=auth_headers)).status_code == 404
    await client.put(f"{API}/integrations/email", headers=auth_headers, json={
        "imap_host": "imap.example.com", "username": "me@example.com", "password": "wrong"})

    def fail(access):  # noqa: ANN001
        raise ConnectorError("Email login failed (for Gmail use an App Password)")

    monkeypatch.setattr(sources_router, "verify_imap_login", fail)
    r = (await client.post(f"{API}/integrations/email/test", headers=auth_headers)).json()
    assert r == {"ok": False, "error": "Email login failed (for Gmail use an App Password)"}
    assert (await client.delete(f"{API}/integrations/email", headers=auth_headers)).status_code == 204
    assert (await client.get(f"{API}/integrations/email", headers=auth_headers)).status_code == 404


@respx.mock
async def test_remote_countries_preference(client: AsyncClient, auth_headers: dict[str, str], session_factory) -> None:  # noqa: ANN001
    prefs = (await client.get(f"{API}/preferences", headers=auth_headers)).json()
    assert prefs["remote_countries"] == ["US", "GB", "DE", "FR"]
    assert (await client.patch(f"{API}/preferences", headers=auth_headers,
                               json={"remote_countries": ["USA"]})).status_code == 422

    board = {"jobs": [
        {"id": 1, "title": "Backend Engineer", "location": {"name": "Remote - US"}, "absolute_url": "https://x/1"},
        {"id": 2, "title": "Backend Engineer II", "location": {"name": "Remote, United Kingdom"}, "absolute_url": "https://x/2"},
        {"id": 3, "title": "Platform Engineer", "location": {"name": "Remote - EMEA"}, "absolute_url": "https://x/3"},
        {"id": 4, "title": "Support Engineer", "location": {"name": "Remote - Brazil"}, "absolute_url": "https://x/4"},
        {"id": 5, "title": "Office Engineer", "location": {"name": "New York, NY, United States"}, "absolute_url": "https://x/5"},
        {"id": 6, "title": "Berlin Engineer", "location": {"name": "Berlin, Germany"}, "absolute_url": "https://x/6"},
    ]}
    mock_boards(gh={"gitlab": board})
    run = await discover(client, auth_headers, "greenhouse")
    titles = {i["title"] for i in (await jobs(client, auth_headers))["items"]}
    # Remote roles in US/UK/Europe are in; Brazil-only remote and on-site roles abroad are out.
    assert titles == {"Backend Engineer", "Backend Engineer II", "Platform Engineer"}
    assert run["sources"]["greenhouse"]["in_market"] == 3

    # Switching the preference off excludes them on the next run.
    await client.patch(f"{API}/preferences", headers=auth_headers, json={"remote_countries": []})
    await _allow_rerun(session_factory)
    respx.reset()
    mock_boards(gh={"gitlab": board})
    run = await discover(client, auth_headers, "greenhouse")
    assert run["sources"]["greenhouse"]["in_market"] == 0
