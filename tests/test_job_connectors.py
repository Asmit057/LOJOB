"""Connector-level tests: normalization, retries, rate limits, isolation per board. No real network."""

import uuid

import httpx
import pytest
import respx

from app.database.models.enums import ApplyChannel, EmploymentType, WorkplaceType
from app.job_sources.aggregators import AdzunaConnector, RemotiveConnector
from app.job_sources.ashby import AshbyConnector
from app.job_sources.base import (
    CompanyTarget,
    ConnectorError,
    HttpFetcher,
    RateLimitedError,
    SearchCriteria,
)
from app.job_sources.company_careers import CompanyCareersConnector, detect_ats_links
from app.job_sources.email_alerts import parse_alert_html
from app.job_sources.greenhouse import GreenhouseConnector
from app.job_sources.indeed import IndeedAlertsConnector
from app.job_sources.lever import LeverConnector
from app.job_sources.linkedin import LinkedInAlertsConnector
from app.job_sources.location import location_matches
from app.job_sources.naukri import NaukriAlertsConnector
from app.job_sources.smartrecruiters import SmartRecruitersConnector
from app.job_sources.utils import detect_ats, extract_experience, html_to_text
from app.job_sources.workable import WorkableConnector
from tests import job_fixtures as fx

UA = "JobSearcherBot/test"


def criteria(*companies: CompanyTarget, titles: list[str] | None = None) -> SearchCriteria:
    return SearchCriteria(user_id=uuid.uuid4(), markets=["IN", "REMOTE"], desired_titles=titles or [],
                          companies=list(companies))


def company(ats: str, token: str | None = None, name: str = "Co", url: str | None = None) -> CompanyTarget:
    return CompanyTarget(id=uuid.uuid4(), name=name, ats_type=ats, board_token=token, careers_url=url)


@pytest.fixture
async def fetcher():
    async with httpx.AsyncClient() as client:
        yield HttpFetcher(client, max_retries=2, backoff=0, min_interval=0)


@respx.mock
async def test_greenhouse_normalization_and_missing_board(fetcher: HttpFetcher) -> None:
    respx.get("https://boards-api.greenhouse.io/v1/boards/gitlab/jobs").mock(
        return_value=httpx.Response(200, json=fx.GREENHOUSE_GITLAB))
    respx.get("https://boards-api.greenhouse.io/v1/boards/nope/jobs").mock(return_value=httpx.Response(404))
    gitlab, nope = company("greenhouse", "gitlab", "GitLab"), company("greenhouse", "nope", "Nope")
    result = await GreenhouseConnector(fetcher).fetch_jobs(criteria(gitlab, nope))

    assert len(result.jobs) == 3
    job = result.jobs[0]
    assert job.external_id == "gitlab:111" and job.title == "Senior Backend Engineer (Python)"
    assert job.location == "Bengaluru, India" and job.department == "Engineering"
    assert "alert(" not in job.description and "FastAPI" in job.description  # HTML + scripts stripped
    assert job.apply_channel == ApplyChannel.ATS_FORM and job.ats_board == "gitlab"
    # The listing keeps the company's own link; applying uses Greenhouse's official embeddable form.
    assert job.apply_url == "https://job-boards.greenhouse.io/embed/job_app?for=gitlab&token=111"
    assert job.original_url != job.apply_url
    assert result.jobs[2].workplace_type == WorkplaceType.REMOTE and result.jobs[2].is_remote
    assert result.company_status[gitlab.id][0] == "OK"
    assert result.company_status[nope.id][0] == "NOT_FOUND"  # one bad board doesn't fail the connector
    assert result.complete_boards["greenhouse:gitlab"] == {"gitlab:111", "gitlab:112", "gitlab:113"}


