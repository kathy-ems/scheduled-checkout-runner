"""Shared Playwright launch/context setup.

The target site sits behind bot detection that the original Selenium
bot had to specifically defeat (disabling navigator.webdriver, hiding the
automation flag) — without it, a *headless* run can get bounced back to the
login page even with perfectly valid session cookies, which looks
indistinguishable from an actually-expired session. Every context we open —
login, session verification, and the real booking run — needs the same
hardening applied consistently, or only `scripts/login.py` (headed) works
and everything headless silently fails.
"""

from __future__ import annotations

from playwright.sync_api import Browser, BrowserContext, Playwright

LAUNCH_ARGS = ["--disable-blink-features=AutomationControlled"]
HIDE_WEBDRIVER_SCRIPT = "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"


def launch(playwright: Playwright, headless: bool) -> Browser:
    return playwright.chromium.launch(headless=headless, args=LAUNCH_ARGS)


def new_context(browser: Browser, storage_state: str | None = None, viewport: dict | None = None) -> BrowserContext:
    context = browser.new_context(storage_state=storage_state, viewport=viewport)
    context.add_init_script(HIDE_WEBDRIVER_SCRIPT)
    return context
