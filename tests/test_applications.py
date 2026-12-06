"""Auto-apply runner + applications API, with fake browser/email executors (no real submissions)."""

import asyncio
import uuid
from email import message_from_bytes
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update

from app.applications.router import get_email_sender, get_form_executor
from app.apply_engine import runner
from app.apply_engine.answers import PendingQuestion, Resolution
from app.apply_engine.email_apply import build_message
from app.apply_engine.form_engine import FormRunResult
from app.database.models import Job, JobMatch
from app.database.models.enums import ApplyChannel, MatchStatus
from app.main import app
from tests.conftest import API, register_and_login
from tests.test_automation import ready_user
from tests.test_resumes import PDF_BYTES


class FakeForm:
    """Stands in for the browser. outcome_for(url) decides what 'happens' on each job's form."""

    def __init__(self, default: str = "SUBMITTED_CONFIRMED", per_title: dict[str, str] | None = None) -> None:
        self.default, self.per_title, self.calls = default, per_title or {}, []

    async def __call__(self, url: str, resolver, resume_path, dry_run: bool) -> FormRunResult:  # noqa: ANN001
        self.calls.append({"url": url, "dry_run": dry_run, "resume": resume_path.read_bytes() if resume_path else None})
        outcome = next((o for t, o in self.per_title.items() if t in url), self.default)
        if outcome == "RAISE":
            raise RuntimeError("browser crashed")
        if dry_run and outcome in ("SUBMITTED_CONFIRMED", "SUBMITTED_UNCONFIRMED"):
            outcome = "DRY_RUN_FILLED"
        res = Resolution()
        if outcome == "NEEDS_INPUT":
            res.pending = [PendingQuestion("why", "Why do you want to join us?", "textarea", [], "No verified answer")]
        return FormRunResult(outcome, f"fake {outcome}", resolution=res, screenshot=b"\x89PNGfake",
                             confirmation_text="Thank you for applying!" if outcome == "SUBMITTED_CONFIRMED" else None,
                             steps=["Opened form"])


class FakeEmail:
    def __init__(self, fail: bool = False) -> None:
        self.sent: list[Any] = []
        self.fail = fail

    def __call__(self, access, draft) -> str:  # noqa: ANN001
        if self.fail:
            raise OSError("smtp down")
        self.sent.append((access, draft))
        return "<msg-1@example>"


@pytest.fixture
def fakes():
    form, mail = FakeForm(), FakeEmail()
    app.dependency_overrides[get_form_executor] = lambda: form
    app.dependency_overrides[get_email_sender] = lambda: mail
    yield form, mail
    app.dependency_overrides.pop(get_form_executor, None)
    app.dependency_overrides.pop(get_email_sender, None)


async def run(client: AsyncClient, headers: dict[str, str], **params: Any) -> dict[str, Any]:
    r = await client.post(f"{API}/applications/run", headers=headers, params=params)
    assert r.status_code == 200, r.text
    return r.json()


async def apps(client: AsyncClient, headers: dict[str, str], **params: Any) -> dict[str, dict[str, Any]]:
    r = await client.get(f"{API}/applications", headers=headers, params=params)
    return {a["job_title"]: a for a in r.json()["items"]}


async def go_live(client: AsyncClient, headers: dict[str, str], **extra: Any) -> None:
    await client.patch(f"{API}/settings", headers=headers, json={"dry_run_mode": False, **extra})


