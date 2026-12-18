"""Page object for the supplier portal: every selector and page quirk lives here.

Locators use what a person sees (labels, roles, button names), never generated ids or CSS
paths: the portal changes element ids on every page load, and labels are also what changes
least when a site is redesigned.
"""

import re
from pathlib import Path

from playwright.sync_api import Page, Response
from playwright.sync_api import TimeoutError as PlaywrightTimeout

from portal_rpa.records import InvoiceRecord


class TransientError(Exception):
    """Might work if tried again: server error, timeout, expired session."""


class Rejected(Exception):
    """Will never work as-is: the portal refused the data. Retrying would only repeat it."""


class Portal:
    def __init__(
        self, page: Page, base_url: str, username: str, password: str, handle_overlays: bool = True
    ):
        self.page, self.base_url = page, base_url.rstrip("/")
        self.username, self.password = username, password
        self.logins = 0
        if handle_overlays:
            # Whenever the maintenance notice covers the page, Playwright acknowledges it before
            # the next action, wherever in the flow it appears.
            notice = page.get_by_role("dialog", name="Maintenance notice")
            page.add_locator_handler(
                notice, lambda d: d.get_by_role("button", name="Acknowledge").click()
            )

    # -- navigation ---------------------------------------------------------------------------

    def _on_login_page(self) -> bool:
        return "/login" in self.page.url

    def _raise_for_server_error(self, response: Response | None = None) -> None:
        if (response is not None and response.status >= 500) or self.page.title().startswith("500"):
            raise TransientError("portal returned a server error")

    def login(self) -> None:
        self.page.goto(f"{self.base_url}/login")
        self.page.get_by_label("Username").fill(self.username)
        self.page.get_by_label("Password").fill(self.password)
        self.page.get_by_role("button", name="Log in").click()
        self.page.wait_for_load_state()
        if self._on_login_page():
            raise Rejected("login failed: check PORTAL_USERNAME / PORTAL_PASSWORD")
        self.logins += 1

    def open(self, path: str) -> None:
        """Go to a page, logging in again first if the session has expired."""
        response = self.page.goto(f"{self.base_url}{path}")
        if self._on_login_page():
            self.login()
            response = self.page.goto(f"{self.base_url}{path}")
        self._raise_for_server_error(response)

    def _after_submit(self, action) -> None:
        """Click something that posts a form; classify what came back."""
        with self.page.expect_response(lambda r: r.request.method == "POST") as info:
            action()
        self.page.wait_for_load_state()
        self._raise_for_server_error(info.value)
        if self._on_login_page():
            raise TransientError("session expired mid-form; the draft was lost")
        alert = self.page.get_by_role("alert")
        if alert.count():
            raise Rejected(re.sub(r"\s+", " ", alert.first.inner_text()).strip())

    # -- queries ------------------------------------------------------------------------------

    def find_submission(self, invoice_number: str) -> list[str]:
        """Confirmation numbers of submissions already on the portal for this invoice."""
        self.open(f"/invoices?q={invoice_number}")
        rows = self.page.get_by_role("table", name="Submitted invoices").locator("tbody tr")
        found = []
        for i in range(rows.count()):
            cells = rows.nth(i).locator("td").all_inner_texts()
            if len(cells) > 1 and cells[1].strip().lower() == invoice_number.lower():
                found.append(cells[0].strip())
        return found

    # -- the three-step form ------------------------------------------------------------------

    def submit(self, rec: InvoiceRecord, pdf: Path) -> str:
        page = self.page
        self.open("/invoices/new")

        po = page.get_by_label("Purchase order")
        # The PO list loads with JavaScript after the page: wait for it, then check the PO
        # exists before choosing it, so an unknown PO is a clear rejection, not a timeout.
        po.locator("option", has_text="Select a purchase order").wait_for(state="attached")
        options = [o.strip() for o in po.locator("option").all_inner_texts()][1:]
        if not options:
            # An empty list means the lookup failed (e.g. the session expired while it loaded),
            # not that the PO doesn't exist: try again rather than reject.
            raise TransientError("the purchase-order list did not load")
        if rec.po_number not in options:
            raise Rejected(f"purchase order {rec.po_number} is not open on the portal")
        po.select_option(rec.po_number)
        page.get_by_label("Invoice number").fill(rec.invoice_number)
        page.get_by_label("Invoice date (DD/MM/YYYY)").fill(rec.portal_date)
        page.get_by_label("Currency").select_option(rec.currency)
        self._after_submit(lambda: page.get_by_role("button", name="Next").click())

        for i, line in enumerate(rec.line_items, 1):
            if i > 1:
                page.get_by_role("button", name="Add line").click()
            page.get_by_label(f"Description {i}", exact=True).fill(line.description)
            page.get_by_label(f"Quantity {i}", exact=True).fill(str(line.quantity))
            page.get_by_label(f"Unit price {i}", exact=True).fill(str(line.unit_price))
        page.get_by_label("Tax").fill(str(rec.tax))
        page.get_by_label("Invoice total").fill(str(rec.total))
        self._after_submit(lambda: page.get_by_role("button", name="Next").click())

        page.get_by_label("Invoice PDF").set_input_files(pdf)
        page.get_by_label("I confirm these details are correct").check()
        self._after_submit(lambda: page.get_by_role("button", name="Submit invoice").click())

        try:
            return page.get_by_test_id("confirmation").inner_text(timeout=5000).strip()
        except PlaywrightTimeout as e:
            raise TransientError("no confirmation number on the page") from e
