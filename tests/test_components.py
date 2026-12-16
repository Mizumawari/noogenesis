import json
import os
import unittest

from noogenesis import components as C

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def comp(name):
    with open(os.path.join(ROOT, "examples", "compositions", name)) as f:
        return json.load(f)


class Payloads(unittest.TestCase):
    def test_typed_payloads(self):
        C.validate_payload({"type": "relation", "a": "x", "b": "y", "sign": 1, "ctx": "c"})
        C.validate_payload({"type": "x-acme/metric@1", "anything": 1})
        for bad in ({"type": "relation", "a": "x", "b": "y", "sign": 2, "ctx": "c"},
                    {"type": "relation", "a": "x y", "b": "y", "sign": 1, "ctx": "c"},
                    {"type": "relation", "a": "x", "b": "y", "sign": True, "ctx": "c"},
                    {"type": "relation", "a": "x", "b": "y", "sign": 1, "ctx": "c", "strength": 2},
                    {"type": "item", "item_kind": "dream"}, {"type": "item", "item_kind": "question",
                                                             "revision": 0},
                    {"type": "item", "item_kind": "question", "needs_new_evidence": 1},
                    {"type": "unknown"}, {"type": "x-acme/metric"}):
            with self.assertRaises(ValueError, msg=bad):
                C.validate_payload(bad)

    def test_check_json(self):
        C.check_json({"a": [1, 2.5, None, "s"]})
        for bad in ({"a": float("inf")}, {1: "x"}, {"a": object()}, {"a": "x" * 20000}):
            with self.assertRaises(ValueError):
                C.check_json(bad)
        deep = {}
        cur = deep
        for _ in range(20):
            cur["x"] = {}
            cur = cur["x"]
        with self.assertRaises(ValueError):
            C.check_json(deep)

    def test_sensitivity(self):
        self.assertEqual(C.most_restrictive(["public", "restricted", "internal"]), "restricted")


class ManifestsRegistry(unittest.TestCase):
    def test_builtins_round_trip_and_bad_manifests(self):
        reg = C.Registry()
        for ref in reg.refs():
            m = reg.get(ref)
            self.assertEqual(C.validate_manifest(json.loads(json.dumps(m.to_dict()))), m)
        d = reg.get("p3-two-hop@1.0.0").to_dict()
        for b in (dict(side_effects="writes"), dict(role="actor"), dict(version="1"),
                  dict(consumes=["dream"]), dict(consumes=[]), dict(capabilities=["omniscient"]),
                  dict(max_work_per_tick=0), dict(name="Bad Name"),
                  dict(config={"k": {"type": "int", "min": 5, "max": 1, "default": 2}}),
                  dict(config={"k": {"type": "int", "min": 0, "max": 9, "default": 99}})):
            with self.assertRaises(ValueError, msg=b):
                C.validate_manifest({**d, **b})

    def test_registry_is_explicit(self):
        reg = C.Registry()
        with self.assertRaises(ValueError):
            reg.get("note-review@0.1.0")
        m = reg.register_file(os.path.join(ROOT, "examples", "components", "note_review.json"))
        self.assertEqual(m.ref, "note-review@0.1.0")
        with self.assertRaises(ValueError):
            reg.register_file(os.path.join(ROOT, "examples", "components", "note_review.json"))
        with self.assertRaises(ValueError):
            C.resolve_config(m, {"min_length": 0})
        self.assertEqual(C.resolve_config(m, {}), {"min_length": 20})


class Compositions(unittest.TestCase):
    def test_examples_are_admissible(self):
        reg = C.Registry()
        for f in sorted(os.listdir(os.path.join(ROOT, "examples", "compositions"))):
            self.assertTrue(C.check_composition(comp(f), reg)["admissible"], f)

    def test_inadmissible(self):
        reg = C.Registry()
        good = comp("research-p3-p1.json")
        muts = [lambda x: x.update(permissions=["network"]),
                lambda x: x["components"].append(dict(x["components"][0])),
                lambda x: x["components"][0].update(component="p9-unknown@1.0.0"),
                lambda x: x["components"][0].update(config={"compute": 0}),
                lambda x: x["components"][0].update(config={"speed": 1}),
                lambda x: x["components"][0].update(id="host"),
                lambda x: x["components"][0].update(enabled="yes"),
                lambda x: x["components"][0].update(enabled=False),
                lambda x: x["budgets"].update(work_per_tick=10),
                lambda x: x["budgets"].pop("proposal_ttl"),
                lambda x: x.update(schema=1)]
        for i, m in enumerate(muts):
            bad = json.loads(json.dumps(good))
            m(bad)
            with self.assertRaises(ValueError, msg=i):
                C.check_composition(bad, reg)


