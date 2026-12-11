import itertools
import json
import math
import os
import random
import subprocess
import sys
import tempfile
import unittest

from noogenesis.interest import (CapacityError, Config, InterestState, LogMismatch, Outcome,
                                 StateStore, outcome_from_json, replay_log)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TRUST = Config(trusted_reporters=("r",))


def oc(i, topic="x", at=0.0, result="confirmed", **kw):
    kw.setdefault("reporter", "r")
    kw.setdefault("evidence_ref", f"ev{i}" if result != "inconclusive" else "")
    return Outcome(origin=("src", str(i)), topic=topic, at=at,
                   disposition=kw.pop("disposition", "processed"), result=result, **kw)


class Validation(unittest.TestCase):
    def test_outcome_validation(self):
        for bad in (dict(result="maybe"), dict(disposition="lost"), dict(at=math.inf),
                    dict(question_id="has space"), dict(version=2), dict(version=True),
                    dict(reporter=1), dict(evidence_ref="x" * 10_000)):
            with self.assertRaises(ValueError, msg=bad):
                oc(1, **bad)
        with self.assertRaises(ValueError):
            Outcome(origin=("src", ""), topic="t", at=0, disposition="processed")
        with self.assertRaises(ValueError):
            Outcome(origin=["src", "1"], topic="t", at=0, disposition="processed")

    def test_config_validation_and_types(self):
        for bad in (dict(half_life=0), dict(half_life=math.nan), dict(max_topics=0),
                    dict(max_topics=1.5), dict(require_evidence=1), dict(half_life="1"),
                    dict(reorder_window=5, replay_horizon=1), dict(weight_cap=-1),
                    dict(drift_refutes=-1), dict(trusted_reporters=["r"])):
            with self.assertRaises(ValueError, msg=bad):
                Config(**bad)
        with self.assertRaises(ValueError):
            InterestState("bad id with spaces")

    def test_origin_keys_do_not_collide_on_separators(self):
        a = Outcome(origin=("a\x1fb", "c"), topic="t", at=0, disposition="rejected")
        b = Outcome(origin=("a", "b\x1fc"), topic="t", at=0, disposition="rejected")
        self.assertNotEqual(a.key, b.key)
        self.assertEqual(len(a.key), 64)


class IdentityClockAuthority(unittest.TestCase):
    def test_replay_idempotent_and_conflict_quarantined(self):
        s = InterestState("a", TRUST)
        self.assertEqual(s.apply(oc(1)), "applied")
        w = s.weight("x", 0)
        self.assertEqual(s.apply(oc(1)), "duplicate")
        self.assertEqual(s.weight("x", 0), w)
        self.assertEqual(s.apply(oc(1, result="refuted")), "quarantined:conflict")
        self.assertEqual(s.topics["x"].refuted, 0)

    def test_out_of_order_rejected_and_never_amplifies(self):
        s = InterestState("a", Config(reorder_window=5, half_life=10, trusted_reporters=("r",)))
        s.apply(oc(1, at=100))
        self.assertEqual(s.apply(oc(2, at=10)), "quarantined:out_of_order")
        self.assertEqual(s.apply(oc(3, topic="y", at=97)), "applied")
        self.assertAlmostEqual(s.weight("x", 50), 1.0)

    def test_default_trusts_nobody_and_evidence_required(self):
        s = InterestState("a")
        self.assertEqual(s.apply(oc(1)), "quarantined:untrusted")
        s = InterestState("a", Config(trusted_reporters=("verifier",)))
        self.assertEqual(s.apply(oc(1, reporter="other")), "quarantined:untrusted")
        self.assertEqual(s.apply(oc(2, reporter="verifier", evidence_ref="")), "quarantined:no_evidence")
        self.assertEqual(s.apply(oc(3, reporter="verifier")), "applied")
        self.assertEqual(s.apply(oc(4, result="inconclusive", reporter="anyone")), "applied")

    def test_inconclusive_and_proposals_do_not_reinforce(self):
        s = InterestState("a", TRUST)
        s.apply(oc(1))
        before = s.weight("x", 0)
        s.apply(oc(2, result="inconclusive"))
        s.apply(oc(3, result="inconclusive", disposition="rejected"))
        self.assertEqual(s.weight("x", 0), before)

    def test_seen_retention_bounded_by_horizon(self):
        s = InterestState("a", Config(replay_horizon=10, reorder_window=5, trusted_reporters=("r",)))
        for i in range(100):
            s.apply(oc(i, topic=f"t{i % 3}", at=float(i)))
        self.assertLessEqual(len(s.seen), 12)

    def test_capacity_failure_is_atomic_and_retry_does_not_report_duplicate(self):
        s = InterestState("a", Config(max_seen=3, replay_horizon=100, trusted_reporters=("r",)))
        for i in range(3):
            s.apply(oc(i, at=float(i)))
        snap = json.dumps(s.to_dict(), sort_keys=True)
        for _ in range(2):
            with self.assertRaises(CapacityError):
                s.apply(oc(9, at=3.0))
            self.assertEqual(json.dumps(s.to_dict(), sort_keys=True), snap)
        restored = InterestState.from_dict(json.loads(snap))
        with self.assertRaises(CapacityError):
            restored.apply(oc(9, at=3.0))
        self.assertEqual(s.apply(oc(9, at=200.0)), "applied")    # old identities aged out

    def test_weights_capped_and_topics_bounded(self):
        s = InterestState("a", Config(weight_cap=3, max_topics=4, trusted_reporters=("r",)))
        for i in range(20):
            s.apply(oc(i, topic=f"t{i % 6}", at=0.0))
        self.assertLessEqual(len(s.topics), 4)
        self.assertTrue(all(it.weight <= 3 for it in s.topics.values()))


