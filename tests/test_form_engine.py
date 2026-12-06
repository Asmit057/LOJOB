"""Real headless-Chromium tests of the form engine against local fixture forms (never a real job site)."""

import asyncio
import uuid
from pathlib import Path

import pytest

from app.answers.service import normalize_question
from app.apply_engine.answers import AnswerResolver, FormField
from app.apply_engine.form_engine import apply_via_form, run_in_own_loop
from app.database.models import AnswerBankEntry
from tests.form_server import FormServer

FACTS = {"full_name": "Asha Rao", "first_name": "Asha", "last_name": "Rao", "email": "asha@example.com",
         "phone": "+91 98765 43210", "linkedin": "https://linkedin.com/in/asha", "location": "Bengaluru",
         "years_experience": "4.5", "notice_period": "30 days"}


def bank(*pairs: tuple[str, str], verified: bool = True) -> list[AnswerBankEntry]:
    return [AnswerBankEntry(id=uuid.uuid4(), user_id=uuid.uuid4(), question=q, normalized_question=normalize_question(q),
                            answer=a, is_verified=verified) for q, a in pairs]


BANK = bank(("Are you legally authorized to work in India?", "Yes"), ("Willing to relocate?", "No"))


def _browser_available() -> bool:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            pw.chromium.launch().close()
        return True
    except Exception:  # noqa: BLE001
        return False


browser = pytest.mark.skipif(not _browser_available(), reason="Playwright Chromium not installed")


async def run(url: str, resolver: AnswerResolver, resume: Path, dry_run: bool):  # noqa: ANN201
    return await asyncio.to_thread(run_in_own_loop, lambda: apply_via_form(
        url, resolver, resume, dry_run=dry_run, page_timeout=15, confirm_timeout=5))


@pytest.fixture
def resume(tmp_path: Path) -> Path:
    p = tmp_path / "Asha Rao CV.pdf"
    p.write_bytes(b"%PDF-1.4\nresume\n%%EOF\n")
    return p


# ---------------------------------------------------------------- resolver (no browser)
def test_resolver_uses_only_verified_sources() -> None:
    fields = [FormField("a", "First Name", "text", True), FormField("b", "Email", "email", True),
              FormField("c", "Resume/CV", "file", True), FormField("d", "Gender", "select", False,
                                                                   ["Male", "Female", "Decline to self-identify"]),
              FormField("e", "Race", "select", True, ["A", "B", "I don't wish to answer"]),
              FormField("f", "Veteran status", "select", True, ["Yes", "No"]),
              FormField("g", "Are you legally authorized to work in India?", "select", True, ["Yes", "No"]),
              FormField("h", "I agree to the privacy policy", "checkbox", True),
              FormField("i", "Why do you want to join us?", "textarea", True),
              FormField("j", "Twitter handle", "text", False),
              FormField("k", "Expected salary", "text", True),
              FormField("l", "Cover letter", "file", False)]
    unverified = bank(("Why do you want to join us?", "Because"), verified=False)
    res = AnswerResolver(FACTS, BANK + unverified).resolve(fields)
    filled = {f.key: (f.value, f.source) for f in res.fills}
    assert filled["a"] == ("Asha", "profile:first_name") and filled["b"][0] == "asha@example.com"
    assert filled["c"] == ("<resume>", "resume") and res.resume_field == "c"
    assert filled["e"] == ("I don't wish to answer", "decline_option")  # required + has a decline option
    assert filled["g"] == ("Yes", "answer_bank")
    pending = {q.key: q.reason for q in res.pending}
    assert "demographic" in pending["f"]          # required, no decline option -> only you can answer
    assert "Consent required" in pending["h"]     # never ticks consent on its own
    assert "i" in pending                          # unverified bank answers are ignored
    assert "k" in pending                          # no expected salary in the verified facts
    assert {"Gender", "Twitter handle", "Cover letter"} <= set(res.skipped_optional)

    consent = AnswerResolver(FACTS, bank(("I agree to the privacy policy", "yes"))).resolve([fields[7]])
    assert consent.fills[0].source == "consent:answer_bank"  # you approved this exact wording before


# ---------------------------------------------------------------- browser
@browser
async def test_dry_run_fills_but_never_submits(resume: Path) -> None:
    with FormServer() as srv:
        result = await run(f"{srv.base}/form", AnswerResolver(FACTS, BANK), resume, dry_run=True)
        assert result.outcome == "DRY_RUN_FILLED" and result.screenshot and result.screenshot[:4] == b"\x89PNG"
        assert srv.submissions == []
        assert {f.label for f in result.fields} >= {"First Name", "Email", "Resume/CV", "Willing to relocate?"}


