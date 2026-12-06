"""Fill and submit public ATS application forms with Playwright — only where it is permitted.

Hard rules
* Any CAPTCHA (reCAPTCHA incl. invisible, hCaptcha, Cloudflare Turnstile) or login wall -> stop immediately and hand
  the application to you. We never try to solve, avoid or bypass them.
* Field values come only from the AnswerResolver (verified profile + Answer Bank). Unknown required -> stop & ask.
* "Submitted" is only reported when a confirmation is actually seen after clicking submit.
* Page content is untrusted: it is only pattern-matched, never interpreted as instructions.
"""

import asyncio
import re
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from app.apply_engine.answers import COVER_LETTER_FILE, AnswerResolver, FormField, Resolution

Outcome = Literal["SUBMITTED_CONFIRMED", "SUBMITTED_UNCONFIRMED", "DRY_RUN_FILLED", "NEEDS_INPUT",
                  "BLOCKED_CAPTCHA", "BLOCKED_LOGIN", "NO_FORM", "VALIDATION_ERROR", "ERROR",
                  "ASSIST_TIMEOUT", "ASSIST_CLOSED"]

CAPTCHA_SELECTORS = [
    "iframe[src*='recaptcha']", "iframe[src*='hcaptcha']", "iframe[src*='challenges.cloudflare.com']",
    ".g-recaptcha", ".h-captcha", ".cf-turnstile", "[data-sitekey]", "script[src*='recaptcha/api']",
    "script[src*='hcaptcha.com']", "script[src*='turnstile']", "#captcha", "[id*='captcha' i]",
]
CONFIRM_RE = re.compile(
    r"thank(s| you) for (applying|your application|your interest)|application (has been |was )?(submitted|received|"
    r"sent)|we('ve| have) received your application|successfully (submitted|applied)|your application is complete",
    re.I)
CONFIRM_URL_RE = re.compile(r"(confirmation|thank|thanks|success|submitted)", re.I)
APPLY_LINK_RE = re.compile(r"^\s*(apply( now| for this (job|position|role))?|start (your )?application)\s*$", re.I)
SUBMIT_RE = re.compile(r"submit|send application|apply", re.I)
ERROR_SELECTORS = ["[aria-invalid='true']", ".error:visible", ".field-error", "[role='alert']"]

# JS: list the form's fields with labels, tagging each element so it can be found again.
_EXTRACT_JS = r"""
(form) => {
  const text = (el) => (el ? (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim() : "");
  const labelFor = (el) => {
    let t = "";
    if (el.id) { const l = form.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) t = text(l); }
    if (!t && el.closest("label")) t = text(el.closest("label"));
    if (!t && el.getAttribute("aria-label")) t = el.getAttribute("aria-label");
    if (!t && el.getAttribute("aria-labelledby")) {
      t = el.getAttribute("aria-labelledby").split(" ").map(id => text(document.getElementById(id))).join(" ");
    }
    if (!t) { const fs = el.closest("fieldset"); if (fs) t = text(fs.querySelector("legend")); }
    if (!t && el.placeholder) t = el.placeholder;
    if (!t) t = el.name || el.id || "";
    return t.slice(0, 300);
  };
  const visible = (el) => { const s = getComputedStyle(el); return s.display !== "none" && s.visibility !== "hidden"; };
  const out = []; const radios = {};
  let i = 0;
  for (const el of form.querySelectorAll("input, textarea, select")) {
    const type = (el.tagName === "SELECT") ? "select" : (el.tagName === "TEXTAREA" ? "textarea" : (el.type || "text"));
    if (["hidden", "submit", "button", "reset", "image", "password"].includes(type)) continue;
    if (type !== "file" && !visible(el)) continue;
    const label = labelFor(el);
    const required = el.required || el.getAttribute("aria-required") === "true" || /\*\s*$/.test(label);
    if (type === "radio") {
      const g = el.name || ("radio" + i);
      if (!radios[g]) {
        const fs = el.closest("fieldset"); const legend = fs ? text(fs.querySelector("legend")) : "";
        radios[g] = {key: "g_" + g, label: (legend || g).replace(/\*\s*$/, "").trim(), type: "radio",
                     required: /\*\s*$/.test(legend), options: [], name: g};
        out.push(radios[g]);
      }
      const optLabel = labelFor(el);
      el.setAttribute("data-autoapply-key", "g_" + g + "::" + optLabel);
      radios[g].options.push(optLabel);
      radios[g].required = radios[g].required || required;
      continue;
    }
    const key = "f" + (i++);
    el.setAttribute("data-autoapply-key", key);
    const options = type === "select" ? Array.from(el.options).map(o => o.text.trim()).filter(t => t && !/^select|^choose|^--/i.test(t)) : [];
    out.push({key, label: label.replace(/\*\s*$/, "").trim(), type, required, options});
  }
  return out;
}
"""


