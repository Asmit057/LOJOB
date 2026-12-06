"""Every supported source. Each connector class is independent; add a new one here to enable it."""

from app.core.config import Settings
from app.job_sources.aggregators import AdzunaConnector, ArbeitnowConnector, JoobleConnector, RemotiveConnector
from app.job_sources.ashby import AshbyConnector
from app.job_sources.base import HttpFetcher, JobSourceConnector
from app.job_sources.company_careers import CompanyCareersConnector
from app.job_sources.foundit import FounditAlertsConnector
from app.job_sources.greenhouse import GreenhouseConnector
from app.job_sources.indeed import IndeedAlertsConnector
from app.job_sources.lever import LeverConnector
from app.job_sources.linkedin import LinkedInAlertsConnector
from app.job_sources.naukri import NaukriAlertsConnector
from app.job_sources.smartrecruiters import SmartRecruitersConnector
from app.job_sources.workable import WorkableConnector
from app.job_sources.workday import WorkdayConnector

CONNECTOR_CLASSES: dict[str, type[JobSourceConnector]] = {
    cls.key: cls
    for cls in (
        GreenhouseConnector, LeverConnector, AshbyConnector, SmartRecruitersConnector, WorkableConnector,
        WorkdayConnector,
        CompanyCareersConnector, AdzunaConnector, JoobleConnector, RemotiveConnector, ArbeitnowConnector,
        LinkedInAlertsConnector, NaukriAlertsConnector, IndeedAlertsConnector, FounditAlertsConnector,
    )
}


def build_connector(key: str, fetcher: HttpFetcher, settings: Settings) -> JobSourceConnector:
    cls = CONNECTOR_CLASSES[key]
    if cls is AdzunaConnector:
        return AdzunaConnector(fetcher, app_id=settings.ADZUNA_APP_ID, app_key=settings.ADZUNA_APP_KEY,
                               country=settings.ADZUNA_COUNTRY)
    if cls is JoobleConnector:
        return JoobleConnector(fetcher, api_key=settings.JOOBLE_API_KEY)
    if cls is SmartRecruitersConnector:
        return SmartRecruitersConnector(fetcher, max_detail_fetches=settings.CONNECTOR_MAX_DETAIL_FETCHES)
    if cls is CompanyCareersConnector:
        return CompanyCareersConnector(fetcher, user_agent=settings.CONNECTOR_USER_AGENT)
    return cls(fetcher)
