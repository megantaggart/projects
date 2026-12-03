"""Bounded controller API actions; preserves every Service/NetworkPolicy object."""
import copy
import json
import subprocess
import sys
import time

p = json.load(sys.stdin)
namespace = "homelab-downloads"
name = "qbittorrent"

def run(arguments, data=None, timeout=60):
    result = subprocess.run(["k3s", "kubectl", *arguments], input=data, capture_output=True, text=True, timeout=timeout)
    if result.returncode:raise RuntimeError("Downloader controller API operation failed")
    return result.stdout

def deployment():
    value = json.loads(run(["get", "deployment", name, "-n", namespace, "-o", "json"]))
    assert value["metadata"]["uid"] == p["expected_deployment_uid"]
    return value

def pods():
    return json.loads(run(["get", "pods", "-n", namespace, "-o", "json"]))["items"]

def zero_proof(known=()):
    deadline = time.monotonic() + 60
    stable = 0
    while True:
        value = deployment()
        replica_sets = json.loads(run(["get", "replicasets", "-n", namespace, "-o", "json"]))["items"]
        owned = [item for item in replica_sets if any(owner.get("uid") == value["metadata"]["uid"] and owner.get("kind") == "Deployment"
                 for owner in item["metadata"].get("ownerReferences", []))]
        observed = value.get("status", {}).get("observedGeneration", 0) >= value["metadata"].get("generation", 1)
        rs_zero = all(item["spec"].get("replicas", 1) == 0
            and item.get("status", {}).get("observedGeneration", 0) >= item["metadata"].get("generation", 1)
            and all(item.get("status", {}).get(key, 0) == 0 for key in ("replicas", "fullyLabeledReplicas", "readyReplicas", "availableReplicas")) for item in owned)
        dep_zero = all(value.get("status", {}).get(key, 0) == 0 for key in ("replicas", "updatedReplicas", "readyReplicas", "availableReplicas"))
        remaining = pods()
        tail = deployment()
        unchanged = (tail["metadata"]["resourceVersion"] == value["metadata"]["resourceVersion"]
                     and tail["metadata"].get("generation", 1) == value["metadata"].get("generation", 1))
        clear = value["spec"]["replicas"] == 0 and observed and rs_zero and dep_zero and not remaining and unchanged
        stable = stable + 1 if clear else 0
        if stable >= 2:break
        if time.monotonic() > deadline:raise RuntimeError("Downloader controllers have not observed a stable zero-owner state")
        time.sleep(1)
    assert run(["get", "--raw", "/readyz"]).strip() == "ok"
    return {"namespace": namespace, "deployment": name, "deployment_uid": value["metadata"]["uid"],
            "resource_version": value["metadata"]["resourceVersion"], "desired_replicas": 0,
            "pods_deleted": True, "api_ready": True, "verified_at": time.time(),
            "controllers_observed_zero": True, "stable_observations": stable,
            "deployment_generation": value["metadata"].get("generation", 1),
            "deployment_observed_generation": value["status"]["observedGeneration"],
            "deployment_status_counts": {key: value.get("status", {}).get(key, 0) for key in ("replicas", "updatedReplicas", "readyReplicas", "availableReplicas")},
            "owned_replica_sets": [{"uid": item["metadata"]["uid"], "generation": item["metadata"]["generation"],
                "observed_generation": item["status"]["observedGeneration"], "desired": item["spec"].get("replicas", 1),
                "current": item["status"].get("replicas", 0),
                "status_counts": {key: item.get("status", {}).get(key, 0) for key in ("replicas", "fullyLabeledReplicas", "readyReplicas", "availableReplicas")}} for item in owned],
            "known_pod_uids": sorted(set(known))}

action = p["action"]
if action == "assert-zero":
    out = {"api_zero_proof": zero_proof(p.get("known_pod_uids", [])), "replicas": 0, "pods": 0}