@dataclass
class FormRunResult:
    outcome: Outcome
    message: str
    fields: list[FormField] = field(default_factory=list)
    resolution: Resolution | None = None
    confirmation_text: str | None = None
    screenshot: bytes | None = None
    final_url: str | None = None
    steps: list[str] = field(default_factory=list)


def run_in_own_loop(factory: Callable[[], Awaitable[Any]]) -> Any:
    """Run an async Playwright job on a fresh event loop (Proactor on Windows), from a worker thread.

    The API server's loop may not support subprocesses (e.g. uvicorn --reload on Windows), and Playwright needs them.
    """
    loop = asyncio.ProactorEventLoop() if sys.platform == "win32" else asyncio.new_event_loop()  # type: ignore[attr-defined]
    try:
        return loop.run_until_complete(factory())
    finally:
        loop.close()


async def _has_captcha(page: Any) -> bool:
    for selector in CAPTCHA_SELECTORS:
        try:
            if await page.locator(selector).count():
                return True
        except Exception:  # noqa: BLE001 - invalid selector on some engines
            continue
    return False


async def _score(container: Any) -> int:
    return (await container.locator("input[type=file]").count()) * 5 + \
        await container.locator("input[type=email]").count() * 3 + \
        await container.locator("input, textarea, select").count()


async def _find_form(page: Any, wait_ms: int = 10_000) -> Any | None:
    try:  # single-page apps render their fields after load
        await page.wait_for_selector("input:not([type=hidden]), textarea, select", timeout=wait_ms)
    except Exception:  # noqa: BLE001
        pass
    forms = page.locator("form")
    best, best_score = None, -1
    for i in range(await forms.count()):
        form = forms.nth(i)
        score = await _score(form)
        if score > best_score:
            best, best_score = form, score
    if best_score >= 3:
        return best
    # Forms built without a <form> element (e.g. Ashby): use the page if it clearly holds an application form.
    body = page.locator("body")
    if await body.locator("input[type=file]").count() and await _score(body) >= 6:
        return body
    return None


async def _open_form(page: Any, steps: list[str]) -> Any | None:
    # Short first look: many job pages only show an "Apply" link; don't wait long for fields that aren't there.
    form = await _find_form(page, wait_ms=3_000)
    if form is not None:
        return form
    links = page.get_by_role("link", name=APPLY_LINK_RE).or_(page.get_by_role("button", name=APPLY_LINK_RE))
    if await links.count():
        steps.append("Clicked the 'Apply' button to open the form")
        await links.first.click()
        await page.wait_for_load_state("domcontentloaded")
        await page.wait_for_timeout(800)
        return await _find_form(page)
    return None


async def _fill(form: Any, resolution: Resolution, resume_path: Path | None, lenient: bool = False) -> int:
    filled = 0
    for fill in resolution.fills:
        try:
            await _fill_one(form, fill, resolution.cover_letter_file if fill.value == COVER_LETTER_FILE
                            else resume_path)
            filled += 1
        except Exception:  # noqa: BLE001
            if not lenient:
                raise
    return filled


async def _fill_one(form: Any, fill: Any, resume_path: Path | None) -> None:
    if fill.key.startswith("g_"):  # radio group: check the option whose label is the answer
        await form.locator(f'[data-autoapply-key="{fill.key}::{fill.value}"]').check()
        return
    el = form.locator(f'[data-autoapply-key="{fill.key}"]')
    kind = await el.evaluate("e => e.tagName === 'SELECT' ? 'select' : (e.type || 'text')")
    if kind == "file":
        if resume_path is not None:
            await el.set_input_files(str(resume_path))
    elif kind == "select":
        await el.select_option(label=fill.value)
    elif kind == "checkbox":
        if fill.value.lower() in ("yes", "true", "1"):
            await el.check()
    else:
        await el.fill(fill.value)


async def _page_text(page: Any) -> str:
    try:
        return await page.inner_text("body", timeout=3000)
    except Exception:  # noqa: BLE001
        return ""


