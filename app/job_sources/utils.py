"""Shared normalization helpers. All external content is treated as untrusted text."""

import html
import re
from datetime import UTC, date, datetime
from html.parser import HTMLParser
from urllib.parse import parse_qs, unquote, urlparse

from app.database.models.enums import ApplyChannel, EmploymentType, WorkplaceType
from app.job_sources.base import NormalizedJob

MAX_DESCRIPTION_CHARS = 50_000

ATS_URL_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("greenhouse", re.compile(r"https?://(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_board\?for=)?([\w-]+)", re.I)),
    ("lever", re.compile(r"https?://jobs(?:\.eu)?\.lever\.co/([\w.-]+)", re.I)),
    ("ashby", re.compile(r"https?://jobs\.ashbyhq\.com/([\w.%-]+)", re.I)),
    ("smartrecruiters", re.compile(r"https?://(?:jobs|careers)\.smartrecruiters\.com/([\w-]+)", re.I)),
    ("workable", re.compile(r"https?://apply\.workable\.com/([\w-]+)", re.I)),
]
_NOT_BOARD_TOKENS = {"embed", "j", "api", "jobs", "oneclick-ui", "v1"}
# Workday careers sites: https://{tenant}.wd{N}.myworkdayjobs.com/[en-US/]{site}/...  -> token "tenant.wdN/site"
WORKDAY_URL_RE = re.compile(r"https?://([\w-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([\w-]+)", re.I)
# ATSs whose application forms need an account on the employer's site: jobs are found, but you apply yourself.
NO_AUTO_APPLY_ATS = {"workday"}

EMAIL_APPLY_RE = re.compile(
    r"(?:send|email|e-mail|mail|share|forward)\s+(?:your\s+|an?\s+|updated\s+)*(?:cv|resume|résumé|profile|application)"
    r"[^.\n]{0,80}?([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})",
    re.I,
)
EXPERIENCE_RANGE_RE = re.compile(r"(\d{1,2})\s*(?:-|–|to)\s*(\d{1,2})\+?\s*(?:years|yrs)", re.I)
EXPERIENCE_MIN_RE = re.compile(r"(\d{1,2})\+?\s*(?:\+\s*)?(?:years|yrs)(?:\s+of)?(?:\s+\w+){0,3}\s+experience", re.I)
EXPERIENCE_PLUS_RE = re.compile(r"(\d{1,2})\s*\+\s*(?:years|yrs)", re.I)

EMPLOYMENT_MAP = {
    "full-time": EmploymentType.FULL_TIME, "full time": EmploymentType.FULL_TIME, "fulltime": EmploymentType.FULL_TIME,
    "full_time": EmploymentType.FULL_TIME, "permanent": EmploymentType.FULL_TIME,
    "part-time": EmploymentType.PART_TIME, "part time": EmploymentType.PART_TIME, "parttime": EmploymentType.PART_TIME,
    "part_time": EmploymentType.PART_TIME,
    "contract": EmploymentType.CONTRACT, "contractor": EmploymentType.CONTRACT, "temporary": EmploymentType.CONTRACT,
    "intern": EmploymentType.INTERNSHIP, "internship": EmploymentType.INTERNSHIP,
    "freelance": EmploymentType.FREELANCE,
}


class _TextExtractor(HTMLParser):
    BLOCK = {"p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section", "article"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ANN001
        if tag in ("script", "style", "noscript", "template"):
            self._skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")
        if tag == "li":
            self.parts.append("- ")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "noscript", "template"):
            self._skip = max(0, self._skip - 1)
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def html_to_text(value: str | None, *, unescape_first: bool = False) -> str:
    """Strip markup (and scripts) to plain text."""
    if not value:
        return ""
    if unescape_first:
        value = html.unescape(value)
    parser = _TextExtractor()
    try:
        parser.feed(value)
        parser.close()
    except Exception:  # noqa: BLE001 - malformed HTML: fall back to regex stripping
        return re.sub(r"<[^>]+>", " ", value)[:MAX_DESCRIPTION_CHARS]
    text = "".join(parser.parts)
    text = re.sub(r"[ \t ]+", " ", text)
    text = re.sub(r"\n\s*\n\s*\n+", "\n\n", text)
    return "\n".join(line.strip() for line in text.split("\n")).strip()[:MAX_DESCRIPTION_CHARS]


