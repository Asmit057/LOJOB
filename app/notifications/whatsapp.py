"""WhatsApp messages to YOUR OWN number through CallMeBot (free for personal use).

Setup (once, by you): save CallMeBot's number in your phone, send it the activation message shown on
callmebot.com, and it replies with your personal API key. Paste the key and your number (with country code) under
Integrations. CallMeBot is a free shared service: messages can take a few seconds and are text only.
"""

import re
from collections.abc import Awaitable, Callable

import httpx

CALLMEBOT_URL = "https://api.callmebot.com/whatsapp.php"
PHONE_RE = re.compile(r"^\+[1-9]\d{7,14}$")
MAX_CHARS = 1500

WhatsAppSender = Callable[[str, str, str], Awaitable[None]]   # (phone, api_key, text)


class WhatsAppError(Exception):
    pass


def normalize_phone(phone: str) -> str:
    cleaned = re.sub(r"[\s()-]", "", phone.strip())
    if cleaned.startswith("00"):
        cleaned = "+" + cleaned[2:]
    if not PHONE_RE.match(cleaned):
        raise ValueError("Enter your WhatsApp number with the country code, e.g. +919876543210")
    return cleaned


async def callmebot_send(phone: str, api_key: str, text: str) -> None:
    async with httpx.AsyncClient(timeout=30) as client:
        try:
            response = await client.get(CALLMEBOT_URL, params={"phone": phone, "text": text[:MAX_CHARS],
                                                               "apikey": api_key})
        except httpx.HTTPError as exc:
            raise WhatsAppError(f"CallMeBot not reachable: {type(exc).__name__}") from exc
    body = re.sub(r"<[^>]+>", " ", response.text)
    body = re.sub(r"\s+", " ", body).strip()
    low = body.lower()
    if response.status_code != 200 or "invalid" in low or "error" in low or "not " in low and "queued" not in low:
        raise WhatsAppError(f"CallMeBot refused the message: {body[:200] or response.status_code}")


_override: WhatsAppSender | None = None   # tests


def set_whatsapp_override(sender: WhatsAppSender | None) -> None:
    global _override
    _override = sender


async def send_whatsapp(phone: str, api_key: str, text: str) -> None:
    await (_override or callmebot_send)(phone, api_key, text)
