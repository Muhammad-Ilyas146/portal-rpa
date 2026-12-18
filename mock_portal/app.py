"""A mock supplier portal with the problems real ones have.

"Lumen Freight Supplier Portal" (fictional) is where a supplier must type in every invoice by
hand: there is no API. It is server-rendered HTML with a bit of JavaScript, and it misbehaves the
way such portals do. Every misbehaviour is switchable and seeded, so a run can be reproduced:

  slow pages            responses delayed at random
  maintenance modal     a full-screen notice that blocks clicks until acknowledged
  500 before commit     the submit fails and nothing is saved
  500 after commit      the submit IS saved, but the browser gets an error page. A bot that
                        simply retries creates a duplicate invoice.
  session expiry        the session ends after N requests; the draft is lost
  random element IDs    every input gets a new id on each page load, so id selectors break

Also realistic: a CSRF token on every form, a purchase-order dropdown that loads asynchronously,
line-item rows added with JavaScript, a required PDF upload, a DD/MM/YYYY date field, and
server-side validation messages.

Test-only endpoints under /__test__ reset the state, set the faults and expose what was saved.
"""

import html
import random
import secrets
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

USERS = {"acme-billing": ("Acme Industrial Supplies", "correct-horse-battery")}
PURCHASE_ORDERS = {
    "Acme Industrial Supplies": [f"PO-{n}" for n in range(4500, 4530)],
}
PAGE_SIZE = 20


@dataclass
class Faults:
    seed: int = 0
    p_slow: float = 0.0
    slow_max_s: float = 1.0
    p_modal: float = 0.0
    p_500_before: float = 0.0
    p_500_after: float = 0.0
    session_max_requests: int = 0  # 0 = never expires
    po_delay_s: float = 0.4


@dataclass
class Session:
    user: str
    vendor: str
    csrf: str = field(default_factory=lambda: secrets.token_urlsafe(16))
    requests: int = 0
    draft: dict = field(default_factory=dict)


@dataclass
class Submission:
    confirmation: str
    vendor: str
    invoice_number: str
    po_number: str
    invoice_date: str
    currency: str
    lines: list[dict]
    tax: str
    total: str
    pdf_name: str
    pdf_bytes: int
    submitted_at: str


class PortalState:
    def __init__(self):
        self.lock = threading.Lock()
        self.reset(Faults())

    def reset(self, faults: Faults) -> None:
        self.faults = faults
        self.rng = random.Random(faults.seed)
        self.sessions: dict[str, Session] = {}
        self.submissions: list[Submission] = []
        self.counter = 0
        self.stats = {
            "requests": 0,
            "errors_before": 0,
            "errors_after": 0,
            "modals": 0,
            "expired_sessions": 0,
            "slow": 0,
        }

    def roll(self, p: float) -> bool:
        with self.lock:
            return p > 0 and self.rng.random() < p


state = PortalState()
app = FastAPI(title="Lumen Freight Supplier Portal (mock)", docs_url=None, redoc_url=None)


# ------------------------------------------------------------------------------------------
# HTML helpers
# ------------------------------------------------------------------------------------------

CSS = """
body{font-family:Arial,sans-serif;margin:0;background:#eef1f4;color:#222}
header{background:#123f6b;color:#fff;padding:10px 24px} header a{color:#fff;margin-right:16px}
main{max-width:860px;margin:24px auto;background:#fff;padding:24px;border:1px solid #ccd}
label{display:block;margin-top:12px;font-weight:bold} input,select{padding:6px;width:280px}
table{border-collapse:collapse;width:100%} td,th{border:1px solid #ccd;padding:6px}
.error{background:#fde8e8;border:1px solid #c33;padding:10px;margin-bottom:12px}
.ok{background:#e6f6e6;border:1px solid #393;padding:10px}
#overlay{position:fixed;inset:0;background:rgba(0,0,0,.55);display:flex;align-items:center;
justify-content:center} #overlay div{background:#fff;padding:24px;max-width:420px}
button{margin-top:16px;padding:8px 18px}
"""


def esc(v) -> str:
    return html.escape(str(v), quote=True)


def fid() -> str:
    # A new random id on every render: selectors like #invoice_number break, labels don't.
    return "f" + secrets.token_hex(4)


def field_html(label: str, name: str, value: str = "", type_: str = "text", extra: str = "") -> str:
    i = fid()
    return (
        f'<label for="{i}">{esc(label)}</label>'
        f'<input id="{i}" name="{name}" type="{type_}" value="{esc(value)}" {extra}>'
    )


