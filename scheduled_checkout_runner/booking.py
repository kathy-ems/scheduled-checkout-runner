"""Playwright automation for the club's listing.

Selectors here were reverse-engineered from the live Angular Material site
(see the original Selenium version in git history) and may need updating if
the site's markup changes.
"""

from __future__ import annotations

import re
import time as time_module
from dataclasses import dataclass
from datetime import datetime
from typing import Callable

from playwright.sync_api import Locator, Page
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from scheduled_checkout_runner.config import BookingConfig
from scheduled_checkout_runner.timing import elapsed_since, wait_for_release

MAX_SCROLL_ATTEMPTS = 20
SELECT_SLOT_REFRESH_ATTEMPTS = 8  # full scans of the listing before giving up
SELECT_SLOT_REFRESH_DELAY_MS = 2_000  # pause before re-clicking GET SLOTS on scan 2+
DEFAULT_TIMEOUT_MS = 8_000
NAVIGATION_TIMEOUT_MS = 30_000
GUEST_INFO_URL_MARKER = "/booking/golf/guestinfo"
GUEST_INFO_HANDOFF_WAIT_S = 10 * 60  # how long to leave the guest info page open for a human to finish
PROCEED_SCROLL_SETTLE_MS = 1_000  # let the cart re-render after adding attendees before scrolling

# Everyone hits "Get Slots" the same second it opens, so the site can get
# slow — these govern re-clicking it if the first click comes back with
# nothing, without piling requests onto an already-struggling server.
GET_SLOTS_RETRY_BUDGET_S = 60  # keep re-clicking for up to this long after release
GET_SLOTS_ATTEMPT_TIMEOUT_MS = 15_000  # how long one click gets to render a result
GET_SLOTS_MIN_RETRY_DELAY_MS = 500  # floor delay between clicks even when the site responds fast
NO_SLOTS_LINGER_S = 5 * 60  # leave a real "No Slots Found" on screen before giving up

# "Slot already on hold" popup: someone else is mid-checkout on the slot we
# picked. Keep re-pressing GET SLOTS (at most once a second, each time
# waiting for the slot payload to reload) and try the slot again.
HOLD_POPUP_TEXT = re.compile(r"on hold", re.IGNORECASE)
HOLD_RETRY_BUDGET_S = 11 * 60  # the site's own hold lasts 10 min, so outlast it
HOLD_RETRY_MIN_INTERVAL_S = 1.0  # at most one GET SLOTS press per second
HOLD_POPUP_WAIT_MS = 5_000  # how long BOOK gets to show the party menu or the popup

# The "This slot is already on hold" message only flashes on screen for a
# moment, so polling for it misses it. Watch the DOM for it instead and
# latch a flag the moment it's added, however briefly it stays.
HOLD_WATCHER_JS = r"""
(() => {
  if (window.__slotHeldWatcher) return;
  const re = /on hold/i;
  const skip = n => n.nodeType === 1 && (n.tagName === 'STYLE' || n.tagName === 'SCRIPT');
  const start = () => {
    const obs = new MutationObserver(muts => {
      for (const m of muts) {
        if (m.type === 'characterData') {
          if (re.test(m.target.textContent || '')) { window.__slotHeld = true; return; }
          continue;
        }
        for (const n of m.addedNodes) {
          if (skip(n)) continue;
          if (re.test(n.textContent || '')) { window.__slotHeld = true; return; }
        }
      }
    });
    obs.observe(document.documentElement, {childList: true, subtree: true, characterData: true});
    window.__slotHeldWatcher = obs;
  };
  if (document.documentElement) start();
  else document.addEventListener('DOMContentLoaded', start);
})();
"""


class BookingError(Exception):
    """Base class for expected booking failures (as opposed to bugs)."""


class NoSlotsFoundError(BookingError):
    """The venue has no slots at all for the reserved day."""


class SlotUnavailableError(BookingError):
    """Scrolled through the whole listing without finding a matching slot."""


class SlotOnHoldError(BookingError):
    """Selected a slot but the site didn't advance to the cart (someone else grabbed it)."""


class SlotHeldError(BookingError):
    """The site showed its "slot already on hold" popup — retry via GET SLOTS."""


