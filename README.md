# Reservation Reservation Bot

Books slots on the club's member portal by racing the exact second new slots
release (10pm Eastern by default) and clicking through slot selection before
the slot gets grabbed. Use `--get-slots-at HHMM` to override the release
time — handy for testing, or if a venue ever releases at a different time.

Everyone clicks "Get Slots" the same instant it opens, so the site can be
slow to respond right then. If a click gets no response at all within its
own timeout, the bot re-clicks — but only after confirming the previous
click's result actually rendered (never firing a click while one's still in
flight) — for up to a minute after the release second before giving up. A
real "No Slots Found" answer is different: that's the site definitively
responding, not a symptom of the release-second race, so it's not retried —
it's left on screen for 5 minutes (no keypress needed) before the browser
closes, so you can see it for yourself.

If real slots exist but a full scroll-through finds none with enough open
spots, that's not necessarily final either — slots can free up while
scanning (a hold expires, someone cancels). It refreshes via GET SLOTS and
scans again from the top (waiting 2s before each re-click of GET SLOTS),
up to 8 full scans, before giving up.

## Why login and booking are separate

That release-second race leaves no room for solving a CAPTCHA. So login
happens once, ahead of time, in its own step; the timed booking run just
loads that saved session:

1. `python scripts/login.py` — opens a real, visible Chrome window,
   pre-fills your username/password from `.env`, and waits for you to solve
   the CAPTCHA. Saves the session to `storage_state.json`.
2. `python -m scheduled_checkout_runner.cli ...` — loads `storage_state.json` into a
   fresh browser context and runs the actual timed booking attempt(s).

`storage_state.json` is a normal cookie session, so it eventually expires —
just re-run `scripts/login.py` when `cli` reports it's stale.

If you're driving this from an interactive Claude Code session with the
Claude in Chrome extension connected, you can ask Claude to drive the login
page in your real Chrome browser instead of running `scripts/login.py` — but
that only works in a live chat, not from a cron job, so `scripts/login.py`
is the reliable path for anything scheduled.

There's also a `scheduled-checkout` Claude Code skill (`.claude/skills/scheduled-checkout/`)
that wraps both steps — ask Claude to "book a slot on venue 4 for 2
attendees" and it'll check the session and build the right CLI flags for you.

## Getting Started

```
python3.11 -m venv .venv
source .venv/bin/activate
pip install poetry
poetry install
playwright install chromium
```

Ask a fellow engineer for the `.env` (see `.env-example` for the shape).

## Log in

```
python scripts/login.py
```

## Book a slot

```
python -m scheduled_checkout_runner.cli --venue 4 --party-size 2 --day 15 --test
```

The bot runs headed (a visible browser window). It waits for the release
time, clicks GET SLOTS, picks a slot, chooses the party size, and **stops as
soon as the page reaches `/booking/golf/guestinfo` and it has added
`--party-size` attendees**. From there a human finishes checkout by hand in
that same window: PROCEED, reCAPTCHA, CONFIRM. The browser stays open for 10 minutes (the site's own
hold window) and then closes.

`--test` and `--live` only control timing: `--test` clicks GET SLOTS right
away, `--live` waits for the real 10pm Eastern release. Either way the bot
stops at guest info and nothing is booked until you finish checkout.

There's no automated retry-on-failure: a human is present for the whole run,
so one failed attempt reports why and stops rather than silently trying
again. Re-run it yourself if you want another go. On a failure, a screenshot
and the page HTML land in `debug/`, and the browser stays open until you
press Enter.

Key flags (see `scheduled_checkout_runner/config.py` for the full list):

| Flag | Meaning |
|---|---|
| `--venue N` | Venue number |
| `--party-size N` | 1-4 attendees |
| `--day N` | Day of month to reserve |
| `--slot-time 'HH:MM AM'` | Desired slot, used with `--specific-time` |
| `--first-available` / `--specific-time` | Book the first open slot (default) vs. exactly `--slot-time` |
| `--late-session` | Look for a late-session slot (only some venues list them) |
| `--auto-date` | Pick `--day` automatically based on the venue's booking window |
| `--get-slots-at HHMM` | Override when "Get Slots" gets clicked, 24h e.g. `1920` for 7:20 PM (default: real 10pm Eastern release). Works in `--test` or `--live`. |
| `--test` / `--live` | Only control timing: `--test` (default) clicks GET SLOTS right away, `--live` waits for the real 10pm Eastern release |

## Running via cron

Since every run is headed (see above), cron needs a logged-in GUI session to
open a browser window into — the "wake the Mac" step below covers that. Be
at the machine at release time: the bot stops at guest info and you have
10 minutes to finish checkout before the window closes.

`run.sh` / `run_personal.sh` activate the venv, load `.env`, and forward
their arguments straight to `scheduled_checkout_runner.cli`:

```
# Book the cradle for Fridays, first available, 2 attendees
57 18 * * WED /Users/kathyems/Dropbox/git/scheduled-checkout-runner/run_personal.sh --venue 10 --party-size 2 --first-available --auto-date --live
```

Logs land wherever cron sends stdout/stderr for that user (`/var/mail/<user>`
by default).

### Wake the Mac for a cron job

```
sudo pmset repeat wakeorpoweron MTWRFSU 21:55:00
```

To cancel: `sudo pmset repeat cancel`

## Troubleshooting

- **"No saved session found" / "session looks expired"** — run
  `python scripts/login.py` again. Note that re-logging into the member portal
  in your regular, everyday browser does **not** fix this: `scripts/login.py`
  launches its own separate Playwright-controlled browser with its own
  cookie jar (saved to `storage_state.json`), entirely independent from
  your regular Chrome profile. You always have to explicitly re-run it.
- **Selectors stop matching mid-run** — the site's Angular Material markup
  (`.available-slot`, `.schedule-time`, `.guest-container`, etc., in
  `scheduled_checkout_runner/booking.py`) may have changed; re-check it against the live
  page.
- **`playwright._impl._errors.Error: Executable doesn't exist`** — run
  `playwright install chromium`.


# How to run

## Ask Claude: "book venue 4 for 2 attendees on the 21st"

OR

## From the repo root (/Users/kathyems/Dropbox/git/scheduled-checkout-runner):

```
cd /Users/kathyems/Dropbox/git/scheduled-checkout-runner
```

One-time setup (already done in this session, but for reference):
source .venv/bin/activate
poetry install
playwright install chromium

1. Open Terminal on your computer and run these commands.
 Log in (do this once, and again whenever the session expires):
```
source .venv/bin/activate && python scripts/login.py
```

A real Chrome window opens, pre-fills your username/password, and waits for you to solve the CAPTCHA. Once you're past login it saves storage_state.json and closes.

2. Make a booking right now without a specific booking window:
```
source .venv/bin/activate && python -m scheduled_checkout_runner.cli --venue 2 --party-size 1 --day 26 --next-month --test
```

3. To run it so it activates at the booking window time (10pm eastern):
```
source .venv/bin/activate && python -m scheduled_checkout_runner.cli --venue 4 --party-size 4 --day 26 --get-slots-at 2200 --next-month --live
```


Swap in whatever venue/attendees/day you want — full flag list is in the README or python -m scheduled_checkout_runner.cli --help. 


If you don't want to type source .venv/bin/activate every time, run_personal.sh does that plus loads .env for you:

./run_personal.sh --venue 4 --party-size 2 --day 20 --test