def page(title: str, body: str, session: Session | None = None, status: int = 200) -> HTMLResponse:
    nav = ""
    if session:
        nav = (
            '<a href="/">Dashboard</a><a href="/invoices/new">Submit invoice</a>'
            '<a href="/invoices">Submitted invoices</a>'
            f'<span style="float:right">{esc(session.vendor)} · <a href="/logout">Log out</a>'
            "</span>"
        )
    modal = ""
    if session and state.roll(state.faults.p_modal):
        state.stats["modals"] += 1
        modal = (
            '<div id="overlay"><div role="dialog" aria-label="Maintenance notice">'
            "<h2>Scheduled maintenance</h2><p>The portal will be unavailable on Sunday "
            "02:00-04:00. Please save your work.</p>"
            "<button onclick=\"document.getElementById('overlay').remove()\">Acknowledge"
            "</button></div></div>"
        )
    return HTMLResponse(
        f"<!doctype html><html><head><title>{esc(title)} - Supplier Portal</title>"
        f"<style>{CSS}</style></head><body><header><b>Lumen Freight Supplier Portal</b> "
        f"{nav}</header><main><h1>{esc(title)}</h1>{body}</main>{modal}</body></html>",
        status_code=status,
    )


def error_box(errors: list[str]) -> str:
    if not errors:
        return ""
    items = "".join(f"<li>{esc(e)}</li>" for e in errors)
    return (
        '<div class="error" role="alert"><b>Please correct the following:</b>'
        f"<ul>{items}</ul></div>"
    )


def csrf_input(s: Session) -> str:
    return f'<input type="hidden" name="csrf" value="{s.csrf}">'


# ------------------------------------------------------------------------------------------
# Middleware: slowness, session accounting
# ------------------------------------------------------------------------------------------


@app.middleware("http")
async def faults_middleware(request: Request, call_next):
    if request.url.path.startswith("/__test__"):
        return await call_next(request)
    state.stats["requests"] += 1
    if state.roll(state.faults.p_slow):
        state.stats["slow"] += 1
        with state.lock:
            delay = state.rng.uniform(0.1, state.faults.slow_max_s)
        time.sleep(delay)  # sync sleep: simulates a slow, single-threaded legacy backend
    return await call_next(request)


def current_session(request: Request) -> Session | None:
    token = request.cookies.get("portal_session")
    s = state.sessions.get(token or "")
    if s is None:
        return None
    s.requests += 1
    limit = state.faults.session_max_requests
    if limit and s.requests > limit:
        state.sessions.pop(token, None)
        state.stats["expired_sessions"] += 1
        return None
    return s


def to_login(expired: bool = True) -> RedirectResponse:
    return RedirectResponse("/login?expired=1" if expired else "/login", status_code=303)


# ------------------------------------------------------------------------------------------
# Login
# ------------------------------------------------------------------------------------------


@app.get("/login")
def login_form(expired: int = 0, error: int = 0):
    notice = ""
    if expired:
        notice = (
            '<div class="error" role="alert">Your session has expired. Please log in again.</div>'
        )
    if error:
        notice = '<div class="error" role="alert">Invalid username or password.</div>'
    body = (
        f"{notice}<form method=post action=/login>"
        f"{field_html('Username', 'username')}"
        f"{field_html('Password', 'password', type_='password')}"
        "<button type=submit>Log in</button></form>"
    )
    return page("Log in", body)


@app.post("/login")
def login(username: str = Form(""), password: str = Form("")):
    user = USERS.get(username)
    if not user or not secrets.compare_digest(user[1], password):
        return RedirectResponse("/login?error=1", status_code=303)
    token = secrets.token_urlsafe(24)
    state.sessions[token] = Session(user=username, vendor=user[0])
    resp = RedirectResponse("/", status_code=303)
    resp.set_cookie("portal_session", token, httponly=True, samesite="lax")
    return resp


@app.get("/logout")
def logout(request: Request):
    state.sessions.pop(request.cookies.get("portal_session", ""), None)
    return to_login(expired=False)


@app.get("/")
def dashboard(request: Request):
    s = current_session(request)
    if not s:
        return to_login()
    mine = [x for x in state.submissions if x.vendor == s.vendor]
    body = (
        f"<p>Welcome, {esc(s.vendor)}.</p><p>{len(mine)} invoices submitted.</p>"
        '<p><a href="/invoices/new">Submit a new invoice</a></p>'
    )
    return page("Dashboard", body, s)


