"""Synthetic preparation/activation boundaries for the five-container downloader."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import service_migration_qbittorrent as module


def example():
    containers = []
    for role in sorted(module.ROLES):
        mounts = [{"destination": value, "source": "/srv/example/" + role + value,
                   "writable": value in {"/config", "/state", "/downloads"}}
                  for value in sorted(module.ALLOWED_MOUNTS[role])]
        containers.append({"role": role,
                           "image": "homelab/" + role + ":sha256-" + "a" * 64,
                           "mounts": mounts, "environment": {}})
    vpn = next(item for item in containers if item["role"] == "vpn")
    vpn["environment"] = {"VPN_SERVICE_PROVIDER": "nordvpn", "VPN_TYPE": "openvpn",
                          "SERVER_CATEGORIES": "Double VPN",
                          "OPENVPN_USER_SECRETFILE": "/run/secrets/openvpn_user",
                          "OPENVPN_PASSWORD_SECRETFILE": "/run/secrets/openvpn_password"}
    qbit = next(item for item in containers if item["role"] == "qbittorrent")
    qbit["command"] = ["/bin/sh", "/app/start-qbittorrent.sh"]
    qbit["environment"] = {"QBT_WEBUI_PORT": "8080", "QBT_TORRENTING_PORT": "54321"}
    return {"node": "k3s-worker-example", "webui_port": 8080,
            "client_cidrs": ["192.168.20.0/24"], "containers": containers}


class DownloaderManifest(unittest.TestCase):
    def deployment(self, result):
        return next(item for item in result["items"] if item["kind"] == "Deployment")

    def test_preparation_is_scaled_to_zero_and_pins_one_host(self):
        result = module.render(example())
        deployment = self.deployment(result)
        self.assertEqual(deployment["spec"]["replicas"], 0)
        self.assertEqual(deployment["spec"]["strategy"], {"type": "Recreate"})
        pod = deployment["spec"]["template"]["spec"]
        self.assertNotIn("nodeName", pod)  # scheduler must still enforce Pi taints
        self.assertEqual(pod["nodeSelector"], {"homelab.local/workloads": "enabled"})
        self.assertEqual(pod["affinity"]["nodeAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]
                         ["nodeSelectorTerms"][0]["matchFields"][0]["values"], ["k3s-worker-example"])
        self.assertNotIn("Secret", [item["kind"] for item in result["items"]])

    def test_activation_rejects_missing_or_incomplete_owner_proof(self):
        for proof in (None, {}, {key: True for key in module.REQUIRED_PROOFS - {"old_owner_stopped"}}):
            with self.assertRaises(ValueError):
                module.render(example(), active=True, handover=proof)
        result = module.render(example(), active=True, handover={key: True for key in module.REQUIRED_PROOFS})
        self.assertEqual(self.deployment(result)["spec"]["replicas"], 1)

    def test_vpn_native_sidecar_starts_first_and_outlives_main_apps(self):
        pod = self.deployment(module.render(example()))["spec"]["template"]["spec"]
        self.assertEqual(len(pod["containers"]), 4)
        self.assertEqual(pod["initContainers"][0]["name"], "vpn")
        self.assertEqual(pod["initContainers"][0]["restartPolicy"], "Always")
        self.assertIn("startupProbe", pod["initContainers"][0])
        self.assertEqual(pod["terminationGracePeriodSeconds"], 1800)
        self.assertFalse(pod["automountServiceAccountToken"])
        self.assertFalse(pod["hostNetwork"])

    def test_search_and_maintenance_cannot_be_silently_omitted(self):
        settings = example()
        settings["containers"] = [item for item in settings["containers"] if item["role"] != "search-tor"]
        with self.assertRaises(ValueError):
            module.render(settings)

    def test_plaintext_credential_environment_is_rejected(self):
        settings = example()
        vpn = next(item for item in settings["containers"] if item["role"] == "vpn")
        vpn["environment"]["OPENVPN_PASSWORD"] = "synthetic-not-a-secret"
        with self.assertRaises(ValueError):
            module.render(settings)

    def test_single_hop_category_or_default_provider_is_rejected(self):
        settings = example()
        vpn = next(item for item in settings["containers"] if item["role"] == "vpn")
        vpn["environment"]["SERVER_CATEGORIES"] = "Standard VPN"
        with self.assertRaises(ValueError):
            module.render(settings)

    def test_unpinned_or_unavailable_image_cannot_be_pulled_implicitly(self):
        settings = example()
        settings["containers"][0]["image"] = "example/latest:latest"
        with self.assertRaises(ValueError):
            module.render(settings)
        pod = self.deployment(module.render(example()))["spec"]["template"]["spec"]
        self.assertTrue(all(item["imagePullPolicy"] == "Never" for item in pod["containers"] + pod["initContainers"]))

    def test_mounts_do_not_create_local_fallback_and_secrets_remain_readonly(self):
        settings = example()
        pod = self.deployment(module.render(settings))["spec"]["template"]["spec"]
        self.assertTrue(all(item.get("hostPath", {}).get("type") != "DirectoryOrCreate" for item in pod["volumes"]))
        qbit = next(item for item in pod["containers"] if item["name"] == "qbittorrent")
        self.assertIn("/proc/self/mountinfo", qbit["command"][2])
        self.assertIn("exit 78", qbit["command"][2])
        vpn = next(item for item in settings["containers"] if item["role"] == "vpn")
        vpn["mounts"][0]["writable"] = True
        with self.assertRaises(ValueError):
            module.render(settings)

    def test_public_webui_clients_and_privileged_app_users_are_rejected(self):
        settings = example()
        settings["client_cidrs"] = ["0.0.0.0/0"]
        with self.assertRaises(ValueError):
            module.render(settings)
        settings = example()
        settings["uid"] = 0
        with self.assertRaises(ValueError):
            module.render(settings)

    def test_preserves_different_nonroot_search_image_ownership(self):
        settings = example()
        browser = next(item for item in settings["containers"] if item["role"] == "search-browser")
        browser.update(uid=10001, gid=10002)
        pod = self.deployment(module.render(settings))["spec"]["template"]["spec"]
        actual = next(item for item in pod["containers"] if item["name"] == "search-browser")
        self.assertEqual(actual["securityContext"]["runAsUser"], 10001)
        self.assertEqual(actual["securityContext"]["runAsGroup"], 10002)

    def test_host_double_removes_inner_vpn_and_all_privileged_mounts(self):
        settings = example()
        settings.update(internet_mode="host-double-vpn", host_guard_boot_dependency=True)
        settings["containers"] = [item for item in settings["containers"] if item["role"] != "vpn"]
        result = module.render(settings)
        pod = self.deployment(result)["spec"]["template"]["spec"]
        self.assertNotIn("initContainers", pod)
        self.assertEqual(pod["dnsPolicy"], "ClusterFirst")
        self.assertEqual(pod["dnsConfig"], {"options": [{"name": "ndots", "value": "1"}]})
        self.assertEqual(len(pod["containers"]), 4)
        self.assertTrue(all(item["securityContext"]["capabilities"] == {"drop": ["ALL"]} for item in pod["containers"]))
        self.assertTrue(all("/dev/" not in item.get("hostPath", {}).get("path", "") for item in pod["volumes"]))
        policy = next(item for item in result["items"] if item["kind"] == "NetworkPolicy")
        dns = policy["spec"]["egress"][1]
        self.assertEqual(dns["to"][0]["podSelector"]["matchLabels"], {"k8s-app": "kube-dns"})
        self.assertEqual({item["protocol"] for item in dns["ports"]}, {"TCP", "UDP"})
        settings["host_guard_boot_dependency"] = False
        with self.assertRaises(ValueError):module.render(settings)

    def test_host_proxy_ingress_accepts_only_one_inspected_gateway(self):
        settings = example()
        settings.update(internet_mode="host-double-vpn", host_guard_boot_dependency=True, host_proxy_cidr="10.42.3.1/32")
        settings["containers"] = [item for item in settings["containers"] if item["role"] != "vpn"]
        result = module.render(settings)
        policy = next(item for item in result["items"] if item["kind"] == "NetworkPolicy")
        self.assertEqual(policy["spec"]["ingress"][0]["from"][-1], {"ipBlock": {"cidr": "10.42.3.1/32"}})
        self.assertEqual(policy["spec"]["ingress"][0]["ports"], [{"protocol": "TCP", "port": 8080}])
        for invalid in ("10.42.0.0/16", "10.99.0.1/32", "0.0.0.0/0"):
            settings["host_proxy_cidr"] = invalid
            with self.assertRaises(ValueError):module.render(settings)

    def test_host_mode_preserves_an_optional_inspected_torrent_port(self):
        settings = example()
        settings.update(internet_mode="host-double-vpn", host_guard_boot_dependency=True)
        settings["containers"] = [item for item in settings["containers"] if item["role"] != "vpn"]
        qbit = next(item for item in settings["containers"] if item["role"] == "qbittorrent")
        result = module.render(settings)
        pod = self.deployment(result)["spec"]["template"]["spec"]
        actual = next(item for item in pod["containers"] if item["name"] == "qbittorrent")
        self.assertIn({"name": "QBT_TORRENTING_PORT", "value": "54321"}, actual["env"])
        qbit["environment"].pop("QBT_TORRENTING_PORT")
        module.render(settings)  # Absence is valid when the original omits it.
        for invalid in ("not-a-port", "0"):
            qbit["environment"]["QBT_TORRENTING_PORT"] = invalid
            with self.assertRaises(ValueError):module.render(settings)

    def test_split_core_keeps_writers_together_and_scopes_search_egress(self):
        settings=example()
        settings.update(internet_mode="host-double-vpn",host_guard_boot_dependency=True,
            bundle_layout="core-with-search-service",search_namespace="homelab-download-search",search_egress_ports=[54320])
        settings["containers"]=[item for item in settings["containers"] if item["role"] in {"qbittorrent","maintenance"}]
        result=module.render(settings)
        pod=self.deployment(result)["spec"]["template"]["spec"]
        self.assertEqual({item["name"] for item in pod["containers"]},{"qbittorrent","maintenance"})
        self.assertEqual(pod["terminationGracePeriodSeconds"],1800)
        policy=next(item for item in result["items"] if item["kind"]=="NetworkPolicy")
        search=policy["spec"]["egress"][-1]
        self.assertEqual(search["to"][0]["podSelector"]["matchLabels"],{"app.kubernetes.io/name":"torrent-search"})
        self.assertEqual(search["ports"],[{"protocol":"TCP","port":54320}])
        settings["containers"].append(next(item for item in example()["containers"] if item["role"]=="search-tor"))
        with self.assertRaises(ValueError):module.render(settings)


if __name__ == "__main__":
    unittest.main()
