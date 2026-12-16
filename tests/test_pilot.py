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

    def answers(self, forms, delay=10, useful=lambda i: i % 2 == 0):
        return [dict(id=r["id"], verified=True, useful=useful(i), review_seconds=10,
                     evidence="test/1", delay_days=delay) for i, r in enumerate(forms)]

    def proposed(self, block, skip=()):
        return [dict(row, status="proposed", **dict.fromkeys(pilot.FIELDS, "test"))
                if row["id"] not in skip else dict(row, status="incubating")
                for row in copy.deepcopy(block["forms"])]

    def test_incubating_is_complete_not_pending(self):
        block = self.start()
        miss = block["cells"]["cycle"]["samples"]["miss"][0]
        forms = self.proposed(block, skip={miss})
        ready = [r for r in forms if r["status"] == "proposed"]
        exp = [dict(id=r["id"], unexpected=True, expectation_day=0) for r in ready]
        report = pilot.evaluate(block, forms, exp, self.answers(ready, useful=lambda i: True), 30)
        self.assertEqual((report["pending"], report["incubating"]), (0, 1))
        cycle = report["arms"]["cycle"]["all"]["miss"]
        self.assertEqual((cycle["pending"], cycle["useful"]), (0, cycle["n"] - 1))
        arm = pilot.pool([report])["arms"]["cycle"]
        self.assertEqual((arm["incomplete"], arm["matched_blocks"]), (0, 1))
        self.assertIsNotNone(arm["miss_fraction"]["estimate"])
        self.assertEqual(arm["missing_rate"], 0)

    def test_surprise_follows_unexpected(self):
        block = self.start()
        forms = self.proposed(block)
        def pooled(flag):
            exp = [dict(id=r["id"], unexpected=flag, expectation_day=0) for r in forms]
            report = pilot.evaluate(block, forms, exp, self.answers(forms), 30)
            return report, pilot.pool([report])["arms"]["cycle"]
        (r1, a1), (r0, a0) = pooled(True), pooled(False)
        cell = r1["arms"]["cycle"]["all"]["off"]
        self.assertEqual(cell["surprises"], cell["useful"])
        self.assertEqual(r0["arms"]["cycle"]["all"]["off"]["surprises"], 0)
        self.assertEqual(a1["matched_rates"], a0["matched_rates"])
        self.assertNotEqual(a1["matched_surprise_rates"], a0["matched_surprise_rates"])
        self.assertEqual(a0["matched_surprise_rates"]["off"]["numerator"], 0)

    def test_missing_verdicts_withhold_with_bounds(self):
        reports = []
        for window, seed, delay in (("a", 1, 10), ("b", 2, 60)):
            block = self.start(window, seed)
            forms = self.proposed(block)
            exp = [dict(id=r["id"], unexpected=True, expectation_day=0) for r in forms]
            reports.append(pilot.evaluate(block, forms, exp, self.answers(forms, delay), 30))
        complete = pilot.pool(reports[:1])
        for arm in complete["arms"].values():
            low, high = arm["sensitivity_bounds"]
            self.assertEqual(low, high)
            if arm["miss_fraction"]["estimate"] is not None:
                self.assertEqual(arm["conclusion"], "reportable")
                self.assertAlmostEqual(low, arm["miss_fraction"]["estimate"])
        censored = pilot.pool(reports)
        for arm in censored["arms"].values():
            self.assertEqual(arm["conclusion"], "withheld")
            self.assertGreater(arm["missing_rate"], pilot.MAX_MISSING)
            low, high = arm["sensitivity_bounds"]
            point = arm["miss_fraction"]["estimate"]
            if point is not None:
                self.assertLessEqual(low, point)
                self.assertGreaterEqual(high, point)
                self.assertLess(low, high)

    def test_random_seed_stays_off_forms(self):
        block = pilot.start(self.ledger, "window-secret", "transition", 4000, 5)
        entry = json.loads(self.ledger.read_text())
        self.assertEqual((entry["seed"], entry["seed_source"]), (block["seed"], "random"))
        self.assertTrue(0 <= entry["seed"] < 2**63)
        path = self.ledger.parent / "block.json"
        path.write_text(json.dumps(block))
        out = subprocess.check_output([sys.executable, "-m", "noogenesis.pilot", "blind", str(path)])
        forms = json.loads(out)
        text = out.decode()
        for row in forms:
            self.assertEqual(set(row), {"id", "tags", "status", *pilot.FIELDS})
        for secret in (str(block["seed"]), block["window"], block["reservation"], "transition"):
            self.assertNotIn(secret, text)
        self.assertEqual(self.start("x")["seed_source"], "explicit")

    def test_list_is_read_only(self):
        block = self.start()
        folder = self.ledger.parent
        (folder / "block.json").write_text(json.dumps(block))
        (folder / "forms.json").write_text(json.dumps(block["forms"]))
        tag = block["forms"][0]["tags"][0]
        (folder / "gloss.json").write_text(json.dumps({tag: "a|b"}))
        before = self.ledger.read_bytes()
        def run(*args):
            return subprocess.check_output([sys.executable, "-m", "noogenesis.pilot", "list", *args]).decode()
        plain = run(str(folder / "forms.json"))
        self.assertEqual(plain, run(str(folder / "block.json")))
        self.assertIn(f"| {block['forms'][0]['id'][:8]} |", plain)
        self.assertNotIn(block["forms"][0]["id"], plain)
        self.assertIn(f"| {tag} |", plain)
        glossed = run(str(folder / "forms.json"), "--glossary", str(folder / "gloss.json"))
        self.assertIn(f"| {tag} | a\\|b |", glossed)
        self.assertIn("(unglossed)", glossed)
        self.assertEqual(before, self.ledger.read_bytes())
        with self.assertRaises(ValueError):
            pilot.listing([{"id": "x"}])
        with self.assertRaises(ValueError):
            pilot.listing(block["forms"], {"t": 1})

    def test_cell_budget_is_per_stratum_not_arm_union(self):
        # Codex regression: transition seed 1, 14 votes at 80 s. Each stratum
        # holds at most 160 s and the block 1,120 s, but every arm's deduplicated
        # union holds 4 forms (320 s). That union is not a cell.
        block = self.start()
        forms = self.proposed(block)
        self.assertEqual(len(forms), 14)
        exp = [dict(id=r["id"], unexpected=True, expectation_day=0) for r in forms]
        answers = self.answers(forms)
        for row in answers:
            row["review_seconds"] = 80
        report = pilot.evaluate(block, forms, exp, answers, 30)
        self.assertEqual(report["review_seconds"], 1120)
        for arm in report["arms"].values():
            self.assertEqual(arm["unique"]["n"], 4)
        # A single stratum over 300 s is still rejected.
        cell = set(block["cells"]["cycle"]["samples"]["miss"])
        for row in answers:
            row["review_seconds"] = 151 if row["id"] in cell else 1
        with self.assertRaisesRegex(ValueError, "cell budget"):
            pilot.evaluate(block, forms, exp, answers, 30)

    def test_report_omits_raw_seed_but_pool_rejects_reuse(self):
        def report(window, seed):
            block = self.start(window, seed)
            forms = self.proposed(block)
            exp = [dict(id=r["id"], unexpected=True, expectation_day=0) for r in forms]
            return block, pilot.evaluate(block, forms, exp, self.answers(forms), 30)
        block, first = report("a", 1234567)
        self.assertNotIn("seed", first)
        self.assertNotIn("1234567", json.dumps(first))
        self.assertEqual(first["seed_digest"], pilot.seed_digest(block["seed"]))
        _, reused = report("b", 1234567)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            pilot.pool([first, reused])
        _, other = report("c", 7654321)
        self.assertEqual(pilot.pool([first, other])["blocks"], 2)
        legacy = {k: v for k, v in first.items() if k != "seed_digest"}
        legacy["seed"] = block["seed"]
        with self.assertRaisesRegex(ValueError, "duplicate"):
            pilot.pool([legacy, dict(reused, block="x")])
