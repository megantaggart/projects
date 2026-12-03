"""Reject unresolved controller ownership even when a Pod list is empty."""
import ast
import copy
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

source = Path(__file__).resolve().parents[1] / "tools/qbittorrent_cluster_action.py"
tree = ast.parse(source.read_text())
function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "zero_proof")


class ControllerZero(unittest.TestCase):
    def context(self, *, stale_deployment=False, pending_replica_set=False, fail_time=False):
        value = {"metadata": {"uid": "owner", "resourceVersion": "9", "generation": 2},
                 "spec": {"replicas": 0}, "status": {"observedGeneration": 1 if stale_deployment else 2}}
        rs = [{"metadata": {"uid": "older", "generation": 2, "ownerReferences": [{"uid": "owner", "kind": "Deployment"}]},
               "spec": {"replicas": 1 if pending_replica_set else 0}, "status": {"observedGeneration": 2}},
              {"metadata": {"uid": "newest", "generation": 1, "ownerReferences": [{"uid": "owner", "kind": "Deployment"}]},
               "spec": {"replicas": 0}, "status": {"observedGeneration": 1}}]
        def run(arguments):
            return json.dumps({"items": rs}) if "replicasets" in arguments else "ok"
        clock = SimpleNamespace(monotonic=Mock(side_effect=[0, 100] if fail_time else [0, 1]), sleep=Mock(), time=lambda: 1000)
        context = {"deployment": lambda: copy.deepcopy(value), "pods": lambda: [], "run": run,
                   "json": json, "time": clock, "namespace": "synthetic", "name": "qbittorrent"}
        exec(compile(ast.Module(body=[function], type_ignores=[]), str(source), "exec"), context)
        return context

    def test_empty_pods_cannot_hide_an_old_owned_replica_set_desired_one(self):
        context = self.context(pending_replica_set=True, fail_time=True)
        with self.assertRaises(RuntimeError):context["zero_proof"]()

    def test_unobserved_deployment_generation_is_not_a_stop_proof(self):
        context = self.context(stale_deployment=True, fail_time=True)
        with self.assertRaises(RuntimeError):context["zero_proof"]()

    def test_all_owned_sets_converge_before_two_stable_observations(self):
        proof = self.context()["zero_proof"]()
        self.assertEqual(proof["stable_observations"], 2)
        self.assertTrue(proof["controllers_observed_zero"])
        self.assertEqual(len(proof["owned_replica_sets"]), 2)
        self.assertTrue(all(item["desired"] == 0 for item in proof["owned_replica_sets"]))


if __name__ == "__main__":unittest.main()
