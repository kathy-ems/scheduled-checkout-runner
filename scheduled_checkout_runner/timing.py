"""Precise busy-wait until the slot release window opens."""

from __future__ import annotations

import time as time_module
from datetime import datetime, time
from typing import Callable

from scheduled_checkout_runner.config import TimingWindow


def current_clock_time(now: datetime | None = None) -> time:
    dt_now = now or datetime.now()
    return time(dt_now.hour, dt_now.minute, dt_now.second)


def in_release_window(current: time, timing: TimingWindow) -> bool:
    return timing.begin <= current < timing.end


def wait_for_release(
    timing: TimingWindow,
    sleep_fn: Callable[[float], None] = time_module.sleep,
    now_fn: Callable[[], time] = current_clock_time,
    log: Callable[[str], None] = print,
) -> time:
    """Block until `timing`'s release window opens, polling tighter as it nears.

    Returns the clock time at which it stopped waiting (either because the
    window opened, or because the window already passed today).
    """
    while True:
        current = now_fn()
        if in_release_window(current, timing):
            return current
        if current >= timing.end:
            log(f"Release window for today ({timing.label}) already passed at {current}; proceeding anyway")
            return current

        log(f"Waiting for release window: now={current}, opens={timing.begin} ({timing.label})")
        if current >= timing.t_minus_1:
            sleep_fn(0.05)
        elif current >= timing.t_minus_2:
            sleep_fn(0.5)
        else:
            sleep_fn(1)


def elapsed_since(start: datetime, message: str, log: Callable[[str], None] = print) -> None:
    seconds = (datetime.now() - start).total_seconds()
    log(f"{message} in {seconds:.3f}s")
