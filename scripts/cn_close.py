"""A-share deployment checks around the native AlphaSift report and ledger."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import time
from datetime import datetime
from importlib.metadata import version
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from alphasift.jsonutil import atomic_write_strict_json, dumps_strict_json
from alphasift.pack import load_pack
from alphasift.snapshot import fetch_cn_snapshot
from scripts.track_record import _latest_benchmark_date, load_runs, run_session, strategies_for

TZ = ZoneInfo("Asia/Shanghai")
MIN_COVERAGE = 0.99
# Separate 2026-12-03 KlineShare full-market capture, before excluding zero quotes.
REFERENCE = {"sh": 2318, "sz": 2905, "bj": 358}
FIELDS = (
    "price", "amount", "change_pct", "total_mv", "circ_mv",
    "pe_ratio", "pb_ratio", "volume_ratio", "turnover_rate",
)
REPORT_PATH = "data/report.json"
CANDIDATES_PATH = "data/candidates.json"


def checked_snapshot(trade_date: str, quality: dict) -> pd.DataFrame:
    started = time.monotonic()
    try:
        frame = fetch_cn_snapshot("em_datacenter")
    finally:
        quality["snapshot_seconds"] = round(time.monotonic() - started, 2)
    snapshot_source = frame.attrs.get("snapshot_source")
    fields = ["code", "name", "MAX_TRADE_DATE", *FIELDS]
    missing = sorted(set(fields) - set(frame))
    quality.update(snapshot_source=snapshot_source, snapshot_quote_date=frame.attrs.get("quote_date"),
                   snapshot_rows=len(frame), missing_fields=missing)
    if missing:
        raise ValueError(f"Snapshot fields missing: {missing}")
    dates = pd.to_datetime(frame["MAX_TRADE_DATE"], errors="coerce").dt.strftime("%Y-%m-%d")
    code = frame["code"].astype("string").str.zfill(6)
    venue = code.str.slice(0, 2).map(
        {"60": "sh", "68": "sh", "00": "sz", "30": "sz", "92": "bj", "83": "bj", "87": "bj", "43": "bj"}
    )
    numeric = frame[list(FIELDS)].apply(pd.to_numeric, errors="coerce")
    good = (
        dates.eq(trade_date) & venue.notna() & code.str.fullmatch(r"\d{6}")
        & frame["name"].fillna("").str.strip().ne("")
        & np.isfinite(numeric).all(axis=1) & numeric["price"].gt(0)
        & numeric["amount"].ge(0) & numeric["total_mv"].gt(0)
    ).fillna(False)
    if code[good].duplicated().any():
        raise ValueError("Duplicate dated stock codes")
    counts = venue[good].value_counts().to_dict()
    coverage = {key: min(1.0, counts.get(key, 0) / total) for key, total in REFERENCE.items()}
    quality.update(
        valid_snapshot_rows=int(good.sum()), excluded_snapshot_rows=int((~good).sum()),
        snapshot_coverage=min(1.0, int(good.sum()) / sum(REFERENCE.values())),
        coverage_reference="2026-12-03 independent KlineShare SH/SZ counts and BSE listing list",
        coverage_reference_counts=REFERENCE, venue_counts=counts, venue_coverage=coverage,
        field_missing_counts={c: int((~np.isfinite(numeric[c])).sum()) for c in FIELDS},
    )
    if quality["snapshot_quote_date"] != trade_date or min(coverage.values()) < MIN_COVERAGE:
        raise ValueError("Snapshot date or per-venue coverage below threshold")
    clean = frame.loc[good].copy()
    clean["code"] = code[good]
    return clean


def checked_pack(directory: Path, snapshot: pd.DataFrame, trade_date: str, quality: dict):
    pack = load_pack(directory)
    quality.update(pack_date=pack.trade_date, pack_sources=list(pack.sources),
                   pack_codes=len(pack.codes), pack_sessions=len(pack.dates))
    if pack.trade_date != trade_date:
        raise ValueError(f"Pack date {pack.trade_date} does not match {trade_date}")
    prices = snapshot.loc[snapshot["amount"].gt(0), ["code", "price"]].set_index("code")["price"]
    if prices.empty:
        raise ValueError("No traded stocks in the snapshot")
    day = pd.DataFrame({key: pack.matrices[key][-1] for key in (
        "open", "high", "low", "close", "pre_close", "volume"
    )}, index=pack.codes).reindex(prices.index)
    good = np.isfinite(day).all(axis=1) & day.gt(0).all(axis=1)
    good &= np.isclose(day["close"], prices, rtol=1e-5, atol=0.011) & day["high"].ge(day["low"])
    quality.update(pack_active_codes=len(prices), pack_matching_codes=int(good.sum()),
                   pack_active_coverage=float(good.mean()))
    venues = {
        "sh": prices.index.str.startswith(("60", "68")),
        "sz": prices.index.str.startswith(("00", "30")),
        "bj": prices.index.str.startswith(("92", "83", "87", "43")),
    }
    matched = set(prices.index[good])
    if any(not mask.any() or good.loc[mask].mean() < MIN_COVERAGE for mask in venues.values()):
        raise ValueError("Pack bars or prices fail 99% checks in one or more venues")
    return pack, matched


def write_status(path: Path, quality: dict, started: float) -> None:
    quality["generated_at"] = datetime.now(TZ).isoformat(timespec="seconds")
    quality["record_seconds"] = round(time.monotonic() - started, 2)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_strict_json(path, quality, indent=2)
    print(dumps_strict_json(quality, indent=None), flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--track", type=Path, required=True)
    parser.add_argument("--pack-dir", type=Path, required=True)
    parser.add_argument("--trade-date", required=True)
    parser.add_argument("--pack-job-result", required=True)
    parser.add_argument("--probe", action="store_true")
    args = parser.parse_args()
    started = time.monotonic()
    day = args.trade_date
    run_id = os.environ.get("GITHUB_RUN_ID", "local")
    path = args.track / ("data/validation" if args.probe else "data") / (
        f"{run_id}.json" if args.probe else "status.json"
    )
    quality = dict(market="cn", trade_date=day, status="blocked",
                   recommendation_allowed=False, report_path=None,
                   alpha_version=version("alphasift"), source_commit=os.getenv("GITHUB_SHA"),
                   run_id=run_id, run_attempt=os.getenv("GITHUB_RUN_ATTEMPT"),
                   event=os.getenv("GITHUB_EVENT_NAME"), pack_job_result=args.pack_job_result)
    try:
        snapshot = checked_snapshot(day, quality)
        benchmark = _latest_benchmark_date("cn", source="sina")
        quality.update(benchmark="CSI 300", benchmark_source="sina", benchmark_latest_date=benchmark)
        if benchmark != day:
            raise ValueError("CSI 300 daily session date does not match")
        if args.pack_job_result != "success":
            raise ValueError(f"Native data-pack job result: {args.pack_job_result}")
        pack, matched = checked_pack(args.pack_dir, snapshot, day, quality)
        screened_snapshot = snapshot[snapshot["code"].isin(matched)]
        if args.probe:
            from alphasift.daily_report import build_daily_report
            from alphasift.pipeline import screen

            results = [
                screen(strategy, market="cn", use_llm=False, snapshot_df=screened_snapshot,
                       allow_snapshot_refetch=False, daily_pack=pack)
                for strategy in strategies_for("cn")
            ]
            report = build_daily_report(
                pack, trade_date=day, expected_trade_date=day, allow_stale_pack=False,
                strategy_runs=results, include_announcements=False, include_news=False,
                ai_brief_mode="off", detail_url="",
            )
            if report.get("trade_date") != day or report.get("pack_is_stale") is not False:
                raise ValueError("Diagnostic report freshness check failed")
            quality["strategies"] = [
                dict(strategy=r.strategy, picks=len(r.picks), degradation=r.degradation)
                for r in results
            ]
            quality["diagnostic_report_path"] = (
                f"data/validation/{run_id}.report.json"
            )
            report["diagnostic"] = True
            report["recommendation_allowed"] = False
            report["candidate_origin"] = "alphasift_rules_diagnostic"
            report["deployment_trade_date"] = day
            report["deployment_snapshot_source"] = quality["snapshot_source"]
            report["deployment_pack_sources"] = quality["pack_sources"]
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_strict_json(args.track / quality["diagnostic_report_path"], report, indent=2)
            quality["status"] = "probe_ok"
            return 0
        now = datetime.now(TZ)
        from scripts.cn_session import require_live
        from scripts.track_record import session_date
        deadline = os.environ.get("CN_DEADLINE", day + "T23:59:59.999999+08:00")
        require_live(day, deadline, now)
        if session_date("cn", now.isoformat()) != day:
            raise ValueError("Native strategy session differs from the validated CN session")
        log = run_session("asia", args.track, markets=["cn"], ai_track="off",
                          pack_dir=args.pack_dir, cn_snapshot=screened_snapshot)
        quality["strategies"] = log["entries"]
        runs = [r for r in load_runs(args.track) if r["market"] == "cn" and r["date"] == day
                and r.get("track", "rules") == "rules"]
        if {r["strategy"] for r in runs} != set(strategies_for("cn")):
            raise ValueError("One or more native strategy results are missing")
        output = args.track / REPORT_PATH
        subprocess.run(
            ["alphasift", "daily-report", "--pack-dir", str(args.pack_dir),
             "--runs-dir", str(args.track / "data/runs"), "--expected-trade-date", day,
             "--ai-brief", "off", "--no-news", "--no-announcements", "--detail-url", "",
             "--output-json", str(output)],
            check=True, timeout=240,
        )
        report = json.loads(output.read_text(encoding="utf-8"))
        if report.get("trade_date") != day or report.get("pack_is_stale") is not False:
            raise ValueError("Native report freshness check failed")
        candidates = []
        for run in runs:
            raw = json.loads(Path(run["path"]).read_text(encoding="utf-8"))
            for pick in raw["picks"]:
                code = str(pick["code"]).zfill(6)
                # The compact feed is the only candidate input for ChatGPT.
                if code not in matched or not pick.get("price"):
                    continue
                if raw.get("daily_enriched") and pick.get("daily_source") != "daily_pack":
                    continue
                candidates.append({
                    "code": code, "name": pick["name"], "price": pick["price"],
                    "strategy": run["strategy"], "rank": pick.get("rank"),
                    "reason": str(pick.get("ranking_reason") or "")[:160],
                })
        require_live(day, deadline, datetime.now(TZ))
        quality.update(status="ready", recommendation_allowed=True, report_path=REPORT_PATH,
                       candidates_path=CANDIDATES_PATH, candidate_rows=len(candidates))
        atomic_write_strict_json(args.track / CANDIDATES_PATH, {
            "trade_date": day, "generated_at": datetime.now(TZ).isoformat(timespec="seconds"),
            "snapshot_source": quality["snapshot_source"], "pack_sources": quality["pack_sources"],
            "run_id": run_id, "origin": "alphasift_rules", "candidates": candidates,
        }, indent=2)
        report["deployment_quality"] = dict(quality, generated_at=datetime.now(TZ).isoformat(timespec="seconds"))
        report["candidate_origin"] = "alphasift_rules"
        report["matched_trade_date"] = day
        atomic_write_strict_json(output, report, indent=2)
        archive = args.track / "data/reports" / f"{day}.json"
        archive.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_strict_json(archive, report, indent=2)
        return 0
    except Exception as exc:
        quality.update(status="blocked", recommendation_allowed=False, report_path=None,
                       candidates_path=None, reason=str(exc)[:500])
        return 1
    finally:
        write_status(path, quality, started)
        if not args.probe:
            history = args.track / "data/health" / f"{day}.json"
            history.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_strict_json(history, quality, indent=2)


if __name__ == "__main__":
    raise SystemExit(main())