@browser
async def test_submit_with_confirmation_and_apply_link(resume: Path) -> None:
    with FormServer() as srv:
        result = await run(f"{srv.base}/job", AnswerResolver(FACTS, BANK), resume, dry_run=False)
        assert result.outcome == "SUBMITTED_CONFIRMED", result.message
        assert "Thank you for applying" in (result.confirmation_text or "")
        assert any("Apply" in s for s in result.steps)
        sent = srv.submissions[0]["fields"]
        assert sent["first_name"] == "Asha" and sent["last_name"] == "Rao" and sent["email"] == "asha@example.com"
        assert sent["auth"] == "Yes" and sent["relocate"] == "no"
        assert sent["gender"] == ""                                     # optional demographic left blank
        assert sent["resume"]["filename"] == "Asha Rao CV.pdf"
        assert sent["resume"]["bytes"] == resume.read_bytes()           # the original file, unchanged


@browser
async def test_a_search_box_is_never_mistaken_for_the_application(resume: Path) -> None:
    with FormServer() as srv:
        result = await run(f"{srv.base}/careers-search", AnswerResolver(FACTS, BANK), resume, dry_run=False)
        assert result.outcome == "NO_FORM", result.message
        assert srv.submissions == []
        result = await run(f"{srv.base}/careers-search-apply", AnswerResolver(FACTS, BANK), resume, dry_run=False)
        assert result.outcome == "SUBMITTED_CONFIRMED", result.message          # followed "Apply" to the real form
        assert srv.submissions[0]["fields"]["email"] == "asha@example.com"


@browser
@pytest.mark.parametrize("path,outcome", [("/captcha", "BLOCKED_CAPTCHA"), ("/login", "BLOCKED_LOGIN"),
                                          ("/question", "NEEDS_INPUT")])
async def test_stops_before_submitting(resume: Path, path: str, outcome: str) -> None:
    with FormServer() as srv:
        result = await run(f"{srv.base}{path}", AnswerResolver(FACTS, BANK), resume, dry_run=False)
        assert result.outcome == outcome, result.message
        assert srv.submissions == []  # nothing was sent
        if outcome == "NEEDS_INPUT":
            assert [q.label for q in result.resolution.pending] == ["Why do you want to join us?"]


@browser
async def test_no_confirmation_and_validation_errors_are_not_success(resume: Path) -> None:
    with FormServer() as srv:
        silent = await run(f"{srv.base}/silent-form", AnswerResolver(FACTS, BANK), resume, dry_run=False)
        assert silent.outcome == "SUBMITTED_UNCONFIRMED"
        invalid = await run(f"{srv.base}/validation", AnswerResolver(FACTS, BANK), resume, dry_run=False)
        assert invalid.outcome == "VALIDATION_ERROR"


async def assist(url: str, resolver: AnswerResolver, resume: Path, wait: float):  # noqa: ANN201
    from app.apply_engine.form_engine import assist_via_form

    return await asyncio.to_thread(run_in_own_loop, lambda: assist_via_form(
        url, resolver, resume, headless=True, wait_seconds=wait, page_timeout=15))


@browser
async def test_assisted_mode_prefills_and_waits_for_the_person(resume: Path) -> None:
    with FormServer() as srv:
        # The person submits (timer) after solving the CAPTCHA: recorded as confirmed.
        done = await assist(f"{srv.base}/assist-user", AnswerResolver(FACTS, BANK), resume, wait=20)
        assert done.outcome == "SUBMITTED_CONFIRMED" and "Thank you" in (done.confirmation_text or "")
        sent = srv.submissions[0]["fields"]
        assert sent["first_name"] == "Asha" and sent["resume"]["bytes"] == resume.read_bytes()  # pre-filled by us

        # Nobody submits: we never click submit ourselves, so nothing is sent.
        srv.submissions.clear()
        idle = await assist(f"{srv.base}/captcha", AnswerResolver(FACTS, BANK), resume, wait=3)
        assert idle.outcome == "ASSIST_TIMEOUT" and srv.submissions == []
        assert any("CAPTCHA" in s for s in idle.steps)


@browser
async def test_finds_forms_without_form_element(resume: Path) -> None:
    with FormServer() as srv:
        result = await run(f"{srv.base}/spa", AnswerResolver(FACTS, BANK), resume, dry_run=True)
        assert result.outcome == "DRY_RUN_FILLED", result.message
        assert {f.label for f in result.fields} >= {"Full name", "Email", "Resume"}


# ---------------------------------------------------------------- Greenhouse-style forms
GH_FACTS = {**FACTS, "phone_country": "India", "school": "Indian Institute of Technology Delhi",
            "degree": "Bachelor's Degree", "graduation_year": "2019", "current_company": "Acme Corp"}


