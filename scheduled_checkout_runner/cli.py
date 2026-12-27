"""CLI entrypoint: a single booking attempt across the release-time race.

A human starts and watches this run end-to-end: the bot grabs a slot, stops
on the guest info page, and leaves the browser open for the human to finish
checkout. There's no automated retry loop — if an attempt fails, it reports
why and stops rather than silently trying again.

Usage:
    python -m scheduled_checkout_runner.cli --venue 4 --party-size 2 --test
"""

from __future__ import annotations

import sys
from datetime import datetime

from playwright.sync_api import sync_playwright

from scheduled_checkout_runner import browser as browser_lib
from scheduled_checkout_runner import session
from scheduled_checkout_runner.booking import (
    BookingError,
    BookingResult,
    NoSlotsFoundError,
    SessionExpiredError,
    SlotBooker,
    SlotUnavailableError,
)
from scheduled_checkout_runner.config import (
    REPO_ROOT,
    STORAGE_STATE_PATH,
    BookingConfig,
    build_arg_parser,
    config_from_args,
)

DEBUG_DIR = REPO_ROOT / "debug"


def _dump_debug_state(page, log=print) -> None:
    """Save a screenshot + HTML snapshot of the page a failure happened on.

    A permanent record of what the page looked like when it failed.
    """
    try:
        DEBUG_DIR.mkdir(exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        screenshot_path = DEBUG_DIR / f"error-{stamp}.png"
        html_path = DEBUG_DIR / f"error-{stamp}.html"
        page.screenshot(path=str(screenshot_path), full_page=True)
        html_path.write_text(page.content())
        log(f">>> Saved failure screenshot to {screenshot_path}")
        log(f">>> Saved failure page HTML to {html_path}")
    except Exception as e:
        log(f">>> Could not capture debug screenshot/HTML: {e}")


def _run_one_attempt(config: BookingConfig, log=print) -> BookingResult:
    with sync_playwright() as p:
        # Always headed: the human finishes checkout in this window.
        browser = browser_lib.launch(p, headless=False)
        try:
            context = browser_lib.new_context(browser, storage_state=str(STORAGE_STATE_PATH))
            page = context.new_page()
            try:
                return SlotBooker(page, config, log=log).run()
            except NoSlotsFoundError:
                # Already left "No Slots Found" on screen for a while inside
                # booking.py before raising — no extra keypress-gated pause.
                _dump_debug_state(page, log=log)
                raise
            except Exception as e:
                _dump_debug_state(page, log=log)
                log(f">>> Error: {type(e).__name__}: {e}")
                log(">>> Error occurred — browser window left open for inspection/screenshotting.")
                try:
                    input(">>> Press Enter here once you're done looking, to close it and continue... ")
                except EOFError:
                    pass  # no terminal attached (e.g. cron) — don't mask the real error
                raise
        finally:
            browser.close()


def _describe(config: BookingConfig) -> str:
    if config.late_session:
        return "afternoon"
    if config.book_first_avail:
        return "first available"
    return config.desired_slot_time


def try_booking(config: BookingConfig) -> bool:
    print(
        f"----- Booking {_describe(config)} slot on venue No. {config.venue_number} "
        f"on day {config.reservation_day} for {config.party_size} attendee(s) -----"
    )

    try:
        result = _run_one_attempt(config)
    except SessionExpiredError as e:
        print(f"Session expired mid-run: {e}", file=sys.stderr)
        return False
    except SlotUnavailableError as e:
        print(f"No slots available: {e}")
        return False
    except BookingError as e:
        print(f"Booking failed: {e}")
        return False
    except Exception as e:
        print(f"Unexpected error: {e}")
        return False
    else:
        print(f"----- Handed off slot {result.slot_time} at guest info -----")
        return True


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    config = config_from_args(args)

    if not config.base_url or not config.listing_url:
        print("URL / LISTING_URL not set — check your .env file", file=sys.stderr)
        return 1

    if not session.session_exists():
        print("No saved session found. Run `python scripts/login.py` first to log in.", file=sys.stderr)
        return 1

    session_ok, reason = session.verify_session(config.listing_url)
    if not session_ok:
        print(f"Saved session looks expired ({reason}). Run `python scripts/login.py` to log in again.", file=sys.stderr)
        return 1

    return 0 if try_booking(config) else 1


if __name__ == "__main__":
    raise SystemExit(main())
