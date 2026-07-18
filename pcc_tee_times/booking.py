"""Playwright automation for the club's tee sheet.

Selectors here were reverse-engineered from the live Angular Material site
(see the original Selenium version in git history) and may need updating if
the site's markup changes.
"""

from __future__ import annotations

import time as time_module
from dataclasses import dataclass
from datetime import datetime
from typing import Callable

from playwright.sync_api import Locator, Page
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from pcc_tee_times.config import BookingConfig
from pcc_tee_times.timing import elapsed_since, wait_for_release

MAX_SCROLL_ATTEMPTS = 20
DEFAULT_TIMEOUT_MS = 8_000
NAVIGATION_TIMEOUT_MS = 30_000
GUEST_INFO_SETTLE_WAIT_MS = 3_000  # let player-count state sync before PROCEED
CAPTCHA_CHALLENGE_WAIT_S = 5 * 60  # how long to wait for a human to solve a CAPTCHA challenge
CONFIRM_WAIT_S = 10 * 60  # how long to wait for a human to review and click CONFIRM/CANCEL
CONFIRMATION_URL_MARKER = "/booking/golf/confirmation"  # only real proof the site actually booked it
CONFIRMATION_LINGER_S = 2 * 60  # leave the Success page open so the human can review/screenshot it

# Everyone hits "Get Slots" the same second it opens, so the site can get
# slow — these govern re-clicking it if the first click comes back with
# nothing, without piling requests onto an already-struggling server.
GET_SLOTS_RETRY_BUDGET_S = 60  # keep re-clicking for up to this long after release
GET_SLOTS_ATTEMPT_TIMEOUT_MS = 15_000  # how long one click gets to render a result
GET_SLOTS_MIN_RETRY_DELAY_MS = 500  # floor delay between clicks even when the site responds fast


class BookingError(Exception):
    """Base class for expected booking failures (as opposed to bugs)."""


class NoSlotsFoundError(BookingError):
    """The course has no slots at all for the reserved day."""


class TeeTimeUnavailableError(BookingError):
    """Scrolled through the whole tee sheet without finding a matching slot."""


class OverlayPopupError(BookingError):
    """The site showed a blocking error overlay (e.g. an already-full slot)."""


class SlotOnHoldError(BookingError):
    """Selected a slot but the site didn't advance to the cart (someone else grabbed it)."""


class SessionExpiredError(BookingError):
    """Got bounced to the login page — the saved session needs a fresh scripts/login.py run."""


class CheckoutValidationError(BookingError):
    """Clicked PROCEED but the page never advanced to the confirmation step (e.g. a site-side
    "select the correct number of players" validation error kept it on the same page)."""


class CaptchaChallengeError(BookingError):
    """A reCAPTCHA image challenge appeared and no human solved it in time."""


@dataclass
class BookingResult:
    success: bool
    tee_time_info: str | None = None
    # True only when the site actually showed the /booking/golf/Confirmation
    # success page — not just "the human did something at the CONFIRM step".
    confirmed: bool = False


