"""A tiny local web server with ATS-like application forms, so the browser engine can be tested for real
without touching any real job site."""

import email
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

FIELDS = """
<label for="first_name">First Name *</label><input id="first_name" name="first_name" required>
<label for="last_name">Last Name *</label><input id="last_name" name="last_name" required>
<label for="email">Email *</label><input id="email" name="email" type="email" required>
<label for="phone">Phone</label><input id="phone" name="phone" type="tel">
<label for="resume">Resume/CV *</label><input id="resume" name="resume" type="file" required>
<label for="linkedin">LinkedIn Profile</label><input id="linkedin" name="linkedin">
<label for="auth">Are you legally authorized to work in India? *</label>
<select id="auth" name="auth" required><option value="">Select...</option><option>Yes</option><option>No</option></select>
<label for="gender">Gender</label>
<select id="gender" name="gender"><option value="">Select...</option><option>Male</option><option>Female</option>
<option>Decline to self-identify</option></select>
<fieldset><legend>Willing to relocate? *</legend>
<label><input type="radio" name="relocate" value="yes" required>Yes</label>
<label><input type="radio" name="relocate" value="no">No</label></fieldset>
"""


def page(body: str) -> str:
    return f"<!doctype html><html><head><title>Job</title></head><body><h1>Backend Engineer</h1>{body}</body></html>"


def form(action: str = "/submit", extra: str = "", attrs: str = "") -> str:
    return (f'<form id="application-form" action="{action}" method="post" enctype="multipart/form-data" {attrs}>'
            f'{FIELDS}{extra}<button type="submit">Submit application</button></form>')


def combobox(cid: str, label: str, options: list[str], search: bool = False) -> str:
    """A custom dropdown like Greenhouse's (React-select): a role=combobox text input + a listbox shown on click,
    an aria-hidden required helper input, and the chosen value posted in a hidden field. With search=True the
    options only appear after typing (like a "School" or "City" search)."""
    opts = ",".join(f'"{o}"' for o in options)
    return (f'<div class="field"><label id="{cid}-label" for="{cid}">{label}*</label>'
            f'<input id="{cid}" role="combobox" aria-required="true" aria-controls="{cid}-lb" '
            f'aria-labelledby="{cid}-label" autocomplete="off">'
            f'<input required tabindex="-1" aria-hidden="true" class="requiredInput" value="">'
            f'<input type="hidden" name="{cid}"><div id="{cid}-lb" role="listbox"></div>'
            f'<script>comboBox("{cid}", [{opts}], {str(search).lower()});</script></div>')


COMBO_JS = """<script>
function comboBox(id, options, search) {
  const el = document.getElementById(id), lb = document.getElementById(id + "-lb");
  const show = () => {
    const q = el.value.toLowerCase();
    const list = search && !q ? [] : options.filter(o => o.toLowerCase().includes(q) || !q);
    lb.innerHTML = "";
    for (const o of list) {
      const d = document.createElement("div"); d.setAttribute("role", "option"); d.textContent = o;
      d.onclick = () => { el.value = o; document.getElementsByName(id)[0].value = o;
                          el.nextElementSibling.value = o; lb.innerHTML = ""; };
      lb.appendChild(d);
    }
  };
  el.addEventListener("click", show); el.addEventListener("input", show);
  el.addEventListener("keydown", e => { if (e.key === "Escape") lb.innerHTML = ""; });
}
</script>"""

GREENHOUSE = COMBO_JS + (
    '<form id="application-form" action="/submit" method="post" enctype="multipart/form-data">'
    '<label for="first_name">First Name*</label><input id="first_name" name="first_name" aria-required="true">'
    '<label for="last_name">Last Name*</label><input id="last_name" name="last_name" aria-required="true">'
    '<label for="email">Email*</label><input id="email" name="email" aria-required="true">'
    '<fieldset><legend>Phone</legend>'
    + combobox("country", "Country", ["India", "Indonesia", "United States"]) +
    '<input type="search" aria-label="Search" style="width:0;height:0;border:0;padding:0">'
    '<label for="phone">Phone*</label><input id="phone" name="phone" type="tel" aria-required="true"></fieldset>'
    '<div role="group" aria-labelledby="upload-label-resume"><div id="upload-label-resume">Resume/CV</div>'
    '<button type="button">Attach</button><label for="resume">Attach</label>'
    '<input id="resume" name="resume" type="file" style="position:absolute;width:1px;height:1px"></div>'
    + combobox("school", "School", ["Indian Institute of Technology Delhi", "Delhi University"], search=True)
    + combobox("degree", "Degree", ["Bachelor's Degree", "Master's Degree"]) +
    '<label for="employer">Who is your current or previous employer?*</label>'
    '<input id="employer" name="employer" aria-required="true">'
    '<label for="grad">Year of graduation*</label><input id="grad" name="grad" aria-required="true">'
    '<fieldset><legend>Please select the country or countries you anticipate working in. *</legend>'
    '<label><input type="checkbox" name="countries[]" value="Brazil">Brazil</label>'
    '<label><input type="checkbox" name="countries[]" value="India">India</label>'
    '<label><input type="checkbox" name="countries[]" value="Singapore">Singapore</label></fieldset>'
    '<label for="nda">Please review the NDA and indicate your agreement by typing your full name below*</label>'
    '<input id="nda" name="nda" aria-required="true">'
    + combobox("privacy", "I acknowledge that I have read the Candidate Privacy Notice", ["Acknowledge"]) +
    '<button type="submit">Submit application</button></form>')

