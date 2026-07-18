"""CLI entrypoint: a single booking attempt across the release-time race.

A human starts and watches this run end-to-end (CAPTCHA can show up at
login and again at checkout), so there's no automated retry loop here — if
an attempt fails, it reports why and stops rather than silently trying
again.

Usage:
    python -m pcc_tee_times.cli --course 4 --players 2 --test
"""

from __future__ import annotations

import sys
from datetime import datetime

from playwright.sync_api import sync_playwright

from pcc_tee_times import browser as browser_lib
from pcc_tee_times import session
from pcc_tee_times.booking import (
    BookingError,
    BookingResult,
    CheckoutValidationError,
    NoSlotsFoundError,
    OverlayPopupError,
    SessionExpiredError,
    TeeTimeBooker,
    TeeTimeUnavailableError,
)
from pcc_tee_times.config import (
    REPO_ROOT,
    STORAGE_STATE_PATH,
    BookingConfig,
    build_arg_parser,
    config_from_args,
)
from pcc_tee_times.notify import EmailNotifier

DEBUG_DIR = REPO_ROOT / "debug"


def _dump_debug_state(page, log=print) -> None:
    """Save a screenshot + HTML snapshot of the page a failure happened on.

    Useful for --live/headless failures where there's no window to look at,
    and as a permanent record even for headed --test failures.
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


def _run_one_attempt(config: BookingConfig, notifier: EmailNotifier, log=print) -> BookingResult:
    with sync_playwright() as p:
        # Always headed, even in --live: reCAPTCHA can appear on the final
        # confirm step (not just login), and a human may need to see and
        # click through it — a headless window can't show anyone anything.
        browser = browser_lib.launch(p, headless=False)
        try:
            context = browser_lib.new_context(browser, storage_state=str(STORAGE_STATE_PATH))
            page = context.new_page()
            try:
                result = TeeTimeBooker(page, config, log=log, notify=notifier.send).run()
            except CheckoutValidationError:
                # Already gave a human a full email + up-to-9-minute window
                # to fix it and click PROCEED themselves, inside checkout()
                # — no extra indefinite keypress-gated pause on top of that.
                _dump_debug_state(page, log=log)
                raise
            except Exception:
                _dump_debug_state(page, log=log)
                log(">>> Error occurred — browser window left open for inspection/screenshotting.")
                input(">>> Press Enter here once you're done looking, to close it and continue... ")
                raise
            else:
                # Don't slam the browser shut the instant CONFIRM/CANCEL is
                # detected — that can be right as the confirmation page is
                # still rendering. Leave it open until the human is done
                # looking, same as the error path.
                log(">>> Done — browser window left open so you can review the page.")
                input(">>> Press Enter here once you're done looking, to close it and continue... ")
                return result
        finally:
            browser.close()


def _describe(config: BookingConfig) -> tuple[str, str]:
    if config.afternoon_round:
        tee_time_desc = "afternoon"
    elif config.book_first_avail:
        tee_time_desc = "first available"
    else:
        tee_time_desc = config.desired_tee_time
    player_type = "guest(s)" if config.book_guests else "member(s)"
    return tee_time_desc, player_type


def try_booking(config: BookingConfig, notifier: EmailNotifier) -> bool:
    tee_time_desc, player_type = _describe(config)

    notifier.send(
        "Booking A Tee Time",
        f"Starting for {tee_time_desc} tee time on course No. {config.course_number} "
        f"on day {config.reservation_day} for {config.num_players} {player_type}",
    )
    print(
        f"----- Booking {tee_time_desc} tee time on course No. {config.course_number} "
        f"on day {config.reservation_day} for {config.num_players} {player_type} -----"
    )

    try:
        result = _run_one_attempt(config, notifier)
    except NoSlotsFoundError as e:
        notifier.send("Booking Issue: Course Not Open", str(e))
        return False
    except OverlayPopupError as e:
        notifier.send("Booking Issue: Overlay Popup Error", str(e))
        return False
    except SessionExpiredError as e:
        notifier.send("Booking Issue: Session Expired", str(e))
        print(f"Session expired mid-run: {e}", file=sys.stderr)
        return False
    except TeeTimeUnavailableError as e:
        notifier.send("Booking Issue: No Tee Times Available", str(e))
        print(f"No tee times available: {e}")
        return False
    except CheckoutValidationError as e:
        # Still an accurate failure (never claim "BOOKED" here) — but a
        # PROCEED timing hiccup isn't worth an alarming email when nothing
        # real is at stake in --test.
        if not config.test_mode:
            notifier.send("Unable to Book A Tee Time", str(e))
        print(f"Could not verify the booking reached confirmation: {e}")
        return False
    except BookingError as e:
        notifier.send("Unable to Book A Tee Time", str(e))
        print(f"Booking failed: {e}")
        return False
    except Exception as e:
        notifier.send("Error: Unable to Book A Tee Time", f"Unexpected error booking course {config.course_number}: {e}")
        print(f"Unexpected error: {e}")
        return False
    else:
        # `confirmed` means the site actually showed the Success confirmation
        # page — CONFIRM is always a human click now, so this can honestly be
        # a cancel or a timeout, not just a booking every time.
        if result.confirmed:
            notifier.send("Tee Time is BOOKED!", f"Booked {config.num_players} {player_type} tee time(s) for {result.tee_time_info}.")
            print(f"----- Tee time reserved for {config.num_players} {player_type}: {result.tee_time_info} -----")
        else:
            notifier.send(
                "Tee Time Not Confirmed",
                f"Reached checkout for {result.tee_time_info} but couldn't verify it was actually confirmed "
                "(cancelled, or no action taken in time).",
            )
            print(f"----- Could not verify booking was confirmed for {result.tee_time_info} -----")
        return result.confirmed


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    config = config_from_args(args)

    if not config.base_url or not config.teesheet_url:
        print("URL / TEESHEET_URL not set — check your .env file", file=sys.stderr)
        return 1

    if not session.session_exists():
        print("No saved session found. Run `python scripts/login.py` first to log in.", file=sys.stderr)
        return 1

    session_ok, reason = session.verify_session(config.teesheet_url)
    if not session_ok:
        print(f"Saved session looks expired ({reason}). Run `python scripts/login.py` to log in again.", file=sys.stderr)
        return 1

    notifier = EmailNotifier(config.email_address, config.email_password, enabled=not config.test_mode)
    try:
        success = try_booking(config, notifier)
    finally:
        notifier.close()

    return 0 if success else 1


if __name__ == "__main__":
    raise SystemExit(main())