@respx.mock
async def test_lever_ashby_workable_normalization(fetcher: HttpFetcher) -> None:
    respx.get("https://api.lever.co/v0/postings/cred").mock(return_value=httpx.Response(200, json=fx.LEVER_CRED))
    respx.get("https://api.lever.co/v0/postings/gone").mock(
        return_value=httpx.Response(200, json={"ok": False, "error": "Document not found"}))
    respx.get("https://api.ashbyhq.com/posting-api/job-board/linear").mock(
        return_value=httpx.Response(200, json=fx.ASHBY_LINEAR))
    respx.get("https://apply.workable.com/api/v1/widget/accounts/huggingface").mock(
        return_value=httpx.Response(200, json=fx.WORKABLE_HF))

    cred, gone = company("lever", "cred", "CRED"), company("lever", "gone")
    lever = await LeverConnector(fetcher).fetch_jobs(criteria(cred, gone))
    j = lever.jobs[0]
    assert j.location == "Bangalore, India" and j.employment_type == EmploymentType.FULL_TIME
    assert j.salary_min == 2000000 and j.salary_period == "YEAR" and j.salary_currency == "INR"
    assert "2+ years" in j.description and j.apply_url.endswith("/apply")
    assert lever.company_status[gone.id][0] == "NOT_FOUND"

    ashby = await AshbyConnector(fetcher).fetch_jobs(criteria(company("ashby", "linear", "Linear")))
    assert [x.title for x in ashby.jobs] == ["Product Engineer"]  # unlisted job skipped
    assert ashby.jobs[0].is_remote and ashby.jobs[0].salary_max == 200000 and ashby.jobs[0].salary_currency == "USD"

    wk = await WorkableConnector(fetcher).fetch_jobs(criteria(company("workable", "huggingface", "Hugging Face")))
    assert wk.jobs[0].location == "Bengaluru, Karnataka, India" and wk.jobs[0].is_remote


@respx.mock
async def test_smartrecruiters_fetches_details_only_in_market(fetcher: HttpFetcher) -> None:
    respx.get("https://api.smartrecruiters.com/v1/companies/Freshworks/postings").mock(
        return_value=httpx.Response(200, json=fx.SMARTRECRUITERS_LIST))
    detail = respx.get("https://api.smartrecruiters.com/v1/companies/Freshworks/postings/7001").mock(
        return_value=httpx.Response(200, json=fx.SMARTRECRUITERS_DETAIL))
    us_detail = respx.get("https://api.smartrecruiters.com/v1/companies/Freshworks/postings/7002").mock(
        return_value=httpx.Response(200, json={}))
    result = await SmartRecruitersConnector(fetcher).fetch_jobs(
        criteria(company("smartrecruiters", "Freshworks", "Freshworks")))
    assert [j.title for j in result.jobs] == ["Data Engineer"]
    assert detail.called and not us_detail.called
    assert "Airflow" in result.jobs[0].description
    assert result.jobs[0].original_url.endswith("7001-data-engineer")


@respx.mock
async def test_retries_on_429_and_5xx_then_succeeds(fetcher: HttpFetcher) -> None:
    route = respx.get("https://boards-api.greenhouse.io/v1/boards/gitlab/jobs").mock(side_effect=[
        httpx.Response(429, headers={"Retry-After": "0"}),
        httpx.Response(503),
        httpx.Response(200, json=fx.GREENHOUSE_GITLAB),
    ])
    result = await GreenhouseConnector(fetcher).fetch_jobs(criteria(company("greenhouse", "gitlab")))
    assert route.call_count == 3 and len(result.jobs) == 3


@respx.mock
async def test_persistent_429_raises_rate_limited_without_bypass(fetcher: HttpFetcher) -> None:
    route = respx.get("https://boards-api.greenhouse.io/v1/boards/gitlab/jobs").mock(
        return_value=httpx.Response(429, headers={"Retry-After": "0"}))
    with pytest.raises(RateLimitedError):
        await GreenhouseConnector(fetcher).fetch_jobs(criteria(company("greenhouse", "gitlab")))
    assert route.call_count == 3  # 1 try + 2 retries, then it stops


@respx.mock
async def test_all_boards_failing_raises(fetcher: HttpFetcher) -> None:
    respx.get(url__regex=r"https://boards-api\.greenhouse\.io/.*").mock(return_value=httpx.Response(500))
    with pytest.raises(ConnectorError):
        await GreenhouseConnector(fetcher).fetch_jobs(criteria(company("greenhouse", "a"), company("greenhouse", "b")))


