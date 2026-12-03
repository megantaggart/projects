"""Coordinated handover with bounded failure handling and strict source fencing.

One private request keeps credentials in memory. Every detailed operation result
is stored on NAS. On any post-stop failure the candidate is gracefully scaled to
an observed zero and its all-state runtime cleaned before restoring Docker.
"""
import datetime
import json
from pathlib import Path

from private_admin_input import read_request
from qbittorrent_handover_private import ARCHIVE, READ
from rollout_host_vpn import ssh_python
from stage_qbittorrent_private import STAGE
import ssh_admin

def main():
    p = read_request();tools = Path(__file__).parent
    helper = (tools / "backup_k3s.py").read_text()
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    def archive(name, record):
        ssh_python("agent.home.arpa", ARCHIVE, {"helper": helper, "nas_root": p["nas_root"], "name": name, "record": record})
    def cluster(action, known=()):
        payload = ssh_python("agent.home.arpa", READ, {"helper": helper, "nas_root": p["nas_root"], "action": action})
        payload.update(action=action, known_pod_uids=list(known))
        result = ssh_admin.run(p["controller"], (tools / "qbittorrent_cluster_action.py").read_text(), payload,
            password=p["controller_password"], timeout=2000 if action == "stop-candidate" else 260)
        archive("cutover-" + stamp + "-" + action + ".json", result)
        if result["returncode"]:raise RuntimeError("Downloader controller step failed")
        report = json.loads(result["stdout"])
        if "api_zero_proof" in report:archive("candidate-zero-proof.json", report["api_zero_proof"])
        if action == "activate":archive("candidate-activation.json", report)
        return report
    def host(action):
        payload = {"action": action, "nas_root": p["nas_root"], "probe": (tools / "qbittorrent_local_probe.py").read_text(),
            "sources": {name: (tools / name).read_text() for name in
                ("backup_k3s.py", "service_migration_backup.py", "service_state.py", "qbittorrent_state.py")}}
        result = ssh_admin.run(p["host"], (tools / "qbittorrent_handover_host.py").read_text(), payload,
            password=p["ssh_password"], timeout=2000 if action == "stop-source" else 300)
        archive("cutover-" + stamp + "-" + action + ".json", result)
        if result["returncode"]:raise RuntimeError("Downloader host step failed")
        return json.loads(result["stdout"])
    source_stop_attempted = False
    try:
        prepared = ssh_python("agent.home.arpa", READ, {"helper": helper, "nas_root": p["nas_root"], "action": "assert-zero"})
        stage = ssh_admin.run(p["controller"], STAGE, {"manifest": prepared["manifest"]}, password=p["controller_password"], timeout=240)
        archive("cutover-" + stamp + "-stage-zero.json", stage)
        if stage["returncode"]:raise RuntimeError("Final zero-replica downloader validation failed")
        host("preflight")
        cluster("assert-zero")
        source_stop_attempted = True
        host("stop-source")
        print(json.dumps({"phase": "original-stopped-fresh-state-restored"}), flush=True)
        cluster("activate")
        print(json.dumps({"phase": "four-app-candidate-ready"}), flush=True)
        accepted = host("verify-candidate")
        host("canonical-endpoint")
        archive("host-double-handover-acceptance.json", accepted)
        print(json.dumps({"phase": "candidate-api-backup-accepted-cluster-ingress-pending", **accepted}), flush=True)
    except Exception:
        if source_stop_attempted:
            proof = cluster("stop-candidate")["api_zero_proof"]
            host("cleanup-candidate")
            cluster("assert-zero", proof["known_pod_uids"])
            host("rollback-source")
            restored = host("verify-source")
            print(json.dumps({"phase": "source-restored-after-failure", **restored}), flush=True)
        raise RuntimeError("Downloader handover did not pass; detailed NAS evidence retained") from None

if __name__ == "__main__":main()