async def test_dry_run_by_default_then_live(client: AsyncClient, auth_headers: dict[str, str], fakes) -> None:  # noqa: ANN001
    form, _ = fakes
    await ready_user(client, auth_headers)
    assert (await client.get(f"{API}/settings", headers=auth_headers)).json()["dry_run_mode"] is True

    r = await run(client, auth_headers)
    assert r["dry_run"] is True and r["queued"]["ready"] == 3 and r["results"] == {"dry_run": 3}
    assert all(c["dry_run"] for c in form.calls)
    a = await apps(client, auth_headers)
    assert {x["status"] for x in a.values()} == {"READY_TO_APPLY"} and all(x["dry_run_at"] for x in a.values())
    assert (await client.get(f"{API}/settings/usage", headers=auth_headers)).json()["submitted_today"] == 0

    # Going live requires switching the setting off deliberately.
    blocked = await client.post(f"{API}/applications/run", headers=auth_headers, params={"dry_run": "false"})
    assert blocked.status_code == 409
    await go_live(client, auth_headers, resume_mode="SAME_RESUME")
    r = await run(client, auth_headers)
    assert r["dry_run"] is False and r["results"] == {"applied": 3}
    a = await apps(client, auth_headers)
    backend = a["Senior Backend Engineer"]
    assert backend["status"] == "APPLIED" and backend["confirmation_type"] == "PAGE" and backend["mode"] == "AUTO"
    assert form.calls[-1]["resume"] == PDF_BYTES  # the original resume, byte-for-byte

    detail = (await client.get(f"{API}/applications/{backend['id']}", headers=auth_headers)).json()
    assert detail["confirmation_text"] == "Thank you for applying!" and detail["has_evidence"]
    assert detail["resume_note"] == "Original resume, sent exactly as uploaded"
    assert detail["generated_resume_id"] is None
    assert [log["event"] for log in detail["logs"]][:2] == ["status.ready_to_apply", "resume.selected"]
    ev = await client.get(f"{API}/applications/{backend['id']}/evidence", headers=auth_headers)
    assert ev.status_code == 200 and ev.content == b"\x89PNGfake"

    usage = (await client.get(f"{API}/settings/usage", headers=auth_headers)).json()
    assert usage["submitted_today"] == 3 and usage["automatic_today"] == 3
    # Nothing is applied twice: the next run finds nothing new.
    r = await run(client, auth_headers)
    assert r["queued"] == {"ready": 0, "pending_approval": 0} and r["results"] == {}
    stats = (await client.get(f"{API}/automation/preview", headers=auth_headers)).json()
    assert stats["summary"]["auto_apply_today"] == 0


async def test_outcomes_needs_input_review_captcha_and_failure(client: AsyncClient, auth_headers: dict[str, str],
                                                               fakes) -> None:  # noqa: ANN001
    form, _ = fakes
    form.per_title = {"token=1": "NEEDS_INPUT", "token=3": "BLOCKED_CAPTCHA", "token=4": "SUBMITTED_UNCONFIRMED"}
    await ready_user(client, auth_headers)
    await go_live(client, auth_headers)
    r = await run(client, auth_headers)
    assert r["results"] == {"needs_input": 1, "assisted": 1, "needs_review": 1}
    a = await apps(client, auth_headers)
    needs = a["Senior Backend Engineer"]
    assert needs["status"] == "NEEDS_INPUT"
    assert a["Platform Engineer"]["status"] == "ASSISTED"          # CAPTCHA -> you finish it
    assert a["Regional Sales Director"]["status"] == "NEEDS_REVIEW"  # no confirmation -> not called "applied"
    assert (await client.get(f"{API}/settings/usage", headers=auth_headers)).json()["submitted_today"] == 1

    # Answer the pending question: saved to the Answer Bank, application re-queued.
    bad = await client.post(f"{API}/applications/{needs['id']}/answers", headers=auth_headers,
                            json={"answers": {"nope": "x"}})
    assert bad.status_code == 422
    ok = await client.post(f"{API}/applications/{needs['id']}/answers", headers=auth_headers,
                           json={"answers": {"why": "I like building payment APIs."}})
    assert ok.status_code == 200 and ok.json()["status"] == "READY_TO_APPLY"
    bank = (await client.get(f"{API}/answers", headers=auth_headers)).json()
    entry = next(b for b in bank if b["question"] == "Why do you want to join us?")
    assert entry["is_verified"] and entry["source"] == "APPLICATION_PROMPT"

    form.per_title = {}
    r = await run(client, auth_headers)
    assert r["results"] == {"applied": 1}

    # User-assisted: kit + manual confirmation (distinguished from confirmed submissions).
    platform = a["Platform Engineer"]
    kit = (await client.get(f"{API}/applications/{platform['id']}/kit", headers=auth_headers)).json()
    assert kit["profile"]["first_name"] and kit["resume_download"].endswith("/download")
    assert any(x["question"] == "Why do you want to join us?" for x in kit["answers"])
    done = (await client.post(f"{API}/applications/{platform['id']}/mark-submitted", headers=auth_headers)).json()
    assert done["status"] == "APPLIED" and done["confirmation_type"] == "MANUAL"
    assert set(await apps(client, auth_headers, confirmed="false")) == {"Platform Engineer"}
    assert set(await apps(client, auth_headers, confirmed="true")) == {"Senior Backend Engineer"}


