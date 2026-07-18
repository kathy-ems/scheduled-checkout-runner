"""Configuration and CLI argument parsing for the tee time booking bot."""

from __future__ import annotations

import argparse
import os
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent
STORAGE_STATE_PATH = REPO_ROOT / "storage_state.json"

# Days before a tee time's release that each course opens for booking.
# Course 10 is the Cradle (short course), which opens much closer in.
COURSE_BOOKING_DAYS_OUT_LIVE = {1: 8, 2: 8, 3: 8, 4: 8, 5: 8, 6: 8, 7: 11, 8: 11, 9: 11, 10: 2}
COURSE_BOOKING_DAYS_OUT_TEST = {1: 7, 2: 7, 3: 7, 4: 7, 5: 7, 6: 7, 7: 10, 8: 10, 9: 10, 10: 1}


@dataclass
class TimingWindow:
    begin: time
    t_minus_1: time  # 1s before begin: tighten polling
    t_minus_2: time  # 2s before begin: start tightening polling
    end: time
    label: str


@dataclass
class BookingConfig:
    # Site / credentials — repr=False so these never land in logs/tracebacks
    base_url: str
    teesheet_url: str
    username: str = field(repr=False, default="")
    password: str = field(repr=False, default="")

    # What to book
    course_number: int = 4
    num_players: int = 4
    book_first_avail: bool = True
    desired_tee_time: str = "10:00 AM"
    afternoon_round: bool = False
    book_guests: bool = False

    # When to book
    reservation_day: int = date.today().day
    is_current_month: bool = True
    is_previous_month: bool = False
    auto_select_date: bool = False

    # Run mode
    test_mode: bool = True

    # Notifications
    email_address: str | None = None
    email_password: str | None = field(repr=False, default=None)

    # Override for when "Get Slots" should be clicked, e.g. time(19, 20) for
    # 7:20 PM — otherwise defaults to the real 10pm Eastern release time (or
    # an always-ready window in --test mode).
    get_slots_at: time | None = None

    timing: TimingWindow = field(init=False)

    def __post_init__(self) -> None:
        self.timing = resolve_timing_window(self.test_mode, self.get_slots_at)
        if self.afternoon_round:
            # Historical quirk of the site: courses 2 and 4's afternoon slots
            # are listed under a "09:1..." prefix rather than a real PM time.
            self.desired_tee_time = "09:1"
        if self.auto_select_date:
            day, is_current, is_previous = compute_reservation_date(
                today=date.today(),
                course_number=self.course_number,
                test_mode=self.test_mode,
            )
            self.reservation_day = day
            self.is_current_month = is_current
            self.is_previous_month = is_previous


def _timing_window_for(begin: time, label: str) -> TimingWindow:
    """Build a TimingWindow around a release instant: 1s/2s early-polling
    markers before it, and a 7-minute end (matches the site's actual release
    window)."""
    begin_dt = datetime.combine(date.today(), begin)
    return TimingWindow(
        begin=begin,
        t_minus_1=(begin_dt - timedelta(seconds=1)).time(),
        t_minus_2=(begin_dt - timedelta(seconds=2)).time(),
        end=(begin_dt + timedelta(minutes=7)).time(),
        label=label,
    )


def resolve_timing_window(test_mode: bool, override_time: time | None = None) -> TimingWindow:
    """Return the polling window for when 'Get Slots' should be clicked.

    This machine only runs in Eastern time, so that's the only real-release
    default; `override_time` (--get-slots-at) takes priority over everything
    else, including in --test mode, so it can also be used to exercise the
    real wait-and-click-at-the-second logic at a convenient time.
    """
    if override_time is not None:
        return _timing_window_for(override_time, label=f"custom ({override_time.strftime('%H:%M')})")
    if test_mode:
        return TimingWindow(
            begin=time(0, 59, 40),
            t_minus_1=time(0, 59, 39),
            t_minus_2=time(0, 59, 38),
            end=time(23, 59, 59),
            label="testing",
        )
    return _timing_window_for(time(22, 0, 0), label="eastern")


