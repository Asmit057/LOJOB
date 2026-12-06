"""Starter list of companies with public ATS boards that have India-based and/or remote roles.

Checked against the live public APIs on 2026-11-28. Boards change: if one stops working, discovery marks it
NOT_FOUND and keeps going. Add or remove companies freely via /api/v1/companies.
"""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import TrackedCompany

SEED_COMPANIES: list[tuple[str, str, str]] = [
    # (company name, ats_type, board token)
    ("GitLab", "greenhouse", "gitlab"),
    ("Stripe", "greenhouse", "stripe"),
    ("Databricks", "greenhouse", "databricks"),
    ("MongoDB", "greenhouse", "mongodb"),
    ("Coinbase", "greenhouse", "coinbase"),
    ("Zscaler", "greenhouse", "zscaler"),
    ("Okta", "greenhouse", "okta"),
    ("Twilio", "greenhouse", "twilio"),
    ("Rubrik", "greenhouse", "rubrik"),
    ("Airbnb", "greenhouse", "airbnb"),
    ("Elastic", "greenhouse", "elastic"),
    ("Groww", "greenhouse", "groww"),
    ("HackerRank", "greenhouse", "hackerrank"),
    ("Druva", "greenhouse", "druva"),
    ("CRED", "lever", "cred"),
    ("Zeta", "lever", "zeta"),
    ("Paytm", "lever", "paytm"),
    ("MindTickle", "lever", "mindtickle"),
    ("OpenAI", "ashby", "openai"),
    ("Notion", "ashby", "notion"),
    ("Ramp", "ashby", "ramp"),
    ("Linear", "ashby", "linear"),
    ("Supabase", "ashby", "supabase"),
    ("Replit", "ashby", "replit"),
    ("Perplexity", "ashby", "perplexity"),
    ("Cursor", "ashby", "cursor"),
    ("PostHog", "ashby", "posthog"),
    ("Freshworks", "smartrecruiters", "Freshworks"),
    ("ServiceNow", "smartrecruiters", "ServiceNow"),
    ("Bosch", "smartrecruiters", "BoschGroup"),
    ("Experian", "smartrecruiters", "Experian"),
    ("Hugging Face", "workable", "huggingface"),
    ("Netguru", "workable", "netguru"),
    # Workday (checked 2026-12-06): found automatically, you apply yourself (Workday needs an account per employer).
    ("NVIDIA", "workday", "nvidia.wd5/NVIDIAExternalCareerSite"),
    ("Salesforce", "workday", "salesforce.wd12/External_Career_Site"),
    ("Cisco", "workday", "cisco.wd5/Cisco_Careers"),
    ("Intel", "workday", "intel.wd1/External"),
    ("Adobe", "workday", "adobe.wd5/external_experienced"),
    ("Mastercard", "workday", "mastercard.wd1/CorporateCareers"),
    ("HP", "workday", "hp.wd5/ExternalCareerSite"),
    ("PayPal", "workday", "paypal.wd1/jobs"),
]


async def seed_companies(db: AsyncSession, user_id: uuid.UUID) -> int:
    existing = {(c.ats_type, (c.board_token or "").lower()) for c in (await db.scalars(
        select(TrackedCompany).where(TrackedCompany.user_id == user_id))).all()}
    added = 0
    for name, ats, token in SEED_COMPANIES:
        if (ats, token.lower()) not in existing:
            db.add(TrackedCompany(user_id=user_id, name=name, ats_type=ats, board_token=token, is_seeded=True))
            added += 1
    return added
