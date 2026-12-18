# portal-rpa

[![CI](https://github.com/Muhammad-Ilyas146/portal-rpa/actions/workflows/ci.yml/badge.svg)](https://github.com/Muhammad-Ilyas146/portal-rpa/actions/workflows/ci.yml)

A Playwright bot that types invoices into a supplier portal that has **no API**, and does it
in a way a finance team can trust: **every invoice filed exactly once**, even when the portal
is slow, throws errors, pops up notices or logs you out halfway through a form.

![The bot logging in, checking for an existing submission, dismissing a maintenance notice, filling the three-step form and getting a confirmation number](docs/demo.gif)

## The problem

Many companies must enter invoices, orders or claims into a customer's or supplier's web portal
by hand, because the portal has no API. It's slow, error-prone work, and the obvious fix (a
script that fills the form) has a nasty failure mode: **the portal saves the invoice but shows
an error page**. The script retries, and the invoice is filed twice. In accounts payable, a
duplicate invoice is a duplicate payment.

This project is that automation done properly, measured against the script most people write
first.

## Results

Same 40 invoices (32 valid, 4 with a wrong total, 4 with an unknown purchase order), same form
code, against the [mock portal](#the-mock-portal). Counted from what the portal actually
stored, not from what the scripts report.

| Portal | Script | Filed exactly once | Duplicates | Missing | Invalid filed | Time |
|---|---|---|---|---|---|---|
| clean | naive | 32/32 | 0 | 0 | 0 | 79 s |
| clean | **this bot** | **32/32** | **0** | **0** | **0** | 69 s |
| bad day (seed 1) | naive | 30/32 | 0 | 2 | 0 | 312 s |
| bad day (seed 1) | **this bot** | **32/32** | **0** | **0** | **0** | 105 s |
| bad day (seed 2) | naive | 29/32 | 2 | 1 | 0 | 281 s |
| bad day (seed 2) | **this bot** | **32/32** | **0** | **0** | **0** | 118 s |
| error after save | naive | 21/32 | **15** | 0 | 0 | 104 s |
| error after save | **this bot** | **32/32** | **0** | **0** | **0** | 76 s |

- **bad day**: 20% of pages slow, a maintenance pop-up on 15% of pages, 5% of submits failing
  before saving and 5% *after* saving, sessions expiring every 40 requests.
- **error after save**: 25% of submits are saved and then answered with an error page. The bot
  hit 12 of these and filed no duplicates; the naive script filed 15 duplicates.

On a clean portal both scripts get everything right, which is exactly why the naive approach
gets shipped. The difference only shows when the portal misbehaves. The bot is also 2.4–3x
faster on a bad day: it dismisses pop-ups instead of waiting for clicks to time out, and it
doesn't retry invoices that can never succeed.

Reproduce: `python -m bench.benchmark` (about 15 minutes), or run the **Benchmark** workflow
under Actions. Raw numbers, including the faults each run hit: [`bench/results.json`](bench/results.json).

## How it stays correct

| Problem | What the bot does |
|---|---|
| Submit saved, but an error page came back | **Looks the invoice up on the portal before every attempt.** If it's there, it records the confirmation number instead of submitting again |
| Re-running a batch after a crash | A local SQLite ledger skips invoices already finished; the portal lookup covers anything the ledger missed |
| Invalid data | Checked before the browser opens (totals add up, PDF exists and is a PDF, currency accepted); reported, never submitted |
| Portal rejects the data | Validation messages are read from the page and reported. Not retried: retrying a rejection can only repeat it |
| Temporary failures (500s, timeouts) | Retried with exponential backoff, up to 4 attempts |
| Session expires mid-form | Detected (redirect to login), logs in again, starts the form over |
| Maintenance pop-up blocking clicks | A Playwright locator handler acknowledges it automatically, wherever it appears |
| Element ids change on every page load | All locators use labels, roles and button names: what a person sees |
| Dropdown filled by JavaScript | Waits for the options, then checks the PO exists before choosing it; an empty list (failed lookup) counts as temporary, not as "PO doesn't exist" |
| Something still fails | Saves a screenshot, the page HTML and a Playwright trace of that invoice for whoever investigates |

Every run writes `report.md` and `report.json`: each invoice's outcome (`submitted`,
`already_submitted`, `rejected`, `failed`), confirmation number, attempts, and a "Needs
attention" list with links to the evidence.

## Run it

```bash
pip install -e ".[dev]"
python -m playwright install chromium

# terminal 1: the mock portal
uvicorn mock_portal.app:app --port 8000

# terminal 2: check, then submit the example batch
portal-rpa validate examples/records.json
PORTAL_USERNAME=acme-billing PORTAL_PASSWORD=correct-horse-battery \
  portal-rpa run examples/records.json --portal-url http://127.0.0.1:8000 --headed --slow-mo 200
cat runs/latest/report.md
```

Run it again and nothing is filed twice. Credentials only come from environment variables.
`--video` records the run, `--no-trace` turns off failure traces.

Input is JSON (an array, or JSON Lines). Field names match
[DocExtract](https://github.com/Muhammad-Ilyas146/docextract)'s invoice schema, plus the purchase
order and the PDF to attach. A DocExtract document (`{"data": {...}}`) is accepted directly:

```json
{"invoice_number": "ACME-20260001", "po_number": "PO-4517", "invoice_date": "2026-03-08", "currency": "USD", "tax": "5.31", "total": "82.68", "pdf_path": "pdfs/ACME-20260001.pdf",
 "line_items": [{"description": "Gasket set", "quantity": 1, "unit_price": "77.37"}]}
```

## The mock portal

[`mock_portal/app.py`](mock_portal/app.py) stands in for a real portal so the bot can be tested
and benchmarked without touching anyone's production system: login with CSRF tokens, a
three-step form, a purchase-order list loaded by JavaScript, line-item rows added by JavaScript,
a required PDF upload, DD/MM/YYYY dates, server-side validation, and a search page. Every
failure mode above can be switched on with a seeded random generator, so runs are reproducible.
Pointing the bot at a different portal means rewriting `portal.py`, the page object; the
runner, ledger, retries and reporting stay the same.

## Layout

```
src/portal_rpa/
  portal.py    page object: every selector, the three form steps, error classification
  runner.py    batch loop: check-before-submit, retries, evidence, reports
  records.py   input schema and pre-checks
  ledger.py    SQLite record of outcomes, for safe re-runs
  cli.py       portal-rpa validate / run
mock_portal/   the portal under test
bench/         naive baseline, data generator, benchmark
tests/         18 tests, 10 of them end-to-end in headless Chromium
```

## Limitations

- One browser, one invoice at a time. Parallel sessions would be faster but many real portals
  limit concurrent logins; that's a per-portal decision.
- The duplicate check relies on the portal's search being up to date right after a submit. If a
  portal indexes submissions with a delay, the check needs a wait or a second lookup.
- CAPTCHAs and 2FA are out of scope on purpose: on a real portal those need the portal owner's
  agreement (usually an API or a service account), not a workaround.