# ------------------------------------------------------------------------------------------
# Step 1: header details (PO dropdown loads asynchronously)
# ------------------------------------------------------------------------------------------


@app.get("/api/purchase-orders")
def purchase_orders(request: Request):
    s = current_session(request)
    if not s:
        return JSONResponse({"error": "session expired"}, status_code=401)
    time.sleep(state.faults.po_delay_s)
    return {"purchase_orders": PURCHASE_ORDERS.get(s.vendor, [])}


def step1_html(s: Session, errors: list[str], d: dict) -> HTMLResponse:
    po_id, cur_id = fid(), fid()
    body = (
        f"{error_box(errors)}<p>Step 1 of 3: Invoice details</p>"
        f"<form method=post action=/invoices/new/details>{csrf_input(s)}"
        f'<label for="{po_id}">Purchase order</label>'
        f'<select id="{po_id}" name="po_number" data-selected="{esc(d.get("po_number", ""))}">'
        '<option value="">Loading purchase orders...</option></select>'
        f"{field_html('Invoice number', 'invoice_number', d.get('invoice_number', ''))}"
        f"{field_html('Invoice date (DD/MM/YYYY)', 'invoice_date', d.get('invoice_date', ''))}"
        f'<label for="{cur_id}">Currency</label><select id="{cur_id}" name="currency">'
        + "".join(
            f"<option{' selected' if c == d.get('currency', 'USD') else ''}>{c}</option>"
            for c in ("USD", "EUR", "GBP", "PKR")
        )
        + "</select><br><button type=submit>Next</button></form>"
        f"""<script>
        fetch('/api/purchase-orders').then(r => r.json()).then(data => {{
          const sel = document.getElementById('{po_id}');
          sel.innerHTML = '<option value="">Select a purchase order</option>' +
            (data.purchase_orders || []).map(p => `<option>${{p}}</option>`).join('');
          if (sel.dataset.selected) sel.value = sel.dataset.selected;
        }});
        </script>"""
    )
    return page("Submit invoice", body, s)


@app.get("/invoices/new")
def new_invoice(request: Request):
    s = current_session(request)
    if not s:
        return to_login()
    s.draft = {}
    return step1_html(s, [], {})


@app.post("/invoices/new/details")
def save_details(
    request: Request,
    csrf: str = Form(""),
    po_number: str = Form(""),
    invoice_number: str = Form(""),
    invoice_date: str = Form(""),
    currency: str = Form("USD"),
):
    s = current_session(request)
    if not s:
        return to_login()
    if csrf != s.csrf:
        return page("Error", error_box(["Your form has expired. Please start again."]), s, 400)
    d = {
        "po_number": po_number,
        "invoice_number": invoice_number.strip(),
        "invoice_date": invoice_date.strip(),
        "currency": currency,
    }
    errors = []
    if po_number not in PURCHASE_ORDERS.get(s.vendor, []):
        errors.append("Select a valid purchase order.")
    if not d["invoice_number"]:
        errors.append("Invoice number is required.")
    try:
        datetime.strptime(d["invoice_date"], "%d/%m/%Y")
    except ValueError:
        errors.append("Invoice date must be in DD/MM/YYYY format.")
    if errors:
        return step1_html(s, errors, d)
    s.draft = d
    return RedirectResponse("/invoices/new/lines", status_code=303)


# ------------------------------------------------------------------------------------------
# Step 2: line items (rows added with JavaScript)
# ------------------------------------------------------------------------------------------


def lines_html(s: Session, errors: list[str]) -> HTMLResponse:
    body = (
        f"{error_box(errors)}<p>Step 2 of 3: Line items for invoice "
        f"{esc(s.draft.get('invoice_number'))}</p>"
        f"<form method=post action=/invoices/new/lines>{csrf_input(s)}"
        "<table><thead><tr><th>Description</th><th>Quantity</th><th>Unit price</th></tr></thead>"
        "<tbody id=lines></tbody></table>"
        "<button type=button id=add-line>Add line</button>"
        f"{field_html('Tax', 'tax', '0.00')}{field_html('Invoice total', 'total')}"
        "<br><button type=submit>Next</button></form>"
        """<script>
        let n = 0;
        function addLine() {
          n += 1;
          const r = Math.random().toString(16).slice(2, 8);
          const row = document.createElement('tr');
          row.innerHTML =
            `<td><input id="d${r}" name="description" aria-label="Description ${n}"></td>` +
            `<td><input id="q${r}" name="quantity" aria-label="Quantity ${n}"></td>` +
            `<td><input id="p${r}" name="unit_price" aria-label="Unit price ${n}"></td>`;
          document.getElementById('lines').appendChild(row);
        }
        document.getElementById('add-line').addEventListener('click', addLine);
        addLine();
        </script>"""
    )
    return page("Submit invoice", body, s)


