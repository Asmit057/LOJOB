"""Free AI config, cover letters, smart screening answers, and job alerts by email / WhatsApp (all mocked)."""

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update

from app.ai_engine import cover_letter as cl
from app.ai_engine.openai_provider import parse_json_object
from app.ai_engine.provider import LLMError, RateLimiter
from app.apply_engine.answers import AnswerResolver, FormField
from app.core.config import Settings
from app.database.models import Job, JobMatch
from app.database.models.enums import ApplyChannel
from app.notifications import job_alerts
from app.notifications.whatsapp import set_whatsapp_override
from tests.conftest import API
from tests.test_automation import ready_user


class FakeLLM:
    name = "fake"

    def __init__(self, reply: dict[str, Any] | Exception) -> None:
        self.reply, self.calls = reply, []

    async def complete_json(self, *, system: str, user: str) -> dict[str, Any]:
        self.calls.append(user)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


MATERIAL = {"facts": {"full_name": "Asha Rao", "email": "asha@example.com", "current_title": "Backend Engineer",
                      "current_company": "Acme Corp", "years_experience": "4.5"},
            "summary": "Backend engineer building Python APIs.", "skills": ["Python", "FastAPI", "PostgreSQL"],
            "experience": [{"title": "Backend Engineer", "company": "Acme Corp", "current": True, "years": "2021-present",
                            "achievements": ["Built microservices with FastAPI"], "technologies": ["Kafka"]}],
            "projects": [], "education": []}


# ---------------------------------------------------------------- AI provider config (free plans)
def test_ai_presets_and_legacy_openai_key() -> None:
    gem = Settings(AI_PROVIDER="gemini", AI_API_KEY="g-key").ai()
    assert gem is not None and gem.base_url.startswith("https://generativelanguage.googleapis.com")
    assert gem.model == "gemini-flash-latest" and gem.embedding_model == "gemini-embedding-001"
    assert gem.requests_per_minute > 0   # free plan: requests are spaced out
    groq = Settings(AI_PROVIDER="groq", AI_API_KEY="k").ai()
    assert groq is not None and groq.embedding_model is None   # Groq has no embeddings: TF-IDF is used
    legacy = Settings(OPENAI_API_KEY="sk-x").ai()
    assert legacy is not None and legacy.provider == "openai" and legacy.base_url is None
    assert Settings().ai() is None or Settings().ai().provider   # nothing set in tests -> rules only
    assert Settings(AI_PROVIDER="gemini").ai() is None             # provider without a key does nothing
    assert Settings(AI_PROVIDER="custom", AI_API_KEY="k", AI_MODEL="m", AI_EMBEDDING_MODEL="none").ai().embedding_model is None


