import copy
import json
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from noogenesis import pilot, transition


class PilotTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ledger = Path(tmp.name) / "ledger"

    def start(self, window="w", seed=1, engine="transition"):
        return pilot.start(self.ledger, window, engine, 4000, 5, seed)

    def test_disabled(self):
        self.assertEqual(pilot.start(self.ledger, "w", "replay", 4000)["reserved"], 0)
        for share in (True, -1, 6):
            with self.assertRaises(ValueError):
                pilot.start(self.ledger, "w", "transition", 4000, share)
        self.assertFalse(self.ledger.exists())

    def test_race_across_engines(self):
        def launch(engine):
            try:
                return self.start(engine=engine)["reserved"]
            except ValueError as exc:
                self.assertIn("already reserved", str(exc))
                return 0
        with ThreadPoolExecutor(2) as executor:
            results = list(executor.map(launch, ["transition", "replay"]))
        self.assertEqual(results.count(0), 1)
        self.assertLessEqual(sum(results), 200)
        self.assertEqual(len(self.ledger.read_text().splitlines()), 1)

    def test_fail_closed(self):
        with patch.object(transition, "run", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.start()
        with self.assertRaises(ValueError):
            self.start(engine="replay")
        with self.ledger.open("ab") as f:
            f.write(b"{")
        with self.assertRaises(ValueError):
            self.start("new")

    def test_blind_integrity(self):
        block = self.start()
        forms = copy.deepcopy(block["forms"])
        self.assertTrue(forms)
        self.assertEqual(set(forms[0]), {"id", "tags", "status", *pilot.FIELDS})
        self.assertEqual(len(forms), len({r["id"] for r in forms}))
        forms[0]["status"] = "incubating"
        self.assertEqual(pilot.evaluate(block, forms, [], [], 30)["proposed"], 0)
        forms[0]["status"] = "proposed"
        with self.assertRaises(ValueError):
            pilot.evaluate(block, forms, [], [], 30)
        forms[0].update(dict.fromkeys(pilot.FIELDS, "test"))
        self.assertEqual(pilot.evaluate(block, forms, [], [], 30)["proposed"], 1)
        block["seed"] += 1
        with self.assertRaises(ValueError):
            pilot.evaluate(block, forms, [], [], 30)

    def test_follow_up(self):
        block = self.start()
        forms = [dict(row, status="proposed", **dict.fromkeys(pilot.FIELDS, "test"))
                 for row in block["forms"]]
        exp = [dict(id=r["id"], unexpected=True, expectation_day=0) for r in forms]
        answers = [dict(id=r["id"], verified=True, useful=True, review_seconds=10,
                        evidence="test/1", delay_days=60) for r in forms]
        def report(day):
            return pilot.evaluate(block, forms, exp, answers, day)
        self.assertEqual(report(30)["pending"], len(forms))
        self.assertIsNone(pilot.pool([report(30)])["arms"]["cycle"]["miss_fraction"]["estimate"])
        self.assertEqual(report(60)["pending"], 0)
        self.assertTrue(pilot.pool([report(90)])["pipeline_only"])
        with self.assertRaises(ValueError):
            pilot.pool([report(60), report(60)])
        for arm in report(60)["arms"].values():
            self.assertEqual(len({r["n"] for r in arm["matched"].values()}), 1)

    def test_ratio_of_sums(self):
        stats = pilot.interval([(1, 1), (0, 9), (0, 0)])
        self.assertEqual(stats["estimate"], .1)
        self.assertEqual(stats["blocks"], 3)
        self.assertIsNone(pilot.interval([(0, 0)])["estimate"])
        self.assertEqual(stats, pilot.interval([(1, 1), (0, 9), (0, 0)]))

    def test_revisit_without_generation(self):
        rows = transition.synthetic(3)
        snap = transition.run(rows, total=4000, percent=5, seed=3, capture=("fork", 2))["capture"]
        a, b = self.ledger.parent / "snapshot", self.ledger.parent / "input"
        a.write_text(json.dumps(snap))
        b.write_text(json.dumps(rows))
        output = subprocess.check_output([sys.executable, "-m", "noogenesis.transition",
            "--total", "0", "--revisit", str(a), "--records", str(b)])
        self.assertEqual(json.loads(output)["reserved"], 0)