def parse_datetime(value: object) -> datetime | None:
    if value in (None, ""):
        return None
    try:
        if isinstance(value, int | float):
            ts = float(value) / (1000 if value > 10_000_000_000 else 1)
            return datetime.fromtimestamp(ts, tz=UTC)
        text = str(value).strip().replace("Z", "+00:00")
        parsed = datetime.fromisoformat(text) if "T" in text or "-" in text else None
        if parsed is None:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    except (ValueError, OverflowError, OSError):
        return None


def parse_date(value: object) -> date | None:
    dt = parse_datetime(value)
    return dt.date() if dt else None


def map_employment(value: str | None) -> EmploymentType | None:
    if not value:
        return None
    low = value.strip().lower()
    if low in EMPLOYMENT_MAP:
        return EMPLOYMENT_MAP[low]
    for key, mapped in EMPLOYMENT_MAP.items():
        if key in low:
            return mapped
    return None


def map_workplace(value: str | None, *, location: str | None = None, is_remote: bool | None = None) -> WorkplaceType:
    low = (value or "").lower().replace("-", "").replace("_", "").replace(" ", "")
    if low in ("remote", "telecommute", "fullyremote"):
        return WorkplaceType.REMOTE
    if low == "hybrid":
        return WorkplaceType.HYBRID
    if low in ("onsite", "inoffice", "office"):
        return WorkplaceType.ONSITE
    if is_remote:
        return WorkplaceType.REMOTE
    loc = (location or "").lower()
    if "hybrid" in loc:
        return WorkplaceType.HYBRID
    if "remote" in loc or "anywhere" in loc or "work from home" in loc:
        return WorkplaceType.REMOTE
    return WorkplaceType.UNKNOWN


def detect_ats(url: str | None) -> tuple[str | None, str | None]:
    """Return (ats_type, board_token) when a URL points at a supported public ATS."""
    if not url:
        return None, None
    if (m := WORKDAY_URL_RE.search(url)) and m.group(3).lower() not in ("wday", "job"):
        return "workday", f"{m.group(1).lower()}.{m.group(2).lower()}/{m.group(3)}"
    for ats, pattern in ATS_URL_PATTERNS:
        m = pattern.search(url)
        if m and m.group(1).lower() not in _NOT_BOARD_TOKENS:
            return ats, unquote(m.group(1))
    return None, None


def unwrap_redirect(url: str) -> str:
    """Return the destination of a tracking/redirect URL when it is embedded in the query string."""
    try:
        query = parse_qs(urlparse(url).query)
    except ValueError:
        return url
    for values in query.values():
        for v in values:
            if v.startswith(("http://", "https://")):
                return v
    return url


def extract_experience(text: str) -> tuple[float | None, float | None]:
    if m := EXPERIENCE_RANGE_RE.search(text):
        lo, hi = float(m.group(1)), float(m.group(2))
        return (lo, hi) if lo <= hi <= 40 else (None, None)
    if m := EXPERIENCE_MIN_RE.search(text):
        lo = float(m.group(1))
        return (lo, None) if lo <= 40 else (None, None)
    if m := EXPERIENCE_PLUS_RE.search(text):  # "10+ years" without the word "experience" (common in titles)
        lo = float(m.group(1))
        return (lo, None) if lo <= 40 else (None, None)
    return None, None


def finalize(job: NormalizedJob) -> NormalizedJob:
    """Decide how this job can be applied to. Only ATS forms and email applications are automatable."""
    if job.ats_type is None:
        ats, board = detect_ats(job.apply_url) if job.apply_url else (None, None)
        if ats is None:
            ats, board = detect_ats(job.original_url)
        if ats:
            job.ats_type, job.ats_board = ats, board
    if job.ats_type in NO_AUTO_APPLY_ATS:
        job.apply_channel = ApplyChannel.ASSIST
    elif job.ats_type and job.ats_type != "careers_page":
        job.apply_channel = ApplyChannel.ATS_FORM
    elif m := EMAIL_APPLY_RE.search(job.description or ""):
        job.apply_channel, job.apply_email = ApplyChannel.EMAIL, m.group(1)
    else:
        job.apply_channel = ApplyChannel.ASSIST
    if job.workplace_type == WorkplaceType.UNKNOWN:
        job.workplace_type = map_workplace(None, location=job.location, is_remote=job.is_remote)
    job.is_remote = job.is_remote or job.workplace_type == WorkplaceType.REMOTE
    job.title = job.title.strip()[:300] or "Untitled role"
    job.company_name = job.company_name.strip()[:255] or "Unknown company"
    if job.location:
        job.location = job.location.strip()[:500]
    return job