class Questions(unittest.TestCase):
    def test_evidence_alone_creates_no_question(self):
        s = InterestState("a", TRUST)
        s.apply(oc(1))
        self.assertEqual(s.questions, {})

    def test_refutation_closes_only_named_question_and_topic_is_bound(self):
        s = InterestState("a", TRUST)
        s.apply(oc(1, question_id="q1"))
        s.apply(oc(2, question_id="q2"))
        s.apply(oc(3, result="refuted", question_id="q1"))
        s.apply(oc(4, result="refuted"))
        self.assertEqual({q.id: q.status for q in s.questions.values()},
                         {"q1": "refuted", "q2": "open"})
        self.assertEqual(s.apply(oc(5, topic="other", question_id="q2")),
                         "quarantined:question_topic_mismatch")

    def test_reads_do_not_mutate_and_future_query_is_reversible(self):
        s = InterestState("a", Config(question_ttl=10, trusted_reporters=("r",)))
        s.apply(oc(1, question_id="q1", at=0))
        snap = s.to_dict()
        self.assertEqual(s.open_questions(1000), [])
        self.assertEqual(s.question_status("q1", 1000), "expired")
        self.assertEqual(s.to_dict(), snap)
        self.assertEqual([q.id for q in s.open_questions(5)], ["q1"])

    def test_late_evidence_and_revival_are_order_independent(self):
        cfg = Config(question_ttl=10, reorder_window=50, replay_horizon=100,
                     trusted_reporters=("r",))
        events = [oc(1, question_id="q", at=0), oc(2, question_id="q", at=25),
                  oc(3, question_id="q", at=8), oc(4, result="refuted", question_id="q", at=30),
                  oc(5, result="refuted", question_id="q", at=28)]
        states = set()
        for perm in itertools.permutations(events):
            s = InterestState("a", cfg)
            for e in perm:
                s.apply(e)
            q = s.questions.get("q")
            states.add(None if q is None else json.dumps(
                {k: v for k, v in vars(q).items()}, sort_keys=True))
        self.assertEqual(len(states), 1)
        q = json.loads(next(iter(states)))
        self.assertEqual((q["status"], q["resolved_at"]), ("refuted", 28))

    def test_expired_question_revived_by_new_evidence(self):
        s = InterestState("a", Config(question_ttl=10, trusted_reporters=("r",)))
        s.apply(oc(1, question_id="q", at=0))
        self.assertEqual(s.question_status("q", 20), "expired")
        s.apply(oc(2, question_id="q", at=21))
        self.assertEqual(s.question_status("q", 21), "open")

    def test_capacity_eviction_is_recorded(self):
        s = InterestState("a", Config(max_questions=2, trusted_reporters=("r",)))
        for i in range(3):
            s.apply(oc(i, topic=f"t{i}", question_id=f"q{i}", at=float(i)))
        self.assertEqual(len(s.questions), 2)
        self.assertEqual(s.counts["question_evicted"], 1)
        self.assertEqual(s.evictions[0]["question"], "q0")

    def test_drift_guard(self):
        s = InterestState("a", Config(drift_refutes=3, gain_refuted=-0.1, trusted_reporters=("r",)))
        for i in range(3):
            s.apply(oc(i))
        for i in range(3, 6):
            s.apply(oc(i, result="refuted"))
        self.assertEqual(s.weight("x", 0), 0.0)
        self.assertEqual(s.topics["x"].drift_resets, 1)


