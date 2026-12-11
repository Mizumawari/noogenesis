import json
import os
import subprocess
import sys
import unittest

from noogenesis.components import (MANIFESTS, SCHEMA, Component, HypothesisGenerator,
                                   InterestSelector, ItemScheduler, Manifest, check_composition,
                                   conformance, most_restrictive, reference_loop,
                                   selector_conformance, validate_manifest, validate_record)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def rec(**kw):
    d = {"kind": "candidate", "id": "c1", "producer": "gen", "at": 0,
         "body": {"target": "t", "claim": "x", "test": "y"}, "provenance": [], "reason": "r",
         "cost": {}, "sensitivity": "internal", "schema": SCHEMA}
    d.update(kw)
    return d


class Records(unittest.TestCase):
    def test_valid_and_invalid(self):
        self.assertEqual(validate_record(rec()).kind, "candidate")
        bad = [dict(schema=2), dict(kind="dream"), dict(id="has space"), dict(at=float("nan")),
               dict(reason="Has Caps"), dict(sensitivity="secret"), dict(provenance=["ok", 1]),
               dict(cost={"work": -1}), dict(body={"target": "t"}), dict(extra=1),
               dict(body={"target": "t", "claim": "x", "test": "y", "blob": "z" * 20000}),
               dict(kind="outcome", body={"candidate_id": "c", "result": "great",
                                          "evidence_ref": "e", "reporter": "r"})]
        for b in bad:
            with self.assertRaises(ValueError, msg=b):
                validate_record(rec(**b))

    def test_sensitivity_order(self):
        self.assertEqual(most_restrictive(["public", "restricted", "internal"]), "restricted")
        self.assertEqual(most_restrictive([]), "public")


class Manifests(unittest.TestCase):
    def test_builtin_manifests_validate(self):
        for m in MANIFESTS.values():
            self.assertEqual(validate_manifest(json.loads(json.dumps(m.to_dict()))), m)

    def test_bad_manifest_and_side_effects(self):
        d = MANIFESTS["p3.two_hop"].to_dict()
        for b in (dict(side_effects="writes files"), dict(role="actor"), dict(version="1"),
                  dict(produces=["dream"]), dict(max_work_per_tick=0)):
            with self.assertRaises(ValueError, msg=b):
                validate_manifest({**d, **b})


class Compositions(unittest.TestCase):
    def test_examples_check(self):
        d = os.path.join(ROOT, "examples", "compositions")
        for f in sorted(os.listdir(d)):
            with open(os.path.join(d, f)) as fh:
                self.assertEqual(check_composition(json.load(fh))["side_effects"], ["none"], f)

    def test_incompatible_compositions_rejected(self):
        with open(os.path.join(ROOT, "examples", "compositions", "reference-p3-p1.json")) as fh:
            good = json.load(fh)
        muts = [lambda x: x.update(permissions=["network"]),
                lambda x: x["components"].append({"id": "gen", "manifest": "p3.bounded", "config": {}}),
                lambda x: x["components"][0].update(manifest="p9.unknown"),
                lambda x: x["components"][0].update(config={"compute": 0}),
                lambda x: x["components"][0].update(config={"speed": 1}),
                lambda x: x["connections"].append({"from": "sel", "to": "gen", "kind": "outcome"}),
                lambda x: x["connections"].append({"from": "gen", "to": "ghost", "kind": "candidate"}),
                lambda x: x.update(schema=2)]
        for i, m in enumerate(muts):
            bad = json.loads(json.dumps(good))
            m(bad)
            with self.assertRaises(ValueError, msg=i):
                check_composition(bad)


class Conformance(unittest.TestCase):
    def test_builtin_components_conform(self):
        for g in ("two_hop", "bounded", "pairwise_filtered"):
            rep = conformance(lambda g=g: HypothesisGenerator(g))
            self.assertTrue(all(rep.values()), (g, rep))
        for g in ("periodic_hashed", "eligible_random", "gbc"):
            rep = conformance(lambda g=g: ItemScheduler(g))
            self.assertTrue(all(rep.values()), (g, rep))
        rep = selector_conformance(InterestSelector)
        self.assertTrue(all(rep.values()), rep)

    def test_conformance_catches_a_bad_component(self):
        class Bad(Component):
            manifest = Manifest("bad", "1.0.0", "generator", ("evidence",), ("candidate",), {},
                                "none", "nothing", 10)
            n = 0

            def propose(self, evidence, budget, tick):
                Bad.n += 1                                     # hidden global: not deterministic
                evidence[0].body["claim"] = "changed"          # mutates its input
                return [validate_record(rec(id=f"c{tick}-{i}-{Bad.n}", provenance=["nowhere"],
                                            reason="unspecified", sensitivity="public"))
                        for i in range(budget + 1)]

        rep = conformance(Bad)
        for k in ("budget_respected", "deterministic", "inputs_not_mutated", "provenance_resolves",
                  "reason_codes_present", "sensitivity_propagated", "cost_reported"):
            self.assertFalse(rep[k], k)

    def test_cli(self):
        r = subprocess.run([sys.executable, "-m", "noogenesis.components", "conformance"], cwd=ROOT,
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)


class Reference(unittest.TestCase):
    def test_reference_loop_runs_with_and_without_selector(self):
        a = reference_loop(3000, ticks=5)
        b = reference_loop(3000, ticks=5, use_selector=False)
        self.assertEqual(a["proposed"], b["proposed"])
        self.assertEqual(a["true"] + a["false"], a["proposed"])


if __name__ == "__main__":
    unittest.main()
