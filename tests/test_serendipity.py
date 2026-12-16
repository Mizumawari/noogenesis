import json
import unittest
from unittest.mock import patch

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
                self.assertEqual(sum(arm[k] for k in ("duplicates", "empty", "below_threshold"))
                                 + len(arm["offers"]), block["slots_per_arm"])

    def test_replay_and_blind_pool(self):
        block = self.block()
        self.assertEqual(block, run(self.rows[::-1], total=2000, percent=5, seed=3))
        ids = {i for arm in block["arms"].values() for i in arm["offers"]}
        self.assertGreater(len(ids), 0)
        self.assertEqual(len(ids), len(block["review"]))
        self.assertTrue(all(set(r) == {"id", "tags"} for r in block["review"]))
        self.assertEqual(ids, {r["id"] for r in block["review"]})
        self.assertEqual(score(block, [])["pending"], len(ids))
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

    def test_hold_and_habituation(self):
        with patch("noogenesis.serendipity.IgnitionScheduler.feed", return_value=None) as feed:
            report = self.block()
        self.assertTrue(feed.called)
        for name in ("associate", "persist"):
            self.assertFalse(report["arms"][name]["offers"])
            self.assertGreater(report["arms"][name]["below_threshold"], 0)
        offers = self.block()["arms"]["persist"]["offers"].values()
        self.assertTrue(offers)
        self.assertEqual(len(offers), len({tuple(o["records"]) for o in offers}))
        for a in offers:
            for b in offers:
                if a["tick"] // 3 == b["tick"] // 3:
                    self.assertEqual(a["question"], b["question"])

    def test_delayed_outcomes(self):
        report = self.block()
        direct = set(report["arms"]["direct"]["offers"])
        other = {r["id"] for r in report["review"]} - direct
        positive = dict(id=min(other), verified=True, useful=True, unexpected=True,
                        evidence="check/42", delay_days=30)
        control = dict(positive, id=min(direct))
        result = score(report, [positive, control])
        self.assertEqual(result["unique_surprises_beyond_direct"], 1)
        self.assertEqual(result["arms"]["direct"]["beyond_direct"], 0)
        self.assertEqual(result["arms"]["direct"]["delays_days"], [30])
        self.assertEqual(score(report, [dict(positive, useful=False)])["unique_surprises_beyond_direct"], 0)
        for bad in ([positive, positive], [dict(positive, id="unknown")],
                    [dict(positive, verified=False)], [dict(positive, delay_days=-1)]):
            with self.assertRaises(ValueError):
                score(report, bad)
        self.assertEqual(self.block(), report)

    def test_strict_input(self):
        for bad in (self.rows[:2], self.rows + [self.rows[0]],
                    [dict(self.rows[0], raw="not allowed")] + self.rows[1:]):
            with self.assertRaises(ValueError):
                run(bad, total=1000, percent=5)
