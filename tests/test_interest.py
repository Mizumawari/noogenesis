import json
import math
import os
import random
import subprocess
import sys
import tempfile
import unittest

from noogenesis.interest import (Config, InterestState, Outcome, StateStore,
                                 outcome_from_json, replay_log)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def oc(i, topic="x", at=0.0, result="confirmed", **kw):
    kw.setdefault("reporter", "r")
    kw.setdefault("evidence_ref", f"ev{i}" if result != "inconclusive" else "")
    return Outcome(origin=("src", str(i)), topic=topic, at=at,
                   disposition=kw.pop("disposition", "processed"), result=result, **kw)


class OutcomeAndConfigValidation(unittest.TestCase):
    def test_outcome_validation(self):
        with self.assertRaises(ValueError):
            oc(1, result="maybe")
        with self.assertRaises(ValueError):
            oc(1, disposition="lost")
        with self.assertRaises(ValueError):
            Outcome(origin=("src", ""), topic="t", at=0, disposition="processed")
        with self.assertRaises(ValueError):
            oc(1, at=math.inf)

    def test_config_validation(self):
        for bad in (dict(half_life=0), dict(half_life=math.nan), dict(max_topics=0),
                    dict(reorder_window=5, replay_horizon=1), dict(weight_cap=-1),
                    dict(drift_refutes=-1)):
            with self.assertRaises(ValueError, msg=bad):
                Config(**bad)
        with self.assertRaises(ValueError):
            InterestState("bad id with spaces")


class IdentityClockAuthority(unittest.TestCase):
    def test_replay_is_idempotent_and_conflict_quarantined(self):
        s = InterestState("a")
        self.assertEqual(s.apply(oc(1)), "applied")
        w = s.weight("x", 0)
        self.assertEqual(s.apply(oc(1)), "duplicate")
        self.assertEqual(s.weight("x", 0), w)
        self.assertEqual(s.topics["x"].confirmed, 1)
        self.assertEqual(s.apply(oc(1, result="refuted")), "quarantined:conflict")
        self.assertEqual(s.topics["x"].refuted, 0)

    def test_out_of_order_rejected_and_never_amplifies(self):
        s = InterestState("a", Config(reorder_window=5, half_life=10))
        s.apply(oc(1, at=100))
        self.assertEqual(s.apply(oc(2, at=10)), "quarantined:out_of_order")
        self.assertEqual(s.apply(oc(3, topic="y", at=97)), "applied")    # within window
        self.assertLessEqual(s.weight("x", 50), s.weight("x", 100))       # past query: no amplification
        self.assertAlmostEqual(s.weight("x", 50), 1.0)

    def test_untrusted_and_unevidenced_results_quarantined(self):
        s = InterestState("a", Config(trusted_reporters=("verifier",)))
        self.assertEqual(s.apply(oc(1, reporter="other")), "quarantined:untrusted")
        self.assertEqual(s.apply(oc(2, reporter="verifier", evidence_ref="")), "quarantined:no_evidence")
        self.assertEqual(s.apply(oc(3, reporter="verifier")), "applied")
        self.assertEqual(s.apply(oc(4, result="inconclusive", reporter="anyone")), "applied")

    def test_inconclusive_does_not_reinforce(self):
        s = InterestState("a")
        s.apply(oc(1))
        before = s.weight("x", 0)
        s.apply(oc(2, result="inconclusive"))
        self.assertEqual(s.weight("x", 0), before)

    def test_seen_retention_bounded_by_horizon(self):
        s = InterestState("a", Config(replay_horizon=10, reorder_window=5))
        for i in range(100):
            s.apply(oc(i, topic=f"t{i % 3}", at=float(i)))
        self.assertLessEqual(len(s.seen), 12)
        self.assertEqual(s.apply(oc(50, topic="t2", at=50.0)), "quarantined:out_of_order")

    def test_weights_capped_and_topics_bounded(self):
        s = InterestState("a", Config(weight_cap=3, max_topics=4))
        for i in range(20):
            s.apply(oc(i, topic=f"t{i % 6}", at=0.0))
        self.assertLessEqual(len(s.topics), 4)
        self.assertTrue(all(it.weight <= 3 for it in s.topics.values()))


