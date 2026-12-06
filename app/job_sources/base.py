"""Common connector interface, normalized job shape and a polite HTTP client.

Every platform has its own connector class. A connector only fetches and normalizes; it never writes to
the database, so one connector failing can never affect another.
"""

import asyncio
import time
import uuid
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from email.utils import parsedate_to_datetime
from typing import Any, ClassVar

import httpx
from pydantic import BaseModel, Field, ValidationInfo, field_validator

from app.database.models.enums import ApplyChannel, EmploymentType, SourceKind, WorkplaceType


class ConnectorError(Exception):
    """A source failed (network, HTTP error, bad payload)."""


class RateLimitedError(ConnectorError):
    """The source kept answering 429 after all retries. We back off; we never try to bypass it."""


class NotConfiguredError(ConnectorError):
    """The source needs configuration (API key, email integration, companies) that isn't set."""


class NormalizedJob(BaseModel):
    source_key: str
    external_id: str = Field(max_length=255)
    title: str = Field(max_length=300)
    company_name: str = Field(max_length=255)
    department: str | None = Field(default=None, max_length=255)
    description: str = ""
    location: str | None = Field(default=None, max_length=500)
    is_remote: bool = False
    workplace_type: WorkplaceType = WorkplaceType.UNKNOWN
    employment_type: EmploymentType | None = None
    salary_min: int | None = None
    salary_max: int | None = None
    salary_currency: str | None = Field(default=None, max_length=3)
    salary_period: str | None = None  # YEAR / MONTH / HOUR
    posted_at: datetime | None = None
    application_deadline: date | None = None
    original_url: str = Field(max_length=2000)
    apply_url: str | None = Field(default=None, max_length=2000)
    apply_channel: ApplyChannel = ApplyChannel.ASSIST
    apply_email: str | None = None
    ats_type: str | None = None
    ats_board: str | None = Field(default=None, max_length=255)

    @field_validator("external_id", "title", "company_name", "department", "location", "original_url",
                     "apply_url", "apply_email", "ats_board", mode="before")
    @classmethod
    def _trim(cls, value: object, info: ValidationInfo) -> object:
        """External data is messy: trim over-long strings rather than failing the whole source."""
        if isinstance(value, str):
            value = value.strip()
            limit = _LIMITS.get(info.field_name or "")
            if limit and len(value) > limit:
                value = value[: limit - 1].rstrip() + "\u2026" if info.field_name in _ELLIPSIS else value[:limit]
        return value

    @field_validator("salary_currency", mode="before")
    @classmethod
    def _currency(cls, value: object) -> object:
        return value.strip().upper() if isinstance(value, str) and len(value.strip()) == 3 else None


_LIMITS = {"external_id": 255, "title": 300, "company_name": 255, "department": 255, "location": 500,
           "original_url": 2000, "apply_url": 2000, "apply_email": 320, "ats_board": 255}
_ELLIPSIS = {"title", "location", "department", "company_name"}


@dataclass
class CompanyTarget:
    id: uuid.UUID
    name: str
    ats_type: str
    board_token: str | None = None
    careers_url: str | None = None


@dataclass
class EmailAccess:
    host: str
    port: int
    username: str
    password: str
    folder: str = "INBOX"
    lookback_days: int = 7


@dataclass
class SearchCriteria:
    user_id: uuid.UUID
    markets: list[str]
    remote_countries: list[str] = field(default_factory=list)
    desired_titles: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)
    preferred_locations: list[str] = field(default_factory=list)
    companies: list[CompanyTarget] = field(default_factory=list)
    max_days_old: int = 30
    email: EmailAccess | None = None

    def companies_for(self, ats_type: str) -> list[CompanyTarget]:
        return [c for c in self.companies if c.ats_type == ats_type]

    def search_terms(self, limit: int = 3) -> list[str]:
        terms = self.desired_titles or self.keywords
        return list(dict.fromkeys(t.strip() for t in terms if t.strip()))[:limit]


@dataclass
class ConnectorResult:
    jobs: list[NormalizedJob] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    # Per-company outcome for ATS boards: company id -> ("OK" | "NOT_FOUND" | "ERROR", job count, error)
    company_status: dict[uuid.UUID, tuple[str, int, str | None]] = field(default_factory=dict)
    # Boards fetched completely: (ats_board) -> external ids seen. Used to close jobs that disappeared.
    complete_boards: dict[str, set[str]] = field(default_factory=dict)
    requests: int = 0


