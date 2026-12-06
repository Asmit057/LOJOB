"""Greenhouse public Job Board API (documented, no auth): boards-api.greenhouse.io/v1/boards/{token}/jobs"""

from urllib.parse import quote

from app.job_sources.base import BoardConnector, CompanyTarget, NormalizedJob, SearchCriteria
from app.job_sources.utils import finalize, html_to_text, map_workplace, parse_date, parse_datetime

API = "https://boards-api.greenhouse.io/v1/boards/{token}/jobs"



def embed_form_url(board_token: str, job_id: object) -> str:
    """Greenhouse's official application form for one job (what company careers pages embed)."""
    return f"https://job-boards.greenhouse.io/embed/job_app?for={board_token}&token={job_id}"

class GreenhouseConnector(BoardConnector):
    key = "greenhouse"
    ats_type = "greenhouse"
    display_name = "Greenhouse"
    description = "Public job boards of companies hiring through Greenhouse."

    async def fetch_board(self, company: CompanyTarget, criteria: SearchCriteria) -> list[NormalizedJob] | None:
        token = company.board_token or ""
        data = await self.fetcher.get_json(API.format(token=quote(token, safe="")), params={"content": "true"},
                                           allow_404=True)
        if data is None:
            return None
        jobs = [j for j in data.get("jobs", []) if j.get("id") and j.get("title")]
        return self.normalize_all(jobs, company, self.normalize)

    def normalize(self, j: dict, company: CompanyTarget) -> NormalizedJob:
        location = (j.get("location") or {}).get("name")
        departments = j.get("departments") or []
        url = j.get("absolute_url") or f"https://job-boards.greenhouse.io/{company.board_token}/jobs/{j['id']}"
        return finalize(NormalizedJob(
            source_key=self.key,
            external_id=f"{company.board_token}:{j['id']}",
            title=j["title"],
            company_name=j.get("company_name") or company.name,
            department=departments[0].get("name") if departments else None,
            description=html_to_text(j.get("content"), unescape_first=True),
            location=location,
            workplace_type=map_workplace(None, location=location),
            posted_at=parse_datetime(j.get("first_published") or j.get("updated_at")),
            application_deadline=parse_date(j.get("application_deadline")),
            original_url=url,
            # Many companies point absolute_url at their own careers site, which shows the Greenhouse form inside a
            # frame (or not at all). Apply on Greenhouse's embeddable form: the same official form, always there.
            apply_url=embed_form_url(company.board_token, j["id"]),
            ats_type="greenhouse",
            ats_board=company.board_token,
        ))
