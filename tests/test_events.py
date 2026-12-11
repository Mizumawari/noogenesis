import os
import tempfile
import unittest

from noogenesis.events import (Deduplicator, Event, MissingDataDetector,
                               dump_jsonl, load_jsonl, merge_streams)


def ev(i, t, type_="x", entity="e", **kw):
    return Event(id=str(i), source="test", observed_at=t, type=type_, entity=entity, **kw)


class EventTests(unittest.TestCase):
    def test_validation(self):
        with self.assertRaises(ValueError):
            ev(1, 0, confidence=1.5)
        with self.assertRaises(ValueError):
            ev(1, 0, magnitude=-1)
        with self.assertRaises(ValueError):
            ev(1, 0, sensitivity="secret")
        with self.assertRaises(ValueError):
            ev("", 0)
        with self.assertRaises(ValueError):
            ev(1, 0, ttl=0)

    def test_key_and_arrival_defaults(self):
        e = ev(1, 5.0)
        self.assertEqual(e.key, "x:e")
        self.assertEqual(e.arrival, 5.0)
        self.assertEqual(ev(2, 5.0, ingested_at=7.0).arrival, 7.0)

    def test_ttl(self):
        e = ev(1, 10.0, ttl=5.0)
        self.assertFalse(e.expired(15.0))
        self.assertTrue(e.expired(15.1))

    def test_jsonl_roundtrip(self):
        events = [ev(1, 1.0, tags=("a", "b")), ev(2, 2.0, dedup_key="k")]
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "e.jsonl")
            dump_jsonl(events, p)
            self.assertEqual(load_jsonl(p), events)

    def test_rejects_unknown_schema(self):
        d = ev(1, 0).to_dict()
        d["schema"] = 99
        with self.assertRaises(ValueError):
            Event.from_dict(d)

    def test_merge_is_ordered_and_stable(self):
        a = [ev("b", 2.0), ev("a", 1.0)]
        b = [ev("c", 1.0)]
        self.assertEqual([e.id for e in merge_streams(a, b)], ["a", "c", "b"])


class DeduplicatorTests(unittest.TestCase):
    def test_window(self):
        d = Deduplicator(10.0)
        self.assertTrue(d.accept(ev(1, 0.0)))
        self.assertFalse(d.accept(ev(2, 5.0)))
        self.assertTrue(d.accept(ev(3, 10.0)))
        self.assertTrue(d.accept(ev(4, 11.0, entity="other")))


class MissingDataTests(unittest.TestCase):
    def test_gap_detected_once_and_recovered(self):
        m = MissingDataDetector(expected_interval=10.0, tolerance=3.0)
        m.observe(ev(1, 0.0, "heartbeat", "a"))
        self.assertEqual(m.tick(25.0), [])
        gaps = m.tick(31.0)
        self.assertEqual([(g.type, g.entity) for g in gaps], [("data_gap", "a")])
        self.assertIn("gap_seconds=31.0", gaps[0].evidence_ref)
        self.assertEqual(m.tick(60.0), [])            # not re-emitted
        rec = m.observe(ev(2, 70.0, "heartbeat", "a"))
        self.assertEqual([r.type for r in rec], ["data_recovered"])
        self.assertEqual(m.observe(ev(3, 80.0, "heartbeat", "a")), [])

    def test_unknown_entities_are_not_reported(self):
        m = MissingDataDetector(10.0)
        self.assertEqual(m.tick(1000.0), [])


if __name__ == "__main__":
    unittest.main()
