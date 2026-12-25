"""Descriptive daily events. No forward results are used by entry rules."""
from functools import lru_cache

import numpy as np
import pandas as pd

SIGNALS = (
    ("Stoch", "StochSlow_Cross_Buy", "StochSlow_Cross_Sell", "반전"),
    ("MACD", "MACD_Cross_Buy", "MACD_Cross_Sell", "모멘텀"),
    ("Hull", "Hull_Turn_Bull", "Hull_Turn_Bear", "추세"),
    ("DMI", "DMI_Cross_Bull", "DMI_Cross_Bear", "방향"),
    ("SuperTrend", "SuperTrend_Buy", "SuperTrend_Sell", "추세"),
)
WINDOWS = (1, 3, 5, 10)
BUYS = [s[1] for s in SIGNALS]
SELLS = [s[2] for s in SIGNALS]
NAMES = [s[0] for s in SIGNALS]


@lru_cache(maxsize=32)
def _sessions(year, end_year):
    import pandas_market_calendars as calendars
    days = calendars.get_calendar("NYSE").valid_days(f"{year}-01-01", f"{end_year}-12-31")
    return {day.date(): i for i, day in enumerate(days)}


def _intervals(frame):
    """Missing exchange sessions interrupt a rolling window."""
    index = frame.index
    if not isinstance(index, pd.DatetimeIndex) or index.empty or index.hasnans:
        return None
    if not index.is_monotonic_increasing or not index.is_unique:
        return None
    dates = index.date
    calendar = _sessions(dates[0].year, dates[-1].year)
    return pd.Series([calendar.get(day, np.nan) for day in dates], index=index)


def signal_timeline(frame):
    if frame is None or not set(BUYS).issubset(frame):
        return pd.DataFrame()
    sessions = _intervals(frame)
    if sessions is None:
        return pd.DataFrame()
    source = frame[BUYS]
    valid = sessions.notna() & source.notna().all(axis=1)
    events = source.eq(True).fillna(False).astype(float).where(valid, np.nan)
    result = pd.DataFrame(index=frame.index)
    for w in WINDOWS:
        present = events.rolling(w).max()
        complete = sessions.diff().eq(1).rolling(w - 1).sum().eq(w - 1) if w > 1 else valid
        count = present.sum(axis=1, min_count=len(BUYS))
        result[f"cluster_{w}d"] = count.where(complete)
    five = result["cluster_5d"]
    result["cluster_first"] = five.ge(3) & five.shift().lt(3)
    result["cluster_valid"] = five.notna() & five.shift().notna()
    return result


def _events(frame):
    for i, (date, row) in enumerate(frame.iterrows()):
        for label, buy, sell, role in SIGNALS:
            for key, side in [(buy, "buy"), (sell, "sell")]:
                if pd.notna(row[key]) and row[key] == 1:
                    yield dict(key=key, label=label, dir=side, role=role,
                               date=str(date.date()), days_ago=len(frame)-i-1)


def cluster_snapshot(frame):
    """Return observations without changing eligibility or final decisions."""
    if frame is None or frame.empty:
        return {}
    tail = frame.tail(10)
    timeline = signal_timeline(tail)
    if timeline.empty or not timeline.iloc[-1].cluster_valid:
        return {}
    last = timeline.iloc[-1]
    recent = tail.reindex(columns=BUYS + SELLS).tail(5)
    events = list(_events(recent))
    buys = [s for s in events if s["dir"] == "buy"]
    by_day = {}
    for event in buys:
        by_day.setdefault(event["date"], []).append(event["label"])
    result = {f"cluster_{w}d": int(last[f"cluster_{w}d"]) for w in WINDOWS
              if pd.notna(last[f"cluster_{w}d"])}
    sells = sorted({s["label"] for s in events if s["dir"] == "sell"})
    result.update(
        cluster_first=bool(last.cluster_first),
        cluster_groups=len({s["role"] for s in buys}),
        cluster_sequence=" → ".join("+".join(labels) for labels in by_day.values()),
        cluster_conflict=", ".join(sells) if recent[SELLS].notna().all().all() else "미확인",
        cluster_events=events,
    )
    if last.cluster_first:
        trades = study(frame, 3, 10, only_first=True)
        result["cluster_n3"] = len(trades)
        if len(trades):
            result["cluster_win3"] = round(float(100 * trades.net.gt(0).mean()), 1)
            result["cluster_avg3"] = round(float(trades.net.mean()), 2)
    return result


def forward_gain(frame, horizon, prefix=""):
    """From open t+1 to close t+h, excluding incomplete holding periods."""
    def prices(key):
        values = pd.to_numeric(frame.get(prefix + key, pd.Series(np.nan, index=frame.index)), errors="coerce")
        return values.where(np.isfinite(values) & values.gt(0))

    start, end = prices("Open"), prices("Close")
    valid = start.notna() & end.notna()
    calendar = _intervals(frame)
    if calendar is not None:
        valid &= calendar.diff().eq(1)
    if prefix and prefix + "Observed" in frame:
        valid &= frame[prefix + "Observed"].eq(True)
    complete = valid.rolling(horizon).sum().shift(-horizon).eq(horizon)
    return (end.shift(-horizon) / start.shift(-1) - 1).where(complete)


def study(frame, horizon=3, cost_bps=10, *, only_first=False):
    """Completed historical events, including losses, in percent."""
    if horizon not in WINDOWS or not 0 <= cost_bps < 10000:
        raise ValueError("Invalid horizon or round trip cost")
    timeline = signal_timeline(frame)
    if timeline.empty:
        return pd.DataFrame()
    net = 100 * forward_gain(frame, horizon) - cost_bps / 100
    mask = timeline.cluster_first if only_first else timeline.cluster_1d.gt(0)
    rows = timeline.loc[net.notna() & mask].copy()
    rows["net"] = net.loc[rows.index]
    rows["excess"] = rows.net - 100 * forward_gain(frame, horizon, "SPY_").reindex(rows.index)
    if not only_first:
        rows["signals"] = ["+".join(label for label, key in zip(NAMES, BUYS) if row[key])
                           for _, row in frame.loc[rows.index, BUYS].iterrows()]
        if "SPY_Risk_On" in frame and "SPY_Risk_Off" in frame:
            rows["regime"] = np.select(
                [frame.loc[rows.index, k].eq(True) for k in ("SPY_Risk_On", "SPY_Risk_Off")],
                ["강세", "약세"], default="중립·미확인")
    return rows