async def test_failures_are_isolated(client: AsyncClient, auth_headers: dict[str, str], fakes) -> None:  # noqa: ANN001
    form, _ = fakes
    form.per_title = {"token=1": "RAISE", "token=3": "VALIDATION_ERROR"}
    await ready_user(client, auth_headers)
    await go_live(client, auth_headers)
    r = await run(client, auth_headers)
    assert r["results"] == {"failed": 2, "applied": 1}
    a = await apps(client, auth_headers)
    assert a["Senior Backend Engineer"]["status"] == "APPLICATION_FAILED"
    assert "browser crashed" in a["Senior Backend Engineer"]["error"]
    # A failed application needs your approval to retry; approving with run_now retries it.
    form.per_title = {}
    retry = (await client.post(f"{API}/applications/{a['Senior Backend Engineer']['id']}/approve", headers=auth_headers,
                               params={"run_now": "true"})).json()
    assert retry["status"] == "APPLIED" and retry["mode"] == "APPROVED"


async def test_hybrid_approval_and_reject(client: AsyncClient, auth_headers: dict[str, str], fakes) -> None:  # noqa: ANN001
    await ready_user(client, auth_headers)
    await go_live(client, auth_headers, approval_mode="HYBRID", hybrid_auto_apply_min_score=101 - 1)
    r = await run(client, auth_headers)
    assert r["queued"]["pending_approval"] >= 2
    a = await apps(client, auth_headers, status="PENDING_APPROVAL")
    platform, sales = a["Platform Engineer"], a["Regional Sales Director"]
    approved = (await client.post(f"{API}/applications/{platform['id']}/approve", headers=auth_headers)).json()
    assert approved["status"] == "READY_TO_APPLY"
    rejected = (await client.post(f"{API}/applications/{sales['id']}/reject", headers=auth_headers)).json()
    assert rejected["status"] == "CANCELLED"
    r = await run(client, auth_headers)
    assert (await apps(client, auth_headers))["Platform Engineer"]["status"] == "APPLIED"
    assert (await apps(client, auth_headers))["Platform Engineer"]["mode"] == "APPROVED"
    # A rejected job is dismissed and never queued again.
    preview = (await client.get(f"{API}/automation/preview", headers=auth_headers)).json()
    assert "Regional Sales Director" not in {i["title"] for i in preview["items"]}
    assert (await client.post(f"{API}/applications/{sales['id']}/approve", headers=auth_headers)).status_code == 409


async def test_limits_pause_and_lock(client: AsyncClient, auth_headers: dict[str, str], fakes) -> None:  # noqa: ANN001
    await ready_user(client, auth_headers)
    await go_live(client, auth_headers, daily_application_limit=1)
    r = await run(client, auth_headers)
    assert r["queued"]["ready"] == 1 and r["results"] == {"applied": 1}
    assert (await run(client, auth_headers))["results"] == {}  # daily limit used up

    await client.patch(f"{API}/settings", headers=auth_headers, json={"daily_application_limit": 15})
    await client.post(f"{API}/settings/automation/pause", headers=auth_headers)
    assert (await run(client, auth_headers))["results"] == {}

    me = uuid.UUID((await client.get(f"{API}/users/me", headers=auth_headers)).json()["id"])
    lock = runner._locks.setdefault(me, asyncio.Lock())
    async with lock:
        assert (await client.post(f"{API}/applications/run", headers=auth_headers)).status_code == 409