elif action == "activate":
    zero_proof()
    proof = p["source_proof"]
    assert proof["source_stopped"] == 5 and proof["restart_disabled"] == 5
    assert proof["final_snapshot_verified"] and proof["candidate_cri_running"] == 0
    assert 0 <= time.time() - proof["verified_at"] <= 120
    value = copy.deepcopy(next(item for item in p["manifest"]["items"] if item["kind"] == "Deployment"))
    assert value["metadata"]["name"] == name and value["metadata"]["namespace"] == namespace and value["spec"]["replicas"] == 0
    value["spec"]["replicas"] = 1
    pod = value["spec"]["template"]["spec"]
    assert value["spec"]["template"]["metadata"]["annotations"]["homelab.local/internet-mode"] == "host-double-vpn"
    assert not pod.get("initContainers") and pod["dnsPolicy"] == "ClusterFirst"
    assert pod["containers"]
    expected_roles = {"qbittorrent", "maintenance"} if value["spec"]["template"]["metadata"]["annotations"].get("homelab.local/bundle-layout") == "core-with-search-service" else {"qbittorrent", "maintenance", "search-browser", "search-tor"}
    assert {item["name"] for item in pod["containers"]} == expected_roles and len(pod["containers"]) == len(expected_roles)
    assert all(item["securityContext"]["capabilities"] == {"drop": ["ALL"]} for item in pod["containers"])
    assert not any(item.get("hostPath", {}).get("path", "").startswith("/dev/") for item in pod["volumes"])
    assert p["host_guard_proof"]["accepted"] is True
    guard_at = p["host_guard_proof"]["verified_at"]
    if "revalidated_at" in p["host_guard_proof"]:
        assert p["host_guard_proof"]["test_verified_at"] == guard_at and p["host_guard_proof"]["revalidation_healthy"] is True
        assert p["host_guard_proof"]["revalidated_at"] >= guard_at
        guard_at = p["host_guard_proof"]["revalidated_at"]
    assert 0 <= time.time() - guard_at <= 3600 and guard_at == proof["host_guard_validation_at"]
    intended_nodes = pod["affinity"]["nodeAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]["nodeSelectorTerms"][0]["matchFields"][0]["values"]
    assert intended_nodes == [p["host_guard_proof"]["node"]] == [proof["host_guard_node"]]
    assert p["host_guard_proof"]["internet_mode"] == "host-double-vpn" and p["host_guard_proof"]["boot_guard_dependency_verified"] is True
    assert p["host_guard_proof"]["policy_sha256"] == proof["host_guard_policy_sha256"]
    qbit = next(item for item in pod["containers"] if item["name"] == "qbittorrent")
    wrapper_mount = next(item for item in qbit["volumeMounts"] if item["mountPath"] == "/app/start-qbittorrent.sh")
    assert next(item["hostPath"]["path"] for item in pod["volumes"] if item["name"] == wrapper_mount["name"]) == p["expected_wrapper_path"]
    assert p["expected_wrapper_sha256"] == proof["candidate_wrapper_sha256"]
    value["spec"]["template"]["metadata"].setdefault("annotations", {})["homelab.local/owner-generation"] = p["owner_generation"]
    run(["apply", "--dry-run=server", "--validate=strict", "-f", "-"], json.dumps(value))
    run(["apply", "-f", "-"], json.dumps(value))
    run(["rollout", "status", "deployment/" + name, "-n", namespace, "--timeout=180s"], timeout=195)
    actual = deployment();running = pods()
    assert actual["spec"]["replicas"] == 1 and len(running) == 1
    assert any(item["type"] == "Ready" and item["status"] == "True" for item in running[0]["status"]["conditions"])
    service = json.loads(run(["get", "service", name, "-n", namespace, "-o", "json"]))
    out = {"candidate_ready": True, "pods": 1, "pod_uid": running[0]["metadata"]["uid"],
           "node": running[0]["spec"]["nodeName"], "service_ip": service["spec"]["clusterIP"],
           "service_port": next(item["port"] for item in service["spec"]["ports"] if item["name"] == "http"),
           "deployment_uid": actual["metadata"]["uid"]}
elif action == "stop-candidate":
    value = deployment();known = set(p.get("known_pod_uids", []))
    known.update(item["metadata"]["uid"] for item in pods())
    run(["scale", "deployment/" + name, "-n", namespace, "--replicas=0"])
    deadline = time.monotonic() + 1830
    while True:
        remaining = pods();known.update(item["metadata"]["uid"] for item in remaining)
        if not remaining:break
        if time.monotonic() > deadline:raise RuntimeError("Candidate Pods have not completed graceful termination")
        time.sleep(2)
    out = {"api_zero_proof": zero_proof(known), "replicas": 0, "pods": 0}
else:raise ValueError("Unknown bounded downloader API action")
print(json.dumps(out))
