"""Workday connector (mocked): search per title + market, capped detail requests, user-assisted apply."""

import json
import uuid

import httpx
import respx

from app.database.models.enums import ApplyChannel, EmploymentType, WorkplaceType
from app.job_sources.base import CompanyTarget, HttpFetcher, NormalizedJob, SearchCriteria
from app.job_sources.utils import detect_ats, finalize
from app.job_sources.workday import WorkdayConnector, parse_token

BASE = "https://acme.wd3.myworkdayjobs.com/wday/cxs/acme/Careers"
LIST = {"total": 2, "jobPostings": [
    {"title": "Backend Engineer", "externalPath": "/job/India-Bengaluru/Backend-Engineer_R1", "locationsText": "India, Bengaluru"},
    {"title": "Backend Engineer, Payments", "externalPath": "/job/Remote/Backend-Engineer-Payments_R2", "locationsText": "2 Locations"},
]}
DETAIL = {"jobPostingInfo": {"title": "Backend Engineer", "jobDescription": "<p>Build <b>Python</b> APIs. 3+ years.</p>",
                             "location": "India, Bengaluru", "timeType": "Full time", "startDate": "2026-12-01",
                             "jobReqId": "R1", "externalUrl": "https://acme.wd3.myworkdayjobs.com/Careers/job/India-Bengaluru/Backend-Engineer_R1"}}


def test_tokens_and_url_detection() -> None:
    assert parse_token("nvidia.wd5/NVIDIAExternalCareerSite") == ("nvidia.wd5", "nvidia", "NVIDIAExternalCareerSite")
    assert parse_token("nvidia") is None
    assert detect_ats("https://nvidia.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite/job/X_JR1") == \
        ("workday", "nvidia.wd5/NVIDIAExternalCareerSite")
    # A Workday link found by another source is never auto-applied (it needs an account): user-assisted.
    job = finalize(NormalizedJob(source_key="adzuna", external_id="1", title="Dev", company_name="Acme",
                                 original_url="https://acme.wd3.myworkdayjobs.com/Careers/job/X_R9"))
    assert job.ats_type == "workday" and job.apply_channel == ApplyChannel.ASSIST


@respx.mock
async def test_workday_search_and_details() -> None:
    searches: list[str] = []

    def search(request: httpx.Request) -> httpx.Response:
        searches.append(json.loads(request.content)["searchText"])
        return httpx.Response(200, json=LIST)

    respx.post(f"{BASE}/jobs").mock(side_effect=search)
    respx.get(f"{BASE}/job/India-Bengaluru/Backend-Engineer_R1").mock(return_value=httpx.Response(200, json=DETAIL))
    respx.get(f"{BASE}/job/Remote/Backend-Engineer-Payments_R2").mock(return_value=httpx.Response(404))
    async with httpx.AsyncClient() as client:
        connector = WorkdayConnector(HttpFetcher(client, max_retries=0, backoff=0, min_interval=0))
        company = CompanyTarget(id=uuid.uuid4(), name="Acme", ats_type="workday", board_token="acme.wd3/Careers")
        result = await connector.fetch_jobs(SearchCriteria(user_id=uuid.uuid4(), markets=["IN", "REMOTE"],
                                                           desired_titles=["Backend Engineer"], companies=[company]))
    assert searches == ["Backend Engineer India", "Backend Engineer Remote"]
    assert len(result.jobs) == 2 and not result.complete_boards   # search results: never used to close jobs
    job = next(j for j in result.jobs if j.external_id.endswith(":R1"))
    assert job.description.startswith("Build Python APIs") and job.location == "India, Bengaluru"
    assert job.employment_type == EmploymentType.FULL_TIME and job.posted_at.date().isoformat() == "2026-12-01"
    assert job.apply_channel == ApplyChannel.ASSIST and job.ats_type == "workday"
    other = next(j for j in result.jobs if j is not job)   # detail missing: list data is still kept
    assert other.title == "Backend Engineer, Payments" and other.workplace_type in (WorkplaceType.REMOTE,
                                                                                   WorkplaceType.UNKNOWN)