async def apply_via_form(url: str, resolver: AnswerResolver, resume_path: Path | None, *, dry_run: bool,
                         headless: bool = True, page_timeout: float = 45, confirm_timeout: float = 20) -> FormRunResult:
    from playwright.async_api import Error as PlaywrightError
    from playwright.async_api import async_playwright

    steps: list[str] = []
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=headless)
        context = await browser.new_context(accept_downloads=False)
        page = await context.new_page()
        page.set_default_timeout(page_timeout * 1000)

        async def shot() -> bytes | None:
            try:
                return await page.screenshot(full_page=True)
            except PlaywrightError:
                return None

        try:
            await page.goto(url, wait_until="domcontentloaded")
            await page.wait_for_timeout(500)
            steps.append(f"Opened {page.url}")
            if await page.locator("input[type=password]").count():
                return FormRunResult("BLOCKED_LOGIN", "The site asks you to sign in: apply manually",
                                     screenshot=await shot(), final_url=page.url, steps=steps)
            form = await _open_form(page, steps)
            if await _has_captcha(page):
                return FormRunResult("BLOCKED_CAPTCHA", "A CAPTCHA protects this form: please apply manually",
                                     screenshot=await shot(), final_url=page.url, steps=steps)
            if form is None:
                return FormRunResult("NO_FORM", "No application form found on the page", screenshot=await shot(),
                                     final_url=page.url, steps=steps)

            fields = [FormField(**{k: v for k, v in f.items() if k in ("key", "label", "type", "required", "options")})
                      for f in await form.evaluate(_EXTRACT_JS)]
            steps.append(f"Found {len(fields)} fields")
            resolution = resolver.resolve(fields)
            if resolution.pending and (n := await resolver.answer_with_ai(resolution)):
                steps.append(f"Answered {n} open question(s) from your verified profile with AI")
            if resolution.pending:
                return FormRunResult("NEEDS_INPUT", f"{len(resolution.pending)} required question(s) need your answer",
                                     fields=fields, resolution=resolution, screenshot=await shot(),
                                     final_url=page.url, steps=steps)

            await _fill(form, resolution, resume_path)
            steps.append(f"Filled {len(resolution.fills)} fields")
            if await _has_captcha(page):
                return FormRunResult("BLOCKED_CAPTCHA", "A CAPTCHA appeared: please apply manually", fields=fields,
                                     resolution=resolution, screenshot=await shot(), final_url=page.url, steps=steps)
            if dry_run:
                return FormRunResult("DRY_RUN_FILLED", "Dry run: form filled, NOT submitted", fields=fields,
                                     resolution=resolution, screenshot=await shot(), final_url=page.url, steps=steps)

            start_url = page.url
            submit = form.locator("button[type=submit], input[type=submit]")
            if not await submit.count():
                submit = form.get_by_role("button", name=SUBMIT_RE)
            if not await submit.count():
                return FormRunResult("NO_FORM", "No submit button found", fields=fields, resolution=resolution,
                                     screenshot=await shot(), final_url=page.url, steps=steps)
            await submit.first.click()
            steps.append("Clicked submit")

            deadline = asyncio.get_running_loop().time() + confirm_timeout
            while asyncio.get_running_loop().time() < deadline:
                await page.wait_for_timeout(500)
                body = await _page_text(page)
                if m := CONFIRM_RE.search(body):
                    snippet = body[max(0, m.start() - 80): m.end() + 120].strip()
                    return FormRunResult("SUBMITTED_CONFIRMED", "Application submitted and confirmed", fields=fields,
                                         resolution=resolution, confirmation_text=snippet[:900],
                                         screenshot=await shot(), final_url=page.url, steps=steps)
                if page.url != start_url and CONFIRM_URL_RE.search(page.url):
                    return FormRunResult("SUBMITTED_CONFIRMED", "Confirmation page reached", fields=fields,
                                         resolution=resolution, confirmation_text=f"Redirected to {page.url}",
                                         screenshot=await shot(), final_url=page.url, steps=steps)
                if await _has_captcha(page):
                    return FormRunResult("BLOCKED_CAPTCHA", "A CAPTCHA appeared after submit: finish manually",
                                         fields=fields, resolution=resolution, screenshot=await shot(),
                                         final_url=page.url, steps=steps)
                for selector in ERROR_SELECTORS:
                    if page.url == start_url and await page.locator(selector).count():
                        errors = await _page_text(page)
                        return FormRunResult("VALIDATION_ERROR", "The form reported errors; nothing was submitted",
                                             fields=fields, resolution=resolution, screenshot=await shot(),
                                             final_url=page.url, steps=steps + [errors[:300]])
            return FormRunResult("SUBMITTED_UNCONFIRMED", "Submitted, but no confirmation was shown: please check",
                                 fields=fields, resolution=resolution, screenshot=await shot(), final_url=page.url,
                                 steps=steps)
        except PlaywrightError as exc:
            return FormRunResult("ERROR", f"Browser error: {str(exc).splitlines()[0][:300]}",
                                 screenshot=await shot(), final_url=page.url, steps=steps)
        finally:
            await context.close()
            await browser.close()


