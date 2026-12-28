import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from scripts.cn_session import TZ, plan, require_live, resolve


class SessionTest(unittest.TestCase):
    days = ["2026-12-24", "2026-12-25", "2026-12-28", "2026-12-29"]

    def test_windows(self):
        for stamp, day, live in [
            ("25T01:40", "24", True), ("25T09:14", "24", True),
            ("25T09:15", "24", False), ("25T15:59", "24", False),
            ("25T16:00", "25", True), ("26T01:40", "25", True),
            ("28T08:00", "25", True), ("28T09:15", "25", False),
            ("28T18:37", "28", True),
        ]:
            now = datetime.fromisoformat("2026-12-" + stamp).replace(tzinfo=TZ)
            target, end = resolve(now, self.days)
            self.assertEqual(target, "2026-12-" + day)
            if live:
                require_live(target, end.isoformat(), now)
            else:
                with self.assertRaises(ValueError):
                    require_live(target, end.isoformat(), now)

    def test_calendar(self):
        now = datetime(2026, 12, 28, 10, tzinfo=TZ)
        with self.assertRaises(ValueError):
            resolve(now, self.days[:2])
        day, end = resolve(now, self.days[:2] + self.days[-1:])
        self.assertEqual(day, self.days[1])
        self.assertEqual(end.day, 29)

    def test_modes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            day = self.days[1]
            def put(name, **kw):
                p = root / name
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(json.dumps(kw))
            self.assertEqual(plan(root, day, True, False), "publish")
            self.assertEqual(plan(root, day, False, False), "evaluate")
            self.assertEqual(plan(root, day, True, True), "probe")
            put("data/status.json", trade_date=day, status="ready", recommendation_allowed=True,
                evaluation_completed=True, evaluation_at="t", run_id="r")
            put("data/candidates.json", trade_date=day, run_id="r")
            put(f"data/reports/{day}.json", trade_date=day, deployment_quality={"run_id": "r"})
            self.assertEqual(plan(root, day, True, False), "evaluate")
            put("site/evaluation.json", evaluated_at="t")
            self.assertEqual(plan(root, day, True, False), "skip")
            with self.assertRaises(ValueError):
                plan(root, self.days[0], True, False)
