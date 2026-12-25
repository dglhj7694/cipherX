"""Offline acceptance check using two unmodified post-close final artifacts."""
import argparse
import csv
from collections import Counter
from datetime import datetime
import json
from pathlib import Path

from scripts.daily_scan_and_notify import _run_post_close_combined
from telegram_pipeline.sender import split_daily_report
from telegram_pipeline.decisions import entry_block, price_error


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def replay(root, out):
    folders = [p for p in root.glob("daily-scan-*final-*") if "combined" not in p.name]
    if len(folders) != 2:
        raise ValueError("Expected default and extended final artifact directories")
    folders.sort(key=lambda p: "ext-" in p.name)
    metadata = read(next(folders[0].glob("run_meta_*_merged.json")))
    stamp = metadata["run_stamp"]
    out.mkdir(parents=True, exist_ok=True)
    args = argparse.Namespace(combine_final_dirs=folders, run_stamp=stamp, dry_run=True,
                              skip_telegram=True, skip_digest_publish=True)
    _run_post_close_combined(args, run_at_kst=datetime.fromisoformat(metadata["run_at_kst"]), out_dir=out)
    rows = read(out / f"scan_rows_{stamp}_combined_merged.json")
    digest = read(out / "telegram_digest/post_close/latest.json")
    day = datetime.fromisoformat(digest["market_date"]).date()
    valid = [r for r in rows if r["scan_status"] != "skipped"]
    buys = sorted((r for r in valid if r["decision"] == "BUY_CANDIDATE"), key=lambda r: int(r["qbs_rank"]))
    tickers = [r["ticker"] for r in buys]
    sections = {s["key"]: [i["ticker"] for i in s["items"]] for s in digest["sections"]}
    summary = digest["briefing_refs"]["decision_summary"]
    risk = set().union(*(sections[k] for k in ("scan_taxonomy_avoid", "sell_risk", "chase_risk")))
    stats = dict(day=str(day), total=len(rows), valid=len(valid), skipped=len(rows)-len(valid),
                 directions=Counter(r["market_direction"] for r in valid),
                 actions=Counter(r["decision"] for r in rows),
                 exclusions=Counter(r["scan_skip_reason"] for r in rows if r["decision"] == "NO_DATA"),
                 candidates=tickers, shown=sections["qbs_buy_now"], chars=len(summary),
                 conflicts=sorted(set(tickers) & risk))
    refs = digest["briefing_refs"]
    messages = refs["telegram_messages"]
    assert refs["expected_order"] == ["01_market", "02_setups", "03_risk", "csv"]
    assert len(messages) == 3
    for i, (key, text) in enumerate(zip(refs["expected_order"][:3], messages), 1):
        assert f"{i}/3" in text and str(day) in text
        parts = split_daily_report(text, str(day), i)
        assert parts and all(len(part.encode("utf-16-le")) <= 8192 for part in parts)
        assert all(line in "\n".join(parts) for line in text.splitlines() if line.startswith("• "))
        assert (out / f"telegram_{key}_{stamp}_combined_merged.txt").read_text(encoding="utf-8") == text
    assert f"최종 매수 검토 {len(buys)}개" in messages[1]
    assert all(f"• {symbol} " in messages[1] for symbol in tickers)
    stats["message_lengths"] = list(map(len, messages))
    info = read(out / "insights.json")
    perf = read(out / "performance.json")
    assert info == refs["insights"] and perf == refs["performance"]
    assert [p["ticker"] for p in info["plans"]] == tickers
    assert [p["ticker"] for p in perf["days"][str(day)]] == tickers
    assert info["breadth"]["count"] == len(valid)
    assert set(perf["summary"]) == {"1", "3", "5", "10", "20", "60"}
    observed = perf["watch_days"][str(day)]
    assert len(observed) <= 3 and not set(tickers) & {w["ticker"] for w in observed}
    assert all(r.get("stage") and r.get("hull_phase") for r in valid)
    assert all(not g["n"] and g["pending"] == len(buys) for g in perf["summary"].values())
    stats.update(themes=len(info["themes"]), plan_states=Counter(p["plan_state"] for p in info["plans"]))
    evidence = json.dumps(stats, ensure_ascii=False)
    print("VERIFIED", evidence)
    print(summary)
    (out / "verification.json").write_text(evidence, encoding="utf-8")
    with (out / f"scanner_full_{stamp}_combined_merged.csv").open(encoding="utf-8-sig", newline="") as handle:
        exported = csv.reader(handle)
        header = next(exported)
        assert all(f"({key})" in title for key, title in zip(
            ["ticker", "decision", "decision_reason", "market_direction", "latest_bar_date"], header
        )), header[:5]
        for field in ("stage", "playbook", "hma21_delta_pct", "weekly_hma21_pct", "peer_rank", "timing_budget"):
            assert sum(title.endswith(f"({field})") for title in header) == 1
        by_symbol = {r["ticker"]: r["decision"] for r in rows}
        group, note = [next(i for i, field in enumerate(header) if field.endswith(f"({key})"))
                       for key in ("candidate_group", "candidate_note")]
        csv_rows = list(exported)
        assert {r[0]: r[1] for r in csv_rows} == by_symbol
        lists = {r[0]: (r[group], r[note]) for r in csv_rows if r[group]}
        assert all(lists[t][0].startswith("매수 검토 · ") for t in tickers)
        shown = [line[2:].split(" — ", 1) for line in messages[1].splitlines() if line.startswith("• ")]
        assert len({t for t, _ in shown}) == len(shown)
        assert {t for t, _ in shown} == set(lists)
        assert all(reason and lists[t][1] == reason for t, reason in shown)
        print("LISTS", len(lists), len(shown), Counter(group for group, _ in lists.values()))
    assert len(rows) == len(set(r["ticker"] for r in rows)) == digest["universe_count"]
    assert len(valid) == digest["result_count"] == len(rows) - digest["skip_count"]
    assert all(not price_error(r, day) for r in valid)
    assert not stats["conflicts"] and all(not entry_block(r, day) for r in buys)
    assert set(tickers) == {r["ticker"] for r in rows if r.get("qbs_bucket") == "BUY_NOW"}
    assert sections["qbs_buy_now"] == tickers[:20] and len(summary) < 3500
    cards = digest["briefing_refs"]["decision_cards"]
    assert [i["ticker"] for i in cards[0]["items"]] == tickers[:5]
    assert [c["count"] for c in cards] == [len(buys), stats["directions"]["STRONG"], stats["directions"]["WEAK"]]
    assert all(r["score_version"] == "swing-v3" and 0 <= r["strength_score"] <= 100
               and 0 <= r["timing_score"] <= 100 and 0 <= r["qbs_score"] <= 100 for r in valid)
    assert all(r["close_rr"] >= 1.5 and r["risk_pct"] <= 8 and r["plan_state"] == "조건 확인"
               and r["dollar_volume_20"] >= 20_000_000 for r in buys)
    if stamp == "50994690608-1":
        print("COMPARISON", [(r["ticker"], r["decision"], r.get("swing_block"), r.get("qbs_score"))
                             for r in valid if r["ticker"] in {"BJRI","OSPN","FENC","SUPN","LOAR","PBLS","SBGI","AZTA"}])
        assert stats["themes"] > 0
        assert (len(rows), len(valid), str(day)) == (3092, 3040, "2026-12-21")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    replay(args.root, args.out)