async def test_email_apply(client: AsyncClient, auth_headers: dict[str, str], fakes, session_factory) -> None:  # noqa: ANN001
    _, mail = fakes
    await ready_user(client, auth_headers)
    async with session_factory() as s:
        await s.execute(update(Job).where(Job.title == "Senior Backend Engineer").values(
            apply_channel=ApplyChannel.EMAIL, apply_email="careers@gitlab.example"))
        await s.commit()
    await go_live(client, auth_headers)

    # Sending isn't enabled: the email is prepared and handed to you, nothing is sent.
    await run(client, auth_headers)
    email_app = (await apps(client, auth_headers))["Senior Backend Engineer"]
    assert email_app["channel"] == "EMAIL" and email_app["status"] == "ASSISTED"
    kit = (await client.get(f"{API}/applications/{email_app['id']}/kit", headers=auth_headers)).json()
    assert any(p["label"] == "Body" for p in kit["prepared"])
    assert not mail.sent

    # Enable sending; applying to another email job sends it with the original resume attached.
    # (Reject the first one, otherwise the near-identical second job is refused as a duplicate.)
    await client.post(f"{API}/applications/{email_app['id']}/reject", headers=auth_headers)
    await client.put(f"{API}/integrations/email", headers=auth_headers, json={
        "imap_host": "imap.example.com", "username": "asha@example.com", "password": "app-pass",
        "smtp_host": "smtp.example.com", "send_enabled": True})
    async with session_factory() as s:
        job = await s.scalar(select(Job).where(Job.title == "Senior Backend Engineer II"))
        await s.execute(update(Job).where(Job.id == job.id).values(apply_channel=ApplyChannel.EMAIL,
                                                                   apply_email="hiring@gitlab.example"))
        await s.commit()
    created = await client.post(f"{API}/jobs/{job.id}/apply", headers=auth_headers, json={"run_now": True})
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["status"] == "APPLIED" and body["confirmation_type"] == "EMAIL_SENT"
    assert "no employer reply yet" in body["confirmation_text"]  # honest: sent, not "confirmed by employer"
    access, draft = mail.sent[0]
    assert access.host == "smtp.example.com" and draft.to == "hiring@gitlab.example"
    msg = message_from_bytes(build_message(draft).as_bytes())
    attachment = next(p for p in msg.walk() if p.get_filename())
    # Default JOB_SPECIFIC mode: the tailored PDF (built from verified facts) is attached.
    assert attachment.get_filename() == "Asha Rao - GitLab.pdf"
    assert attachment.get_payload(decode=True).startswith(b"%PDF-1.4\n%tailored")
    assert "Asha Rao" in draft.body and "Python" in draft.body


async def test_apply_endpoint_assisted_duplicates_and_isolation(client: AsyncClient, auth_headers: dict[str, str],
                                                                fakes, session_factory) -> None:  # noqa: ANN001
    await ready_user(client, auth_headers)
    async with session_factory() as s:
        await s.execute(update(Job).where(Job.title == "Platform Engineer").values(apply_channel=ApplyChannel.ASSIST))
        await s.commit()
        platform = await s.scalar(select(Job).where(Job.title == "Platform Engineer"))
        backend = await s.scalar(select(Job).where(Job.title == "Senior Backend Engineer"))
    r = await client.post(f"{API}/jobs/{platform.id}/apply", headers=auth_headers, json={})
    assert r.status_code == 201 and r.json()["status"] == "ASSISTED" and r.json()["mode"] == "ASSISTED"
    assert (await client.post(f"{API}/jobs/{platform.id}/apply", headers=auth_headers, json={})).status_code == 409

    r = await client.post(f"{API}/jobs/{backend.id}/apply", headers=auth_headers, json={})
    assert r.status_code == 201 and r.json()["status"] == "READY_TO_APPLY" and r.json()["mode"] == "APPROVED"

    bob = await register_and_login(client, email="bob@example.com", full_name="Bob")
    assert (await client.get(f"{API}/applications/{r.json()['id']}", headers=bob)).status_code == 404
    assert (await client.post(f"{API}/applications/{r.json()['id']}/approve", headers=bob)).status_code == 404
    assert (await client.get(f"{API}/applications", headers=bob)).json()["total"] == 0
    assert (await client.post(f"{API}/jobs/{backend.id}/apply", headers=bob, json={})).status_code == 404


