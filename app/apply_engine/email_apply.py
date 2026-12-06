"""Email applications ("send your CV to jobs@company.com"), sent from your own mail account.

The message uses only verified profile facts and attaches your original resume unchanged. Success means your
mail server accepted the message: that is reported as EMAIL_SENT, not as an employer confirmation.
"""

import re
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr, make_msgid


@dataclass
class SmtpAccess:
    host: str
    port: int
    security: str          # SSL / STARTTLS
    username: str
    password: str


@dataclass
class EmailDraft:
    to: str
    subject: str
    body: str
    from_addr: str
    from_name: str
    reply_to: str | None
    attachment_name: str
    attachment_type: str
    attachment: bytes


def compose(*, to: str, job_title: str, company: str, facts: dict[str, str], matched_skills: list[str],
            from_addr: str, resume_name: str, resume_type: str, resume_bytes: bytes,
            body: str | None = None) -> EmailDraft:
    """Build the application email. `body` (the job's cover letter) replaces the short default text."""
    name = facts.get("full_name", "")
    if body:
        if not re.search(r"resume|cv", body, re.I):
            body += "\n\nMy resume is attached."
        return EmailDraft(
            to=to, subject=f"Application: {job_title} - {name}".strip(" -"), body=body.strip(), from_addr=from_addr,
            from_name=name, reply_to=facts.get("email"), attachment_name=resume_name, attachment_type=resume_type,
            attachment=resume_bytes,
        )
    lines = [f"Dear {company} hiring team,", "",
             f"I would like to apply for the {job_title} position."]
    about = []
    if facts.get("current_title") and facts.get("current_company"):
        about.append(f"I currently work as {facts['current_title']} at {facts['current_company']}")
    elif facts.get("current_title"):
        about.append(f"I currently work as {facts['current_title']}")
    if facts.get("years_experience"):
        about.append(f"with {facts['years_experience']} years of experience")
    if about:
        lines.append(" ".join(about) + ".")
    if matched_skills:
        lines.append("Relevant skills: " + ", ".join(matched_skills[:10]) + ".")
    lines += ["", "My resume is attached."]
    contact = [facts[k] for k in ("phone", "linkedin", "github", "portfolio") if facts.get(k)]
    lines += ["", "Best regards,", name, *contact, facts.get("email", "")]
    return EmailDraft(
        to=to, subject=f"Application: {job_title} - {name}".strip(" -"), body="\n".join(lines).strip(),
        from_addr=from_addr, from_name=name, reply_to=facts.get("email"), attachment_name=resume_name,
        attachment_type=resume_type, attachment=resume_bytes,
    )


def build_message(draft: EmailDraft) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = formataddr((draft.from_name, draft.from_addr))
    msg["To"] = draft.to
    msg["Subject"] = draft.subject
    msg["Message-ID"] = make_msgid()
    if draft.reply_to and draft.reply_to.lower() != draft.from_addr.lower():
        msg["Reply-To"] = draft.reply_to
    msg.set_content(draft.body)
    maintype, _, subtype = draft.attachment_type.partition("/")
    msg.add_attachment(draft.attachment, maintype=maintype, subtype=subtype, filename=draft.attachment_name)
    return msg


def send(access: SmtpAccess, draft: EmailDraft) -> str:
    """Send synchronously (call via a thread). Returns the Message-ID. Raises on any SMTP failure."""
    msg = build_message(draft)
    context = ssl.create_default_context()
    if access.security == "STARTTLS":
        with smtplib.SMTP(access.host, access.port, timeout=30) as server:
            server.starttls(context=context)
            server.login(access.username, access.password)
            server.send_message(msg)
    else:
        with smtplib.SMTP_SSL(access.host, access.port, context=context, timeout=30) as server:
            server.login(access.username, access.password)
            server.send_message(msg)
    return str(msg["Message-ID"])