def compute_reservation_date(today: date, course_number: int, test_mode: bool) -> tuple[int, bool, bool]:
    """Pick the reservation day based on how far out `course_number` opens.

    Returns (day_of_month, is_current_month, is_previous_month). The
    "previous month" flag exists because the end-date picker defaults to
    a few days past the reservation day; if today is late enough in the
    month that adding 5 days wraps into next month, the end-date calendar
    needs to be paged back a month to land on the reservation day.
    """
    days_out_table = COURSE_BOOKING_DAYS_OUT_TEST if test_mode else COURSE_BOOKING_DAYS_OUT_LIVE
    days_out = days_out_table[course_number]
    future_date = today + timedelta(days=days_out)
    default_end_date = today + timedelta(days=5)

    is_current_month = today.month == future_date.month
    is_previous_month = today.day > default_end_date.day
    return future_date.day, is_current_month, is_previous_month


def load_env_config() -> dict:
    load_dotenv()
    return {
        "base_url": os.environ.get("URL", ""),
        "teesheet_url": os.environ.get("TEESHEET_URL", ""),
        "username": os.environ.get("USERNAME", ""),
        "password": os.environ.get("PASSWORD", ""),
        "email_address": os.environ.get("EMAIL"),
        "email_password": os.environ.get("EMAIL_PASSWORD"),
    }


def _parse_hhmm(value: str) -> time:
    if len(value) != 4 or not value.isdigit():
        raise argparse.ArgumentTypeError(f"'{value}' is not a valid HHMM time (expected 4 digits, e.g. 1920 for 7:20 PM)")
    hour, minute = int(value[:2]), int(value[2:])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise argparse.ArgumentTypeError(f"'{value}' is not a valid 24-hour HHMM time (hour 00-23, minute 00-59)")
    return time(hour, minute)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Book a tee time at the club")
    parser.add_argument("--course", type=int, default=4, help="Course number (cradle is 10)")
    parser.add_argument("--players", type=int, default=4, choices=[1, 2, 3, 4], help="Number of players")
    parser.add_argument("--day", type=int, default=date.today().day, help="Day of month to reserve")
    parser.add_argument("--tee-time", default="10:00 AM", help="Desired tee time, e.g. '10:00 AM'")
    parser.add_argument(
        "--get-slots-at",
        type=_parse_hhmm,
        default=None,
        metavar="HHMM",
        help="Override when 'Get Slots' gets clicked, 24h HHMM (e.g. 1920 for 7:20 PM). "
        "Works in --test or --live; default is the real 10pm Eastern release.",
    )

    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--test", dest="test_mode", action="store_true", help="Test mode: stops before final confirm, nothing gets booked")
    mode.add_argument("--live", dest="test_mode", action="store_false", help="Live mode: actually clicks CONFIRM and books for real")
    parser.set_defaults(test_mode=True)

    parser.add_argument("--first-available", action="store_true", default=True, help="Book the first available slot (default)")
    parser.add_argument("--specific-time", dest="first_available", action="store_false", help="Book --tee-time exactly instead of first available")
    parser.add_argument("--afternoon", action="store_true", default=False, help="Look for an afternoon round on courses 2/4")
    parser.add_argument("--guests", action="store_true", default=False, help="Book guests instead of members")
    parser.add_argument("--auto-date", action="store_true", default=False, help="Pick --day automatically based on the course's booking window")
    parser.add_argument("--current-month", dest="is_current_month", action="store_true", default=True)
    parser.add_argument("--next-month", dest="is_current_month", action="store_false")
    parser.add_argument("--previous-month-end-date", dest="is_previous_month", action="store_true", default=False)
    return parser


def config_from_args(args: argparse.Namespace) -> BookingConfig:
    env = load_env_config()
    return BookingConfig(
        base_url=env["base_url"],
        teesheet_url=env["teesheet_url"],
        username=env["username"],
        password=env["password"],
        email_address=env["email_address"],
        email_password=env["email_password"],
        course_number=args.course,
        num_players=args.players,
        book_first_avail=args.first_available,
        desired_tee_time=args.tee_time,
        afternoon_round=args.afternoon,
        book_guests=args.guests,
        reservation_day=args.day,
        is_current_month=args.is_current_month,
        is_previous_month=args.is_previous_month,
        auto_select_date=args.auto_date,
        test_mode=args.test_mode,
        get_slots_at=args.get_slots_at,
    )
