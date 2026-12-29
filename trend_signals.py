"""Close-only price structure and signal transitions. No forward returns in detection."""
from dataclasses import dataclass
from datetime import datetime

import numpy as np
import pandas as pd

from scripts.market_clock import NY, last_close
from signal_clusters import BUYS, SELLS, NAMES, _intervals

LABELS = {
    "UP_WATCH": "상승 반전 예고", "DOWN_WATCH": "하락 반전 경고",
    "UP_TURN": "상승 반전 확인", "DOWN_TURN": "하락 반전 확인",
    "UP_RESUME": "상승 추세 재개", "DOWN_RESUME": "하락 추세 재개",
    "EXIT": "상승 보호선 이탈", "UP_FAIL": "상승 반전 무효", "DOWN_FAIL": "하락 반전 무효",
}
BUY = ("UP_TURN", "UP_RESUME")
SELL = ("DOWN_TURN", "DOWN_RESUME", "EXIT")
FILTERS = {
    "매수 시점 · 상승 반전 예고": ("UP_WATCH",),
    "매수 시점 · 상승 반전 확인": ("UP_TURN",),
    "매수 시점 · 상승 추세 재개": ("UP_RESUME",),
    "매도 점검 · 하락 반전 경고": ("DOWN_WATCH",),
    "매도 점검 · 하락 반전 확인": ("DOWN_TURN",),
    "매도 점검 · 하락 추세 재개": ("DOWN_RESUME",),
    "매도 점검 · 보호선 이탈": ("EXIT",),
}
FIELDS = {
    "date": "신호 기준일", "state": "추세 상태", "event": "시점 코드",
    "label": "시점 판정", "reason": "시점 근거", "trigger": "반전 확인선",
    "invalid": "반전 무효화선", "guard": "상승 보호선", "origin": "반전 예고일",
}
OHLCV = ["Open", "High", "Low", "Close", "Volume"]


@dataclass
class Watch:
    side: int
    start: int
    trigger: float
    invalid: float


def _extreme(series, window, high):
    bars = series.shift().rolling(window)
    return (bars.max() if high else bars.min()).to_numpy()