@browser
async def test_greenhouse_style_form_is_read_correctly_and_agreements_wait_for_you(resume: Path) -> None:
    with FormServer() as srv:
        result = await run(f"{srv.base}/greenhouse", AnswerResolver(GH_FACTS, BANK), resume, dry_run=False)
        assert result.outcome == "NEEDS_INPUT", result.message
        assert srv.submissions == []
        by_label = {f.label: f for f in result.fields}
        assert not [f for f in result.fields if f.label.startswith("f") and f.label[1:].isdigit()]  # no helper inputs
        assert "Search" not in by_label                                     # the phone code search box is skipped
        assert by_label["Resume/CV"].type == "file"                         # not "Attach"
        assert by_label["Phone Country"].type == "combobox"
        assert by_label["Degree"].options == ["Bachelor's Degree", "Master's Degree"]   # read by opening it
        countries = by_label["Please select the country or countries you anticipate working in."]
        assert countries.type == "checkbox_group" and countries.options == ["Brazil", "India", "Singapore"]
        filled = {f.label: f.value for f in result.resolution.fills}
        assert filled["School"] == "Indian Institute of Technology Delhi" and filled["Year of graduation"] == "2019"
        assert filled["Who is your current or previous employer?"] == "Acme Corp"
        assert filled["Resume/CV"] == "<resume>"
        # Never signed or accepted for you: the NDA (typed name) and the privacy acknowledgment wait for you.
        assert sorted(q.label for q in result.resolution.pending) == sorted([
            "Please select the country or countries you anticipate working in.",
            "Please review the NDA and indicate your agreement by typing your full name below",
            "I acknowledge that I have read the Candidate Privacy Notice"])


@browser
async def test_greenhouse_style_form_submits_with_your_approved_answers(resume: Path) -> None:
    approved = BANK + bank(("Please select the country or countries you anticipate working in.", "India"),
                           ("Please review the NDA and indicate your agreement by typing your full name below", "Yes"),
                           ("I acknowledge that I have read the Candidate Privacy Notice", "Acknowledge"))
    with FormServer() as srv:
        result = await run(f"{srv.base}/greenhouse", AnswerResolver(GH_FACTS, approved), resume, dry_run=False)
        assert result.outcome == "SUBMITTED_CONFIRMED", (result.message, result.steps)
        sent = srv.submissions[0]["fields"]
        assert sent["country"] == "India" and sent["degree"] == "Bachelor's Degree"
        assert sent["school"] == "Indian Institute of Technology Delhi"         # typed, then the matching option
        assert sent["employer"] == "Acme Corp" and sent["grad"] == "2019"
        assert sent["countries[]"] == ["India"]
        assert sent["nda"] == "Asha Rao" and sent["privacy"] == "Acknowledge"
        assert sent["resume"]["bytes"] == resume.read_bytes()


@browser
async def test_recaptcha_enterprise_is_caught_before_asking_you_anything(resume: Path) -> None:
    with FormServer() as srv:
        result = await run(f"{srv.base}/greenhouse-captcha", AnswerResolver(GH_FACTS, BANK), resume, dry_run=False)
        assert result.outcome == "BLOCKED_CAPTCHA", result.message
        assert srv.submissions == []


def test_profile_facts_use_verified_education_and_experience() -> None:
    from datetime import date

    from app.apply_engine.answers import profile_facts
    from app.database.models import CandidateProfile
    from app.database.models.profile import Education, Experience

    profile = CandidateProfile(full_name="Asha Rao", phone="+91 98765 43210", unverified_fields=[], education=[
        Education(institution="Delhi Public School", degree="Class XII", end_date=date(2014, 5, 1), is_verified=True),
        Education(institution="IIT Delhi", degree="B.Tech", field_of_study="Computer Science",
                  end_date=date(2018, 6, 1), is_verified=True),
        Education(institution="Unverified U", degree="MBA", end_date=date(2022, 6, 1), is_verified=False),
    ], experience=[Experience(company="Acme", title="Backend Engineer", is_current=True, is_verified=True)])
    facts = profile_facts(profile)
    assert facts["school"] == "IIT Delhi" and facts["degree"] == "B.Tech" and facts["graduation_year"] == "2018"
    assert facts["field_of_study"] == "Computer Science" and facts["phone_country"] == "India"
    assert facts["current_company"] == "Acme" and facts["current_title"] == "Backend Engineer"


def test_location_means_where_you_live_not_any_mention_of_location() -> None:
    res = AnswerResolver(FACTS, []).resolve([
        FormField("a", "Location (City)", "combobox", True),
        FormField("b", "Are you authorized to work in the location(s) you selected?", "combobox", True, ["Yes", "No"]),
        FormField("c", "Do you opt-in to receive WhatsApp messages from us?", "combobox", True, ["Yes", "No"]),
        FormField("d", "What do you identify as?", "combobox", True, ["Man", "Woman"]),
    ])
    assert [(f.key, f.value) for f in res.fills] == [("a", "Bengaluru")]
    pending = {q.key: q.reason for q in res.pending}
    assert "No verified answer" in pending["b"]           # never answered with your city
    assert "Consent required" in pending["c"] and "demographic" in pending["d"]
