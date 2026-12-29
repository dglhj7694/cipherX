from __future__ import annotations

import time
from datetime import datetime

from scripts.market_clock import NY, last_close
from dataclasses import dataclass
from typing import Any

from audit import build_audit_payload
from chart import build_metadata
from domain import AnalysisRequest, AnalysisViewModel
from strategy import build_strategy_payload
from utils import compute_and_cache
from trend_signals import timeline


@dataclass
class AnalysisArtifacts:
    data_frame: Any | None
    display_frame: Any | None
    meta: AnalysisViewModel | None
    prompt_text: str | None
    chart_json: str | None
    audit: dict[str, Any] | None


class AnalysisService:
    def analyze(self, request: AnalysisRequest, prompt_builder) -> AnalysisArtifacts:
        cache_buster = int(time.time()) if request.refresh else None
        df = compute_and_cache(request.ticker, cache_buster, bias_mode=request.bias_mode)
        if df is None or getattr(df, "empty", True) or len(df) < 50:
            return AnalysisArtifacts(None, None, None, "데이터 부족", None, None)

        dc = df.dropna(subset=["WT1", "WT2"]).tail(request.chart_days).copy()
        if dc.empty:
            return AnalysisArtifacts(df, dc, None, "차트 데이터 부족", None, None)

        closed = last_close(datetime.now(NY))
        dc.attrs["completed_through"] = closed
        events = timeline(df.loc[df.index.date <= closed])
        if not events.empty:
            dc = dc.join(events)
            dc.attrs["completed_through"] = closed
        meta_payload = build_metadata(dc, request.ticker)
        meta = AnalysisViewModel.from_payload(meta_payload)
        audit = build_audit_payload(
            df.loc[df.index.date <= closed],
            ticker=request.ticker,
            lookback_bars=max(request.chart_days, 252),
            bias_mode=request.bias_mode,
        )
        prompt_text = prompt_builder(dc, meta.to_dict())
        # Build the selected chart only when its tab is opened.
        return AnalysisArtifacts(df, dc, meta, prompt_text, None, audit)

    def build_strategy_payload(self, display_frame):
        return build_strategy_payload(display_frame)
