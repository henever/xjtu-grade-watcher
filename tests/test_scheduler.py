from __future__ import annotations

import random
import unittest
from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo

from xjtu_grade_watcher.config import Settings
from xjtu_grade_watcher.scheduler import evaluate_schedule, is_in_quiet_hours


class TestScheduler(unittest.TestCase):
    def test_quiet_hours_evaluated_in_asia_shanghai_even_from_phoenix_time(self) -> None:
        settings = Settings(
            timezone_name="Asia/Shanghai",
            quiet_hours_start=time(0, 0),
            quiet_hours_end=time(7, 30),
            quiet_hours_mode="pause",
        )
        # 2026-01-10 02:30 Asia/Shanghai == 2026-01-09 11:30 America/Phoenix
        phoenix_now = datetime(2026, 1, 9, 11, 30, tzinfo=ZoneInfo("America/Phoenix"))
        decision = evaluate_schedule(settings, phoenix_now, rng=random.Random(42))
        self.assertFalse(decision.should_run_now)
        self.assertEqual(decision.reason, "quiet_hours_paused")
        # Should wake up around 07:30 Shanghai (~5 hours = 18000s + 0..120s jitter)
        self.assertGreaterEqual(decision.next_delay_seconds, 5 * 3600)
        self.assertLessEqual(decision.next_delay_seconds, 5 * 3600 + 125)

    def test_overnight_wrap_quiet_hours(self) -> None:
        self.assertTrue(is_in_quiet_hours(time(23, 45), time(23, 30), time(7, 30)))
        self.assertTrue(is_in_quiet_hours(time(3, 0), time(23, 30), time(7, 30)))
        self.assertFalse(is_in_quiet_hours(time(12, 0), time(23, 30), time(7, 30)))

    def test_normal_peak_and_vacation_profiles(self) -> None:
        daytime_utc = datetime(2026, 1, 10, 6, 0, tzinfo=timezone.utc)  # 14:00 UTC+8

        normal = evaluate_schedule(
            Settings(schedule_profile="normal", poll_interval_minutes=10, poll_jitter_ratio=0.2),
            daytime_utc,
            rng=random.Random(1),
        )
        self.assertTrue(normal.should_run_now)
        self.assertGreaterEqual(normal.next_delay_seconds, 480.0)
        self.assertLessEqual(normal.next_delay_seconds, 720.0)

        peak = evaluate_schedule(
            Settings(schedule_profile="peak", poll_interval_minutes=10, poll_jitter_ratio=0.2),
            daytime_utc,
            rng=random.Random(1),
        )
        self.assertTrue(peak.should_run_now)
        self.assertGreaterEqual(peak.next_delay_seconds, 240.0)
        self.assertLessEqual(peak.next_delay_seconds, 360.0)

        vac_pause = evaluate_schedule(
            Settings(schedule_profile="vacation", vacation_mode="pause"),
            daytime_utc,
            rng=random.Random(1),
        )
        self.assertFalse(vac_pause.should_run_now)
        self.assertEqual(vac_pause.reason, "vacation_paused")


if __name__ == "__main__":
    unittest.main()