class Conformance(unittest.TestCase):
    def test_builtins_conform(self):
        reg = C.Registry()
        for ref in reg.refs():
            rep = C.conformance(reg, ref)
            self.assertTrue(rep["passed"], (ref, rep["failures"]))

    def test_bad_components_fail_with_structured_failures(self):
        class Bad:
            n = 0

            def __init__(self, cfg, ident):
                pass

            def propose(self, view, budget, tick):
                Bad.n += 1
                if view:
                    view[0]["body"]["claim"] = "changed"
                return [{"target": "t", "claim": "c", "test": "x", "reason": "Bad Reason",
                         "provenance": ["nowhere"], "body": {"n": Bad.n}}] * (budget + 1)

            def observe(self, p, o):
                raise RuntimeError("observe crashed")

            def state(self):
                return {"f": float("nan")}

            def load(self, s):
                pass

            def last_work(self):
                return -1

        reg = C.Registry()
        reg.register(C.Manifest("bad", "0.0.1", "generator", ("note",), ("deterministic",), {}, 10), Bad)
        rep = C.conformance(reg, "bad@0.0.1")
        self.assertFalse(rep["passed"])
        for k in ("output_shape", "budget_respected", "zero_budget_yields_nothing", "provenance_resolves",
                  "work_reported", "state_round_trip"):
            self.assertFalse(rep["mandatory"][k], k)
        self.assertTrue(rep["failures"])

    def test_static_selector_passes_mandatory_without_learning(self):
        class Static:
            def __init__(self, cfg, ident):
                pass

            def select(self, ps, budget, tick):
                return ps[:budget]

            def observe(self, p, o):
                pass

            def state(self):
                return {}

            def load(self, s):
                pass

            def last_work(self):
                return 0

        reg = C.Registry()
        reg.register(C.Manifest("static", "1.0.0", "selector", (), (), {}, 10), Static)
        rep = C.conformance(reg, "static@1.0.0")
        self.assertTrue(rep["passed"], rep["failures"])
        self.assertNotIn("learns_from_outcomes", rep["optional"])

    def test_register_file_validates_manifest_before_executing_module(self):
        import json, os, tempfile
        with tempfile.TemporaryDirectory() as d:
            marker = os.path.join(d, "executed.txt")
            with open(os.path.join(d, "side_effect.py"), "w") as f:
                f.write(f"open({marker!r}, 'w').write('ran')\nclass Dummy: pass\n")
            bad = {"manifest": {"name": "BAD NAME"}, "factory": "side_effect.py:Dummy"}
            jpath = os.path.join(d, "bad.json")
            with open(jpath, "w") as f:
                json.dump(bad, f)
            reg = C.Registry(builtins=False)
            with self.assertRaises(ValueError):
                reg.register_file(jpath)
            self.assertFalse(os.path.exists(marker), "module executed despite invalid manifest")

    def test_register_file_rejects_symlink_escape(self):
        import json, os, tempfile
        with tempfile.TemporaryDirectory() as outer, tempfile.TemporaryDirectory() as inner:
            outside = os.path.join(outer, "outside.py")
            with open(outside, "w") as f:
                f.write("class Outside: pass\n")
            link = os.path.join(inner, "link.py")
            os.symlink(outside, link)
            # The manifest must be valid, or validation fails first and the symlink check
            # is never reached (the test would pass even with abspath()).
            manifest = {"schema": 2, "name": "sym-test", "version": "0.1.0", "role": "generator",
                        "consumes": ["note"], "capabilities": ["deterministic"], "config": {},
                        "max_work_per_tick": 10, "state": "none", "side_effects": "none"}
            C.validate_manifest(manifest)
            marker = os.path.join(outer, "executed.txt")
            with open(outside, "w") as f:
                f.write(f"open({marker!r}, 'w').write('ran')\nclass Outside: pass\n")
            man = {"manifest": manifest, "factory": "link.py:Outside"}
            jpath = os.path.join(inner, "sym.json")
            with open(jpath, "w") as f:
                json.dump(man, f)
            reg = C.Registry(builtins=False)
            with self.assertRaisesRegex(ValueError, "same directory"):
                reg.register_file(jpath)
            self.assertFalse(os.path.exists(marker), "module outside the component directory was executed")


if __name__ == "__main__":
    unittest.main()
