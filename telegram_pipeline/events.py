"""Optional, session-specific data. Never infer signed flow from open interest."""
import json
from pathlib import Path

from scripts.market_clock import sessions
from .decisions import number


def read_events(day, directory):
    path = Path(directory) / f"{day}.json"
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict) or payload.get("market_date") != str(day):
            raise ValueError("session mismatch")
        records = payload["symbols"]
        if not isinstance(records, dict):
            raise ValueError("expected symbols")
        previous, close = sessions(day)[-2:]
        if close[1].date() != day:
            return {}
        return {ticker: parse_record(item, previous[1], close[1]) for ticker, item in records.items()
                if isinstance(item, dict)}
    except (OSError, ValueError, KeyError, IndexError) as exc:
        print(f"::warning::Ignoring optional event data ({type(exc).__name__})")
        return {}


def parse_record(item, previous, close):
    from datetime import datetime

    def current(field):
        try:
            stamp = datetime.fromisoformat(str(item.get(field)))
            return stamp.tzinfo is not None and previous < stamp <= close
        except ValueError:
            return False

    signals = {}
    if current("earnings_at"):
        actual, expected = number(item.get("eps_actual")), number(item.get("eps_consensus_before"))
        if None not in (actual, expected):
            signals["earnings_signal"] = actual > expected
    if current("options_at"):
        # The provider aggregates buy-to-open contracts in the documented DTE/delta range.
        vol, typical, calls, puts = (number(item.get(k)) for k in (
            "options_volume", "options_prior20_avg", "call_bto_premium", "put_bto_premium"))
        if None not in (vol, typical, calls, puts) and min(vol, calls, puts) >= 0 and typical > 0:
            signals["option_signal"] = vol >= 2 * typical and calls > puts
    return signals
