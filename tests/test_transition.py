import json
import unittest
from collections import Counter
from dataclasses import replace

from noogenesis.serendipity import score
from noogenesis.transition import ARMS, layers, revisit_capture, run, schedule, synthetic


class TransitionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = synthetic(3)
        cls.opts = dict(total=4000, percent=5, seed=3)
        cls.block = run(cls.rows, **cls.opts)

    def test_hard_budget(self):
        self.assertEqual(run(None, total=5000)["reserved"], 0)
        self.assertEqual(run(None, total=239, percent=5)["reserved"], 0)
        for val in (-1, 6, True):
            with self.assertRaises(ValueError):
                run(None, total=5000, percent=val)
        self.assertEqual(self.block["reserved"], 192)
        self.assertEqual(sum(len(a["trace"]) for a in self.block["arms"].values()), 192)
        self.assertEqual(tuple(self.block["arms"]), ARMS)
        self.assertLessEqual(len(self.block["review"]), 2 * len(ARMS) * self.block["cap"])

    def test_controls(self):
        self.assertEqual(schedule("wake", 16, 3), schedule("drift", 16, 3)[::-1])
        cycle = schedule("cycle", 16, 3)
        shuffle = schedule("shuffle", 16, 3)
        self.assertNotEqual(cycle, shuffle)
        self.assertEqual(Counter(cycle), Counter(shuffle))
        self.assertTrue(all(replace(s, arousal=s.resolution) == a
                            for s, a in zip(cycle, schedule("aligned", 16, 3))))
        arms = self.block["arms"]
        for k, v in arms.items():
            self.assertEqual([s["stimulus"] for s in v["trace"]],
                             [s["stimulus"] for s in arms["cycle"]["trace"]])
            for mode, selection in v["selected"].items():
                self.assertLessEqual(len(selection), 2)
                if mode == "on":
                    self.assertTrue(all(v["offers"][key]["gate"] == "fired" for key in selection))
        for a, b in (("cycle", "aligned"), ("alert_wide", "diffuse")):
            self.assertEqual(set(arms[a]["offers"]), set(arms[b]["offers"]))

    def test_fork_capture_replay(self):
        arms = self.block["arms"]
        tick = arms["fork"]["fork_at"]
        self.assertIsNotNone(tick)
        fork = arms["fork"]["trace"]
        for i in range(tick + 1):
            self.assertEqual(fork[i].get("candidate"), arms["cycle"]["trace"][i].get("candidate"))
        self.assertEqual([r["lane"] for r in fork[tick+1:tick+3]], ["wide", "focused"])
        report = run(self.rows[::-1], **self.opts, capture=("fork", tick))
        snap = report.pop("capture")
        self.assertEqual(report, self.block)
        self.assertEqual(snap["fingerprint"], fork[tick]["snapshot"])
        self.assertIsNone(snap["interpretation"])
        self.assertTrue(0 < max(snap["after"].values()) <= 1)
        with self.assertRaises(ValueError):
            run(self.rows, **self.opts, capture=("fork", 999))

    def test_revisit_needs_new_evidence(self):
        tick = self.block["arms"]["fork"]["fork_at"]
        snap = run(self.rows, **self.opts, capture=("fork", tick))["capture"]
        snap = json.loads(json.dumps(snap))
        copy = dict(self.rows[0], id="copy")
        self.assertFalse(revisit_capture(snap, self.rows + [copy])["new_bridges"])
        new = dict(copy, tags=snap["tags"], id="third")
        found = revisit_capture(snap, self.rows + [new, dict(new, id="z")])
        self.assertEqual(found["new_bridges"], ["third"])
        self.assertTrue(found["advisory_only"])

    def test_blind_outcomes(self):
        ids = [item["id"] for item in self.block["review"]]
        self.assertTrue(ids)
        self.assertTrue(all(set(r) == {"id", "tags"} for r in self.block["review"]))
        self.assertEqual(len(set(ids)), len(ids))
        self.assertEqual(score(self.block, [])["pending"], len(ids))
        label = dict(id=ids[0], verified=True, unexpected=True, useful=False,
                     evidence="trial/1", review_seconds=4, expectation_day=0, delay_days=90)
        self.assertEqual(score(self.block, [label])["pending"], len(ids)-1)

    def test_invalid_layers_and_capture(self):
        with self.assertRaises(ValueError):
            layers([dict(self.rows[0], motifs=[])])
        with self.assertRaises(ValueError):
            layers([dict(self.rows[0], raw="untrusted")]+self.rows[1:])
        with self.assertRaises(ValueError):
            revisit_capture(dict(tags=[], motifs=[], observed=[]), self.rows)