class Persistence(unittest.TestCase):
    def _state(self):
        s = InterestState("a", TRUST)
        s.apply(oc(1, question_id="q1"))
        return s

    def test_roundtrip_and_schema_checks(self):
        d = self._state().to_dict()
        self.assertEqual(InterestState.from_dict(d).to_dict(), d)
        mutations = [
            lambda x: x.update(version=2), lambda x: x.update(version="3"),
            lambda x: x.update(extra=1), lambda x: x["input"].update(cursor=-1),
            lambda x: x["config"].update(half_life=1.0), lambda x: x["config"].update(max_topics="9"),
            lambda x: x["topics"]["x"].update(weight=1e9), lambda x: x["topics"]["x"].update(confirmed=-1),
            lambda x: x["questions"]["q1"].update(status="weird"),
            lambda x: x["questions"]["q1"].update(opened_at=None),
            lambda x: x["questions"]["q1"].update(evidence=[["a", "b"]]),
            lambda x: x["questions"].update({"bad id": x["questions"]["q1"]}),
            lambda x: x["seen"].update({"k": ["f", 0]}), lambda x: x.update(quarantine=[1]),
            lambda x: x["counts"].update(applied=-1), lambda x: x.update(clock="now"),
        ]
        for i, m in enumerate(mutations):
            bad = json.loads(json.dumps(d))
            m(bad)
            with self.assertRaises((ValueError, TypeError), msg=i):
                InterestState.from_dict(bad)
        with self.assertRaises(ValueError):
            InterestState.from_dict(d, expect_agent="other")
        with self.assertRaises(ValueError):
            InterestState.from_dict(d, expect_config=Config(half_life=1.0))

    def test_store_lock_mode_and_identity_checks(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "s.json")
            with StateStore(p, "a", TRUST) as st:
                st.commit(self._state())
                with self.assertRaises(RuntimeError):
                    StateStore(p, "a", TRUST).__enter__()
                with self.assertRaises(ValueError):
                    st.commit(InterestState("b", TRUST))
                with self.assertRaises(ValueError):
                    st.commit(InterestState("a", Config()))
            self.assertEqual(oct(os.stat(p).st_mode & 0o777), "0o600")
            with self.assertRaises(RuntimeError):
                StateStore(p, "a", TRUST).commit(self._state())


def _write_log(path, n, seed=0, dup_every=7):
    rng = random.Random(seed)
    with open(path, "w") as f:
        for i in range(n):
            r = rng.choice(["confirmed", "refuted", "inconclusive"])
            t = rng.randrange(4)
            o = {"origin": ["src", str(i)], "topic": f"t{t}", "at": float(i),
                 "disposition": "processed", "result": r, "reporter": "r",
                 "evidence_ref": f"ev{i}" if r != "inconclusive" else "",
                 "question_id": f"q{t}-{rng.randrange(2)}"}
            f.write(json.dumps(o) + "\n")
            if i % dup_every == 3:
                f.write(json.dumps(o) + "\n")