PAGES = {
    "/form": page(form()),
    "/greenhouse": page(GREENHOUSE),
    # The same form protected by reCAPTCHA Enterprise: only its script tag is there when the form renders.
    "/greenhouse-captcha": page(GREENHOUSE + '<script src="/recaptcha/enterprise.js?render=test"></script>'),
    # A company careers page: a job search box is not an application form (e.g. stripe.com/careers/search).
    "/careers-search": page('<form action="/search" method="get"><input name="q" placeholder="Search jobs"><select name="team"><option>All teams</option></select><button type="submit">Search</button></form><p>Backend Engineer</p>'),
    "/careers-search-apply": page('<form action="/search" method="get"><input name="q" placeholder="Search jobs"><select name="team"><option>All teams</option></select><button type="submit">Search</button></form><a href="/form">Apply now</a>'),
    "/job": page('<p>Great role.</p><a href="/form">Apply now</a>'),
    "/captcha": page(form(extra='<div class="g-recaptcha" data-sitekey="test-key"></div>')),
    "/login": page('<form action="/login"><label>Email<input name="u"></label>'
                   '<label>Password<input type="password" name="p"></label><button>Sign in</button></form>'),
    "/question": page(form(extra='<label for="why">Why do you want to join us? *</label>'
                                 '<textarea id="why" name="why" required></textarea>')),
    "/silent-form": page(form(action="/silent")),
    # A person completes the CAPTCHA and submits a few seconds later (simulated by a timer).
    "/assist-user": page(form(extra='<div class="g-recaptcha" data-sitekey="test-key"></div>')
                         + "<script>setTimeout(() => document.forms[0].submit(), 4000)</script>"),
    # Fields rendered without a <form> element, like Ashby's application page.
    "/spa": page('<div id="app"><label for="n">Full name *</label><input id="n" required>'
                 '<label for="e">Email *</label><input id="e" type="email" required>'
                 '<label for="r">Resume *</label><input id="r" type="file" required>'
                 '<label for="p">Phone</label><input id="p" type="tel"><button>Submit Application</button></div>'),
    "/validation": page(form(attrs='onsubmit="event.preventDefault(); document.getElementById(\'email\')'
                                   '.setAttribute(\'aria-invalid\', \'true\'); document.body.insertAdjacentHTML('
                                   '\'beforeend\', \'<div role=alert>Email is invalid</div>\')"')),
}


class FormServer:
    def __init__(self) -> None:
        self.submissions: list[dict[str, Any]] = []
        server_self = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:  # silence
                pass

            def _send(self, html: str, code: int = 200) -> None:
                data = html.encode()
                self.send_response(code)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/robots.txt":
                    return self._send("User-agent: *\nAllow: /\n")
                html = PAGES.get(self.path.split("?")[0])
                self._send(html or "not found", 200 if html else 404)

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", 0))
                raw = self.rfile.read(length)
                msg = email.message_from_bytes(
                    f"Content-Type: {self.headers['Content-Type']}\r\n\r\n".encode() + raw)
                fields: dict[str, Any] = {}
                for part in msg.walk() if msg.is_multipart() else []:
                    name = part.get_param("name", header="content-disposition")
                    if not name:
                        continue
                    filename = part.get_filename()
                    payload = part.get_payload(decode=True) or b""
                    value = {"filename": filename, "bytes": payload} if filename else payload.decode()
                    if name.endswith("[]"):                       # checkbox group: every ticked value
                        fields.setdefault(name, []).append(value)
                    else:
                        fields[name] = value
                server_self.submissions.append({"path": self.path, "fields": fields})
                if self.path == "/submit":
                    return self._send(page("<h2>Thank you for applying!</h2><p>We will be in touch.</p>"))
                return self._send(page("<p>Processing...</p>"))

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self) -> "FormServer":
        self.thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
