"""Run the reviewed graceful fence/cleanup/restore sequence in one private session."""
import datetime
import json
from pathlib import Path

from private_admin_input import read_request
from rollout_host_vpn import ssh_python
from qbittorrent_handover_private import ARCHIVE, READ
import ssh_admin


def main():
    request = read_request()
    tools = Path(__file__).parent
    helper = (tools / "backup_k3s.py").read_text()
    def archive(name, record):
        ssh_python("agent.home.arpa", ARCHIVE, {"helper": helper, "nas_root": request["nas_root"],
                   "name": name, "record": record})
    def cluster(action, known=()):
        payload = ssh_python("agent.home.arpa", READ, {"helper": helper, "nas_root": request["nas_root"], "action": action})
        payload.update(action=action, known_pod_uids=list(known))
        result = ssh_admin.run(request["controller"], (tools / "qbittorrent_cluster_action.py").read_text(), payload,
                               password=request["controller_password"], timeout=2000 if action == "stop-candidate" else 150)
        archive("restore-" + action + ".json", result)
        if result["returncode"]:raise RuntimeError("Candidate fencing failed; source must remain stopped")
        report = json.loads(result["stdout"])
        archive("candidate-zero-proof.json", report["api_zero_proof"])
        return report["api_zero_proof"]
    def host(action):
        payload = {"action": action, "nas_root": request["nas_root"],
                   "probe": (tools / "qbittorrent_local_probe.py").read_text(),
                   "sources": {name: (tools / name).read_text() for name in
                               ("backup_k3s.py", "service_migration_backup.py", "service_state.py", "qbittorrent_state.py")}}
        result = ssh_admin.run(request["host"], (tools / "qbittorrent_handover_host.py").read_text(), payload,
                               password=request["ssh_password"], timeout=250)
        archive("restore-" + action + ".json", result)
        if result["returncode"]:raise RuntimeError("Source restoration gate failed; private NAS evidence retained")
        return json.loads(result["stdout"])
    proof = cluster("stop-candidate")
    print(json.dumps({"phase": "candidate-fenced", "desired_replicas": 0, "pods_deleted": True}), flush=True)
    cleanup = host("cleanup-candidate")
    cluster("assert-zero", proof["known_pod_uids"])
    restored = host("rollback-source")
    print(json.dumps({"phase": "original-restored", **restored, **cleanup}), flush=True)


if __name__ == "__main__":main()
