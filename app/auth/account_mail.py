"""Account emails (verify your email, reset your password), sent with the site's own mailer (NOTIFY_SMTP_*).

Free options: a Gmail account with an App Password, or Brevo's free SMTP plan. Without a mailer the link is written
to the server log in development (never in production), so you can still test locally.
"""

import asyncio
import logging
from collections.abc import Callable

from app.core.config import get_settings
from app.notifications.service import _smtp_send

log = logging.getLogger(__name__)
AccountMailer = Callable[[str, str, str], None]
_override: AccountMailer | None = None   # tests


def set_account_mailer_override(mailer: AccountMailer | None) -> None:
    global _override
    _override = mailer


def mailer_configured() -> bool:
    return _override is not None or bool(get_settings().NOTIFY_SMTP_HOST)


async def send_account_email(to: str, subject: str, body: str, *, link: str) -> bool:
    """True if the email was handed to the mail server."""
    s = get_settings()
    if _override is not None:
        await asyncio.to_thread(_override, to, subject, body)
        return True
    if not s.NOTIFY_SMTP_HOST:
        if s.APP_ENV != "production":
            log.warning("No mailer configured (NOTIFY_SMTP_*). %s link for %s: %s", subject, to, link)
        return False
    from_addr = s.NOTIFY_FROM_ADDRESS or s.NOTIFY_SMTP_USERNAME or "noreply@localhost"
    try:
        await asyncio.to_thread(_smtp_send, s.NOTIFY_SMTP_HOST, s.NOTIFY_SMTP_PORT, s.NOTIFY_SMTP_SECURITY,
                                s.NOTIFY_SMTP_USERNAME, s.NOTIFY_SMTP_PASSWORD, from_addr, to, subject, body)
    except Exception as exc:  # noqa: BLE001
        log.error("Account email to %s failed: %s", to, type(exc).__name__)
        return False
    return True


def verification_email(name: str, link: str) -> tuple[str, str]:
    return ("Confirm your email for LOJOB",
            f"Hi {name or 'there'},\n\nPlease confirm your email address for LOJOB by opening this link:\n\n{link}\n\n"
            "The link works for 3 days. If you didn't create a LOJOB account, ignore this email.\n\n- LOJOB")


def reset_email(link: str) -> tuple[str, str]:
    return ("Reset your LOJOB password",
            "Someone (hopefully you) asked to reset your LOJOB password. "
            f"Open this link to choose a new one:\n\n{link}\n\n"
            "The link works for 1 hour and only once. If you didn't ask for this, ignore this email: your password "
            "stays the same.\n\n- LOJOB")