@respx.mock
async def test_aggregators(fetcher: HttpFetcher) -> None:
    adzuna = respx.get("https://api.adzuna.com/v1/api/jobs/in/search/1").mock(
        return_value=httpx.Response(200, json=fx.ADZUNA_RESULTS))
    connector = AdzunaConnector(fetcher, app_id="id", app_key="key")
    assert connector.is_configured(criteria())[0] is False  # no titles yet
    result = await connector.fetch_jobs(criteria(titles=["Backend Engineer"]))
    assert adzuna.calls[0].request.url.params["what"] == "Backend Engineer"
    by_id = {j.external_id: j for j in result.jobs}
    assert by_id["5001"].title == "Senior Backend Engineer" and by_id["5001"].apply_channel == ApplyChannel.ASSIST
    assert by_id["5002"].apply_channel == ApplyChannel.EMAIL and by_id["5002"].apply_email == "careers@initech.example"
    assert AdzunaConnector(fetcher, app_id=None, app_key=None).is_configured(criteria(titles=["x"]))[0] is False

    respx.get("https://remotive.com/api/remote-jobs").mock(return_value=httpx.Response(200, json=fx.REMOTIVE_JOBS))
    remotive = await RemotiveConnector(fetcher).fetch_jobs(criteria(titles=["Python"]))
    assert all(j.is_remote for j in remotive.jobs)
    assert remotive.jobs[0].original_url.startswith("https://remotive.com/")  # link back to Remotive
    assert RemotiveConnector.min_interval_minutes >= 360  # Remotive asks for at most ~4 calls a day


@respx.mock
async def test_careers_page_respects_robots_and_reads_jsonld(fetcher: HttpFetcher) -> None:
    respx.get("https://initrode.example/robots.txt").mock(return_value=httpx.Response(200, text="User-agent: *\nAllow: /\n"))
    respx.get("https://initrode.example/careers").mock(return_value=httpx.Response(200, text=fx.CAREERS_PAGE))
    respx.get("https://blocked.example/robots.txt").mock(
        return_value=httpx.Response(200, text="User-agent: *\nDisallow: /careers\n"))
    blocked_page = respx.get("https://blocked.example/careers").mock(return_value=httpx.Response(200, text="x"))

    ok = company("careers_page", url="https://initrode.example/careers", name="Initrode")
    blocked = company("careers_page", url="https://blocked.example/careers", name="Blocked")
    result = await CompanyCareersConnector(fetcher, user_agent=UA).fetch_jobs(criteria(ok, blocked))
    assert [j.title for j in result.jobs] == ["Platform Engineer"]
    job = result.jobs[0]
    assert job.location == "Chennai, IN" and job.original_url == "https://initrode.example/careers/pe-7"
    assert str(job.application_deadline) == "2026-12-31"
    assert result.company_status[blocked.id][0] == "ERROR" and "robots.txt" in result.company_status[blocked.id][2]
    assert not blocked_page.called  # never fetched a disallowed page
    assert detect_ats_links(fx.CAREERS_PAGE) == [("greenhouse", "initrode")]


def test_alert_email_parsing() -> None:
    li = parse_alert_html(fx.LINKEDIN_ALERT, LinkedInAlertsConnector.platform, "linkedin")
    assert [(j.external_id, j.title, j.company_name) for j in li] == [
        ("4012345678", "Python Developer", "Acme Software"),
        ("4099999999", "Data Engineer", "Globex"),
        ("4055555555", "Sales Manager", "Hooli"),
    ]
    assert li[0].location == "Pune, Maharashtra, India"
    assert li[0].original_url == "https://www.linkedin.com/jobs/view/4012345678/"
    assert all(j.apply_channel == ApplyChannel.ASSIST for j in li)  # never auto-applied

    nk = parse_alert_html(fx.NAUKRI_ALERT, NaukriAlertsConnector.platform, "naukri")
    assert nk[0].external_id == "201124012345" and nk[0].company_name == "Initech"
    ind = parse_alert_html(fx.INDEED_ALERT, IndeedAlertsConnector.platform, "indeed")
    assert ind[0].external_id == "abc123def4567890" and ind[0].original_url.endswith("jk=abc123def4567890")


def test_helpers() -> None:
    assert detect_ats("https://job-boards.greenhouse.io/gitlab/jobs/1") == ("greenhouse", "gitlab")
    assert detect_ats("https://jobs.lever.co/cred/abc") == ("lever", "cred")
    assert detect_ats("https://jobs.ashbyhq.com/openai/123") == ("ashby", "openai")
    assert detect_ats("https://apply.workable.com/j/81B46579FE") == (None, None)  # shortlink, no account
    assert detect_ats("https://example.com/jobs") == (None, None)
    assert extract_experience("Looking for 3-5 years of experience") == (3.0, 5.0)
    assert extract_experience("Need 4+ years of backend experience") == (4.0, None)
    assert html_to_text("<p>a</p><script>bad()</script><li>b</li>") == "a\n\n- b"