async def test_you_can_apply_below_your_minimum_score(client: AsyncClient, auth_headers: dict[str, str],
                                                     fakes, session_factory) -> None:  # noqa: ANN001
    """The minimum score only limits automatic applying; a job you pick yourself can still be applied to."""
    await ready_user(client, auth_headers)
    await client.patch(f"{API}/settings", headers=auth_headers,
                       json={"job_filtering_enabled": True, "minimum_match_score": 90})
    async with session_factory() as s:
        backend = await s.scalar(select(Job).where(Job.title == "Senior Backend Engineer"))
        await s.execute(update(JobMatch).where(JobMatch.job_id == backend.id).values(
            match_score=40, status=MatchStatus.DISCOVERED))   # what a below-minimum job looks like
        await s.commit()
    preview = (await client.get(f"{API}/automation/preview", headers=auth_headers)).json()
    item = next(i for i in preview["items"] if i["job_id"] == str(backend.id))
    assert item["outcome"] == "BLOCKED"                                   # never applied automatically
    r = await client.post(f"{API}/jobs/{backend.id}/apply", headers=auth_headers, json={})
    assert r.status_code == 201 and r.json()["status"] == "READY_TO_APPLY", r.text


async def test_assisted_browser_flow(client: AsyncClient, auth_headers: dict[str, str], fakes) -> None:  # noqa: ANN001
    from app.applications.router import get_assist_executor

    form, _ = fakes
    form.default = "BLOCKED_CAPTCHA"
    calls: list[float] = []

    async def fake_assist(url, resolver, resume, wait_seconds):  # noqa: ANN001
        calls.append(wait_seconds)
        outcome = "SUBMITTED_CONFIRMED" if len(calls) == 1 else "ASSIST_CLOSED"
        return FormRunResult(outcome, "fake", confirmation_text="Thank you for applying!", steps=["Pre-filled 9"])

    app.dependency_overrides[get_assist_executor] = lambda: fake_assist
    try:
        await ready_user(client, auth_headers)
        await go_live(client, auth_headers)
        await run(client, auth_headers)
        a = await apps(client, auth_headers, status="ASSISTED")
        first, second = list(a.values())[:2]
        done = (await client.post(f"{API}/applications/{first['id']}/assist-browser", headers=auth_headers,
                                  params={"wait": "true", "minutes": 1})).json()
        assert done["status"] == "APPLIED" and done["mode"] == "ASSISTED" and done["confirmation_type"] == "PAGE"
        assert calls == [60]
        closed = (await client.post(f"{API}/applications/{second['id']}/assist-browser", headers=auth_headers,
                                    params={"wait": "true"})).json()
        assert closed["status"] == "ASSISTED"  # window closed without confirmation: nothing claimed
        assert (await client.post(f"{API}/applications/{first['id']}/assist-browser",
                                  headers=auth_headers)).status_code == 409
    finally:
        app.dependency_overrides.pop(get_assist_executor, None)


async def test_job_specific_mode_uses_tailored_resume(client: AsyncClient, auth_headers: dict[str, str], fakes) -> None:  # noqa: ANN001
    form, _ = fakes
    await ready_user(client, auth_headers)
    await go_live(client, auth_headers)  # resume_mode defaults to JOB_SPECIFIC_RESUME
    await run(client, auth_headers)
    backend = (await apps(client, auth_headers))["Senior Backend Engineer"]
    detail = (await client.get(f"{API}/applications/{backend['id']}", headers=auth_headers)).json()
    assert detail["generated_resume_id"] and detail["resume_note"].startswith("Tailored resume")
    uploaded = next(c["resume"] for c in form.calls if "token=1" in c["url"])
    assert uploaded.startswith(b"%PDF-1.4\n%tailored")
    gen = (await client.get(f"{API}/resumes/generated", headers=auth_headers, params={"job_id": backend["job_id"]})).json()
    assert len(gen) == 1 and gen[0]["application_id"] == backend["id"]