class HttpFetcher:
    """httpx wrapper: polite request spacing, retries with backoff on 429/5xx, honours Retry-After."""

    def __init__(self, client: httpx.AsyncClient, *, max_retries: int = 3, backoff: float = 1.0,
                 min_interval: float = 0.5, max_retry_after: float = 30.0) -> None:
        self.client = client
        self.max_retries = max_retries
        self.backoff = backoff
        self.min_interval = min_interval
        self.max_retry_after = max_retry_after
        self.requests = 0
        self._last = 0.0
        self._lock = asyncio.Lock()

    async def _throttle(self) -> None:
        async with self._lock:
            wait = self.min_interval - (time.monotonic() - self._last)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last = time.monotonic()

    def _retry_after(self, response: httpx.Response, attempt: int) -> float:
        header = response.headers.get("Retry-After")
        delay: float | None = None
        if header:
            try:
                delay = float(header)
            except ValueError:
                try:
                    delay = max(0.0, parsedate_to_datetime(header).timestamp() - time.time())
                except (TypeError, ValueError):
                    delay = None
        if delay is None:
            delay = self.backoff * (2 ** attempt)
        return min(delay, self.max_retry_after)

    async def request(self, method: str, url: str, *, allow_404: bool = False, **kwargs: Any) -> httpx.Response | None:
        for attempt in range(self.max_retries + 1):
            await self._throttle()
            self.requests += 1
            try:
                response = await self.client.request(method, url, **kwargs)
            except httpx.TransportError as exc:
                if attempt == self.max_retries:
                    raise ConnectorError(f"Network error: {type(exc).__name__}") from exc
                await asyncio.sleep(self.backoff * (2 ** attempt))
                continue

            if response.status_code == 429 or response.status_code >= 500:
                if attempt == self.max_retries:
                    if response.status_code == 429:
                        raise RateLimitedError("Rate limited by the source (HTTP 429); will retry on a later run")
                    raise ConnectorError(f"Source error HTTP {response.status_code}")
                await asyncio.sleep(self._retry_after(response, attempt))
                continue
            if response.status_code == 404 and allow_404:
                return None
            if response.status_code in (401, 403):
                raise ConnectorError(f"Access denied (HTTP {response.status_code}); check credentials/permissions")
            if response.status_code >= 400:
                raise ConnectorError(f"HTTP {response.status_code}")
            return response
        raise ConnectorError("Request failed")  # pragma: no cover

    async def get_json(self, url: str, *, allow_404: bool = False, **kwargs: Any) -> Any:
        response = await self.request("GET", url, allow_404=allow_404, **kwargs)
        if response is None:
            return None
        try:
            return response.json()
        except ValueError as exc:
            raise ConnectorError("Source returned invalid JSON") from exc

    async def post_json(self, url: str, payload: dict[str, Any]) -> Any:
        response = await self.request("POST", url, json=payload)
        try:
            return response.json() if response is not None else None
        except ValueError as exc:
            raise ConnectorError("Source returned invalid JSON") from exc

    async def get_text(self, url: str, *, allow_404: bool = False) -> str | None:
        response = await self.request("GET", url, allow_404=allow_404)
        return response.text if response is not None else None


class JobSourceConnector(ABC):
    key: ClassVar[str]
    display_name: ClassVar[str]
    kind: ClassVar[SourceKind]
    auto_apply_supported: ClassVar[bool] = False
    description: ClassVar[str] = ""
    # Minimum minutes between runs for one user (respect each source's usage guidance).
    min_interval_minutes: ClassVar[int] = 30

    def __init__(self, fetcher: HttpFetcher) -> None:
        self.fetcher = fetcher

    def get_source_name(self) -> str:
        return self.display_name

    def is_configured(self, criteria: SearchCriteria) -> tuple[bool, str | None]:
        """Whether the connector can run for these criteria; returns a reason when it can't."""
        return True, None

    @abstractmethod
    async def fetch_jobs(self, criteria: SearchCriteria) -> ConnectorResult:
        ...


class BoardConnector(JobSourceConnector):
    """Base for public ATS job boards: one request per tracked company, failures isolated per board."""

    kind = SourceKind.ATS_BOARD
    auto_apply_supported = True
    ats_type: ClassVar[str]
    # True when fetch_board returns the WHOLE board (jobs missing from it are closed); False for search-based boards.
    complete_listing: ClassVar[bool] = True

    def is_configured(self, criteria: SearchCriteria) -> tuple[bool, str | None]:
        if not criteria.companies_for(self.ats_type):
            return False, f"No tracked companies use {self.display_name}"
        return True, None

    @abstractmethod
    async def fetch_board(self, company: CompanyTarget, criteria: SearchCriteria) -> list[NormalizedJob] | None:
        """Return all jobs on the board, or None if the board does not exist."""

    async def fetch_jobs(self, criteria: SearchCriteria) -> ConnectorResult:
        result = ConnectorResult()
        companies = criteria.companies_for(self.ats_type)
        failures = 0
        for company in companies:
            try:
                jobs = await self.fetch_board(company, criteria)
            except RateLimitedError:
                raise  # stop hammering this source; other connectors keep running
            except Exception as exc:  # noqa: BLE001 - one broken board never fails the others
                failures += 1
                message = str(exc) if isinstance(exc, ConnectorError) else f"Unexpected data: {type(exc).__name__}"
                result.company_status[company.id] = ("ERROR", 0, message[:500])
                result.warnings.append(f"{company.name}: {message}")
                continue
            if jobs is None:
                result.company_status[company.id] = ("NOT_FOUND", 0, "Board not found; check the board token")
                result.warnings.append(f"{company.name}: board '{company.board_token}' not found")
                continue
            result.company_status[company.id] = ("OK", len(jobs), None)
            if self.complete_listing:
                result.complete_boards[f"{self.ats_type}:{company.board_token}"] = {j.external_id for j in jobs}
            result.jobs.extend(jobs)
        if companies and failures == len(companies):
            raise ConnectorError("All boards failed: " + "; ".join(result.warnings[:3]))
        if self.skipped:
            result.warnings.append(f"Skipped {self.skipped} malformed postings")
        result.requests = self.fetcher.requests
        return result

    skipped: int = 0

    def normalize_all(self, items: list[dict], company: CompanyTarget, fn: Callable[[dict, CompanyTarget],
                      NormalizedJob]) -> list[NormalizedJob]:
        """Normalize each posting independently; a malformed one is skipped, never fatal."""
        jobs: list[NormalizedJob] = []
        for item in items:
            try:
                jobs.append(fn(item, company))
            except Exception:  # noqa: BLE001
                self.skipped += 1
        return jobs