def test_json_parsing_tolerates_fences_and_rate_limiter_spaces_requests() -> None:
    assert parse_json_object('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json_object('Sure! {"a": 2} hope that helps') == {"a": 2}
    with pytest.raises(LLMError):
        parse_json_object("no json here")
    rl = RateLimiter()
    assert rl.reserve(0) == 0
    first, second = rl.reserve(60), rl.reserve(60)
    assert first == 0 and 0.9 < second <= 1.0


# ---------------------------------------------------------------- cover letters
def test_template_letter_uses_verified_facts_only() -> None:
    text = cl.template_letter(MATERIAL, job_title="Python Developer", company="Globex",
                              matched_skills=["Python", "FastAPI"], job_text="Python FastAPI Kubernetes")
    assert text.startswith("Dear Globex hiring team,") and "Python Developer" in text
    assert "Backend Engineer at Acme Corp" in text and "Python and FastAPI" in text
    assert "Kubernetes" not in text   # the job wants it, but it isn't in the profile
    assert text.rstrip().endswith("linkedin") is False and "Asha Rao" in text


def test_grounding_check_rejects_invented_skills_and_numbers() -> None:
    good = ("Dear Globex hiring team,\n\n" + "I build Python and FastAPI services at Acme Corp. " * 8
            + "\n\nBest regards,\nAsha Rao")
    assert cl.check_grounded(good, MATERIAL, "Python Developer at Globex") == []
    invented = good.replace("FastAPI services", "Kubernetes services that cut costs by 40%")
    problems = cl.check_grounded(invented, MATERIAL, "Python Developer")
    assert any("Kubernetes" in p for p in problems) and any("40" in p for p in problems)
    assert cl.check_grounded(good + " [Company]", MATERIAL, "x")[0] == "contains a placeholder"


async def test_ai_letter_used_only_when_grounded(session_factory) -> None:  # noqa: ANN001
    from app.database.models import CandidateProfile, CandidateSkill, User

    async with session_factory() as db:
        user = User(email="cl@example.com", hashed_password="x")
        db.add(user)
        await db.flush()
        profile = CandidateProfile(user_id=user.id, full_name="Asha Rao", contact_email="cl@example.com",
                                   current_designation="Backend Engineer")
        db.add(profile)
        await db.flush()
        db.add(CandidateSkill(profile_id=profile.id, name="Python", normalized_name="python", is_verified=True))
        await db.commit()
        profile = await db.scalar(select(CandidateProfile).where(CandidateProfile.user_id == user.id))

        grounded = "Dear Globex hiring team,\n\n" + "I enjoy building reliable Python services. " * 12 + \
                   "\n\nBest regards,\nAsha Rao"
        letter = await cl.write_cover_letter(profile, job_title="Python Developer", company="Globex",
                                             job_description="We use Python and Go.", matched_skills=["Python"],
                                             llm=FakeLLM({"cover_letter": grounded}))
        assert letter.method == "ai:fake" and letter.text == grounded

        lying = grounded.replace("Python services", "Kubernetes services")
        letter = await cl.write_cover_letter(profile, job_title="Python Developer", company="Globex",
                                             job_description="We use Python and Kubernetes.",
                                             matched_skills=["Python"], llm=FakeLLM({"cover_letter": lying}))
        assert letter.method == "template" and "Kubernetes" in letter.notes[0]

        letter = await cl.write_cover_letter(profile, job_title="Python Developer", company="Globex",
                                             job_description="", matched_skills=[], llm=FakeLLM(LLMError("quota")))
        assert letter.method == "template" and "quota" in letter.notes[0]


# ---------------------------------------------------------------- smart screening answers
def test_smart_answers_from_verified_skills_and_cover_letter_fields(tmp_path) -> None:  # noqa: ANN001
    r = AnswerResolver({"full_name": "Asha Rao"}, [], skills={"Python": 4.5, "Docker": None}, smart=True,
                       material=MATERIAL)
    r.cover_letter = "Dear team, ..."
    r.cover_letter_file = tmp_path / "Cover letter.pdf"
    res = r.resolve([
        FormField("a", "Do you have experience with Python?", "select", True, ["Yes", "No"]),
        FormField("b", "How many years of experience do you have with Python?", "select", True,
                  ["0-2 years", "3-5 years", "5+ years"]),
        FormField("c", "Have you worked with Docker?", "radio", True, ["Yes", "No"]),
        FormField("d", "How many years of Docker experience?", "text", True),       # years unknown -> ask you
        FormField("e", "Do you have experience with Rust?", "select", True, ["Yes", "No"]),   # not your skill
        FormField("f", "Expected salary (Python developer)", "text", True),          # never guessed
        FormField("g", "Cover letter", "textarea", False),
        FormField("h", "Upload your cover letter", "file", False),
        FormField("i", "Resume", "file", True),
    ])
    filled = {f.key: (f.value, f.source) for f in res.fills}
    assert filled["a"] == ("Yes", "skill:Python") and filled["b"] == ("3-5 years", "skill:Python")
    assert filled["c"] == ("Yes", "skill:Docker")
    assert filled["g"][1] == "cover_letter" and filled["h"] == ("<cover_letter>", "cover_letter")
    assert filled["i"] == ("<resume>", "resume") and res.cover_letter_file == r.cover_letter_file
    assert {q.key for q in res.pending} == {"d", "e", "f"}

    off = AnswerResolver({}, [], skills={"Python": 4.5}, smart=False)
    assert [q.key for q in off.resolve([FormField("a", "Do you have experience with Python?", "select", True,
                                                  ["Yes", "No"])]).pending] == ["a"]


async def test_open_questions_answered_with_ai_only_when_grounded(monkeypatch) -> None:  # noqa: ANN001
    r = AnswerResolver({}, [], skills={"Python": 3}, smart=True, material=MATERIAL)
    r.job = {"title": "Python Developer", "company": "Globex", "description": "Python APIs"}
    res = r.resolve([FormField("why", "Why do you want to join Globex?", "textarea", True),
                     FormField("visa", "Do you require visa sponsorship? Tell us more", "textarea", True)])
    assert len(res.pending) == 2
    answer = "I enjoy building Python APIs and I have done that at Acme Corp as a Backend Engineer for years. " * 2
    fake = FakeLLM({"answer": answer})
    monkeypatch.setattr("app.ai_engine.provider.get_llm_provider", lambda: fake)
    assert await r.answer_with_ai(res) == 1
    assert [q.key for q in res.pending] == ["visa"]   # sponsorship is never answered by AI
    assert next(f for f in res.fills if f.key == "why").source == "ai:fake"


# ---------------------------------------------------------------- API: cover letters, WhatsApp, job alerts
async def test_cover_letter_endpoint(client: AsyncClient, auth_headers: dict[str, str], session_factory) -> None:  # noqa: ANN001
    await ready_user(client, auth_headers)
    async with session_factory() as s:
        job = await s.scalar(select(Job).where(Job.title == "Senior Backend Engineer"))
    r = await client.get(f"{API}/jobs/{job.id}/cover-letter", headers=auth_headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["method"] == "template" and body["cover_letter"].startswith("Dear GitLab hiring team,")
    again = (await client.get(f"{API}/jobs/{job.id}/cover-letter", headers=auth_headers)).json()
    assert again["cover_letter"] == body["cover_letter"]      # stored and reused
    assert (await client.post(f"{API}/jobs/{job.id}/cover-letter", headers=auth_headers)).status_code == 200
    other = await client.post(f"{API}/auth/register", json={"email": "eve@example.com", "password": "Passw0rd!x",
                                                            "full_name": "Eve", "accept_terms": True})
    assert other.status_code == 201
    tok = (await client.post(f"{API}/auth/login", json={"email": "eve@example.com", "password": "Passw0rd!x"})).json()
    eve = {"Authorization": f"Bearer {tok['access_token']}"}
    assert (await client.get(f"{API}/jobs/{job.id}/cover-letter", headers=eve)).status_code == 404


async def test_whatsapp_connection(client: AsyncClient, auth_headers: dict[str, str]) -> None:
    sent: list[tuple[str, str, str]] = []

    async def fake(phone: str, key: str, text: str) -> None:
        sent.append((phone, key, text))

    set_whatsapp_override(fake)
    try:
        assert (await client.get(f"{API}/integrations/whatsapp", headers=auth_headers)).json()["connected"] is False
        bad = await client.put(f"{API}/integrations/whatsapp", headers=auth_headers, json={"phone": "98765", "api_key": "123"})
        assert bad.status_code == 422
        r = await client.put(f"{API}/integrations/whatsapp", headers=auth_headers,
                             json={"phone": "+91 98765 43210", "api_key": "123456"})
        assert r.status_code == 200 and r.json()["phone_masked"] == "+91*******210"
        assert "123456" not in r.text
        t = (await client.post(f"{API}/integrations/whatsapp/test", headers=auth_headers)).json()
        assert t["ok"] is True and sent[0][:2] == ("+919876543210", "123456")
        assert (await client.delete(f"{API}/integrations/whatsapp", headers=auth_headers)).status_code == 204
    finally:
        set_whatsapp_override(None)


async def test_job_alerts_for_jobs_you_apply_to_yourself(client: AsyncClient, auth_headers: dict[str, str],
                                                         session_factory) -> None:  # noqa: ANN001
    await ready_user(client, auth_headers)
    async with session_factory() as s:   # pretend this one came from a site without automated applications
        await s.execute(update(Job).where(Job.title == "Platform Engineer").values(
            apply_channel=ApplyChannel.ASSIST, apply_url="https://www.linkedin.com/jobs/view/123"))
        await s.commit()
    emails: list[tuple[str, str, str]] = []
    texts: list[str] = []

    async def fake_wa(phone: str, key: str, text: str) -> None:
        texts.append(text)

    job_alerts.set_alert_mailer_override(lambda to, subject, body: emails.append((to, subject, body)))
    set_whatsapp_override(fake_wa)
    try:
        settings = (await client.get(f"{API}/settings", headers=auth_headers)).json()
        prefs = {**settings["notification_settings"], "job_alert_channels": ["EMAIL", "WHATSAPP"],
                 "job_alert_min_score": 0}
        assert (await client.patch(f"{API}/settings", headers=auth_headers,
                                   json={"notification_settings": prefs})).status_code == 200
        await client.put(f"{API}/integrations/whatsapp", headers=auth_headers,
                         json={"phone": "+919876543210", "api_key": "123456"})

        r = (await client.post(f"{API}/notifications/job-alerts/send", headers=auth_headers)).json()
        assert r["status"] == "SENT" and r["jobs"] == 1, r
        assert r["email"] == "SENT" and r["whatsapp"] == "SENT"
        to, subject, body = emails[0]
        assert to == "asha@example.com" and "Platform Engineer" in subject
        assert "https://www.linkedin.com/jobs/view/123" in body and "Cover letter:" in body
        assert "Dear GitLab hiring team," in body and "doesn't allow automated applications" in body
        assert "Platform Engineer" in texts[0] and "linkedin.com/jobs/view/123" in texts[0] and len(texts[0]) < 1500
        # Jobs auto-apply can handle are not in the alert.
        assert "Senior Backend Engineer" not in body

        again = (await client.post(f"{API}/notifications/job-alerts/send", headers=auth_headers)).json()
        assert again["status"] == "NOTHING_NEW"
        notes = (await client.get(f"{API}/notifications", headers=auth_headers, params={"type": "JOB_ALERT"})).json()
        assert len(notes) == 1 and notes[0]["data"]["delivery"]["whatsapp"] == "SENT"
        async with session_factory() as s:
            match = await s.scalar(select(JobMatch).join(Job, Job.id == JobMatch.job_id)
                                   .where(Job.title == "Platform Engineer"))
            assert match.alerted_at is not None and match.cover_letter
    finally:
        job_alerts.set_alert_mailer_override(None)
        set_whatsapp_override(None)


async def test_you_applied_message_by_email_and_whatsapp(client: AsyncClient, auth_headers: dict[str, str],
                                                         session_factory) -> None:  # noqa: ANN001
    from app.applications.router import get_email_sender, get_form_executor
    from app.main import app
    from app.notifications.service import set_mailer_override
    from tests.test_applications import FakeEmail, FakeForm, go_live, run

    await ready_user(client, auth_headers)
    texts: list[str] = []
    emails: list[tuple[str, str, str]] = []

    async def fake_wa(phone: str, key: str, text: str) -> None:
        texts.append(text)

    set_whatsapp_override(fake_wa)
    set_mailer_override(lambda to, subject, body: emails.append((to, subject, body)))
    app.dependency_overrides[get_form_executor] = lambda: FakeForm()
    app.dependency_overrides[get_email_sender] = lambda: FakeEmail()
    try:
        await client.put(f"{API}/integrations/whatsapp", headers=auth_headers,
                         json={"phone": "+919876543210", "api_key": "123456"})
        await go_live(client, auth_headers, require_approval_low_confidence=False)
        result = await run(client, auth_headers)
        assert result["results"].get("applied"), result
        applied = [b for _, _, b in emails if "You applied on" in b]
        assert applied and "for the role Senior Backend Engineer at GitLab" in applied[0]
        assert texts and "You applied on" in texts[-1] and "Senior Backend Engineer at GitLab" in texts[-1]
        n_texts = len(texts)
        await run(client, auth_headers)          # nothing new: no repeat messages
        assert len(texts) == n_texts
    finally:
        set_whatsapp_override(None)
        set_mailer_override(None)
        app.dependency_overrides.pop(get_form_executor, None)
        app.dependency_overrides.pop(get_email_sender, None)