def timeline(frame):
    """One event at most per bar. A gap resets the watch and protective level."""
    if frame is None or len(frame) < 26 or not set(OHLCV + BUYS + SELLS).issubset(frame):
        return pd.DataFrame()
    sessions = _intervals(frame)
    if sessions is None:
        return pd.DataFrame()
    prices = frame[OHLCV].apply(pd.to_numeric, errors="coerce")
    op, hi, lo, close, vol = (prices[k] for k in OHLCV)
    valid = (np.isfinite(prices).all(axis=1) & prices.gt(0).all(axis=1)
             & (lo <= np.minimum(op, close)) & (hi >= np.maximum(op, close))
             & sessions.notna() & frame[BUYS + SELLS].isin([0, 1]).all(axis=1))
    ready = (valid.rolling(26).sum().eq(26) & sessions.diff().eq(1).rolling(25).sum().eq(25))
    slow = close.rolling(20).mean()
    fast = close.rolling(8).mean()
    tr = np.maximum(hi, close.shift()) - np.minimum(lo, close.shift())
    atr = tr.rolling(14).mean().to_numpy()
    ready = (ready & (atr > 0)).to_numpy()
    rv = (vol / vol.shift().rolling(20).mean()).to_numpy()
    ma, short = slow.to_numpy(), fast.to_numpy()
    c, h, l = close.to_numpy(), hi.to_numpy(), lo.to_numpy()
    top, bottom = _extreme(hi, 3, True), _extreme(lo, 3, False)
    peak, trough = _extreme(hi, 20, True), _extreme(lo, 20, False)
    buy, sell = (frame[keys].eq(True).fillna(False).to_numpy(dtype=bool) for keys in (BUYS, SELLS))
    dates = frame.index.strftime("%Y-%m-%d")
    watch = guard = None
    previous = ""
    records = []
    for i in range(len(frame)):
        if not ready[i]:
            watch = guard = None
            previous = ""
            records.append({})
            continue
        # Establish the previous trend before today's movement.
        up = ma[i-1] > ma[i-6] and c[i-1] > ma[i-1]
        down = ma[i-1] < ma[i-6] and c[i-1] < ma[i-1]
        state = "상승 유지" if ma[i] > ma[i-5] and c[i] > ma[i] else (
            "하락 유지" if ma[i] < ma[i-5] and c[i] < ma[i] else "혼조")
        event, reason = "", ""
        move = c[i] - c[i-1]
        sign = 1 if move > 0 else -1
        extreme = h[i] if sign == 1 else l[i]
        firm = (abs(move) >= .25 * atr[i-1] and h[i] > l[i]
                and abs(extreme - c[i]) <= .4 * (h[i] - l[i]))
        # Latest polarity per indicator over three sessions. Same-bar conflict vetoes the move.
        same, opposite = (buy, sell) if sign == 1 else (sell, buy)
        hits = []
        if firm and not opposite[i].any():
            for j, name in enumerate(NAMES):
                for t in range(i, i - 3, -1):
                    if opposite[t, j]:
                        break
                    if same[t, j]:
                        hits.append(name)
                        break
        evidence = " + ".join(hits)
        active = watch
        if guard is not None and c[i] <= guard:
            event, reason = "EXIT", f"종가가 전일 보호선 {guard:.4f} 이하"
            watch = active = None
        elif watch is not None:
            side = watch.side
            if (c[i] - watch.invalid) * side <= 0:
                event = "UP_FAIL" if side == 1 else "DOWN_FAIL"
                reason = "종가가 예고 시점의 무효화선 도달"
                watch = None
            elif (sign == side and firm and not opposite[i].any() and rv[i] >= 1
                  and (c[i] - watch.trigger) * side > 0 and (c[i] - short[i]) * side > 0):
                event = "UP_TURN" if side == 1 else "DOWN_TURN"
                reason = f"{dates[watch.start]} 예고 후 확인선·8일선 통과, 거래량 {rv[i]:.2f}배"
                watch = None
            elif i - watch.start >= 5:
                watch = active = None

        if not event and hits:
            # A rejection near a recent extreme can precede the moving-average cross.
            reversal = ((sign == 1 and down and min(bottom[i], l[i]) <= trough[i] + .5 * atr[i-1])
                        or (sign == -1 and up and max(top[i], h[i]) >= peak[i] - .5 * atr[i-1]))
            aligned = (sign == 1 and up) or (sign == -1 and down)
            breakout = (c[i] > peak[i]) if sign == 1 else (c[i] < trough[i])
            pullback = (bottom[i] <= short[i-1] and c[i] > top[i] if sign == 1
                        else top[i] >= short[i-1] and c[i] < bottom[i])
            if reversal and (watch is None or watch.side != sign):
                event = "UP_WATCH" if sign == 1 else "DOWN_WATCH"
                high, low = max(top[i], h[i]), min(bottom[i], l[i])
                watch = active = Watch(sign, i, high if sign == 1 else low, low if sign == 1 else high)
                reason = ("20일 저점권 반등" if sign == 1 else "20일 고점권 밀림") + " · " + evidence
            elif (aligned and rv[i] >= 1.2 and (breakout or pullback)
                  and (c[i]-short[i])*sign > 0 and (watch is None or watch.side != sign)):
                event = "UP_RESUME" if sign == 1 else "DOWN_RESUME"
                reason = ("20일 범위 돌파" if breakout else "8일선 조정 후 3일 범위 돌파")
                reason += f" · {evidence} · 거래량 {rv[i]:.2f}배"
                watch = active = None
        # Do not repeat a continuation on adjacent bars of the same push.
        raw_event = event
        if event.endswith("_RESUME") and previous == event:
            event = reason = ""
        previous = raw_event
        if event in BUY or (guard is not None and event not in SELL):
            # Today's updated guard can only fire from tomorrow. Never loosen it.
            guard = max(guard or 0, c[i] - 2.5 * atr[i]) or None
        if not event and watch is not None:
            state = ("상승" if watch.side == 1 else "하락") + f" 반전 확인 대기 · {i - watch.start}/5일"
        record = dict(date=dates[i], state=state, event=event, label=LABELS.get(event, ""),
                      reason=reason, trigger=active.trigger if active else None,
                      invalid=active.invalid if active else None, guard=guard,
                      origin=dates[active.start] if active else "")
        records.append(record)
        if event in SELL:
            guard = None
    return pd.DataFrame(records, index=frame.index, columns=list(FIELDS)).add_prefix("trend_")


def snapshot(frame, closed=None):
    if frame is None or frame.empty or not isinstance(frame.index, pd.DatetimeIndex):
        return {}
    closed = closed or last_close(datetime.now(NY))
    if frame.index[-1].date() != closed:
        return {}
    data = timeline(frame)
    if data.empty or pd.isna(data.iloc[-1].trend_date):
        return {}
    return {k: round(float(v), 6) if k in ("trend_guard", "trend_invalid", "trend_trigger") else v
            for k, v in data.iloc[-1].items() if pd.notna(v)}


def event_on(row, day):
    if (row.get("trend_date") != str(day) or row.get("latest_bar_date") != str(day)
            or row.get("scan_status") == "skipped" or row.get("quality_checked") is False):
        return ""
    return row.get("trend_event", "")


def close_report(rows, day):
    """Only today's events. Never promote an observation to a final decision."""
    items = []
    for row in rows:
        event = event_on(row, day)
        if (event not in LABELS or row.get("quality_checked") is not True
                or row.get("decision") not in {"BUY_CANDIDATE", "WATCH", "RISK", "WAIT"}):
            continue
        items.append({k: row.get(k) for k in
                      ("ticker", "decision", "decision_reason", "price", *("trend_"+k for k in FIELDS))})
    return sorted(items, key=lambda r: r["ticker"])