class TeeTimeBooker:
    def __init__(
        self,
        page: Page,
        config: BookingConfig,
        log: Callable[[str], None] = print,
        notify: Callable[[str, str], None] = lambda subject, message: None,
    ) -> None:
        self.page = page
        self.config = config
        self.log = log
        self.notify = notify
        page.set_default_timeout(DEFAULT_TIMEOUT_MS)
        page.set_default_navigation_timeout(NAVIGATION_TIMEOUT_MS)

    def _hover(self, locator: Locator, retries: int = 3, attempt_timeout_ms: int = 3_000, retry_delay_ms: int = 500) -> None:
        """Hover with a few fast-failing retries rather than one long wait.

        This runs before the release-second wait, where speed still matters —
        the fix for an occasionally-slow page load is to fail fast and retry,
        not to patiently camp on one long wait and eat into the budget.
        """
        last_error: Exception | None = None
        for attempt in range(1, retries + 1):
            try:
                locator.hover(timeout=attempt_timeout_ms)
                return
            except Exception as e:
                last_error = e
                if attempt < retries:
                    self.log(f"Hover retry {attempt}/{retries} after: {e}")
                    self.page.wait_for_timeout(retry_delay_ms)
        raise last_error

    def _click(self, locator: Locator, retries: int = 3, retry_delay_ms: int = 250) -> None:
        """Click with a couple of retries.

        Deliberately resolves to an ElementHandle and clicks that, rather
        than calling Locator.click() directly: on this site, Locator.click()
        reproducibly crashes inside Playwright's own actionability-diagnostic
        code (a "Cannot read properties of undefined (reading 'includes')"
        TypeError deep in its injected selector-generation script) rather
        than raising a normal timeout — ElementHandle.click() takes a
        simpler, older code path that avoids that codepath entirely.
        """
        last_error: Exception | None = None
        for attempt in range(1, retries + 1):
            try:
                handle = locator.element_handle()
                handle.scroll_into_view_if_needed()
                handle.click()
                return
            except Exception as e:
                last_error = e
                if attempt < retries:
                    self.log(f"Click retry {attempt}/{retries} after: {e}")
                    self.page.wait_for_timeout(retry_delay_ms)
        raise last_error

    # -- navigation -----------------------------------------------------

    def navigate_to_course(self, attempts: int = 2) -> None:
        # The tee sheet is an Angular client-side route: hitting its URL with
        # a hard page load (page.goto) leaves the booking widget unmounted,
        # even though the URL itself is correct. It only renders when reached
        # via in-app navigation, same as a real user clicking through the nav.
        for attempt in range(1, attempts + 1):
            self.page.goto(self.config.base_url)
            if "login" not in self.page.url.lower():
                break
            self.log(f"Bounced to login loading the home page (attempt {attempt}/{attempts})")
            if attempt == attempts:
                raise SessionExpiredError(
                    f"Redirected to login when loading {self.config.base_url}; "
                    "the saved session may need a fresh `python scripts/login.py` run"
                )
            self.page.wait_for_timeout(1_000)

        self._hover(self.page.get_by_role("link", name="Golf", exact=True))
        self._click(self.page.get_by_role("link", name="Book Tee Time", exact=True))
        self.page.wait_for_selector("#bookNowAccords")
        self._click(self.page.locator(".book__now__btn").nth(self.config.course_number - 1))

    def _click_calendar_day(self) -> None:
        cells = self.page.locator(".mat-calendar-body-cell-container")
        self._click(cells.nth(self.config.reservation_day - 1))

    def set_reservation_dates(self) -> None:
        cfg = self.config
        date_inputs = self.page.locator("input")

        # End date picker
        self._click(date_inputs.nth(1))
        if cfg.is_previous_month:
            self._click(self.page.locator("button.mat-calendar-previous-button"))
        if not cfg.is_current_month:
            self._click(self.page.locator("button.mat-calendar-next-button"))
        self._click_calendar_day()

        # Start date picker
        self._click(date_inputs.nth(0))
        if not cfg.is_current_month:
            self._click(self.page.locator("button.mat-calendar-next-button"))
        self._click_calendar_day()

    # -- get slots --------------------------------------------------------

    def wait_and_click_get_slots(self) -> None:
        start = datetime.now()
        wait_for_release(self.config.timing, log=self.log)
        elapsed_since(start, "Waiting at GET SLOTS", log=self.log)

        # ".submit-button" is shared with per-slot "BOOK" buttons elsewhere on
        # this page (Angular Material MDC button), which makes it ambiguous
        # by class alone and was tripping a Playwright-internal crash when it
        # tried to disambiguate. The visible label is unique, so match on that.
        get_slots_button = self.page.get_by_role("button", name="GET SLOTS")
        any_slot = self.page.locator(".available-slot")
        no_slots_message = self.page.get_by_text("No Slots Found")
        response_landed = any_slot.first.or_(no_slots_message.first)

        # Everyone clicks the instant slots open, so the site can get slow —
        # if the first click comes back with nothing, keep re-clicking, but
        # only once we've confirmed the previous click's result actually
        # rendered (never fire a click while the last one is still in
        # flight), and only for a bounded time budget rather than forever.
        deadline = time_module.monotonic() + GET_SLOTS_RETRY_BUDGET_S
        attempt = 0
        while True:
            attempt += 1
            self._click(get_slots_button)
            elapsed_since(start, f"Clicked GET SLOTS (attempt {attempt})", log=self.log)
            try:
                response_landed.wait_for(state="visible", timeout=GET_SLOTS_ATTEMPT_TIMEOUT_MS)
            except PlaywrightTimeoutError:
                self.log(f"No response to GET SLOTS within {GET_SLOTS_ATTEMPT_TIMEOUT_MS}ms (attempt {attempt}) — site may be under load")
            else:
                if any_slot.count() > 0:
                    elapsed_since(start, f"Slots appeared (attempt {attempt})", log=self.log)
                    return
                self.log(f"'No Slots Found' on attempt {attempt}")

            if time_module.monotonic() >= deadline:
                raise NoSlotsFoundError(
                    f"No slots found on course {self.config.course_number} after retrying GET SLOTS "
                    f"for {GET_SLOTS_RETRY_BUDGET_S}s"
                )
            self.page.wait_for_timeout(GET_SLOTS_MIN_RETRY_DELAY_MS)

    def _scroll_container(self) -> Locator:
        return self.page.locator("#scrollContainer")

    def _available_slots(self) -> Locator:
        return self.page.locator(".available-slot:not(.booked-slot)")

    def _select_players(self, num_players: int) -> None:
        # BOOK opens a mat-menu overlay with menuitem buttons labeled
        # "1 Player", "2 Players", etc. — not the <li> elements this used
        # to look for inside .guest-container.
        label = f"{num_players} Player" if num_players == 1 else f"{num_players} Players"
        guest_pane = self.page.locator(".guest-container")
        self._click(guest_pane.get_by_role("menuitem", name=label))

    def _scroll_once(self) -> bool:
        """Scroll the tee sheet down one page. Returns False if already at the bottom."""
        container = self._scroll_container()
        scroll_top, scroll_height = container.evaluate(
            "el => [el.scrollTop, el.scrollHeight]"
        )
        container.evaluate("el => { el.scrollTop += el.offsetHeight; }")
        new_scroll_top = container.evaluate("el => el.scrollTop")
        return new_scroll_top != scroll_top or new_scroll_top < scroll_height

    def select_slot(self) -> None:
        # wait_and_click_get_slots() already confirmed at least one slot
        # rendered (retrying GET SLOTS itself until it did, or raising
        # NoSlotsFoundError) — this just picks one with enough capacity.
        cfg = self.config
        if cfg.book_first_avail and not cfg.afternoon_round:
            self._select_first_available()
        else:
            self._select_by_tee_time()

    def _select_first_available(self) -> None:
        for attempt in range(1, MAX_SCROLL_ATTEMPTS + 1):
            for slot in self._available_slots().all():
                slot_time = slot.locator(".schedule-time").inner_text().strip()
                chips = slot.locator(".player-chip-detail").count()
                open_spots = 4 - chips
                self.log(f"  slot {slot_time}: {chips} booked -> {open_spots} open (need {self.config.num_players})")
                if open_spots >= self.config.num_players:
                    self.log(f"Booking slot {slot_time} ({open_spots} open spots)")
                    self._click(slot.locator(".submit-button"))
                    self._select_players(self.config.num_players)
                    return
            self.log(f"Scrolling ({attempt}/{MAX_SCROLL_ATTEMPTS}) -- looking for a slot with {self.config.num_players} open spots")
            if not self._scroll_once():
                break
        raise TeeTimeUnavailableError(
            f"No slot with {self.config.num_players} open spots found on course {self.config.course_number}"
        )

    def _select_by_tee_time(self) -> None:
        cfg = self.config
        for attempt in range(1, MAX_SCROLL_ATTEMPTS + 1):
            for slot in self._available_slots().all():
                slot_time = slot.locator(".schedule-time").inner_text().strip()
                matches = (slot_time in cfg.desired_tee_time) if cfg.afternoon_round else (slot_time == cfg.desired_tee_time)
                if not matches:
                    continue
                chips = slot.locator(".player-chip-detail").count()
                open_spots = 4 - chips
                self.log(f"  slot {slot_time}: {chips} booked -> {open_spots} open (need {cfg.num_players})")
                if open_spots >= cfg.num_players:
                    self.log(f"Booking slot {slot_time} ({open_spots} open spots)")
                    self._click(slot.locator(".submit-button"))
                    self._select_players(cfg.num_players)
                    return
            self.log(f"Scrolling ({attempt}/{MAX_SCROLL_ATTEMPTS}) -- looking for tee time {cfg.desired_tee_time}")
            if not self._scroll_once():
                break
        raise TeeTimeUnavailableError(
            f"Tee time {cfg.desired_tee_time} not available on course {cfg.course_number} for day {cfg.reservation_day}"
        )

    # -- guest info / cart --------------------------------------------------

    def complete_guest_info(self) -> None:
        cfg = self.config
        # Wait for the actual URL transition rather than the loader element:
        # "loader-hidden" is attached (just not visible) on the *previous*
        # page too, so checking it here doesn't prove Angular's router has
        # actually navigated to /guestinfo yet — checking self.page.url right
        # after it resolves races the navigation and false-positives as
        # "on hold".
        try:
            self.page.wait_for_url(lambda url: "guestinfo" in url, timeout=10_000)
        except PlaywrightTimeoutError:
            raise SlotOnHoldError(
                f"Did not advance to guest info after selecting players on course {cfg.course_number}; slot is likely on hold"
            )
        # state="attached" (not the default "visible"): "loader-hidden" is the
        # class applied when the loader itself is hidden (display:none), so
        # waiting for it to become "visible" would time out by definition.
        # We just need it present in the DOM, same as the original Selenium
        # bot's presence_of_element_located check.
        self.page.wait_for_selector(".loader-hidden", state="attached")

        if cfg.book_guests:
            self._click(self.page.get_by_text("My Guest", exact=True))

        # The logged-in member is selected by default; add cfg.num_players - 1
        # more by clicking the "+" (control_point) icon on the top N-1 rows
        # of the Available Members list, top to bottom.
        add_buttons = self.page.locator("mat-icon", has_text="control_point")
        for i in range(cfg.num_players - 1):
            self.log(f"Adding player {i + 2}/{cfg.num_players}")
            self._click(add_buttons.nth(i))

        # The slot is already held for several minutes at this point, so
        # there's no rush — clicking PROCEED before Angular's player-count
        # state has actually finished syncing produced a site-side "select
        # the correct number of players first" error. Give it a beat.
        self.log(f"Waiting {GUEST_INFO_SETTLE_WAIT_MS}ms for player selection to settle before PROCEED")
        self.page.wait_for_timeout(GUEST_INFO_SETTLE_WAIT_MS)

    def _pass_recaptcha(self) -> None:
        """Click the reCAPTCHA checkbox; if that alone doesn't satisfy it,
        email for help and wait right here (same browser, same held slot)
        for a human to solve the challenge.

        Google scores the browser/session and sometimes accepts the
        checkbox click alone with no puzzle — a real, established browser
        session is more likely to get that pass. Clicking the visible
        checkbox is a normal user action, not automation evasion; solving
        an actual image-selection puzzle programmatically is not something
        this bot does.
        """
        recaptcha_frame = self.page.frame_locator('iframe[title="reCAPTCHA"]')
        checkbox = recaptcha_frame.locator("#recaptcha-anchor")
        try:
            checkbox.wait_for(state="visible", timeout=8_000)
        except PlaywrightTimeoutError:
            return  # no CAPTCHA on this page at all

        self._click(checkbox)
        self.page.wait_for_timeout(2_000)  # let it decide whether a challenge is needed
        if checkbox.get_attribute("aria-checked") == "true":
            self.log("reCAPTCHA passed on checkbox click alone")
            return

        self.log("reCAPTCHA challenge appeared — emailing for manual help")
        self.notify(
            "Tee Time On Hold: CAPTCHA Needs You",
            f"Course {self.config.course_number}, day {self.config.reservation_day} is held in the cart "
            f"but reCAPTCHA needs a human to solve it before CONFIRM. Go to the browser now — the hold won't last long.",
        )
        deadline = time_module.monotonic() + CAPTCHA_CHALLENGE_WAIT_S
        while time_module.monotonic() < deadline:
            if checkbox.get_attribute("aria-checked") == "true":
                self.log("CAPTCHA solved — continuing")
                return
            self.page.wait_for_timeout(2_000)
        raise CaptchaChallengeError(
            f"reCAPTCHA challenge on course {self.config.course_number} was not solved within "
            f"{CAPTCHA_CHALLENGE_WAIT_S}s"
        )

    def checkout(self) -> tuple[str, bool]:
        """Returns (tee_time_info, confirmed) — confirmed is True only if the
        site actually showed the /booking/golf/Confirmation success page."""
        cart = self.page.locator(".shopping-cart-container")
        # Scoped to `cart`, not page-wide: an unrelated global "SHOPPING CART"
        # page label also carries the .cart-header-label class elsewhere on
        # the page, which made this ambiguous (2 matches) without scoping.
        tee_time_info = cart.locator(".cart-header-label").first.inner_text()
        tee_time_info = tee_time_info.replace(" - GOLF", "").replace("\n", " - ")

        # PROCEED/CANCEL live in .proceed-container, a *sibling* of
        # .shopping-cart-container, not a descendant of it.
        proceed_button = self.page.locator(".proceed-container").get_by_role("button", name="PROCEED")
        if not proceed_button.is_enabled():
            raise OverlayPopupError(
                f"Proceed button not active on course {self.config.course_number}; may be an overlapping tee time"
            )
        self._click(proceed_button)

        # state="attached" (not the default "visible"): "loader-hidden" is the
        # class applied when the loader itself is hidden (display:none), so
        # waiting for it to become "visible" would time out by definition.
        # We just need it present in the DOM, same as the original Selenium
        # bot's presence_of_element_located check.
        self.page.wait_for_selector(".loader-hidden", state="attached")
        # Singular "detail", not "details" — the outer BOOKING DETAILS panel's
        # actual class, confirmed against the live page.
        confirm_container = self.page.locator(".booking-detail-container")
        confirm_button = confirm_container.get_by_role("button", name="CONFIRM")

        # Don't just assume PROCEED worked: if the site rejected it (e.g. a
        # "select the correct number of players" validation error, or "tee
        # time(s) booked overlapping with the run time") it stays on the
        # same page with PROCEED/CANCEL still showing, never CONFIRM —
        # constructing the locator above doesn't fail on its own, so without
        # this check a rejected PROCEED was being silently reported as booked.
        try:
            confirm_button.wait_for(state="visible", timeout=10_000)
        except PlaywrightTimeoutError:
            # Could be a real, human-actionable problem shown right on the
            # page (e.g. that overlapping-tee-time banner) rather than a
            # timing fluke. Email and wait for a human to fix it and click
            # PROCEED themselves, instead of giving up after one 10s check —
            # always, in --test too: reporting fake success would be worse
            # than a real wait; cli.py softens how test mode *reports* a
            # final failure without ever pretending it actually booked.
            self.log(f"PROCEED did not advance — emailing and waiting up to {CONFIRM_WAIT_S}s for a human to resolve it")
            self.notify(
                "Tee Time Needs Attention",
                f"Course {self.config.course_number}, day {self.config.reservation_day}: stuck at guest info — "
                "PROCEED didn't advance. Go look at the browser, the site may be showing an error that needs "
                f"your input (e.g. an overlapping tee time). Waiting up to {CONFIRM_WAIT_S // 60} minutes for you "
                "to fix it and click PROCEED yourself.",
            )
            try:
                confirm_button.wait_for(state="visible", timeout=CONFIRM_WAIT_S * 1000)
            except PlaywrightTimeoutError:
                raise CheckoutValidationError(
                    f"PROCEED did not advance to the confirmation page on course {self.config.course_number}"
                )

        self._pass_recaptcha()

        # The human always makes the final call — the bot never auto-clicks
        # CONFIRM, in --test or --live. Notify and wait here (same browser,
        # same held slot) for them to click CONFIRM (books it for real) or
        # CANCEL (lets it go), for as long as the site's own hold allows.
        self.notify(
            "Tee Time Ready to Confirm",
            f"Course {self.config.course_number}, day {self.config.reservation_day} is ready — "
            "go to the browser and click CONFIRM to book it, or CANCEL to let it go.",
        )
        self.log(f"Waiting up to {CONFIRM_WAIT_S}s for a human to click CONFIRM or CANCEL in the browser")
        deadline = time_module.monotonic() + CONFIRM_WAIT_S
        while time_module.monotonic() < deadline:
            if CONFIRMATION_URL_MARKER in self.page.url.lower():
                self.log(f"Booking confirmed — leaving the success page open for {CONFIRMATION_LINGER_S}s to review")
                self.page.wait_for_timeout(CONFIRMATION_LINGER_S * 1000)
                return tee_time_info, True
            if confirm_button.count() == 0:
                self.log("Checkout page moved on without reaching the confirmation page — likely cancelled")
                return tee_time_info, False
            self.page.wait_for_timeout(3_000)
        self.log(f"No action taken within {CONFIRM_WAIT_S}s")
        return tee_time_info, False

    # -- orchestration --------------------------------------------------

    def run(self) -> BookingResult:
        self.navigate_to_course()
        self.set_reservation_dates()
        self.wait_and_click_get_slots()
        self.select_slot()
        self.complete_guest_info()
        tee_time_info, confirmed = self.checkout()
        return BookingResult(success=True, tee_time_info=tee_time_info, confirmed=confirmed)
