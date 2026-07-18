# Tee Time Reservation Bot

Books tee times on the club's member portal by racing the exact second new slots
release (10pm Eastern by default) and clicking through slot selection before
the tee time gets grabbed. Use `--get-slots-at HHMM` to override the release
time — handy for testing, or if a course ever releases at a different time.

Everyone clicks "Get Slots" the same instant it opens, so the site can be
slow to respond right then. If the first click comes back with nothing, the
bot keeps re-clicking — but only after confirming the previous click's
result actually rendered (never firing a click while one's still in
flight) — for up to a minute after the release second before giving up.

## Why login and booking are separate

That release-second race leaves no room for solving a CAPTCHA. So login
happens once, ahead of time, in its own step; the timed booking run just
loads that saved session:

1. `python scripts/login.py` — opens a real, visible Chrome window,
   pre-fills your username/password from `.env`, and waits for you to solve
   the CAPTCHA. Saves the session to `storage_state.json`.
2. `python -m pcc_tee_times.cli ...` — loads `storage_state.json` into a
   fresh browser context and runs the actual timed booking attempt(s).

`storage_state.json` is a normal cookie session, so it eventually expires —
just re-run `scripts/login.py` when `cli` reports it's stale.

If you're driving this from an interactive Claude Code session with the
Claude in Chrome extension connected, you can ask Claude to drive the login
page in your real Chrome browser instead of running `scripts/login.py` — but
that only works in a live chat, not from a cron job, so `scripts/login.py`
is the reliable path for anything scheduled.

There's also a `pcc-book` Claude Code skill (`.claude/skills/pcc-book/`)
that wraps both steps — ask Claude to "book a tee time on course 4 for 2
players" and it'll check the session and build the right CLI flags for you.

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

## Book (or test-book) a tee time

```
python -m pcc_tee_times.cli --course 4 --players 2 --day 15 --test
```

Both modes run headed (a visible browser window), and in both, **the bot
never auto-clicks CONFIRM** — a human always makes that final call. Once a
slot is held in the cart, it emails you and waits (up to 10 minutes, matching
the site's own hold window) for you to click CONFIRM yourself in that same
browser window to actually book it, or CANCEL to let it go. `--test` vs.
`--live` now only controls whether status emails actually send (`--test`
just prints them to stdout, so you can dry-run the flow without pinging your
inbox). Headed is required either way because reCAPTCHA can also show up at
checkout (not just login), and the bot clicks the checkbox itself but needs
a visible window for a human to solve an actual challenge if one appears.

It only reports a real "BOOKED!" if the site actually shows the
`/booking/golf/Confirmation` success page — clicking CANCEL, or letting the
10-minute window run out, is correctly reported as not confirmed rather than
assumed successful. On a real confirmation, the browser stays on that page
for an extra 2 minutes so you can review/screenshot it before it closes; the
whole browser window also stays open (waiting on Enter) after any run,
success or failure, rather than closing the instant the outcome is known.

If PROCEED doesn't advance past guest info at all (e.g. the site shows a
"tee time(s) booked overlapping with the run time" error), that's treated as
possibly human-fixable rather than an instant failure: it emails you and
waits up to 10 minutes for you to resolve it and click PROCEED yourself
before giving up.

There's no automated retry-on-failure: since a human is present for the
whole run anyway (CAPTCHA can come up at either end), one failed attempt
just reports why and stops rather than silently trying again — re-run it
yourself if you want another go.

Key flags (see `pcc_tee_times/config.py` for the full list):

| Flag | Meaning |
|---|---|
| `--course N` | Course number (7-9 are the signature courses, 10 is the Cradle) |
| `--players N` | 1-4 players |
| `--day N` | Day of month to reserve |
| `--tee-time 'HH:MM AM'` | Desired tee time, used with `--specific-time` |
| `--first-available` / `--specific-time` | Book the first open slot (default) vs. exactly `--tee-time` |
| `--afternoon` | Look for an afternoon round on courses 2/4 |
| `--guests` | Book guests instead of members |
| `--auto-date` | Pick `--day` automatically based on the course's booking window |
| `--get-slots-at HHMM` | Override when "Get Slots" gets clicked, 24h e.g. `1920` for 7:20 PM (default: real 10pm Eastern release). Works in `--test` or `--live`. |
| `--test` / `--live` | Only controls whether status emails send for real vs. print to stdout (default `--test`); CONFIRM always waits for a human either way |

## Running via cron

Since every run is headed (see above), cron needs a logged-in GUI session to
open a browser window into — the "wake the Mac" step below covers that. Be
near the machine around release time in case reCAPTCHA needs solving; the
bot emails you if that happens, but the hold on the slot only lasts a few
minutes.

`run.sh` / `run_personal.sh` activate the venv, load `.env`, and forward
their arguments straight to `pcc_tee_times.cli`:

```
# Book the cradle for Fridays, first available, 2 players
57 18 * * WED /Users/kathyems/Dropbox/git/pcc-tee-times/run_personal.sh --course 10 --players 2 --first-available --auto-date --live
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
  `pcc_tee_times/booking.py`) may have changed; re-check it against the live
  page.
- **`playwright._impl._errors.Error: Executable doesn't exist`** — run
  `playwright install chromium`.


# How to run

## Ask Claude: "book course 4 for 2 players on the 21st"

OR

## From the repo root (/Users/kathyems/Dropbox/git/pcc-tee-times):

One-time setup (already done in this session, but for reference):
source .venv/bin/activate
poetry install
playwright install chromium

1. Log in (do this once, and again whenever the session expires):
source .venv/bin/activate && python scripts/login.py

A real Chrome window opens, pre-fills your username/password, and waits for you to solve the CAPTCHA. Once you're past login it saves storage_state.json and closes.

2. Run a test booking (headed, safe — stops before the final confirm):
source .venv/bin/activate && python -m pcc_tee_times.cli --course 4 --players 1 --day 19 --get-slots-at 2040 --test

If you don't want to type source .venv/bin/activate every time, run_personal.sh does that plus loads .env for you:

./run_personal.sh --course 4 --players 2 --day 20 --test


3. Run it for real (headless, actually books):
source .venv/bin/activate && python -m pcc_tee_times.cli --course 4 --players 2 --day 21 --test 2>&1 | tail -80


Swap in whatever course/players/day you want — full flag list is in the README or python -m pcc_tee_times.cli --help. 


