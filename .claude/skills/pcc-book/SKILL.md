---
name: pcc-book
description: Book (or test-book) a tee time on the club's member portal — handles session login and runs the timed booking bot in pcc_tee_times/. Use when the user asks to book a tee time, test the tee time bot, check/refresh the login session, or set up a cron entry for a recurring booking.
user-invocable: true
allowed-tools:
  - Bash(python3 *)
  - Bash(cat *)
  - Bash(crontab *)
  - Read
---

# /pcc-book — Tee Time Booking Bot

Drives `pcc_tee_times/` (a Playwright golf tee-time booking bot) from this
directory. Arguments passed: `$ARGUMENTS`.

## How this is split, and why

New tee times release at an exact second (10pm Eastern by default — this
machine only runs in Eastern time; `--get-slots-at` can override it) and get
grabbed within seconds. Login (including CAPTCHA) can't happen in that window
— so login and booking are two separate steps:

1. **Login** (`scripts/login.py`) — opens a real, visible browser, pre-fills
   credentials from `.env`, and waits for a human to solve the CAPTCHA. Saves
   `storage_state.json` (cookies + localStorage).
2. **Booking** (`python -m pcc_tee_times.cli`) — loads that saved session
   into a fresh browser context and runs the fast, deterministic race: wait
   for the release second, click "Get Slots", grab a slot, check out.

If Claude in Chrome is connected in this session, you *may* offer to drive
the login page in the user's real Chrome as an interactive alternative to
step 1 — but `scripts/login.py` is the reliable default since it doesn't
depend on an active chat session (cron jobs can't use Claude in Chrome).

## Steps

1. **Check the session.** Run:
   ```
   python3 -c "from pcc_tee_times import config; print(config.STORAGE_STATE_PATH.exists())"
   ```
   If `False`, or if a prior `cli` run reported the session expired, tell the
   user to run `python3 scripts/login.py` in their own terminal (it opens a
   visible browser window — this isn't something to run headlessly on their
   behalf) and wait for them to confirm it finished before continuing.

2. **Parse the request into flags — this is the point of the skill: the user
   should never have to type flags themselves.** Map plain language onto
   `pcc_tee_times.cli`'s argparse flags (see `pcc_tee_times/config.py` for
   the full list): `--course`, `--players`, `--day`, `--tee-time`,
   `--first-available` / `--specific-time`, `--afternoon`, `--guests`,
   `--auto-date`, `--get-slots-at`.
   Course 10 is the Cradle; 7-9 are the signature courses. For example,
   "book course 4 for 2 players on the 21st" becomes `--course 4 --players 2
   --day 21`; "get slots at 7:20pm" or "run this at 1920" becomes
   `--get-slots-at 1920` (24h HHMM — convert a spoken time to that format).
   If something's ambiguous or missing (which course, how many players),
   ask — don't guess at what gets booked.

3. **The bot never auto-clicks CONFIRM, in `--test` or `--live`.** Once a
   slot is held, it emails and waits (up to 9 min) for a human to click
   CONFIRM or CANCEL themselves in the browser — that's the actual booking
   decision, not something this skill or the flags make. `--test`/`--live`
   now only control whether status emails send for real vs. print to
   stdout; default to `--test` so you're not spamming the user's inbox
   unless they've said this run matters. Both modes run headed (a visible
   browser window); see below for why.

4. **Run it:**
   ```
   python3 -m pcc_tee_times.cli --course <N> --players <N> --day <N> [--test|--live] ...
   ```
   Report what happened (booked / no slots / tee time unavailable / error)
   from the command's output — there's no automated retry-on-failure (a
   human's present for the whole run anyway), so a failed attempt just stops;
   re-run it if the user wants another go.

   reCAPTCHA can reappear at the final checkout
   step, not just login: the bot clicks the checkbox itself and continues
   automatically if that alone satisfies it. If an image challenge appears
   instead, the bot emails the user and waits (several minutes) with the
   browser sitting on that page — tell the user to go solve it there if
   that happens; there's nothing further for you to do until they have.

5. **Cron entries** (recurring bookings): the user's crontab
   (`crontab -l`) has historical entries commented out with the *old*
   positional `main.py` args — if asked to add/restore one, translate it to
   the new flag-based `run.sh`/`run_personal.sh` invocation instead of
   reusing the old positional numbers.

## Safety

- The actual booking decision belongs to the human at the CONFIRM/CANCEL
  step, not to this skill — don't imply you can "make sure it books" beyond
  getting the slot held and notifying them.
- Still confirm with the user before running `--live` — it sends real status
  emails (including "come solve CAPTCHA now") rather than just printing
  them, and a prior "yes, book it" doesn't carry over to a different
  day/course/time.
- Don't touch the user's crontab (`crontab -e`/`crontab -l` writes) without
  confirming the exact schedule and command first.