@app.get("/invoices/new/lines")
def lines_form(request: Request):
    s = current_session(request)
    if not s:
        return to_login()
    if not s.draft:
        return RedirectResponse("/invoices/new", status_code=303)
    return lines_html(s, [])


def _dec(v: str) -> Decimal:
    return Decimal(v.replace(",", "").strip())


@app.post("/invoices/new/lines")
async def save_lines(request: Request):
    s = current_session(request)
    if not s:
        return to_login()
    if not s.draft:
        return RedirectResponse("/invoices/new", status_code=303)
    form = await request.form()
    if form.get("csrf") != s.csrf:
        return page("Error", error_box(["Your form has expired. Please start again."]), s, 400)
    errors, lines = [], []
    rows = zip(
        form.getlist("description"),
        form.getlist("quantity"),
        form.getlist("unit_price"),
        strict=False,
    )
    try:
        for desc, qty, price in rows:
            if not str(desc).strip():
                continue
            lines.append(
                {
                    "description": str(desc).strip(),
                    "quantity": str(_dec(str(qty))),
                    "unit_price": str(_dec(str(price))),
                }
            )
        tax, total = _dec(str(form.get("tax") or "0")), _dec(str(form.get("total") or ""))
    except InvalidOperation:
        return lines_html(s, ["Quantities and amounts must be numbers."])
    if not lines:
        errors.append("Add at least one line item.")
    computed = sum(Decimal(x["quantity"]) * Decimal(x["unit_price"]) for x in lines) + tax
    if lines and abs(computed - total) > Decimal("0.01"):
        errors.append(f"Invoice total {total} does not match the line items plus tax ({computed}).")
    if errors:
        return lines_html(s, errors)
    s.draft.update(lines=lines, tax=str(tax), total=str(total))
    return RedirectResponse("/invoices/new/review", status_code=303)


# ------------------------------------------------------------------------------------------
# Step 3: review, upload, submit
# ------------------------------------------------------------------------------------------


def review_html(s: Session, errors: list[str]) -> HTMLResponse:
    d = s.draft
    rows = "".join(
        f"<tr><td>{esc(x['description'])}</td><td>{esc(x['quantity'])}</td>"
        f"<td>{esc(x['unit_price'])}</td></tr>"
        for x in d["lines"]
    )
    pdf_id, chk_id = fid(), fid()
    body = (
        f"{error_box(errors)}<p>Step 3 of 3: Review and submit</p>"
        f"<p>PO {esc(d['po_number'])} · Invoice {esc(d['invoice_number'])} · "
        f"{esc(d['invoice_date'])} · {esc(d['currency'])} {esc(d['total'])}</p>"
        f"<table>{rows}</table>"
        f'<form method=post action=/invoices/new/submit enctype="multipart/form-data">'
        f'{csrf_input(s)}<label for="{pdf_id}">Invoice PDF</label>'
        f'<input id="{pdf_id}" name="pdf" type="file" accept="application/pdf">'
        f'<label for="{chk_id}"><input id="{chk_id}" name="confirm" type="checkbox" value="yes" '
        'style="width:auto"> I confirm these details are correct</label>'
        "<button type=submit>Submit invoice</button></form>"
    )
    return page("Submit invoice", body, s)


@app.get("/invoices/new/review")
def review(request: Request):
    s = current_session(request)
    if not s:
        return to_login()
    if "lines" not in s.draft:
        return RedirectResponse("/invoices/new", status_code=303)
    return review_html(s, [])


def server_error() -> HTMLResponse:
    return HTMLResponse(
        "<!doctype html><title>500 Internal Server Error</title>"
        "<h1>Internal Server Error</h1><p>Something went wrong. Please try "
        "again later.</p>",
        status_code=500,
    )


