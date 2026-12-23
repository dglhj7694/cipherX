"""Forward observation of frozen daily signals. Prices never feed the ranking."""
from collections import defaultdict
from datetime import date, timedelta
from statistics import mean, median

from .decisions import number

HORIZONS = (1, 3, 5, 10, 20, 60)
KEEP_SESSIONS = 126


def fetch_prices(tickers, start, end):
    import yfinance as yf
    # An exclusive end keeps the in-progress/future bar out of the observation.
    frame = yf.download(sorted(tickers), start=start, end=end + timedelta(days=1),
                        interval="1d", auto_adjust=True, group_by="ticker",
                        threads=4, progress=False, timeout=12, multi_level_index=True)
    quotes = {}
    for ticker in tickers:
        if ticker not in frame.columns.get_level_values(0):
            continue
        for stamp, bar in frame[ticker].iterrows():
            quotes[ticker, stamp.date().isoformat()] = {
                k: number(bar.get(k)) for k in ("Open", "High", "Low", "Close")
            }
    return quotes


def _valid(bar):
    if not bar or not all((number(bar.get(k)) or 0) > 0 for k in ("Open", "High", "Low", "Close")):
        return False
    return bar["Low"] <= min(bar["Open"], bar["Close"]) <= max(bar["Open"], bar["Close"]) <= bar["High"]


def measure(ticker, dates, quotes):
    bars = [quotes.get((ticker, day)) for day in dates]
    spy = [quotes.get(("SPY", day)) for day in dates]
    if not all(_valid(b) for b in bars + spy):
        return None
    entry = bars[0]["Open"]
    gain = 100 * (bars[-1]["Close"] / entry - 1)
    benchmark = 100 * (spy[-1]["Close"] / spy[0]["Open"] - 1)
    peak = entry
    drawdown = 0.0
    for bar in bars:
        peak = max(peak, bar["Close"])
        drawdown = min(drawdown, 100 * (bar["Close"] / peak - 1))
    return dict(max_drawdown=round(drawdown, 4), start=dates[0], end=dates[-1], entry=round(entry, 4), close=round(bars[-1]["Close"], 4),
                gain=round(gain, 4), excess=round(gain - benchmark, 4),
                mfe=round(100 * (max(b["High"] for b in bars) / entry - 1), 4),
                mae=round(100 * (min(b["Low"] for b in bars) / entry - 1), 4))


def _stats(values):
    if not values:
        return {"n": 0}
    drawdowns = [v["max_drawdown"] for v in values if "max_drawdown" in v]
    return {"n": len(values), "worst_drawdown": min(drawdowns, default=None), "win_pct": round(100 * mean(v["gain"] > 0 for v in values), 1),
            "mean": round(mean(v["gain"] for v in values), 2),
            "median": round(median(v["gain"] for v in values), 2),
            "excess": round(mean(v["excess"] for v in values), 2),
            "mean_mae": round(mean(v["mae"] for v in values), 2),
            "mean_mfe": round(mean(v["mfe"] for v in values), 2)}


def _sessions(day):
    import pandas_market_calendars as calendars
    dates = calendars.get_calendar("NYSE").valid_days(day - timedelta(days=210), day)
    return [stamp.date().isoformat() for stamp in dates][-KEEP_SESSIONS:]


def watch_sample(rows, limit=3):
    """Freeze one liquid WATCH per strategy, capped separately from buy performance."""
    pool = sorted((r for r in rows if r.get("playbook") and r.get("decision") == "WATCH"
                   and str(r.get("candidate_group", "")).startswith("관찰 · ")),
                  key=lambda r: (-r["qbs_score"], r["ticker"]))
    best = {}
    for r in pool:
        best.setdefault(r["playbook"], {k: r[k] for k in ("ticker", "playbook", "score_version", "qbs_score")})
    return list(best.values())[:limit]


