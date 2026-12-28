"""Associate a verified evaluation with the same published run only."""
import os
from pathlib import Path

from alphasift.jsonutil import atomic_write_strict_json
from scripts.cn_session import read


def finish(day, mode, run_id):
    target = Path("site/evaluation.json")
    result = read(target)
    if not result.get("evaluated_at") or not isinstance(result.get("runs"), dict):
        raise ValueError("Invalid evaluation")
    status = read("data/status.json")
    if mode == "publish" and (status.get("trade_date") != day or status.get("status") != "ready"
                              or status.get("run_id") != run_id):
        raise ValueError("Report provenance mismatch")
    result["pack_session"] = day
    atomic_write_strict_json(target, result, indent=1)
    if status.get("trade_date") == day and status.get("status") == "ready":
        picks = read("data/candidates.json")
        if not status.get("run_id") or status["run_id"] != picks.get("run_id") or picks.get("trade_date") != day:
            raise ValueError("Candidate provenance mismatch")
        status.update(evaluation_completed=True, evaluation_at=result["evaluated_at"])
        for path in (Path("data/status.json"), Path("data/health") / f"{day}.json"):
            atomic_write_strict_json(path, status, indent=2)


if __name__ == "__main__":
    finish(os.environ["CN_DAY"], os.environ["CN_MODE"], os.environ["GITHUB_RUN_ID"])
