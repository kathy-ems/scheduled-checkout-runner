"""One-time interactive login.

Opens a real (visible) browser window, pre-fills your username/password,
and waits for you to solve any CAPTCHA/2FA prompt. Once you're past the
login page it saves the session (cookies + localStorage) to
storage_state.json, which `scheduled_checkout_runner.cli` loads for the timed booking
run — so the actual booking race never has to deal with a login form.

Run this whenever storage_state.json is missing, or `scheduled_checkout_runner.cli`
reports the saved session has expired:

    python scripts/login.py

If you have the Claude in Chrome extension connected, you can alternatively
ask Claude to navigate your real Chrome browser to the login page and drive
this step interactively — but that only works in a live chat session, not
from a cron job, so this script is the reliable default.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

from scheduled_checkout_runner import browser as browser_lib
from scheduled_checkout_runner.config import STORAGE_STATE_PATH, load_env_config

LOGIN_TIMEOUT_MS = 5 * 60 * 1000  # 5 minutes to solve CAPTCHA / 2FA
PAGE_LOAD_ATTEMPTS = 5
PAGE_LOAD_RETRY_DELAY_S = 3


def _goto_with_retry(page, url: str, attempts: int = PAGE_LOAD_ATTEMPTS) -> None:
    """Load `url`, retrying in the same page/browser on failure.

    A brand-new, empty browser profile's first navigation to this site
    intermittently hits NET::ERR_CERT_AUTHORITY_INVALID even though the
    certificate itself is fine (curl validates it) — it seems to clear up
    after a retry or two in the same session, so retry here instead of
    making the user manually re-run the whole script.
    """
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            page.goto(url)
            return
        except Exception as e:
            last_error = e
            print(f">>> Page load attempt {attempt}/{attempts} failed ({e}); retrying...")
            page.wait_for_timeout(PAGE_LOAD_RETRY_DELAY_S * 1000)
    raise last_error


def _prefill_credentials(page, username: str, password: str) -> None:
    if not username or not password:
        return
    try:
        # Angular reactive-forms formcontrolname, confirmed against the live
        # login page — the username field has no type/autocomplete attribute
        # at all (so guessing by those never matched), and Angular's
        # auto-incrementing #mat-input-N / #signin-input-N ids drift between
        # runs, so formcontrolname is the stable target here.
        username_field = page.locator('input[formcontrolname="userName"]')
        password_field = page.locator('input[formcontrolname="password"]')
        username_field.wait_for(state="visible", timeout=10_000)
        username_field.fill(username)
        password_field.fill(password)
        print(">>> Pre-filled username/password — just solve the CAPTCHA and submit.")
    except PlaywrightTimeoutError:
        print(">>> Couldn't find the expected login fields to pre-fill — log in manually.")


def main() -> int:
    env = load_env_config()
    if not env["base_url"]:
        print("URL not set in .env", file=sys.stderr)
        return 1

    with sync_playwright() as p:
        browser = browser_lib.launch(p, headless=False)
        context = browser_lib.new_context(browser, viewport={"width": 1280, "height": 900})
        page = context.new_page()

        _goto_with_retry(page, env["base_url"])
        print(">>> Loaded login page.")
        _prefill_credentials(page, env["username"], env["password"])

        print(">>> Waiting for you to finish logging in (solve CAPTCHA / 2FA if prompted)...")
        print(f">>> You have {LOGIN_TIMEOUT_MS // 1000}s. This continues automatically once you're off the login page.")
        try:
            page.wait_for_url(lambda url: "login" not in url.lower(), timeout=LOGIN_TIMEOUT_MS)
        except PlaywrightTimeoutError:
            print("Login timed out — still on the login page. Nothing was saved.", file=sys.stderr)
            browser.close()
            return 1

        print(f"Login detected — now on: {page.url}")
        context.storage_state(path=str(STORAGE_STATE_PATH))
        print(f"Saved session to {STORAGE_STATE_PATH}")
        browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