@pytest.mark.parametrize("loc,remote,ok", [
    ("Bangalore, India", False, True), ("Remote - India", True, True), ("Remote, US", True, False),
    ("San Francisco", False, False), ("Remote (Worldwide)", True, True), ("Remote", True, True),
    ("Europe, EMEA, Germany, European timezones", True, False), ("tamil nadu", False, True),
    ("Remote (USA Only)", True, False), ("APAC Remote", True, True), ("London, UK", False, False),
])
def test_market_filter(loc: str, remote: bool, ok: bool) -> None:
    assert location_matches(loc, remote, ["IN", "REMOTE"]) is ok


@respx.mock
async def test_live_regressions_long_fields_and_malformed_postings(fetcher: HttpFetcher) -> None:
    """Found in the live run: one posting with a 2,000+ char location aborted every Greenhouse board."""
    board = {"jobs": [
        {"id": 1, "title": "Backend Engineer", "location": {"name": "Remote - " + "Somewhere; " * 300},
         "absolute_url": "https://job-boards.greenhouse.io/x/jobs/1", "content": ""},
        {"id": 2, "title": "Broken", "location": "not-a-dict", "absolute_url": "https://x/2"},  # malformed
        {"id": 3, "title": "Data Engineer", "location": {"name": "Pune, India"},
         "absolute_url": "https://job-boards.greenhouse.io/x/jobs/3", "content": ""},
    ]}
    respx.get("https://boards-api.greenhouse.io/v1/boards/x/jobs").mock(return_value=httpx.Response(200, json=board))
    result = await GreenhouseConnector(fetcher).fetch_jobs(criteria(company("greenhouse", "x")))
    assert [j.title for j in result.jobs] == ["Backend Engineer", "Data Engineer"]
    assert len(result.jobs[0].location) == 500 and result.jobs[0].location.endswith("\u2026")
    assert "Skipped 1 malformed postings" in result.warnings


def test_remote_within_other_country_is_excluded() -> None:
    assert location_matches("Lisboa, Lisboa, Portugal", True, ["IN", "REMOTE"]) is False
    assert location_matches("Remote - Brazil", True, ["IN", "REMOTE"]) is False
    assert location_matches("Bengaluru, KA, India", True, ["IN", "REMOTE"]) is True


@pytest.mark.parametrize("loc,ok", [
    ("Remote - US", True), ("Remote, United Kingdom", True), ("Remote (Germany)", True), ("Remote - France", True),
    ("Remote - EMEA", True), ("Remote - North America", True), ("Remote - Brazil", False), ("Remote - LATAM", False),
    ("San Francisco, CA", False), ("London, UK", False), ("Bangalore, India", True), ("Remote (Worldwide)", True),
])
def test_remote_countries_filter(loc: str, ok: bool) -> None:
    remote = "remote" in loc.lower()
    assert location_matches(loc, remote, ["IN", "REMOTE"], ["US", "GB", "DE", "FR"]) is ok


@respx.mock
async def test_adzuna_searches_remote_countries(fetcher: HttpFetcher) -> None:
    calls = {c: respx.get(f"https://api.adzuna.com/v1/api/jobs/{c}/search/1").mock(
        return_value=httpx.Response(200, json={"results": [
            {"id": "1", "title": "Python Developer (Remote)", "company": {"display_name": "Acme"},
             "location": {"display_name": "London"}, "description": "Fully remote", "salary_min": 60000,
             "redirect_url": f"https://www.adzuna.{c}/land/1"}]})) for c in ("in", "us", "gb")}
    crit = SearchCriteria(user_id=uuid.uuid4(), markets=["IN", "REMOTE"], remote_countries=["US", "GB", "XX"],
                          desired_titles=["Python Developer"])
    result = await AdzunaConnector(fetcher, app_id="id", app_key="key").fetch_jobs(crit)
    assert all(r.called for r in calls.values())
    assert calls["us"].calls[0].request.url.params["what"] == "Python Developer remote"
    assert calls["in"].calls[0].request.url.params["what"] == "Python Developer"
    gb = next(j for j in result.jobs if j.external_id == "gb:1")
    assert gb.is_remote and gb.salary_currency == "GBP" and gb.location == "Remote, London"
