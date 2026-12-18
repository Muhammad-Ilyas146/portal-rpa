"""Runs a batch of records through the portal, safely.

The one rule that matters most: before every attempt, look the invoice up on the portal. A
submit can be saved by the server and still come back as an error page (or time out), and a
bot that simply retries then files the same invoice twice. Checking first makes retries safe.

Outcomes per record:
  submitted          filed by this run (confirmation number recorded)
  already_submitted  found on the portal before submitting; nothing was filed again
  rejected           invalid input, or the portal refused it: needs a person, not a retry
  failed             still failing after all attempts (temporary problems); retried next run
"""

import json
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from playwright.sync_api import BrowserContext, sync_playwright
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeout

from portal_rpa.ledger import Ledger
from portal_rpa.portal import Portal, Rejected, TransientError
from portal_rpa.records import LoadedRecord


@dataclass
class Settings:
    base_url: str
    username: str
    password: str
    out_dir: Path = Path("runs/latest")
    max_attempts: int = 4
    backoff_s: float = 1.0
    timeout_ms: int = 15_000
    headless: bool = True
    trace_failures: bool = True
    video_dir: Path | None = None  # record a video of the whole run
    slow_mo_ms: int = 0  # slow every action down, to watch or record a run


@dataclass
class Outcome:
    invoice_number: str
    status: str
    confirmation: str | None = None
    attempts: int = 0
    detail: str | None = None
    seconds: float = 0.0
    artifacts: list[str] = field(default_factory=list)


def _save_evidence(ctx: BrowserContext, portal: Portal, folder: Path, trace: bool) -> list[str]:
    folder.mkdir(parents=True, exist_ok=True)
    saved = []
    try:
        portal.page.screenshot(path=folder / "page.png", full_page=True)
        (folder / "page.html").write_text(portal.page.content())
        saved += [str(folder / "page.png"), str(folder / "page.html")]
    except PlaywrightError:
        pass
    if trace:
        ctx.tracing.stop_chunk(path=folder / "trace.zip")
        saved.append(str(folder / "trace.zip"))
    return saved


def process(portal: Portal, item: LoadedRecord, settings: Settings, base_dir: Path) -> Outcome:
    rec = item.record
    out = Outcome(item.key, "failed")
    for attempt in range(1, settings.max_attempts + 1):
        out.attempts = attempt
        try:
            existing = portal.find_submission(rec.invoice_number)
            if existing:
                # On attempt 1: filed earlier (another run, or by hand). On a retry: the previous
                # attempt was saved even though it looked like it failed.
                out.status = "already_submitted" if attempt == 1 else "submitted"
                out.confirmation = existing[0]
                if len(existing) > 1:
                    out.detail = f"portal already has {len(existing)} copies: {existing}"
                return out
            out.confirmation = portal.submit(rec, rec.resolve_pdf(base_dir))
            out.status = "submitted"
            return out
        except Rejected as e:
            out.status, out.detail = "rejected", str(e)
            return out
        except (TransientError, PlaywrightTimeout, PlaywrightError) as e:
            out.detail = f"attempt {attempt}: {type(e).__name__}: {str(e).splitlines()[0][:200]}"
            if attempt < settings.max_attempts:
                time.sleep(settings.backoff_s * 2 ** (attempt - 1))
    return out


def run_batch(items: list[LoadedRecord], settings: Settings, base_dir: Path = Path(".")) -> dict:
    out_dir = Path(settings.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    ledger = Ledger(out_dir / "ledger.sqlite")
    outcomes: list[Outcome] = []
    started = time.perf_counter()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=settings.headless, slow_mo=settings.slow_mo_ms)
        ctx = browser.new_context(
            record_video_dir=settings.video_dir,
            viewport={"width": 1100, "height": 760},
        )
        ctx.set_default_timeout(settings.timeout_ms)
        if settings.trace_failures:
            ctx.tracing.start(screenshots=True, snapshots=True)
        page = ctx.new_page()
        portal = Portal(page, settings.base_url, settings.username, settings.password)

        for item in items:
            t0 = time.perf_counter()
            if item.errors:
                o = Outcome(item.key, "rejected", detail="; ".join(item.errors))
            elif ledger.is_final(item.key):
                prev = ledger.get(item.key)
                o = Outcome(
                    item.key,
                    prev["status"],
                    prev["confirmation"],
                    prev["attempts"],
                    "finished in an earlier run"
                    + (f" ({prev['detail']})" if prev["detail"] else ""),
                )
                outcomes.append(o)
                continue
            else:
                if settings.trace_failures:
                    ctx.tracing.start_chunk(title=item.key)
                o = process(portal, item, settings, base_dir)
                if o.status in ("failed", "rejected"):
                    o.artifacts = _save_evidence(
                        ctx, portal, out_dir / "evidence" / item.key, settings.trace_failures
                    )
                elif settings.trace_failures:
                    ctx.tracing.stop_chunk()  # success: discard the trace
            o.seconds = round(time.perf_counter() - t0, 2)
            ledger.record(o.invoice_number, o.status, o.confirmation, o.attempts, o.detail)
            outcomes.append(o)
            print(
                f"{o.invoice_number:<14} {o.status:<18} {o.confirmation or '':<16} "
                f"{o.detail or ''}",
                flush=True,
            )

        if settings.trace_failures:
            ctx.tracing.stop()
        logins = portal.logins
        ctx.close()  # also finalizes the video file, if recording
        browser.close()

    counts: dict[str, int] = {}
    for o in outcomes:
        counts[o.status] = counts.get(o.status, 0) + 1
    report = {
        "finished_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "portal": settings.base_url,
        "records": len(outcomes),
        "counts": counts,
        "logins": logins,
        "seconds": round(time.perf_counter() - started, 1),
        "outcomes": [asdict(o) for o in outcomes],
    }
    (out_dir / "report.json").write_text(json.dumps(report, indent=2))
    (out_dir / "report.md").write_text(to_markdown(report))
    return report


def to_markdown(report: dict) -> str:
    lines = [
        f"# Portal run {report['finished_at']}",
        "",
        f"{report['records']} records in {report['seconds']} s, {report['logins']} login(s).",
        "",
        "| Status | Count |",
        "|---|---|",
    ]
    lines += [f"| {k} | {v} |" for k, v in sorted(report["counts"].items())]
    lines += [
        "",
        "| Invoice | Status | Confirmation | Attempts | Detail |",
        "|---|---|---|---|---|",
    ]
    lines += [
        f"| {o['invoice_number']} | {o['status']} | {o['confirmation'] or ''} | "
        f"{o['attempts']} | {(o['detail'] or '').replace('|', '/')} |"
        for o in report["outcomes"]
    ]
    needs_attention = [o for o in report["outcomes"] if o["status"] in ("rejected", "failed")]
    if needs_attention:
        lines += ["", "## Needs attention", ""]
        lines += [
            f"- **{o['invoice_number']}** ({o['status']}): {o['detail']}"
            + (f" — evidence: `{o['artifacts'][0].rsplit('/', 1)[0]}`" if o["artifacts"] else "")
            for o in needs_attention
        ]
    return "\n".join(lines) + "\n"
