import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

import fatigue
import garmin_core
import personal_profile
import progress
import training_history as history


def run_record(days_ago, pace, hr):
    day = date.today() - timedelta(days=days_ago)
    return {
        "activityId": days_ago + 1, "startTimeLocal": f"{day} 08:00:00",
        "activityType": {"typeKey": "running"}, "distance": 8000,
        "duration": pace * 8, "averageHR": hr, "elevationGain": 32,
    }


class ProgressTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        env = patch.dict(os.environ, TRAINING_DB=str(Path(folder.name) / "test.sqlite3"))
        env.start()
        self.addCleanup(env.stop)
        self.client = Mock()
        self.client.get_sleep_data.return_value = {}
        self.client.get_activity.return_value = {}
        client = patch.object(garmin_core, "get_client", return_value=self.client)
        client.start()
        self.addCleanup(client.stop)
        self.activities = [run_record(i, 350, 140) for i in (0, 1, 2)]
        self.activities += [run_record(i, 360, 142) for i in (28, 29, 55)]
        self.client.get_activities_by_date.return_value = self.activities

    def test_periods_and_concurrent_cache(self):
        with ThreadPoolExecutor(3) as pool:
            reports = list(pool.map(progress.running_progress, [4, 4, 4]))
        self.client.get_activities_by_date.assert_called_once()
        for report in reports:
            self.assertEqual(sum(w["km"] for w in report["weekly"]), 48)
            self.assertEqual(report["pace_change_s_km_at_similar_hr"]["median_change"], -10)
            self.assertEqual(report["hr_change_bpm_at_similar_pace"]["median_change"], -2)
        self.assertTrue(progress.render(4)[1][0].startswith(b"\x89PNG"))

    def test_no_reuse_or_invented_measurement(self):
        self.activities[0]["averageHR"] = None
        self.activities.append(run_record(35, 360, 142))
        report = progress.running_progress()
        metric = report["pace_change_s_km_at_similar_hr"]
        self.assertEqual(metric["pairs"], 2)
        self.assertIsNone(metric["median_change"])

    def test_weather_and_intervals_exclude_pairs(self):
        for a in self.activities:
            day = a["startTimeLocal"][:10]
            key = a["activityId"]
            history.archive("weather", [(key, day, {"temp_c": 30 if key == 1 else 20})])
            types = ["ACTIVE", "REST"] if key == 2 else ["ACTIVE"]
            laps = [{"intensity": t, "distance_m": 1000, "time_s": 350} for t in types]
            history.archive("laps", [(key, day, laps)])
        report = progress.running_progress()
        self.assertEqual(report["pace_change_s_km_at_similar_hr"]["pairs"], 1)

    def test_offline_preserves_coverage(self):
        progress.running_progress()
        with history.database() as db:
            db.execute("UPDATE history SET payload=json_set(payload,'$.updated','2000-01-01') WHERE kind='sync'")
        self.client.get_activities_by_date.side_effect = TimeoutError()
        self.assertTrue(progress.running_progress()["offline"])
        self.assertIn("error", progress.running_progress(8))
        self.client.get_activities_by_date.side_effect = None
        self.activities.pop(0)
        report = progress.running_progress()
        self.assertEqual(sum(w["runs"] for w in report["weekly"]), 5)

    def test_empty_and_invalid(self):
        self.activities.clear()
        self.assertEqual(progress.render(4)[1], [])
        for weeks in [1, 13, "four"]:
            self.assertIn("error", progress.running_progress(weeks))

    def test_fatigue_distinguishes_one_night_from_repeated_changes(self):
        self.client.get_activity_splits.return_value = {}
        self.client.get_activity_weather.return_value = {}
        today = date.today()
        for count in (1, 4):
            rows = []
            for i in range(90):
                day = str(today - timedelta(days=i))
                rows.append((day, day, {"avg_overnight_hrv": 75, "resting_hr": 48,
                                        "sleep_score": 60 if i < count else 80,
                                        "total_sleep_min": 360 if i < count else 455}))
            history.archive("sleep", rows)
            report = fatigue.fatigue_review()
            self.assertEqual(len(report["today_changes"]), 2)
            self.assertEqual(report["sustained"], [] if count == 1 else ["sueño"])
        history.archive("sleep", [(key, day, dict(row, resting_hr=56)) for key, day, row in rows[:4]])
        report = fatigue.fatigue_review()
        self.assertEqual(report["sustained"], ["cardíaco", "sueño"])
        self.assertIn("compatibles con fatiga", report["status"])

    def test_fatigue_requires_majority_and_groups_related_signals(self):
        running = {"feel": {"n": 4, "recent": 62.5, "below": 2},
                   "rpe_at_similar_pace": {"median_change": 0.5},
                   "pace_s_km_at_similar_hr": {"median_change": -6}}
        self.assertEqual(fatigue._assessment({}, running)["sustained"], [])
        running["feel"]["below"] = 3
        running["rpe_at_similar_pace"]["median_change"] = 1
        self.assertEqual(fatigue._assessment({}, running)["sustained"], ["percepción"])
        running["pace_s_km_at_similar_hr"]["median_change"] = 10
        self.assertEqual(len(fatigue._assessment({}, running)["sustained"]), 2)

    def test_fatigue_load_windows_and_offline(self):
        today = date.today()
        self.activities[:] = [run_record(i, 360, 145) for i in (0, 6, 7, 27, 28, 89)]
        for row in self.activities:
            row.update(activityTrainingLoad=25, activityType={"typeKey": "cycling"})
        report = fatigue.fatigue_review()
        self.assertEqual(report["load_totals"], {7: 50, 28: 100, 90: 150})
        self.assertIn("insuficientes", report["status"])
        self.client.get_activities_by_date.side_effect = TimeoutError()
        with patch.object(progress, "_refresh", side_effect=garmin_core.GarminDataError()):
            cached = fatigue.fatigue_review()
            self.assertTrue(cached["offline"])
            self.assertEqual(cached["to"], str(today))
            self.assertIn("Copia del", fatigue.render())

    def test_profile_excludes_today_and_requires_samples(self):
        today = date.today()
        with history.database() as db:
            nights = [(str(today - timedelta(days=i)), str(today - timedelta(days=i)),
                       {"resting_hr": 50, "avg_overnight_hrv": 60}) for i in range(14)]
            history.write(db, "sleep", nights)
        self.assertIsNone(personal_profile.personal_profile()["resting_hr"])
        history.archive("sleep", [(str(today - timedelta(days=i)), str(today - timedelta(days=i)),
                                   {"resting_hr": 52}) for i in (90, 91)])
        report = personal_profile.personal_profile()
        self.assertEqual(report["resting_hr"], {"median": 50, "n": 14})
        self.assertIsNone(report["hrv_ms"])
        self.assertFalse(report["hr_by_pace_s_km"])
        self.assertIn("14 noches", personal_profile.render())

    def test_profile_temperature_and_recovery(self):
        self.activities[:] = [run_record(i, 360 if i < 5 else 350, 150) for i in (1, 2, 3, 5, 6, 7)]
        progress.running_progress()
        for a in self.activities:
            key = a["activityId"]
            day = a["startTimeLocal"][:10]
            history.archive("weather", [(key, day, {"temp_c": 23 if key < 6 else 16})])
            history.archive("laps", [(key, day, [{"intensity": "ACTIVE"}])])
            if key >= 6:
                history.archive("feedback", [(key, day, {"rpe": 8})])
                morning = str(date.fromisoformat(day) + timedelta(days=1))
                history.archive("sleep", [(morning, morning, {"resting_hr": 55})])
        report = personal_profile.personal_profile()
        self.assertEqual(report["temperature_at_similar_hr"], {"pairs": 3, "warmer_minus_cooler_s_km": 10})
        self.assertEqual(report["morning_after_rpe_7_plus"]["resting_hr"]["n"], 3)
        self.assertEqual(report["pace_s_km_by_hr"][0]["median"], 355)
        self.assertEqual(len(report["hr_by_pace_s_km"]), 2)

    def test_session_reference_uses_prior_similar_runs_only(self):
        self.activities[:] = [run_record(i, 360, 150) for i in (0, 1, 2, 3, 4, 5)]
        progress.running_progress()
        for a in self.activities:
            key = a["activityId"]
            day = a["startTimeLocal"][:10]
            history.archive("weather", [(key, day, {"temp_c": 30 if key == 6 else 18})])
            history.archive("laps", [(key, day, [{"intensity": "ACTIVE"}])])
        self.client.get_activity_splits.return_value = {"lapDTOs": [{"intensityType": "ACTIVE"}]}
        self.client.get_activity_weather.return_value = {"temp": 64}
        self.client.get_activities_by_date.return_value = self.activities[1:2]
        activity = garmin_core.activity_detail("yesterday", client=self.client)["activities"][0]
        refs = progress.session_context(activity)["personal_reference_90d"]
        self.assertEqual(refs["hr_at_similar_pace"], {"median": 150, "n": 3})
        self.assertIsNone(refs["rpe_at_similar_pace"])

    def test_feedback_and_recovery(self):
        def detail(key):
            recent = int(key) <= 3
            return {"summaryDTO": {"directWorkoutRpe": 40 if recent else 60,
                                   "directWorkoutFeel": 75 if recent else 0}}

        self.client.get_activity.side_effect = detail
        for a in self.activities:
            day = a["startTimeLocal"][:10]
            recent = a["activityId"] <= 3
            history.archive("sleep", [(day, day, {"total_sleep_min": 480 if recent else 360,
                                                 "avg_overnight_hrv": 55 if recent else 43})])
        progress.running_progress()
        progress.sync_feedback(10)
        report = progress.running_progress()
        self.assertEqual(report["ratings_before"]["feel_counts"], {"muy mal": 3})
        self.assertEqual(report["ratings_recent"]["median_rpe"], 4)
        self.assertEqual(report["rpe_change_at_similar_pace"]["median_change"], -2)
        self.assertEqual(report["ratings_by_prior_night"]["hrv"]["below"]["median_rpe"], 6)
        self.assertIn("Esfuerzo mediano 4/10", progress.render(4)[0])

    def test_session_detail_and_failed_refresh(self):
        self.client.get_activity.return_value = {"summaryDTO": {"directWorkoutRpe": 70, "directWorkoutFeel": 50}}
        self.client.get_activity_splits.return_value = {}
        self.client.get_activity_weather.return_value = {}
        progress.running_progress()
        self.client.get_activities_by_date.return_value = self.activities[:1]
        activity = garmin_core.activity_detail(client=self.client)["activities"][0]
        self.assertEqual(activity["rpe"], 7)
        self.assertEqual(activity["feel"], "normal")
        previous = progress.session_context(activity)["previous_similar"]
        self.assertEqual(previous["date"], str(date.today() - timedelta(days=1)))
        self.assertEqual(previous["rpe"], 7)
        self.client.get_activity.side_effect = TimeoutError()
        progress.sync_feedback(10)
        self.assertEqual(progress.running_progress()["ratings_recent"]["rpe_count"], 3)

    def test_laps(self):
        laps = [{"time_s": 600, "distance_m": 2000, "pace_s_per_km": 300,
                 "avg_hr": hr, "intensity": "ACTIVE"} for hr in (140, 140, 147, 147)]
        self.assertEqual(progress._lap_metrics(laps)["hr_drift_pct"], 5)
        rest = dict(laps[0], intensity="REST")
        reps = [laps[0], rest, laps[0], rest, dict(laps[0], time_s=610)]
        self.assertEqual(progress._lap_metrics(reps)["pace_range_s_km"], 5)


if __name__ == "__main__":
    unittest.main()