@app.post("/invoices/new/submit")
async def submit(
    request: Request,
    csrf: str = Form(""),
    confirm: str = Form(""),
    pdf: UploadFile | None = File(None),
):
    s = current_session(request)
    if not s:
        return to_login()
    if "lines" not in s.draft:
        return RedirectResponse("/invoices/new", status_code=303)
    if csrf != s.csrf:
        return page("Error", error_box(["Your form has expired. Please start again."]), s, 400)
    content = await pdf.read() if pdf else b""
    errors = []
    if (
        not pdf
        or not pdf.filename
        or not pdf.filename.lower().endswith(".pdf")
        or not content.startswith(b"%PDF")
    ):
        errors.append("Attach the invoice as a PDF file.")
    elif len(content) > 2_000_000:
        errors.append("The PDF must be smaller than 2 MB.")
    if confirm != "yes":
        errors.append("Confirm that the details are correct.")
    if errors:
        return review_html(s, errors)
    if state.roll(state.faults.p_500_before):
        state.stats["errors_before"] += 1
        return server_error()
    with state.lock:
        state.counter += 1
        conf = f"LF-2026-{state.counter:06d}"
        d = s.draft
        state.submissions.append(
            Submission(
                confirmation=conf,
                vendor=s.vendor,
                invoice_number=d["invoice_number"],
                po_number=d["po_number"],
                invoice_date=d["invoice_date"],
                currency=d["currency"],
                lines=d["lines"],
                tax=d["tax"],
                total=d["total"],
                pdf_name=pdf.filename,
                pdf_bytes=len(content),
                submitted_at=datetime.now().isoformat(timespec="seconds"),
            )
        )
    s.draft = {}
    if state.roll(state.faults.p_500_after):
        state.stats["errors_after"] += 1
        return server_error()  # saved, but the user never sees the confirmation
    return RedirectResponse(f"/invoices/{conf}", status_code=303)


@app.get("/invoices/{confirmation}")
def confirmation_page(request: Request, confirmation: str):
    s = current_session(request)
    if not s:
        return to_login()
    sub = next(
        (x for x in state.submissions if x.confirmation == confirmation and x.vendor == s.vendor),
        None,
    )
    if not sub:
        return page("Not found", error_box(["Invoice not found."]), s, 404)
    body = (
        f'<div class="ok" role="status">Invoice {esc(sub.invoice_number)} received. '
        f"Confirmation number: <b data-testid=confirmation>{esc(sub.confirmation)}</b></div>"
    )
    return page("Invoice submitted", body, s)


# ------------------------------------------------------------------------------------------
# Search
# ------------------------------------------------------------------------------------------


@app.get("/invoices")
def list_invoices(request: Request, q: str = "", page_no: int = 1):
    s = current_session(request)
    if not s:
        return to_login()
    mine = [x for x in state.submissions if x.vendor == s.vendor]
    if q:
        mine = [x for x in mine if q.strip().lower() == x.invoice_number.lower()]
    mine = list(reversed(mine))
    chunk = mine[(page_no - 1) * PAGE_SIZE : page_no * PAGE_SIZE]
    rows = "".join(
        f"<tr><td>{esc(x.confirmation)}</td><td>{esc(x.invoice_number)}</td>"
        f"<td>{esc(x.po_number)}</td><td>{esc(x.currency)} {esc(x.total)}</td>"
        f"<td>{esc(x.submitted_at)}</td></tr>"
        for x in chunk
    )
    sid = fid()
    more = (
        f'<a href="/invoices?q={esc(q)}&page_no={page_no + 1}">Next page</a>'
        if len(mine) > page_no * PAGE_SIZE
        else ""
    )
    body = (
        f'<form method=get action=/invoices><label for="{sid}">Invoice number</label>'
        f'<input id="{sid}" name="q" value="{esc(q)}"><button type=submit>Search</button></form>'
        f"<p>{len(mine)} result(s)</p>"
        '<table aria-label="Submitted invoices"><thead><tr><th>Confirmation</th>'
        "<th>Invoice</th><th>PO</th><th>Total</th><th>Submitted</th></tr></thead>"
        f"<tbody>{rows}</tbody></table>{more}"
    )
    return page("Submitted invoices", body, s)


# ------------------------------------------------------------------------------------------
# Test-only control endpoints
# ------------------------------------------------------------------------------------------


@app.post("/__test__/reset")
def test_reset(faults: dict | None = None):
    state.reset(Faults(**(faults or {})))
    return {"ok": True, "faults": asdict(state.faults)}


@app.get("/__test__/submissions")
def test_submissions():
    return {"submissions": [asdict(x) for x in state.submissions], "stats": state.stats}


@app.get("/favicon.ico")
def favicon():
    return Response(status_code=204)
