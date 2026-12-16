import json
import unittest
from collections import Counter
from dataclasses import replace
import math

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
        self.assertTrue(all(replace(s, arousal=cycle[i-1].arousal) == a
                            for i, (s, a) in enumerate(zip(cycle, schedule("delayed", 16, 3)))))
        arms = self.block["arms"]
        for k, v in arms.items():
            self.assertEqual([s["stimulus"] for s in v["trace"]],
                             [s["stimulus"] for s in arms["cycle"]["trace"]])
            for mode, selection in v["selected"].items():
                self.assertLessEqual(len(selection), 2)
                if mode == "on":
                    self.assertTrue(all(v["offers"][key]["gate"] == "fired" for key in selection))
        for a, b in (("cycle", "delayed"), ("alert_wide", "diffuse")):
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

    def test_counterbalanced_questions_and_wave(self):
        from noogenesis.transition import question_stream
        rows = [r for r in self.rows if not r["question"]]
        q = next(r for r in self.rows if r["question"])
        rows += [dict(q, id=f"q{i}") for i in range(8)]
        questions = layers(rows)[1]
        for seed in range(20):
            deck = [q.id for q in question_stream(questions, 16, seed)]
            self.assertEqual(set(deck[:8]), set(deck[8:]))
            self.assertTrue(all(a != b for a, b in zip(deck, deck[8:])))
            wave, shuffle, delayed = [schedule(name, 16, seed)
                                      for name in ("cycle", "shuffle", "delayed")]
            self.assertEqual((wave[0], wave[-1]), (shuffle[0], shuffle[-1]))
            self.assertNotEqual(wave, shuffle)
            self.assertEqual(Counter(wave), Counter(shuffle))
            self.assertFalse(any(a == b for a, b in zip(shuffle, shuffle[1:])))
            self.assertEqual(math.fsum(s.arousal for s in wave), math.fsum(s.arousal for s in delayed))
        arms = run(rows, **self.opts)["arms"]
        schedules = {tuple(t["question"] for t in arm["trace"]) for arm in arms.values()}
        self.assertEqual(len(schedules), 1)

    def test_fork_lane_clock(self):
        arm = self.block["arms"]["fork"]
        start = arm["fork_at"]
        for lane in ("wide", "focused"):
            ticks = [t["local_tick"] for t in arm["trace"] if t["lane"] == lane]
            self.assertGreater(len(ticks), 1)
            self.assertEqual(ticks, list(range(start + 1, start + 1 + len(ticks))))

    def test_shared_budget_and_panels(self):
        from noogenesis.serendipity import run as previous
        for module in (previous, run):
            with self.assertRaisesRegex(ValueError, "already used"):
                module(None, **self.opts, used=192)
        core = run(self.rows, panel="core", **self.opts)
        self.assertEqual(set(core["arms"]), {"random", "midpoint", "cycle", "shuffle"})
        self.assertEqual(core["reserved"], 64)
        self.assertIsNone(score(core, [])["comparisons"]["on"]["unique_beyond_controls"])
        self.assertFalse(run(self.rows, panel="core", total=240, percent=5)["order_contrast"])
        null = run(self.rows, panel="null", **self.opts)
        self.assertNotEqual(null["arms"]["random"]["offers"], null["arms"]["random_b"]["offers"])
        equal = run(self.rows, equalize=True, **self.opts)["arms"]
        self.assertEqual(equal["cycle"]["offers"], equal["delayed"]["offers"])
        self.assertEqual(equal["cycle"]["selected"], equal["delayed"]["selected"])
        self.assertEqual(equal["alert_wide"]["offers"], equal["diffuse"]["offers"])

    def test_blind_miss_audit(self):
        block = self.block
        for arm in block["arms"].values():
            selected = arm["selected"]
            self.assertLessEqual(set(selected["off"]), set(selected["on"] + selected["miss"]))
            misses = [k for k, v in arm["offers"].items() if v["gate"] != "fired"]
            self.assertEqual(len(selected["miss"]), min(2, len(misses)))
            self.assertLessEqual(set(selected["miss"]), set(misses))
        self.assertIsNone(score(block, [])["estimated_useful_miss_fraction"]["diffuse"])
        labels = [dict(id=r["id"], verified=True, unexpected=True, useful=True,
                       evidence="demo", review_seconds=1, expectation_day=0, delay_days=60)
                  for r in block["review"]]
        result = score(block, labels)
        self.assertEqual(result["estimated_useful_miss_fraction"]["diffuse"], 1.)
        d = result["comparisons"]["miss"]["arms"]["diffuse"]
        self.assertAlmostEqual(d["ht_yield_per_slot"], d["offered"] / block["slots_per_arm"])
        with self.assertRaisesRegex(ValueError, "combined review"):
            score(block, [dict(r, review_seconds=150) for r in labels])

    def test_question_order_reaches_trace(self):
        from noogenesis.transition import question_stream
        rows = [r for r in self.rows if not r["question"]]
        template = next(r for r in self.rows if r["question"])
        rows.extend(dict(template, id=f"q{i}") for i in range(8))
        questions = layers(rows)[1]
        expected = [q.id for q in question_stream(questions, 16, self.opts["seed"])]
        self.assertNotEqual(expected[:8], expected[8:])
        for arm in run(rows, **self.opts)["arms"].values():
            self.assertEqual([s["question"] for s in arm["trace"]], expected)

    def test_fork_gate_consumes_local_time_and_is_isolated(self):
        from unittest.mock import patch
        from noogenesis.transition import IgnitionScheduler, replay_arm
        import random
        records, questions, known, features, _ = layers(self.rows)
        seed = self.opts["seed"]
        stimuli = random.Random(seed).choices(records, k=16)
        original = IgnitionScheduler.feed
        calls = {}

        def track(gate, event, **kwargs):
            calls[int(event.id)] = (gate, event.arrival)
            return original(gate, event, **kwargs)

        with patch.object(IgnitionScheduler, "feed", track):
            arm, _, _ = replay_arm("fork", records, questions, known, features,
                                   stimuli, seed, "test", None, False)
        start = arm["fork_at"]
        self.assertIsNotNone(start)
        lanes = {}
        for tick, (gate, arrival) in calls.items():
            if tick > start:
                lane = "wide" if (tick - start) % 2 else "focused"
                self.assertIs(lanes.setdefault(lane, gate), gate)
                self.assertEqual(arrival, start + (tick - start + 1) // 2)
        self.assertEqual(set(lanes), {"wide", "focused"})
        self.assertIsNot(lanes["wide"], lanes["focused"])

    def test_cli_requires_used_in_both_modules(self):
        import subprocess
        import sys
        for module in ("transition", "serendipity"):
            cmd = [sys.executable, "-m", "noogenesis." + module, "--total", "4000", "--percent", "5"]
            for flags, error in (([], "declare --used"), (["--used", "1"], "already used")):
                result = subprocess.run(cmd + flags, capture_output=True, text=True)
                self.assertEqual(result.returncode, 2)
                self.assertIn(error, result.stderr)
            self.assertGreater(json.loads(subprocess.check_output(cmd + ["--used", "0"]))["reserved"], 0)

    def test_review_pairing(self):
        from noogenesis.serendipity import select_reviews
        offers = {str(i): {"gate": "fired" if i % 2 else "rearm_wait"} for i in range(24)}
        for seed in range(20):
            a = select_reviews(offers, 24, seed, "cycle")
            subset = dict(list(offers.items())[3:])
            b = select_reviews(subset, 24, seed, "delayed")
            for mode in ("off", "on", "miss"):
                self.assertEqual([k for k in a[mode] if k in subset], b[mode])