def track(day, plans, previous=None, *, calendar=None, loader=fetch_prices, watch=()):
    """One immutable cohort per session, including empty days. Retry missing quotes."""
    sessions = _sessions(day) if calendar is None else calendar
    current = day.isoformat()
    if not sessions or sessions[-1] != current:
        raise ValueError("Signal date is not a completed trading session")
    previous = previous or {}
    if previous and (previous.get("version") != 1 or not isinstance(previous.get("days"), dict)):
        raise ValueError("Unrecognized signal history")
    old = previous.get("days", {})
    if old and max(old) > current:
        raise ValueError("Refusing to replace newer signal history")
    days = {d: [dict(item, results=dict(item["results"])) for item in old[d]] for d in sessions if d in old}
    prior = {item["ticker"] for item in days.get(sessions[-2], [])} if len(sessions) > 1 else set()
    days.setdefault(current, [
        {"ticker": p["ticker"], "state": p["plan_state"], "strategy": p.get("plan_strategy", "미분류"),
         "repeat": p["ticker"] in prior, "results": {},
         **{k: p[k] for k in ("score_version", "qbs_score", "strength_score", "timing_score", "setup", "playbook", "stage",
                               "plan_entry", "plan_stop", "plan_target1") if k in p}} for p in plans
    ])
    prior_watch = previous.get("watch_days", {})
    watches = {d: [dict(item, results=dict(item["results"])) for item in prior_watch[d]]
               for d in sessions if d in prior_watch}
    watches.setdefault(current, [dict(item, results={}) for item in watch])
    due, pending = [], defaultdict(int)
    for i, signal in enumerate(sessions):
        for item in days.get(signal, []) + watches.get(signal, []):
            for h in HORIZONS:
                key = str(h)
                if i + h >= len(sessions):
                    if "state" in item:
                        pending[key] += 1
                elif key not in item["results"]:
                    due.append((item, key, sessions[i + 1:i + 1 + h]))
    quotes = {}
    if due:
        start = date.fromisoformat(min(d[0] for _, _, d in due))
        try:
            quotes = loader({r["ticker"] for r, _, _ in due} | {"SPY"}, start, day)
        except Exception as exc:
            print(f"::warning::Forward price download failed ({type(exc).__name__}). Retry next scan.")
    missing = defaultdict(int)
    for item, key, dates in due:
        result = measure(item["ticker"], dates, quotes)
        if result:
            item["results"][key] = result
        elif "state" in item:
            missing[key] += 1
    if missing:
        print(f"::warning::Missing mature observations {dict(missing)}")
    records = [item for cohort in days.values() for item in cohort]
    summary, by_strategy, ready = {}, {}, {}
    by_version, by_score, by_playbook, watch_stats = {}, {}, {}, {}
    observations = [item for cohort in watches.values() for item in cohort]
    for h in HORIZONS:
        key = str(h)
        for cohort, report in ((records, by_playbook), (observations, watch_stats)):
            groups = defaultdict(list)
            for item in cohort:
                if key in item["results"]:
                    label = item.get("playbook") or item.get("setup") or item.get("strategy", "미분류")
                    groups[f"{item.get('score_version', 'legacy')} · {label}"].append(item["results"][key])
            report[key] = {name: _stats(values) for name, values in sorted(groups.items())}
        settled = [r for r in records if key in r["results"]]
        summary[key] = dict(_stats([r["results"][key] for r in settled]),
                            pending=pending[key], missing=missing[key])
        ready[key] = _stats([r["results"][key] for r in settled if r["state"] == "조건 확인"])
        versions, bands = defaultdict(list), defaultdict(list)
        for item in settled:
            version = item.get("score_version", "legacy")
            versions[version].append(item["results"][key])
            score = number(item.get("qbs_score"))
            if score is not None:
                band = "90–100" if score >= 90 else "80–<90" if score >= 80 else "70–<80"
                bands[f"{version} · {band}"].append(item["results"][key])
        by_version[key] = {name: _stats(values) for name, values in sorted(versions.items())}
        by_score[key] = {name: _stats(values) for name, values in sorted(bands.items())}
        grouped = defaultdict(list)
        for item in settled:
            grouped[item["strategy"]].append(item["results"][key])
        by_strategy[key] = {name: _stats(values) for name, values in sorted(grouped.items())}
    return dict(version=1, days=days, summary=summary, ready=ready, by_strategy=by_strategy,
                by_version=by_version, by_score=by_score, by_playbook=by_playbook,
                watch_days=watches, watch_stats=watch_stats)
