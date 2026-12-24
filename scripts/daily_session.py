"""One daily scan per completed NYSE session, including delayed schedule events."""
from datetime import date, datetime, time, timedelta
import os
from pathlib import Path

from scripts.market_clock import NY, last_close
from telegram_pipeline.publisher import latest_snapshot


def daily_target(at, manual=False):
    now = at.astimezone(NY)
    day = last_close(now)
    if manual:
        return day
    # The workflow is scheduled for 16:15 ET even on early-close days.
    if day == now.date() and now.time() >= time(16, 15):
        return day
    if now.date() == day + timedelta(days=1) and now.time() < time(9, 30):
        return day
    return None


def fallback_target(day, branch, marker):
    """A watchdog push may only recover the exact currently eligible session."""
    if day is None:
        return None
    if branch != f"ops/close-fallback-{day.isoformat()}":
        return None
    return day if marker.strip() == day.isoformat() else None


def should_run(day, snapshot):
    if not day:
        return False
    if snapshot is None:
        return True
    previous = date.fromisoformat(snapshot["market_date"])
    if previous > day:
        raise RuntimeError("Published close is newer than the target")
    if previous == day:
        if not snapshot.get("briefing_refs", {}).get("combined_universe"):
            raise RuntimeError("Published session is not a combined close")
        return False
    return True


def main():
    now = datetime.now(NY)
    event = os.getenv("GITHUB_EVENT_NAME")
    day = daily_target(now, event == "workflow_dispatch")
    if event == "push":
        marker = Path(".github/close-fallback-trigger.txt")
        day = fallback_target(
            day, os.getenv("GITHUB_REF_NAME", ""),
            marker.read_text(encoding="utf-8") if marker.is_file() else "",
        )
    snapshot, sha = latest_snapshot() if day else ({}, "")
    run = should_run(day, snapshot if sha else None)
    state = "scan" if run else "already published" if day else "outside delivery window"
    message = f"ET {now.isoformat()} · market date {day} · {state}"
    print(message)
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        print(f"run={str(run).lower()}", file=output)
        print(f"market_date={day or ''}", file=output)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
            print(message, file=summary)


if __name__ == "__main__":
    main()