class OfflineReplayAndCrash(unittest.TestCase):
    def _cli(self, log, state, *extra):
        return subprocess.run([sys.executable, "-m", "noogenesis.interest", log, state,
                               "--trust", "r", *extra], cwd=ROOT, capture_output=True, text=True)

    def test_sigkill_at_commit_points_matches_uninterrupted(self):
        with tempfile.TemporaryDirectory() as d:
            log = os.path.join(d, "log.jsonl")
            _write_log(log, 40)
            ref = os.path.join(d, "ref.json")
            self.assertEqual(self._cli(log, ref).returncode, 0)
            with open(ref) as f:
                want = json.load(f)
            self.assertGreater(want["counts"]["duplicate"], 0)
            for crash_at in (0, 5, 17, 44):
                for mode in ("before_replace", "after_replace"):
                    p = os.path.join(d, f"s-{crash_at}-{mode}.json")
                    r = self._cli(log, p, "--crash-after", str(crash_at), "--crash-mode", mode)
                    self.assertEqual(r.returncode, -9, r.stderr)
                    r = self._cli(log, p)
                    self.assertEqual(r.returncode, 0, r.stderr)
                    self.assertEqual([x for x in os.listdir(d) if ".tmp." in x], [])
                    with open(p) as f:
                        self.assertEqual(json.load(f), want, (crash_at, mode))

    def test_truncated_or_replaced_log_refused(self):
        with tempfile.TemporaryDirectory() as d:
            log, p = os.path.join(d, "log.jsonl"), os.path.join(d, "s.json")
            _write_log(log, 10)
            replay_log(log, p, "agent", TRUST)
            with open(log) as f:
                lines = f.readlines()
            with open(log, "w") as f:
                f.writelines(lines[:5])
            with self.assertRaises(LogMismatch):
                replay_log(log, p, "agent", TRUST)
            _write_log(log, 12, seed=1)
            with self.assertRaises(LogMismatch):
                replay_log(log, p, "agent", TRUST)

    def test_appended_log_resumes_and_partial_tail_not_consumed(self):
        with tempfile.TemporaryDirectory() as d:
            log, p = os.path.join(d, "log.jsonl"), os.path.join(d, "s.json")
            _write_log(log, 20)
            with open(log) as f:
                lines = f.readlines()
            with open(log, "w") as f:
                f.writelines(lines[:10])
                f.write(lines[10][:15])                   # torn last line
            st = replay_log(log, p, "agent", TRUST)
            self.assertEqual(st.cursor, 10)
            self.assertEqual(st.counts.get("partial_tail_seen"), 1)
            with open(log, "w") as f:
                f.writelines(lines)
            st = replay_log(log, p, "agent", TRUST)
            full = replay_log(log, os.path.join(d, "ref.json"), "agent", TRUST)
            self.assertEqual(st.cursor, len(lines))
            self.assertEqual(st.to_dict()["topics"], full.to_dict()["topics"])

    def test_lagging_cursor_redelivery_is_deduplicated(self):
        with tempfile.TemporaryDirectory() as d:
            log = os.path.join(d, "log.jsonl")
            _write_log(log, 30)
            full = replay_log(log, os.path.join(d, "s.json"), "agent", TRUST)
            st = InterestState.from_dict(full.to_dict())
            with open(log) as f:
                for line in f.read().splitlines()[10:]:
                    self.assertEqual(st.apply(outcome_from_json(json.loads(line))), "duplicate")
            self.assertEqual(st.to_dict()["topics"], full.to_dict()["topics"])


class DeclaredLimits(unittest.TestCase):
    def test_eviction_drops_tombstone_so_question_can_be_recreated(self):
        s = InterestState("a", Config(max_questions=1, trusted_reporters=("r",)))
        s.apply(oc(1, topic="t0", result="refuted", question_id="q0", at=0))
        s.apply(oc(2, topic="t1", question_id="q1", at=1))
        self.assertNotIn("q0", s.questions)
        self.assertEqual(s.evictions[-1]["status"], "refuted")
        s.apply(oc(3, topic="t0", question_id="q0", at=2))     # documented limit
        self.assertEqual(s.question_status("q0", 2), "open")


if __name__ == "__main__":
    unittest.main()
