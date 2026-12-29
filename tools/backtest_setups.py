"""Evaluate frozen combined snapshots against locally provided adjusted OHLC bars."""
import argparse
import csv
from datetime import date
import json
from pathlib import Path

import pandas_market_calendars as calendars

from telegram_pipeline.decisions import number, price_error
from trend_signals import LABELS, event_on
from telegram_pipeline.outcomes import HORIZONS, _stats, measure


def signals(rows, day):
    seen = set()
    for r in rows:
        ticker = r["ticker"]
        if ticker in seen:
            raise ValueError(f"Duplicate ticker {day} {ticker}")
        seen.add(ticker)
        if r.get("quality_checked") is not True or price_error(r, day):
            continue
        decision = r.get("decision")
        event = event_on(r, day)
        if event in LABELS and decision in ("BUY_CANDIDATE", "WATCH", "WAIT", "RISK"):
            # Raw subsequent long returns, even for exit signals.
            yield ticker, ("trend-v1", decision, LABELS[event])
        if decision in ("BUY_CANDIDATE", "WATCH", "WAIT", "RISK") and "cluster_first" in r:
            count = r.get("cluster_1d", 0)
            if count:
                yield ticker, ("cluster-v1", decision, "당일 1종" if count == 1 else "당일 2종 이상")
            if r["cluster_first"] is True:
                yield ticker, ("cluster-v1", decision, "5일 3종 첫 도달")
                regime = "방어" if r.get("defensive") else "일반"
                yield ticker, ("cluster-v1", decision, f"5일 3종 · {regime} · {r['cluster_sequence']}")
        if decision not in ("BUY_CANDIDATE", "WATCH"):
            continue
        version = r.get("score_version") or "legacy"
        label = r.get("playbook") or r.get("setup") or "미분류"
        if decision == "BUY_CANDIDATE" or str(r.get("candidate_group", "")).startswith("관찰 · "):
            yield ticker, (version, decision, label)
        # Only compare HMA pairs when all four values exist on the same row.
        slopes = [number(r.get(k)) for k in ("hma20_slope_pct", "hma60_slope_pct",
                                             "hma21_delta_pct", "hma55_delta_pct")]
        if None not in slopes and (number(r.get("rs_ratio")) or 0) > 1:
            for name, a, b in (("20/60", *slopes[:2]), ("21/55", *slopes[2:])):
                if min(a, b) > 0:
                    yield ticker, (version, decision, "HMA " + name)


def evaluate(cohorts, dates, quotes, cost_bps=0):
    if number(cost_bps) is None or not 0 <= cost_bps < 10000:
        raise ValueError("Invalid round-trip cost")
    positions = {day: idx for idx, day in enumerate(dates)}
    grouped = {}
    for day, items in cohorts.items():
        i = positions[day]
        for ticker, key in items:
            for h in HORIZONS:
                group = grouped.setdefault((*key, h), dict(pending=0, missing=0, values=[]))
                if i+h >= len(dates):
                    group["pending"] += 1
                    continue
                v = measure(ticker, dates[i+1:i+h+1], quotes)
                if v is None:
                    group["missing"] += 1
                    continue
                for field in ("gain", "excess"):
                    v[field] -= cost_bps / 100
                group["values"].append(v)
    return [dict(version=version, decision=decision, signal=label, horizon=h, cost_bps=cost_bps,
                 pending=g["pending"], missing=g["missing"], **_stats(g["values"]))
            for (version, decision, label, h), g in sorted(grouped.items())]


def backtest(directory, prices, cost_bps):
    cohorts = {}
    for path in sorted(directory.rglob("scan_rows_*_combined_merged.json")):
        rows = json.loads(path.read_text(encoding="utf-8"))
        days = {r["latest_bar_date"] for r in rows if r.get("quality_checked") is True}
        if len(days) != 1 or days & cohorts.keys():
            raise ValueError(f"Missing, duplicate or mixed market date in {path.name}")
        day = days.pop()
        cohorts[day] = list(signals(rows, date.fromisoformat(day)))
        del rows
    if not cohorts:
        raise ValueError("No combined snapshots")
    quotes = {}
    with prices.open(encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            key = r["ticker"], date.fromisoformat(r["date"]).isoformat()
            if key in quotes:
                raise ValueError(f"Duplicate bar {key}")
            quotes[key] = {k: number(r[k]) for k in ("Open", "High", "Low", "Close")}
    end = max(d for t, d in quotes if t == "SPY")
    calendar = calendars.get_calendar("NYSE").valid_days(min(cohorts), end)
    dates = [d.date().isoformat() for d in calendar]
    if not cohorts.keys() <= set(dates):
        raise ValueError("Snapshots outside NYSE sessions or SPY history")
    return evaluate(cohorts, dates, quotes, cost_bps)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("prices", type=Path)
    parser.add_argument("--cost-bps", type=float, default=0)
    args = parser.parse_args()
    print(json.dumps(backtest(args.directory, args.prices, args.cost_bps), ensure_ascii=False, indent=2))
