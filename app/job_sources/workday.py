"""Workday careers sites (used by many large employers: NVIDIA, Salesforce, Cisco, Intel, Adobe, ...).

Discovery uses the same public JSON search that each company's careers page calls ({tenant}.wdN.myworkdayjobs.com/
wday/cxs/{tenant}/{site}/jobs). Only a few searches per company (your titles + India/Remote) and a capped number of
detail requests, rate-limited like every connector.

Applying: Workday asks you to create an account on each employer's site before applying. We don't create accounts
or sign in for you, so Workday jobs are user-assisted: they arrive in your job alerts with the link and a cover letter.
"""

from typing import ClassVar
from urllib.parse import quote

from app.database.models.enums import ApplyChannel
from app.job_sources.base import BoardConnector, CompanyTarget, NormalizedJob, SearchCriteria
from app.job_sources.utils import finalize, html_to_text, map_employment, map_workplace, parse_datetime

SEARCH = "https://{host}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs"
DETAIL = "https://{host}.myworkdayjobs.com/wday/cxs/{tenant}/{site}{path}"
PAGE_SIZE = 20
MAX_SEARCHES = 4
MAX_DETAILS_PER_BOARD = 5


def parse_token(token: str) -> tuple[str, str, str] | None:
    """'nvidia.wd5/NVIDIAExternalCareerSite' -> (host 'nvidia.wd5', tenant 'nvidia', site)."""
    host, _, site = token.strip().partition("/")
    tenant, _, wd = host.partition(".")
    if not tenant or not wd.startswith("wd") or not site:
        return None
    return host.lower(), tenant.lower(), site


class WorkdayConnector(BoardConnector):
    key = "workday"
    ats_type = "workday"
    display_name = "Workday"
    description = "Careers sites of large companies hiring through Workday (you apply yourself; jobs come with a " \
                  "cover letter in your alerts)."
    auto_apply_supported = False
    complete_listing: ClassVar[bool] = False   # we search, so a job missing from results isn't necessarily closed
    # Workday sites sit behind Cloudflare rate limits: search gently (HTTP 429 -> skipped until a later run).
    min_interval_minutes = 240

    def _queries(self, criteria: SearchCriteria) -> list[str]:
        places = [p for p, code in (("India", "IN"), ("Remote", "REMOTE")) if code in criteria.markets] or [""]
        titles = criteria.search_terms(2) or [""]
        return [f"{t} {p}".strip() for t in titles for p in places][:MAX_SEARCHES]

    async def fetch_board(self, company: CompanyTarget, criteria: SearchCriteria) -> list[NormalizedJob] | None:
        parsed = parse_token(company.board_token or "")
        if parsed is None:
            return None
        host, tenant, site = parsed
        url = SEARCH.format(host=host, tenant=quote(tenant), site=quote(site))
        postings: dict[str, dict] = {}
        for text in self._queries(criteria):
            data = await self.fetcher.post_json(url, {"appliedFacets": {}, "limit": PAGE_SIZE, "offset": 0,
                                                      "searchText": text})
            if not isinstance(data, dict) or "jobPostings" not in data:
                return None if not postings else list(self._normalize_list(postings, company, host, site))
            for p in data.get("jobPostings") or []:
                if p.get("externalPath") and p.get("title"):
                    postings.setdefault(p["externalPath"], p)
        jobs: list[NormalizedJob] = []
        for n, (path, item) in enumerate(postings.items()):
            detail = None
            if n < MAX_DETAILS_PER_BOARD:
                try:
                    detail = await self.fetcher.get_json(
                        DETAIL.format(host=host, tenant=quote(tenant), site=quote(site), path=path), allow_404=True)
                except Exception:  # noqa: BLE001 - keep the list entry without a description
                    detail = None
            jobs.extend(self.normalize_all([{"item": item, "detail": (detail or {}).get("jobPostingInfo") or {}}],
                                           company, lambda d, c: self.normalize(d, c, host, site)))
        return jobs

    def _normalize_list(self, postings: dict[str, dict], company: CompanyTarget, host: str, site: str):  # noqa: ANN202
        for item in postings.values():
            yield self.normalize({"item": item, "detail": {}}, company, host, site)

    def normalize(self, d: dict, company: CompanyTarget, host: str = "", site: str = "") -> NormalizedJob:
        item, info = d["item"], d["detail"]
        path = item["externalPath"]
        url = info.get("externalUrl") or f"https://{host}.myworkdayjobs.com/{site}{path}"
        extra = info.get("additionalLocations") or []
        location = "; ".join([info["location"], *extra[:2]]) if info.get("location") else item.get("locationsText")
        job = finalize(NormalizedJob(
            source_key=self.key,
            external_id=f"{host}/{site}:{info.get('jobReqId') or path}"[:255],
            title=info.get("title") or item["title"],
            company_name=company.name,
            description=html_to_text(info.get("jobDescription")),
            location=location,
            workplace_type=map_workplace(info.get("remoteType"), location=location),
            employment_type=map_employment(info.get("timeType")),
            posted_at=parse_datetime(info.get("startDate")),
            original_url=url,
            apply_url=url,
            ats_type="workday",
            ats_board=f"{host}/{site}",
        ))
        job.apply_channel = ApplyChannel.ASSIST
        return job
