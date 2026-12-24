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


def manual_resend_target(day, branch, marker):
    if day is None or branch != f"ops/manual-rescan-{day.isoformat()}":
        return None
    return day if marker.strip() == day.isoformat() else None


def should_run(day, snapshot, resend=False):
    if not day:
        return False
    if snapshot is None:
        if resend:
            raise RuntimeError("Manual resend requires an already-published close")
        return True
    previous = date.fromisoformat(snapshot["market_date"])
    if previous > day:
        raise RuntimeError("Published close is newer than the target")
    if previous == day:
        if not snapshot.get("briefing_refs", {}).get("combined_universe"):
            raise RuntimeError("Published session is not a combined close")
        return resend
    if resend:
        raise RuntimeError("Manual resend cannot replace a missing or older close")
    return True


def main():
    now = datetime.now(NY)
    event = os.getenv("GITHUB_EVENT_NAME")
    branch = os.getenv("GITHUB_REF_NAME", "")
    manual_push = event == "push" and branch.startswith("ops/manual-rescan-")
    resend = manual_push or (event == "workflow_dispatch" and os.getenv("RESEND_PUBLISHED") == "true")
    day = daily_target(now, event == "workflow_dispatch" or manual_push)
    if event == "push":
        path = ".github/manual-rescan-trigger.txt" if manual_push else ".github/close-fallback-trigger.txt"
        marker = Path(path)
        target = manual_resend_target if manual_push else fallback_target
        day = target(day, branch, marker.read_text(encoding="utf-8") if marker.is_file() else "")
    snapshot, sha = latest_snapshot() if day else ({}, "")
    run = should_run(day, snapshot if sha else None, resend=resend)
    state = ("manual resend (no publication)" if run and resend else "scan" if run
             else "already published" if day else "outside delivery window")
    message = f"ET {now.isoformat()} · market date {day} · {state}"
    print(message)
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        print(f"run={str(run).lower()}", file=output)
        print(f"market_date={day or ''}", file=output)
        print(f"resend={str(run and resend).lower()}", file=output)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
            print(message, file=summary)


if __name__ == "__main__":
    main()
