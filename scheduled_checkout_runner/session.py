"""Loading and validating the saved login session (Playwright storage state).

Login happens once, separately (see scripts/login.py), producing
storage_state.json (cookies + localStorage). The booking run loads that
file into a fresh browser context instead of logging in itself, so the
timed race isn't slowed down or blocked by a CAPTCHA.
"""

from __future__ import annotations

from playwright.sync_api import sync_playwright

from scheduled_checkout_runner import browser as browser_lib
from scheduled_checkout_runner.config import STORAGE_STATE_PATH


def session_exists() -> bool:
    return STORAGE_STATE_PATH.exists()


def verify_session(listing_url: str, timeout_ms: int = 15_000, attempts: int = 3) -> tuple[bool, str | None]:
    """Quick headless check that the saved session still logs us in.

    Loads storage_state.json into a throwaway context and visits the listing
    URL; if the site bounces us to a login page, the session has
    expired and scripts/login.py needs to be re-run.

    In practice the *first* navigation in a fresh browser reliably gets
    challenged/bounced to login, and a retry right after reliably succeeds —
    this looks like a bot-detection challenge that clears once satisfied,
    not real session expiry. So retries reuse the same browser/context
    (just re-navigating) instead of relaunching Chromium each time: that's
    both faster and lets whatever clearance the site sets on the first hit
    actually carry over to the retry, rather than discarding it.

    Returns (ok, reason) — reason is None on success, else a short
    human-readable explanation of the *last* attempt's failure.
    """
    if not session_exists():
        return False, "no storage_state.json found"

    with sync_playwright() as p:
        browser = browser_lib.launch(p, headless=True)
        try:
            context = browser_lib.new_context(browser, storage_state=str(STORAGE_STATE_PATH))
            page = context.new_page()

            last_reason: str | None = None
            for attempt in range(1, attempts + 1):
                ok, reason = _check_page(page, listing_url, timeout_ms)
                if ok:
                    return True, None
                last_reason = reason
                if attempt < attempts:
                    # Quiet on purpose: the first hit reliably gets challenged
                    # and the retry reliably clears it, so this isn't a real
                    # problem worth alarming the user about each run.
                    page.wait_for_timeout(1_000)
            return False, last_reason
        finally:
            browser.close()


def _check_page(page, listing_url: str, timeout_ms: int) -> tuple[bool, str | None]:
    try:
        # Not waiting for "networkidle": Angular listing pages tend to
        # poll continuously and may never go fully idle.
        page.goto(listing_url, timeout=timeout_ms, wait_until="domcontentloaded")
        page.wait_for_timeout(1_500)  # let any client-side login redirect settle
    except Exception as e:
        return False, f"error loading listing: {e}"

    if "login" in page.url.lower():
        return False, f"redirected to login page ({page.url})"
    return True, None
