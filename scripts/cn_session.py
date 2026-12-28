"""Resolve one Shanghai session for the complete deployment, without backdating."""
import json
import os
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Shanghai")


def resolve(now, sessions):
    now = now.astimezone(TZ)
    today = now.date()
    days = sorted({date.fromisoformat(str(x)[:10]) for x in sessions})
    if not days or days[-1] < today:
        raise ValueError("Trading calendar does not cover today")
    target = max(d for d in days if d < today or (d == today and now.hour >= 16))
    # Never extend a live publication window into an unverified calendar day.
    next_day = next((d for d in days if d > target), target + timedelta(days=1))
    end = datetime.combine(next_day, time(9, 15), TZ)
    return target.isoformat(), end


def require_live(day, deadline, now):
    start = datetime.combine(date.fromisoformat(day), time(16), TZ)
    end = datetime.fromisoformat(deadline)
    if not start <= now < end:
        raise ValueError(f"Outside CN publication window for {day}: {start} to {end}")


def read(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"Invalid record: {path}")
    return data


def plan(root, day, live, probe):
    if probe:
        return "probe"
    status = read(root / "data/status.json")
    report = read(root / f"data/reports/{day}.json")
    picks = read(root / "data/candidates.json")
    evaluation = read(root / "site/evaluation.json")
    quality = report.get("deployment_quality") or {}
    if any(str(x.get("trade_date", "")) > day for x in (picks, status)):
        raise ValueError("Refusing to overwrite a newer session")
    published = (status.get("status") == "ready"
                 and status.get("recommendation_allowed") is True
                 and status.get("trade_date") == report.get("trade_date") == picks.get("trade_date") == day
                 and status.get("run_id")
                 and status["run_id"] == quality.get("run_id") == picks.get("run_id"))
    if published and status.get("evaluation_completed") is True and evaluation.get("evaluated_at") and (
            evaluation["evaluated_at"] == status.get("evaluation_at")):
        return "skip"
    if published or not live:
        if not published and evaluation.get("pack_session") == day:
            return "skip"
        return "evaluate"
    return "publish"


def main():
    import akshare as ak
    days = ak.calendar_trade_date_hist_sina()["trade_date"]
    now = datetime.now(TZ)
    day, end = resolve(now, days)
    probe = os.environ["PROBE"] == "true"
    live = now < end and os.environ.get("EVAL_ONLY") != "true"
    mode = plan(Path("track"), day, live, probe)
    print(f"Shanghai {now}: target={day}, cutoff={end}, mode={mode}")
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        print(f"day={day}", f"deadline={end.isoformat()}", f"mode={mode}", sep="\n", file=output)


if __name__ == "__main__":
    main()
