---
name: scheduled-checkout
description: Book (or test-book) a slot on the club's member portal — handles session login and runs the timed booking bot in scheduled_checkout_runner/. Use when the user asks to book a slot, test the slot bot, check/refresh the login session, or set up a cron entry for a recurring booking.
user-invocable: true
allowed-tools:
  - Bash(python3 *)
  - Bash(cat *)
  - Bash(crontab *)
  - Read
---

# /scheduled-checkout — Reservation Booking Bot

Drives `scheduled_checkout_runner/` (a Playwright booking slot booking bot) from this
directory. Arguments passed: `$ARGUMENTS`.

## How this is split, and why

New slots release at an exact second (10pm Eastern by default — this
machine only runs in Eastern time; `--get-slots-at` can override it) and get
grabbed within seconds. Login (including CAPTCHA) can't happen in that window
— so login and booking are two separate steps:

1. **Login** (`scripts/login.py`) — opens a real, visible browser, pre-fills
   credentials from `.env`, and waits for a human to solve the CAPTCHA. Saves
   `storage_state.json` (cookies + localStorage).
2. **Booking** (`python -m scheduled_checkout_runner.cli`) — loads that saved session
   into a fresh browser context and runs the fast, deterministic race: wait
   for the release second, click "Get Slots", grab a slot, check out.

If Claude in Chrome is connected in this session, you *may* offer to drive
the login page in the user's real Chrome as an interactive alternative to
step 1 — but `scripts/login.py` is the reliable default since it doesn't
depend on an active chat session (cron jobs can't use Claude in Chrome).

## Steps

1. **Check the session.** Run:
   ```
   python3 -c "from scheduled_checkout_runner import config; print(config.STORAGE_STATE_PATH.exists())"
   ```
   If `False`, or if a prior `cli` run reported the session expired, tell the
   user to run `python3 scripts/login.py` in their own terminal (it opens a
   visible browser window — this isn't something to run headlessly on their
   behalf) and wait for them to confirm it finished before continuing.

2. **Parse the request into flags — this is the point of the skill: the user
   should never have to type flags themselves.** Map plain language onto
   `scheduled_checkout_runner.cli`'s argparse flags (see `scheduled_checkout_runner/config.py` for
   the full list): `--venue`, `--party-size`, `--day`, `--slot-time`,
   `--first-available` / `--specific-time`, `--late-session`,
   `--auto-date`, `--get-slots-at`.
   For example,
   "book venue 4 for 2 attendees on the 21st" becomes `--venue 4 --party-size 2
   --day 21`; "get slots at 7:20pm" or "run this at 1920" becomes
   `--get-slots-at 1920` (24h HHMM — convert a spoken time to that format).
   A bare day-of-month always means the next *future* occurrence of that
   day — never today, never the past. If the number is greater than today's
   day it's the current month; otherwise it's next month and needs
   `--next-month`. On Oct 8, "the 21st" is Oct 21 (`--day 21`) and "the
   8th" is Nov 8 (`--day 8 --next-month`). This rule settles the month on
   its own — don't ask the user which one they meant.
   If something else is ambiguous or missing (which venue, how many
   attendees), ask — don't guess at what gets booked.

3. **The bot stops at the guest info page.** Once a slot is held and the
   page reaches `/booking/golf/guestinfo`, the bot adds `--party-size`
   attendees, then does nothing more and leaves the browser open for 10
   minutes. The human clicks PROCEED, handles reCAPTCHA, and clicks CONFIRM themselves; that's the
   actual booking decision, not something this skill or the flags make.
   `--test` clicks GET SLOTS right away; `--live` waits for the real 10pm
   Eastern release. The browser window is always visible.

4. **Run it:**
   ```
   python3 -m scheduled_checkout_runner.cli --venue <N> --party-size <N> --day <N> [--test|--live] ...
   ```
   Report what happened (booked / no slots / slot unavailable / error)
   from the command's output — there's no automated retry-on-failure (a
   human's present for the whole run anyway), so a failed attempt just stops;
   re-run it if the user wants another go. On success, tell the user the
   slot is held at guest info and they have 10 minutes to finish checkout
   in the browser.

5. **Cron entries** (recurring bookings): the user's crontab
   (`crontab -l`) has historical entries commented out with the *old*
   positional `main.py` args — if asked to add/restore one, translate it to
   the new flag-based `run.sh`/`run_personal.sh` invocation instead of
   reusing the old positional numbers.

## Safety

- The actual booking decision belongs to the human who finishes checkout
  from guest info. Don't imply you can "make sure it books" beyond getting
  the slot held.
- Confirm with the user before running `--live`. A prior "yes, book it"
  doesn't carry over to a different day/venue/time.
- Don't touch the user's crontab (`crontab -e`/`crontab -l` writes) without
  confirming the exact schedule and command first.
