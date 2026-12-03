"""Synthetic checks for health-service migration boundary and scheduling."""

import copy
import importlib.util
from pathlib import Path
import unittest

source = Path(__file__).resolve().parents[1] / "tools" / "service_migration_health.py"
spec = importlib.util.spec_from_file_location("service_migration_health", source)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class HealthMigration(unittest.TestCase):
    def setUp(self):
        self.config = {
            "image": "health-monitor-dashboard:k3s-" + "a" * 64,
            "eligible_nodes": ["test-cpu-a", "test-cpu-b"],
            "nas_health_path": "/mnt/example/Health",
            "allowed_hosts": ["health.example.internal"],
            "client_cidrs": ["192.168.55.0/24", "10.42.0.0/16"],
        }

    def by_kind(self):
        return {o["kind"]: o for o in module.resources(self.config)["items"]}

    def test_local_fallback_and_writable_mount_not_provisioned(self):
        pod = self.by_kind()["Deployment"]["spec"]["template"]["spec"]
        self.assertEqual(pod["volumes"], [{"name": "nas-health", "hostPath": {"path": "/mnt/example/Health/health-monitor", "type": "Directory"}}])
        self.assertTrue(pod["containers"][0]["volumeMounts"][0]["readOnly"])
        environment = {entry["name"]: entry["value"] for entry in pod["containers"][0]["env"]}
        self.assertEqual(environment["HEALTHDB_READONLY_DATA_ROOT"], "/mnt/example/Health/health-monitor")
        self.assertNotIn("emptyDir", str(pod))
        self.assertNotIn("secret", str(pod).lower())

    def test_no_exfiltration_and_only_explicit_private_ingress(self):
        policy = self.by_kind()["NetworkPolicy"]["spec"]
        self.assertEqual(policy["egress"], [])
        self.assertEqual(policy["policyTypes"], ["Ingress", "Egress"])
        self.assertEqual(len(policy["ingress"][0]["from"]), 2)
        self.config["client_cidrs"] = ["0.0.0.0/0"]
        with self.assertRaises(ValueError):
            module.resources(self.config)

    def test_replicas_are_separate_and_updates_can_progress_on_two_nodes(self):
        deployment = self.by_kind()["Deployment"]["spec"]
        pod = deployment["template"]["spec"]
        self.assertEqual(deployment["replicas"], 2)
        self.assertEqual(deployment["strategy"]["rollingUpdate"], {"maxSurge": 0, "maxUnavailable": 1})
        self.assertIn("requiredDuringSchedulingIgnoredDuringExecution", pod["affinity"]["podAntiAffinity"])
        self.assertFalse(pod["automountServiceAccountToken"])
        self.assertEqual(self.by_kind()["Service"]["spec"]["type"], "ClusterIP")

    def test_only_immutable_preloaded_code_image(self):
        pod = self.by_kind()["Deployment"]["spec"]["template"]["spec"]
        self.assertEqual(pod["containers"][0]["imagePullPolicy"], "Never")
        for image in ["app:latest", "app:local", "app:k3s-not-a-hash"]:
            self.config["image"] = image
            with self.assertRaises(ValueError):
                module.resources(self.config)

    def test_nas_auth_and_core_dump_guards_precede_start(self):
        container = self.by_kind()["Deployment"]["spec"]["template"]["spec"]["containers"][0]
        command = container["command"][-1]
        self.assertIn("ulimit -c 0", command)
        self.assertIn("memory.swap.max", command)
        self.assertIn("resource.RLIMIT_CORE", command)
        self.assertLess(command.index("protect_process()"), command.index("from healthdb.storage"))
        self.assertIn("dashboard-auth.json", command)
        self.assertIn("data_root()", command)
        self.assertNotIn("nas_root()", command)
        self.assertIn("/dev/null 2>&1", command)
        self.assertTrue(container["securityContext"]["readOnlyRootFilesystem"])
        self.assertIn("exec", container["readinessProbe"])
        self.assertIn("tcpSocket", container["livenessProbe"])

    def test_reject_invalid_nodes_path_and_hosts(self):
        for key, value in [
            ("eligible_nodes", ["test-cpu-a", "test-cpu-a"]),
            ("eligible_nodes", ["test-cpu-a"]),
            ("nas_health_path", "/mnt/../local"),
            ("nas_health_path", "/tmp/example"),
            ("readonly_data_path", "/mnt/example/Health/Archive"),
            ("allowed_hosts", ["good.example,bad.example"]),
        ]:
            config = copy.deepcopy(self.config)
            config[key] = value
            with self.assertRaises(ValueError):
                module.resources(config)


if __name__ == "__main__":
    unittest.main()