async def assist_via_form(url: str, resolver: AnswerResolver, resume_path: Path | None, *, headless: bool = False,
                          wait_seconds: float = 600, page_timeout: float = 45) -> FormRunResult:
    """User-assisted apply: open a visible browser, pre-fill what we can from verified data, then wait.

    YOU solve any CAPTCHA, complete the remaining fields and click submit. We never click submit here; we only
    watch for the site's confirmation so the application can be recorded with proof.
    """
    from playwright.async_api import Error as PlaywrightError
    from playwright.async_api import async_playwright

    steps: list[str] = []
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=headless)
        context = await browser.new_context(accept_downloads=False)
        page = await context.new_page()
        page.set_default_timeout(page_timeout * 1000)

        async def shot() -> bytes | None:
            try:
                return await page.screenshot(full_page=True)
            except PlaywrightError:
                return None

        try:
            await page.goto(url, wait_until="domcontentloaded")
            steps.append(f"Opened {page.url} for you")
            form = await _open_form(page, steps)
            fields: list[FormField] = []
            resolution: Resolution | None = None
            if form is not None:
                fields = [FormField(**{k: v for k, v in f.items() if k in ("key", "label", "type", "required",
                                                                             "options")})
                          for f in await form.evaluate(_EXTRACT_JS)]
                resolution = resolver.resolve(fields)
                if resolution.pending:
                    await resolver.answer_with_ai(resolution)
                filled = await _fill(form, resolution, resume_path, lenient=True)
                steps.append(f"Pre-filled {filled} of {len(fields)} fields; please complete the rest and submit")
                if await _has_captcha(page):
                    steps.append("This form has a CAPTCHA: please complete it yourself")
            else:
                steps.append("No form detected automatically: please complete the application in the window")

            deadline = asyncio.get_running_loop().time() + wait_seconds
            while asyncio.get_running_loop().time() < deadline:
                if page.is_closed():
                    return FormRunResult("ASSIST_CLOSED", "The window was closed before a confirmation appeared",
                                         fields=fields, resolution=resolution, steps=steps)
                await page.wait_for_timeout(1000)
                body = await _page_text(page)
                if m := CONFIRM_RE.search(body):
                    snippet = body[max(0, m.start() - 80): m.end() + 120].strip()
                    return FormRunResult("SUBMITTED_CONFIRMED", "You submitted it; the site confirmed", fields=fields,
                                         resolution=resolution, confirmation_text=snippet[:900],
                                         screenshot=await shot(), final_url=page.url, steps=steps)
            return FormRunResult("ASSIST_TIMEOUT", "No confirmation seen before the time ran out", fields=fields,
                                 resolution=resolution, screenshot=await shot(), final_url=page.url, steps=steps)
        except PlaywrightError as exc:
            if page.is_closed():
                return FormRunResult("ASSIST_CLOSED", "The window was closed", steps=steps)
            return FormRunResult("ERROR", f"Browser error: {str(exc).splitlines()[0][:300]}", steps=steps)
        finally:
            await context.close()
            await browser.close()


async def inspect_form(url: str, *, headless: bool = True, page_timeout: float = 45) -> dict[str, Any]:
    """Read-only: open a page, report CAPTCHA/login/form fields. Fills and submits nothing."""
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=headless)
        page = await browser.new_page()
        page.set_default_timeout(page_timeout * 1000)
        try:
            await page.goto(url, wait_until="domcontentloaded")
            await page.wait_for_timeout(1500)
            steps: list[str] = []
            login = bool(await page.locator("input[type=password]").count())
            form = None if login else await _open_form(page, steps)
            captcha = await _has_captcha(page)
            fields = await form.evaluate(_EXTRACT_JS) if form is not None else []
            return {"url": page.url, "login_wall": login, "captcha": captcha, "form_found": form is not None,
                    "fields": [{k: f[k] for k in ("label", "type", "required")} for f in fields], "steps": steps}
        finally:
            await browser.close()