class QuestionsAndDrift(unittest.TestCase):
    def test_refutation_closes_only_named_question(self):
        s = InterestState("a")
        s.apply(oc(1, question_id="q1"))
        s.apply(oc(2, question_id="q2"))
        s.apply(oc(3, result="refuted", question_id="q1"))
        status = {q.id: q.status for q in s.questions.values()}
        self.assertEqual(status, {"q1": "refuted", "q2": "open"})
        s.apply(oc(4, result="refuted"))           # names no question: closes none
        self.assertEqual([q.id for q in s.open_questions(0)], ["q2"])

    def test_questions_expire_and_keep_revisit_condition(self):
        s = InterestState("a", Config(question_ttl=10))
        s.apply(oc(1, question_id="q1", at=0))
        self.assertEqual(s.open_questions(20), [])
        self.assertEqual(s.questions["q1"].status, "expired")
        self.assertTrue(s.questions["q1"].revisit_condition)
        s.apply(oc(2, question_id="q1", at=21))
        self.assertEqual(s.questions["q1"].status, "open")

    def test_drift_guard_resets_after_consecutive_refutations(self):
        s = InterestState("a", Config(drift_refutes=3, gain_refuted=-0.1))
        for i in range(3):
            s.apply(oc(i))
        for i in range(3, 6):
            s.apply(oc(i, result="refuted"))
        self.assertEqual(s.weight("x", 0), 0.0)
        self.assertEqual(s.topics["x"].drift_resets, 1)


class Persistence(unittest.TestCase):
    def test_roundtrip_and_schema_checks(self):
        s = InterestState("a")
        s.apply(oc(1, question_id="q1"))
        d = s.to_dict()
        self.assertEqual(InterestState.from_dict(d).to_dict(), d)
        for mutate in (lambda x: x.update(version=1), lambda x: x.update(extra=1),
                       lambda x: x.update(cursor=-1), lambda x: x["config"].update(half_life=1.0),
                       lambda x: x["topics"]["x"].update(weight=1e9)):
            bad = json.loads(json.dumps(d))
            mutate(bad)
            with self.assertRaises(ValueError):
                InterestState.from_dict(bad)
        with self.assertRaises(ValueError):
            InterestState.from_dict(d, expect_agent="other")
        with self.assertRaises(ValueError):
            InterestState.from_dict(d, expect_config=Config(half_life=1.0))

    def test_single_writer_lock_and_file_mode(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "s.json")
            with StateStore(p, "a", Config()) as st:
                st.commit(InterestState("a"))
                with self.assertRaises(RuntimeError):
                    StateStore(p, "a", Config()).__enter__()
            self.assertEqual(oct(os.stat(p).st_mode & 0o777), "0o600")
            with self.assertRaises(RuntimeError):
                StateStore(p, "a", Config()).commit(InterestState("a"))


def _log(path, n, seed=0):
    rng = random.Random(seed)
    with open(path, "w") as f:
        for i in range(n):
            r = rng.choice(["confirmed", "refuted", "inconclusive"])
            o = {"origin": ["src", str(i)], "topic": f"t{rng.randrange(4)}", "at": float(i),
                 "disposition": "processed", "result": r, "reporter": "r",
                 "evidence_ref": f"ev{i}" if r != "inconclusive" else "",
                 "question_id": f"q{rng.randrange(3)}"}
            f.write(json.dumps(o) + "\n")
            if i % 7 == 3:                      # duplicate delivery in the log itself
                f.write(json.dumps(o) + "\n")


class CrashRecovery(unittest.TestCase):
    """Real SIGKILL during commit; restart resumes from the committed cursor."""

    def _cli(self, log, state, *extra):
        return subprocess.run([sys.executable, "-m", "noogenesis.interest", log, state, *extra],
                              cwd=ROOT, capture_output=True, text=True)

    def test_sigkill_at_commit_points_matches_uninterrupted(self):
        with tempfile.TemporaryDirectory() as d:
            log = os.path.join(d, "log.jsonl")
            _log(log, 40)
            ref = os.path.join(d, "ref.json")
            self.assertEqual(self._cli(log, ref).returncode, 0)
            with open(ref) as f:
                want = json.load(f)
            for crash_at in (0, 5, 17, 39):
                for mode in ("before_replace", "after_replace"):
                    p = os.path.join(d, f"s-{crash_at}-{mode}.json")
                    r = self._cli(log, p, "--crash-after", str(crash_at), "--crash-mode", mode)
                    self.assertEqual(r.returncode, -9, r.stderr)
                    self.assertEqual(self._cli(log, p).returncode, 0)
                    self.assertEqual([x for x in os.listdir(d) if ".tmp." in x], [])
                    with open(p) as f:
                        self.assertEqual(json.load(f), want, (crash_at, mode))

    def test_lagging_cursor_replay_is_deduplicated(self):
        with tempfile.TemporaryDirectory() as d:
            log = os.path.join(d, "log.jsonl")
            _log(log, 30)
            p = os.path.join(d, "s.json")
            full = replay_log(log, p, "agent", Config())
            st = InterestState.from_dict(full.to_dict())
            with open(log) as f:
                for line in f.read().splitlines()[10:]:   # re-deliver after an old cursor
                    self.assertIn(st.apply(outcome_from_json(json.loads(line))), ("duplicate",))
            self.assertEqual(st.topics.keys(), full.topics.keys())
            self.assertEqual({k: v.weight for k, v in st.topics.items()},
                             {k: v.weight for k, v in full.topics.items()})


if __name__ == "__main__":
    unittest.main()
