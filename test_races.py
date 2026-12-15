import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import memory
import races


class RaceTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = patch.object(memory, "MEMORY_FILE", Path(folder.name) / "memory.json")
        path.start()
        self.addCleanup(path.stop)
        self.today = date.today()
        self.race = str(self.today + timedelta(days=60))

    def test_month_and_strict_target(self):
        races.race_plan(1, "objetivo", "10k", "sub-40:00", self.race[:7])
        report = races.race_plan(1)["report"]
        self.assertIn("Día pendiente", report)
        self.assertNotIn("Faltan", report)
        self.assertIn("Km 5 · 20:05", report)
        self.assertIn("Meta · 39:50", report)
        self.assertIn("Estimación actual pendiente", report)
        self.assertNotIn("sub-40:00", races.race_plan(2, distance="10K")["report"])

    def test_goal_edit_simulation_and_removal(self):
        races.race_plan(1, "objetivo", "10K", "45:00", self.race)
        races.race_plan(1, "objetivo", "10K", "44:30")
        self.assertIn("Meta · 43:00", races.race_plan(1, distance="10K", time="43:00")["report"])
        report = races.race_plan(1)["report"]
        self.assertIn("Faltan 60 días", report)
        self.assertIn("Meta · 44:30", report)
        self.assertEqual(len(memory.entries(1)), 1)
        memory.forget(1, 1)
        self.assertNotIn("44:30", races.race_plan(1)["report"])

    def test_old_mark_and_recent_equivalence(self):
        old = str(self.today - timedelta(days=91))
        races.race_plan(1, "marca", "10K", "45:45", old)
        report = races.race_plan(1, distance="10K")["report"]
        self.assertIn("45:45", report)
        self.assertIn("Estimación actual pendiente", report)
        races.race_plan(1, "marca", "5K", "22:00", str(self.today))
        report = races.race_plan(1, distance="10K")["report"]
        self.assertIn("Daniels-Gilbert", report)
        self.assertIn("según 5K en 22:00", report)
        races.race_plan(1, "marca", "10K", "46:00", str(self.today))
        races.race_plan(1, "marca", "10K", "44:30", str(self.today))
        report = races.race_plan(1, distance="10K")["report"]
        self.assertIn("Referencia actual · 44:30", report)
        self.assertIn("Últimas dos marcas", report)
        self.assertEqual(len(memory.entries(1)), 3)

    def test_multiple_goals_and_fractional_finish(self):
        for name, target in [("21K", "1:45:00"), ("42K", "3:50:00")]:
            report = races.race_plan(1, "objetivo", name, target)["report"]
            self.assertTrue(report.endswith("Meta · " + target))
        self.assertIn("21K ·", races.race_plan(1)["report"])

    def test_follow_up_on_unique_goal(self):
        races.race_plan(1, "objetivo", "10K", "sub-40:00", self.race[:7])
        simulation = races.race_plan(1, time="43:00")["report"]
        self.assertIn("Meta · 43:00", simulation)
        saved = races.race_plan(1, "objetivo", day=self.race)["report"]
        self.assertIn("sub-40:00", saved)
        self.assertIn("Faltan 60 días", saved)
        self.assertEqual(len(memory.entries(1)), 1)
        self.assertNotIn("/marca", saved)
        with self.assertRaises(ValueError):
            races.race_plan(1, "marca", time="42:30", day=str(self.today))

    def test_invalid_records_never_save(self):
        for action, distance, time, day in [
            ("marca", "5K", "00:00", str(self.today)),
            ("marca", "5K", "21:35", self.race),
            ("marca", "5K", "21:35", str(self.today)[:7]),
            ("objetivo", "10K", "40:80", self.race),
            ("objetivo", "10K", "40:00", "2027-02-30"),
        ]:
            with self.assertRaises(ValueError):
                races.race_plan(1, action, distance, time, day)
        self.assertFalse(memory.entries(1))
