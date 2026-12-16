import json
import unittest
from unittest.mock import patch
from noogenesis.incubation import dream_matches
from noogenesis.memory import MemoryRecord

from noogenesis.serendipity import ARMS, fixture, run, score


class SerendipityTest(unittest.TestCase):
    def setUp(self):
        self.rows = fixture(3)

    def block(self):
        return run(self.rows, total=2000, percent=5, seed=3)

    def test_disabled_and_bounds(self):
        self.assertEqual(run(None, total=1000)["reserved"], 0)
        self.assertEqual(run(None, total=99, percent=5)["arms"], {})
        for percent in (-1, 6, True, 2.5):
            with self.assertRaises(ValueError):
                run(self.rows, total=1000, percent=percent)
        for total in (101, 1234, 100000):
            block = run(self.rows, total=total, percent=5)
            self.assertLessEqual(block["reserved"], min(200, total * 5 // 100))
            self.assertEqual(tuple(block["arms"]), ARMS)
            for arm in block["arms"].values():
                self.assertEqual(sum(arm[k] for k in ("duplicates", "empty"))
                                 + len(arm["offers"]), block["slots_per_arm"])

    def test_replay_and_blind_pool(self):
        block = self.block()
        self.assertEqual(block, run(self.rows[::-1], total=2000, percent=5, seed=3))
        ids = {i for arm in block["arms"].values() for i in arm["offers"]}
        self.assertGreater(len(ids), 0)
        self.assertTrue(all(set(r) == {"id", "tags"} for r in block["review"]))
        chosen = {k for arm in block["arms"].values() for cell in arm["selected"].values() for k in cell}
        self.assertLessEqual(chosen, ids)
        self.assertEqual(chosen, {r["id"] for r in block["review"]})
        self.assertEqual(score(block, [])["pending"], len(chosen))
        json.dumps(block, allow_nan=False)

    def test_exchange_and_known_links(self):
        origins = {r["id"]: r["origin"] for r in self.rows}
        block = self.block()
        offers = block["arms"]["exchange"]["offers"]
        self.assertTrue(offers)
        for offer in offers.values():
            a, b = offer["records"]
            self.assertNotEqual(origins[a], origins[b])
        for candidate in block["review"]:
            self.assertFalse(any(set(candidate["tags"]) <= set(r["tags"]) for r in self.rows))
        rows = [dict(r, origin="only") for r in self.rows]
        report = run(rows, total=1000, percent=5)
        self.assertEqual(report["arms"]["exchange"]["empty"], 10)

    def test_paired_gates(self):
        report = self.block()
        for arm in report["arms"].values():
            self.assertEqual(sum(arm["gate_counts"].values()), len(arm["offers"]))
            self.assertTrue(all(arm["offers"][i]["gate"] == "fired" for i in arm["selected"]["on"]))
            self.assertTrue(all(len(keys) <= 2 for keys in arm["selected"].values()))
        self.assertRaises(ValueError, run, self.rows, total=2000, cap=0)
        offers = report["arms"]["persist"]["offers"].values()
        self.assertTrue(offers)
        self.assertEqual(len(offers), len({tuple(o["records"]) for o in offers}))
        for a in offers:
            for b in offers:
                if a["tick"] // 3 == b["tick"] // 3:
                    self.assertEqual(a["question"], b["question"])

    def test_id_stability_and_revision(self):
        rows = [dict(r, tags=r["tags"][::-1]) for r in self.rows]
        self.assertEqual(run(rows, total=2000, percent=5, seed=3), self.block())
        original = self.block()
        with patch("noogenesis.serendipity.revision", return_value="changed"):
            self.assertNotEqual(self.block()["block"], original["block"])

    @staticmethod
    def outcome(key):
        return dict(id=key, verified=True, useful=True, unexpected=True,
                    evidence="trial/42", expectation_day=0, delay_days=30, review_seconds=16)

    def test_delayed_outcomes(self):
        report = self.block()
        positive = self.outcome(report["review"][0]["id"])
        result = score(report, [positive])
        self.assertEqual(result["pending"], len(report["review"]) - 1)
        self.assertEqual(result["review_seconds"], 16)
        for changes in (dict(id="unknown"), dict(verified=False), dict(delay_days=0),
                        dict(review_seconds=301), dict(expectation_day=30)):
            with self.assertRaises(ValueError):
                score(report, [dict(positive, **changes)])
        with self.assertRaises(ValueError):
            score(report, [positive, positive])
        self.assertEqual(self.block(), report)

    def test_common_random_result_not_incremental(self):
        report = self.block()
        key = report["review"][0]["id"]
        for name, arm in report["arms"].items():
            present = name in ("random", "associate")
            arm["offers"] = {key: {"gate": "rearm_wait"}} if present else {}
            arm["selected"] = dict(off=[key] if name == "associate" else [], on=[])
        cells = score(report, [self.outcome(key)])["comparisons"]["off"]
        self.assertEqual(cells["unique_beyond_controls"], 0)
        self.assertEqual(cells["arms"]["associate"]["surprises"], 1)
        self.assertEqual(cells["arms"]["associate"]["exclusive"], 0)
        self.assertIsNone(cells["arms"]["random"]["per_review"])
        report["arms"]["random"]["offers"].clear()
        self.assertEqual(score(report, [self.outcome(key)])["comparisons"]["off"]["unique_beyond_controls"], 1)

    def test_revisit_requires_changed_evidence(self):
        prior = self.block()["checkpoint"]
        def again(rows):
            return run(rows, total=2000, percent=5, seed=3, prior=prior)
        self.assertEqual(again(self.rows)["reserved"], 0)
        memory = next(r for r in self.rows if not r["question"])
        self.assertEqual(again(self.rows + [dict(memory, id="copy")])["reserved"], 0)
        question = next(r for r in self.rows if r["question"])
        extra = dict(memory, id="novel", tags=[question["tags"][0], "new"])
        block = again(self.rows + [extra])
        self.assertEqual(block["signals"][question["id"]]["reason"], "new_evidence")
        self.assertEqual(block["reserved"], 100)

    def test_dream_post_match(self):
        def rec(name, tags):
            return MemoryRecord(name, frozenset(tags))
        offered = {"key": dict(records=["left", "right"], question="q0")}
        questions = [rec("q0", ["x"]), rec("q1", ["y"])]
        pairs = {"key": ("a", "b")}
        records = [rec("left", ["a", "x"]), rec("bridge", ["b", "y"])]
        trials, blind = dream_matches(offered, pairs, questions, records, "block", 1)
        self.assertEqual(trials["key"]["bridge"], ["bridge"])
        self.assertEqual(len(blind), 2)
        self.assertEqual({row["question"] for row in blind}, {"q0", "q1"})
        self.assertTrue(all(set(row) == {"id", "tags", "question"} for row in blind))
        report = dict(applications=trials, blind_applications=blind, seconds=20)
        yes = self.outcome(trials["key"]["retrospective"])
        no = dict(self.outcome(trials["key"]["scheduled"]), useful=False)
        self.assertEqual(score(report, [yes], applications=True)["paired"]["pending"], 1)
        self.assertEqual(score(report, [yes, no], applications=True)["paired"]["retrospective_only"], 1)
        self.assertFalse(dream_matches(offered, pairs, questions, records[:1], "block", 1)[1])

    def test_strict_input(self):
        for bad in (self.rows[:2], self.rows + [self.rows[0]],
                    [dict(self.rows[0], raw="not allowed")] + self.rows[1:]):
            with self.assertRaises(ValueError):
                run(bad, total=1000, percent=5)

    def test_review_freeze_and_cumulative_budget(self):
        from noogenesis.serendipity import join_reviews
        report = self.block()
        first, second = report["arms"]["random"]["selected"]["off"]
        outcome = self.outcome(first)
        expectation = {k: outcome.pop(k) for k in ("unexpected", "expectation_day")}
        expectation["id"] = first
        self.assertEqual(join_reviews([expectation], [outcome]), [self.outcome(first)])
        with self.assertRaises(ValueError):
            join_reviews([expectation], [dict(outcome, unexpected=True)])
        with self.assertRaises(ValueError):
            join_reviews([], [outcome])
        with self.assertRaises(ValueError):
            score(report, [dict(self.outcome(k), review_seconds=151) for k in (first, second)])

    def test_gate_reasons(self):
        from noogenesis.salience import IgnitionScheduler, SalienceConfig
        from noogenesis.events import Event
        gate = IgnitionScheduler(SalienceConfig(tau=1, cooldown=5, quota=1))
        for t, key, signal, reason in [(0, "a", 1, "below_threshold"), (1, "a", 4, "fired"),
                                       (2, "a", 4, "rearm_wait"), (4, "a", 4, "cooldown"),
                                       (5, "b", 4, "quota")]:
            gate.feed(Event(str(t), "demo", t, "link", key), signal)
            self.assertEqual(gate.last_decision, reason)