class SessionExpiredError(BookingError):
    """Got bounced to the login page — the saved session needs a fresh scripts/login.py run."""


@dataclass
class BookingResult:
    slot_time: str


class SlotBooker:
    def __init__(
        self,
        page: Page,
        config: BookingConfig,
        log: Callable[[str], None] = print,
    ) -> None:
        self.page = page
        self.config = config
        self.log = log
        self.selected_slot_time: str | None = None
        page.set_default_timeout(DEFAULT_TIMEOUT_MS)
        page.set_default_navigation_timeout(NAVIGATION_TIMEOUT_MS)
        # Catch the "already on hold" message whether it's a page toast or a
        # native alert (Playwright would otherwise auto-dismiss the alert
        # unseen). With a dialog listener attached Playwright no longer
        # auto-dismisses, so _on_dialog must close every dialog itself.
        self._held_seen = False
        page.on("dialog", self._on_dialog)
        page.add_init_script(HOLD_WATCHER_JS)

    def _on_dialog(self, dialog) -> None:
        held = bool(HOLD_POPUP_TEXT.search(dialog.message or ""))
        self.log(f"Browser alert: {dialog.message!r}")
        try:
            # Same as Playwright's default for anything else: dismiss.
            dialog.accept() if held else dialog.dismiss()
        except Exception:
            pass
        if held:
            self._held_seen = True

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

    def navigate_to_venue(self, attempts: int = 2) -> None:
        # The listing is an Angular client-side route: hitting its URL with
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
        self._click(self.page.locator(".book__now__btn").nth(self.config.venue_number - 1))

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
        # if a click gets no response at all, keep re-clicking, but only
        # once we've confirmed the previous click's result actually rendered
        # (never fire a click while the last one is still in flight), and
        # only for a bounded time budget rather than forever. A real "No
        # Slots Found" response is different: that's the site definitively
        # answering, not a symptom of the release-second race, so it's not
        # worth retrying at all — one confirmed "no slots" is conclusive.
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
                self.log(f"'No Slots Found' — leaving it on screen for {NO_SLOTS_LINGER_S}s before giving up")
                self.page.wait_for_timeout(NO_SLOTS_LINGER_S * 1000)
                raise NoSlotsFoundError(f"No slots found on venue {self.config.venue_number}")

            if time_module.monotonic() >= deadline:
                self.log(f"Gave up after {GET_SLOTS_RETRY_BUDGET_S}s of retries — leaving it on screen for {NO_SLOTS_LINGER_S}s")
                self.page.wait_for_timeout(NO_SLOTS_LINGER_S * 1000)
                raise NoSlotsFoundError(
                    f"No slots found on venue {self.config.venue_number} after retrying GET SLOTS "
                    f"for {GET_SLOTS_RETRY_BUDGET_S}s"
                )
            self.page.wait_for_timeout(GET_SLOTS_MIN_RETRY_DELAY_MS)

    def _scroll_container(self) -> Locator:
        return self.page.locator("#scrollContainer")

    def _available_slots(self) -> Locator:
        return self.page.locator(".available-slot:not(.booked-slot)")

    def _select_party_size(self, party_size: int) -> None:
        # BOOK opens a mat-menu overlay with menuitem buttons labeled
        # "1 Player", "2 Players", etc. — not the <li> elements this used
        # to look for inside .guest-container. exact=True matters: venues
        # offering up to 14+ attendees mean name="4 Players" without it also
        # substring-matches "14 Players", a strict-mode ambiguity that hung
        # retries indefinitely instead of raising a clean error.
        label = f"{party_size} Player" if party_size == 1 else f"{party_size} Players"
        guest_pane = self.page.locator(".guest-container")
        menu_item = guest_pane.get_by_role("menuitem", name=label, exact=True)
        # BOOK either opens the party-size menu or, if someone else is
        # mid-checkout on this slot, the "already on hold" popup.
        try:
            menu_item.or_(self._hold_popup()).first.wait_for(state="visible", timeout=HOLD_POPUP_WAIT_MS)
        except PlaywrightTimeoutError:
            pass  # fall through to the click's own retries/error
        self._raise_if_held()
        self._click(menu_item)

    def _scroll_once(self) -> bool:
        """Scroll the listing down one page. Returns False if already at the bottom."""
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
        for scan in range(1, SELECT_SLOT_REFRESH_ATTEMPTS + 1):
            try:
                if cfg.book_first_avail and not cfg.late_session:
                    self._select_first_available()
                else:
                    self._select_by_slot_time()
                return
            except SlotUnavailableError:
                if scan == SELECT_SLOT_REFRESH_ATTEMPTS:
                    raise
                # A full scroll with nothing matching isn't necessarily the
                # final answer — slots can free up while scanning (a hold
                # expires, someone cancels) — so refresh via GET SLOTS and
                # scan again from the top rather than giving up immediately.
                self.log(f"No matching slot after a full scroll (scan {scan}/{SELECT_SLOT_REFRESH_ATTEMPTS}) — refreshing GET SLOTS and scanning again")
                self._refresh_get_slots()

    def _refresh_get_slots(self) -> None:
        self._scroll_container().evaluate("el => { el.scrollTop = 0; }")
        any_slot = self.page.locator(".available-slot")
        no_slots_message = self.page.get_by_text("No Slots Found")
        self.page.wait_for_timeout(SELECT_SLOT_REFRESH_DELAY_MS)
        self._click(self.page.get_by_role("button", name="GET SLOTS"))
        try:
            any_slot.first.or_(no_slots_message.first).wait_for(state="visible", timeout=GET_SLOTS_ATTEMPT_TIMEOUT_MS)
        except PlaywrightTimeoutError:
            pass  # let the next scan's own checks (_raise_if_no_slots etc.) sort it out
        if any_slot.count() == 0:
            raise NoSlotsFoundError(f"No slots found on venue {self.config.venue_number}")

    def _select_first_available(self) -> None:
        for attempt in range(1, MAX_SCROLL_ATTEMPTS + 1):
            for slot in self._available_slots().all():
                try:
                    slot_time = slot.locator(".schedule-time").inner_text(timeout=1_000).strip()
                except PlaywrightTimeoutError:
                    continue  # listing re-rendered under us; this element is gone
                chips = slot.locator(".player-chip-detail").count()
                open_spots = 4 - chips
                self.log(f"  slot {slot_time}: {chips} booked -> {open_spots} open (need {self.config.party_size})")
                if open_spots >= self.config.party_size:
                    self.log(f"Booking slot {slot_time} ({open_spots} open spots)")
                    self._click(slot.locator(".submit-button"))
                    self._select_party_size(self.config.party_size)
                    self.selected_slot_time = slot_time
                    return
            self.log(f"Scrolling ({attempt}/{MAX_SCROLL_ATTEMPTS}) -- looking for a slot with {self.config.party_size} open spots")
            if not self._scroll_once():
                break
        raise SlotUnavailableError(
            f"No slot with {self.config.party_size} open spots found on venue {self.config.venue_number}"
        )

    def _select_by_slot_time(self) -> None:
        cfg = self.config
        for attempt in range(1, MAX_SCROLL_ATTEMPTS + 1):
            for slot in self._available_slots().all():
                try:
                    slot_time = slot.locator(".schedule-time").inner_text(timeout=1_000).strip()
                except PlaywrightTimeoutError:
                    continue  # listing re-rendered under us; this element is gone
                matches = (slot_time in cfg.desired_slot_time) if cfg.late_session else (slot_time == cfg.desired_slot_time)
                if not matches:
                    continue
                chips = slot.locator(".player-chip-detail").count()
                open_spots = 4 - chips
                self.log(f"  slot {slot_time}: {chips} booked -> {open_spots} open (need {cfg.party_size})")
                if open_spots >= cfg.party_size:
                    self.log(f"Booking slot {slot_time} ({open_spots} open spots)")
                    self._click(slot.locator(".submit-button"))
                    self._select_party_size(cfg.party_size)
                    self.selected_slot_time = slot_time
                    return
            self.log(f"Scrolling ({attempt}/{MAX_SCROLL_ATTEMPTS}) -- looking for slot {cfg.desired_slot_time}")
            if not self._scroll_once():
                break
        raise SlotUnavailableError(
            f"Slot {cfg.desired_slot_time} not available on venue {cfg.venue_number} for day {cfg.reservation_day}"
        )

    # -- "slot already on hold" handling ------------------------------------

    def _hold_popup(self) -> Locator:
        return self.page.get_by_text(HOLD_POPUP_TEXT)

    def _raise_if_held(self) -> None:
        seen = self._held_seen
        try:
            seen = self.page.evaluate("() => { const v = window.__slotHeld === true; window.__slotHeld = false; return v; }") or seen
        except Exception:
            pass  # mid-navigation; the alert flag / visible check still apply
        if not seen:
            try:
                seen = self._hold_popup().first.is_visible()
            except Exception:
                pass
        if seen:
            self._held_seen = False
            raise SlotHeldError("Slot already on hold")

    def _dismiss_hold_popup(self) -> None:
        overlay = self.page.locator(
            "mat-dialog-container, .mat-mdc-dialog-container, "
            "snack-bar-container, .mat-mdc-snack-bar-container"
        )
        buttons = overlay.get_by_role("button")
        try:
            if buttons.count() > 0:
                buttons.first.click(timeout=2_000)
        except Exception as e:
            self.log(f"Couldn't click the hold popup's button ({e}) — pressing Escape instead")
        # Escape also closes a party-size menu left open behind the popup.
        self.page.keyboard.press("Escape")
        try:
            self._hold_popup().first.wait_for(state="hidden", timeout=2_000)
        except PlaywrightTimeoutError:
            pass  # GET SLOTS is still worth trying

    def _reload_slots_after_hold(self) -> None:
        """Press GET SLOTS and wait for the slot payload to come back and render."""
        try:
            self._scroll_container().evaluate("el => { el.scrollTop = 0; }")
        except Exception:
            pass
        any_slot = self.page.locator(".available-slot")
        no_slots_message = self.page.get_by_text("No Slots Found")
        try:
            with self.page.expect_response(
                lambda r: r.request.resource_type in ("xhr", "fetch"),
                timeout=GET_SLOTS_ATTEMPT_TIMEOUT_MS,
            ) as response_info:
                self._click(self.page.get_by_role("button", name="GET SLOTS"))
            self.log(f"Slot payload reloaded ({response_info.value.url})")
        except PlaywrightTimeoutError:
            self.log(f"No slot payload within {GET_SLOTS_ATTEMPT_TIMEOUT_MS}ms after GET SLOTS")
        try:
            any_slot.first.or_(no_slots_message.first).wait_for(state="visible", timeout=GET_SLOTS_ATTEMPT_TIMEOUT_MS)
        except PlaywrightTimeoutError:
            pass  # the next scan sorts it out
        if any_slot.count() == 0:
            raise NoSlotsFoundError(f"No slots found on venue {self.config.venue_number}")

    def _wait_for_guest_info_or_hold(self, timeout_ms: int = 6_000) -> None:
        deadline = time_module.monotonic() + timeout_ms / 1000
        while time_module.monotonic() < deadline:
            if GUEST_INFO_URL_MARKER in self.page.url.lower():
                return
            self._raise_if_held()
            self.page.wait_for_timeout(200)
        # The "already on hold" message isn't reliably detectable in the DOM,
        # but its effect is: the site never advances to guest info. Treat
        # that the same way and let the caller retry via GET SLOTS.
        raise SlotHeldError("Did not advance to guest info — slot is likely on hold")

    def select_slot_retrying_holds(self) -> None:
        deadline = time_module.monotonic() + HOLD_RETRY_BUDGET_S
        attempt = 0
        last_press = 0.0
        while True:
            attempt += 1
            self._held_seen = False
            try:
                self.page.evaluate("() => { window.__slotHeld = false; }")
            except Exception:
                pass
            try:
                self.select_slot()
                self._wait_for_guest_info_or_hold()
                return
            except (SlotHeldError, PlaywrightTimeoutError) as e:
                if isinstance(e, PlaywrightTimeoutError):
                    # The listing re-rendered under a click mid-retry — just go round again.
                    self.log(f"Click missed while the listing reloaded ({type(e).__name__}) — retrying")
                    try:
                        self.page.keyboard.press("Escape")
                    except Exception:
                        pass
                if time_module.monotonic() >= deadline:
                    raise SlotOnHoldError(
                        f"Slot still on hold after retrying GET SLOTS for {HOLD_RETRY_BUDGET_S}s"
                    )
                self.log(f"Slot on hold (attempt {attempt}) — re-pressing GET SLOTS")
                self._dismiss_hold_popup()
                wait_s = HOLD_RETRY_MIN_INTERVAL_S - (time_module.monotonic() - last_press)
                if wait_s > 0:
                    self.page.wait_for_timeout(int(wait_s * 1000))
                last_press = time_module.monotonic()
                self._reload_slots_after_hold()

    # -- guest info handoff ---------------------------------------------------

    def wait_at_guest_info(self) -> None:
        """Once the slot is held on the guest info page, add the attendees,
        then stop and leave the browser there for a human to finish checkout."""
        cfg = self.config
        # Wait for the actual URL transition rather than the loader element:
        # "loader-hidden" is attached (just not visible) on the *previous*
        # page too, so checking it here doesn't prove Angular's router has
        # actually navigated to /guestinfo yet.
        try:
            self.page.wait_for_url(lambda url: GUEST_INFO_URL_MARKER in url.lower(), timeout=10_000)
        except PlaywrightTimeoutError:
            raise SlotOnHoldError(
                f"Did not advance to guest info after selecting attendees on venue {cfg.venue_number}; slot is likely on hold"
            )
        # state="attached" (not the default "visible"): "loader-hidden" is the
        # class applied when the loader itself is hidden (display:none), so
        # waiting for it to become "visible" would time out by definition.
        self.page.wait_for_selector(".loader-hidden", state="attached")

        # The logged-in member is selected by default; add cfg.party_size - 1
        # more by clicking the "+" (control_point) icon on the top N-1 rows
        # of the Available Members list, top to bottom.
        add_buttons = self.page.locator("mat-icon", has_text="control_point")
        for i in range(cfg.party_size - 1):
            self.log(f"Adding attendee {i + 2}/{cfg.party_size}")
            self._click(add_buttons.nth(i))

        self._scroll_to_proceed()

        self.log(
            f"Slot {self.selected_slot_time} held at guest info — stopping here. "
            f"Browser stays open for {GUEST_INFO_HANDOFF_WAIT_S // 60} minutes for you to finish checkout."
        )
        self.page.wait_for_timeout(GUEST_INFO_HANDOFF_WAIT_S * 1000)

    def _scroll_to_proceed(self, attempts: int = 3) -> None:
        """Bring PROCEED on screen so the human can click it right away.

        Best effort: the slot is already held, so a failure here shouldn't
        end the run.
        """
        # PROCEED/CANCEL live in .proceed-container, a *sibling* of
        # .shopping-cart-container, not a descendant of it.
        proceed_button = self.page.locator(".proceed-container").get_by_role("button", name="PROCEED")
        for attempt in range(1, attempts + 1):
            # Adding attendees re-renders the cart, which shifts the layout
            # after the fact — scrolling immediately got undone. Let it settle.
            self.page.wait_for_timeout(PROCEED_SCROLL_SETTLE_MS)
            try:
                # The page scrolls inside nested containers (.router-content,
                # .cart-container), not the window; native scrollIntoView
                # scrolls every scrollable ancestor, and block: "center" lands
                # it mid-screen instead of flush against an edge.
                proceed_button.evaluate("el => el.scrollIntoView({block: 'center', inline: 'nearest'})")
                in_view = proceed_button.evaluate(
                    "el => { const r = el.getBoundingClientRect();"
                    " return r.top >= 0 && r.bottom <= window.innerHeight; }"
                )
            except Exception as e:
                self.log(f"Could not scroll to PROCEED (attempt {attempt}/{attempts}): {e}")
                continue
            if in_view:
                self.log("Scrolled PROCEED into view")
                return
            self.log(f"PROCEED still off screen after scrolling (attempt {attempt}/{attempts})")
        self.log("Gave up scrolling to PROCEED — scroll down to it by hand")

    # -- orchestration --------------------------------------------------

    def run(self) -> BookingResult:
        self.navigate_to_venue()
        self.set_reservation_dates()
        self.wait_and_click_get_slots()
        self.select_slot_retrying_holds()
        self.wait_at_guest_info()
        return BookingResult(slot_time=self.selected_slot_time)
