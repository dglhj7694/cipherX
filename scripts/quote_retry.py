"""Bounded retries and checks for missing daily closing prices."""
from datetime import datetime, timedelta
import math
from functools import wraps
import time

from scripts.market_clock import NY, sessions


def retry_cache_lock(fetch):
    @wraps(fetch)
    def wrapped(*args, **kwargs):
        for delay in (0.25, 1.0, None):
            try:
                return fetch(*args, **kwargs)
            except Exception as exc:
                if delay is None or "database is locked" not in str(exc).lower():
                    raise
                time.sleep(delay)

    return wrapped


class MissingDailyClose(ValueError):
    """The provider returned an incomplete end-of-day bar."""


def _positive(value):
    try:
        return math.isfinite(float(value)) and float(value) > 0
    except (ValueError, TypeError):
        return False


def close_history(quote, ticker, period, day):
    """Only replace the last unadjusted session. Never interpolate an earlier price."""
    bars = quote.history(period=period, auto_adjust=True)
    if (not day or bars is None or len(bars) < 2 or bars.index[-1].date() != day
            or _positive(bars["Close"].iloc[-1])):
        return bars, "daily"
    try:
        raw = quote.history(period="5d", auto_adjust=False, timeout=12)
        if raw is None or len(raw) < 2 or not raw.index[-2:].equals(bars.index[-2:]):
            raise MissingDailyClose("daily dates do not match")
        last = raw.iloc[-1]
        if not math.isclose(float(raw["Adj Close"].iloc[-2]), float(bars["Close"].iloc[-2]), rel_tol=1e-5):
            raise MissingDailyClose("previous adjusted close mismatch")
        if any(float(last.get(k, 0)) != 0 for k in ("Dividends", "Stock Splits", "Capital Gains")):
            raise MissingDailyClose("corporate action on incomplete bar")
        meta = quote.history_metadata
        stamp = meta["regularMarketTime"]
        if isinstance(stamp, (int, float)):
            stamp = datetime.fromtimestamp(stamp, NY)
        calendar = sessions(day)
        end = calendar[-1][1]
        if bars.index[-2].date() != calendar[-2][1].date() or not _positive(bars["Close"].iloc[-2]):
            raise MissingDailyClose("previous session missing")
        if (meta["symbol"] != ticker or meta["currency"] != "USD" or end.date() != day
                or stamp.tzinfo is None or not end <= stamp <= end + timedelta(minutes=5)):
            raise MissingDailyClose("unconfirmed regular session")
        close = float(meta["regularMarketPrice"])
        op, high, low, volume = (float(last[k]) for k in ("Open", "High", "Low", "Volume"))
        if (not all(_positive(v) for v in (op, high, low, volume, close))
                or not low <= op <= high or not low <= close <= high
                or not math.isclose(high, float(meta["regularMarketDayHigh"]), abs_tol=0.001)
                or not math.isclose(low, float(meta["regularMarketDayLow"]), abs_tol=0.001)
                or volume != float(meta["regularMarketVolume"]) or volume != float(bars["Volume"].iloc[-1])):
            raise MissingDailyClose("regular quote and daily range or volume disagree")
        for field in ("Close", "Adj Close"):
            if _positive(last[field]) and not math.isclose(float(last[field]), close, abs_tol=0.001):
                raise MissingDailyClose("conflicting closing prices")
        result = bars.copy()
        result.loc[result.index[-1], ["Open", "High", "Low", "Close"]] = [op, high, low, close]
        return result, "regular_market_close"
    except MissingDailyClose:
        raise
    except Exception as exc:
        raise MissingDailyClose(f"regular close unavailable ({type(exc).__name__})") from None
