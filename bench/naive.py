"""The script most people write first, kept as the benchmark's baseline.

It shares the bot's form-filling code (portal.py), so the comparison is about reliability
strategy, not selectors. It retries any failure up to 3 times, logging in again each time, but:
  - never checks whether a failed-looking submit was actually saved
  - treats every error the same (retries validation errors too)
  - has no handler for the maintenance pop-up (a retry reloads the page instead)
  - doesn't pre-check records
"""

import contextlib
import time

from playwright.sync_api import sync_playwright

from portal_rpa.portal import Portal
from portal_rpa.records import LoadedRecord


def run_naive(
    items: list[LoadedRecord],
    base_url: str,
    username: str,
    password: str,
    base_dir,
    attempts: int = 3,
    timeout_ms: int = 8000,
) -> dict:
    results = {"submitted": 0, "failed": 0, "seconds": 0.0}
    started = time.perf_counter()
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context()
        ctx.set_default_timeout(timeout_ms)
        portal = Portal(ctx.new_page(), base_url, username, password, handle_overlays=False)
        portal.login()
        for item in items:
            if item.record is None:
                results["failed"] += 1
                continue
            for attempt in range(attempts):
                try:
                    portal.submit(item.record, item.record.resolve_pdf(base_dir))
                    results["submitted"] += 1
                    break
                except Exception:
                    if attempt == attempts - 1:
                        results["failed"] += 1
                    else:
                        with contextlib.suppress(Exception):
                            portal.login()
        browser.close()
    results["seconds"] = round(time.perf_counter() - started, 1)
    return results
