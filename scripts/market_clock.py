"""US equity session boundaries shared by scheduled runs and data checks."""
from datetime import datetime, time, timedelta
from functools import lru_cache
import os
from zoneinfo import ZoneInfo

import pandas_market_calendars as calendars

NY = ZoneInfo("America/New_York")


@lru_cache(maxsize=16)
def sessions(day):
    schedule = calendars.get_calendar("NYSE").schedule(
        start_date=day - timedelta(days=21), end_date=day
    )
    return tuple((r.market_open.to_pydatetime().astimezone(NY),
                  r.market_close.to_pydatetime().astimezone(NY))
                 for r in schedule.itertuples())


def last_close(at):
    now = at.astimezone(NY)
    return next(end.date() for _, end in reversed(sessions(now.date())) if end <= now)


def in_window(at, mode):
    now = at.astimezone(NY)
    start, end = sessions(now.date())[-1]
    if start.date() != now.date():
        return False
    if mode == "pre_market":
        return time(4) <= now.time() and now < start
    if mode == "early_session":
        return start <= now < end
    if mode == "post_close":
        return now >= end
    raise ValueError(mode)


if __name__ == "__main__":
    import sys
    mode = sys.argv[1]
    now = datetime.now(NY)
    allowed = in_window(now, mode)
    # Manual close replays may use the most recently completed trading day.
    if mode == "post_close" and os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
        allowed = True
    print(f"{mode} ET={now.isoformat()} last_close={last_close(now)} run={allowed}")
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        print(f"run={str(allowed).lower()}", file=output)
