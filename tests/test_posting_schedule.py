import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import posting_schedule as schedule


class ScheduleTests(unittest.TestCase):
    def test_daily_milestones(self):
        for hour, minute, due in [
            (9, 59, 0), (10, 30, 1), (12, 10, 1),
            (13, 0, 2), (16, 0, 3), (19, 0, 4), (21, 0, 5),
        ]:
            with self.subTest(hour=hour, minute=minute):
                self.assertEqual(schedule.due_count(datetime(2026, 12, 18, hour, minute)), due)

    def test_counts_only_current_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "posted.json"
            state.write_text(json.dumps({
                "today": {"date": "2026-12-18", "brands": ["audi", "toyota"]}
            }), encoding="utf-8")
            with patch.object(schedule, "STATE", state):
                self.assertEqual(schedule.state_today_count("2026-12-18"), 2)
                self.assertEqual(schedule.state_today_count("2026-12-19"), 0)

    def test_late_run_does_not_publish(self):
        with patch.object(schedule, "ufa_now", return_value=datetime(2026, 12, 18, 23, 55)):
            with patch.object(schedule, "state_today_count", return_value=2):
                with patch.dict("os.environ", {"GITHUB_EVENT_NAME": "schedule"}):
                    with patch.object(schedule.subprocess, "run") as run:
                        schedule.main()
                        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
