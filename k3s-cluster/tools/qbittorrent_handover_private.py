"""Private controller for coordinated downloader host and API operations."""
import datetime
import json
from pathlib import Path

from private_admin_input import read_request
from rollout_host_vpn import ssh_python
import ssh_admin

ARCHIVE = '''import json,sys,os
p=json.load(sys.stdin);ns={'__name__':'nas'};exec(p['helper'],ns)
fd=ns['open_destination'](p['nas_root'],['review','infrastructure','qbittorrent'])
try:ns['atomic_write'](fd,p['name'],[json.dumps(p['record'],indent=2).encode()])
finally:os.close(fd)
print(json.dumps({'archived':True}))
'''

READ = '''import json,sys,os
p=json.load(sys.stdin);ns={'__name__':'nas'};exec(p['helper'],ns)
fd=ns['open_destination'](p['nas_root'],['review','infrastructure','qbittorrent'])
def read(name):
 with os.fdopen(os.open(name,os.O_RDONLY|os.O_NOFOLLOW,dir_fd=fd)) as source:return json.load(source)
try:
 plan=read('migration-plan.json');manifest=read('candidate-inactive.json')
 if 'deployment_uid' not in plan:
  stages=sorted(name for name in os.listdir(fd) if name.startswith('candidate-stage-'))
  stage=read(stages[-1]);assert stage['returncode']==0
  plan['deployment_uid']=json.loads(stage['stdout'])['actual_deployment']['metadata']['uid']
  ns['atomic_write'](fd,'migration-plan.json',[json.dumps(plan,indent=2).encode()])
 wrapper=read('candidate-host-wrapper.json')
 out={'manifest':manifest,'expected_deployment_uid':plan['deployment_uid'],'owner_generation':plan['owner_generation'],
      'expected_wrapper_path':wrapper['candidate_path'],'expected_wrapper_sha256':wrapper['candidate_sha256']}
 if p['action']=='activate':
  out['source_proof']=read('source-stop-proof.json')
  out['host_guard_proof']=read('host-double-pod-guard-acceptance.json')
finally:os.close(fd)
print(json.dumps(out))
'''

def main():
    p = read_request();tools = Path(__file__).parent
    payload = {"action": p["action"], "nas_root": p["nas_root"], "probe": (tools / "qbittorrent_local_probe.py").read_text(),
               "sources": {name: (tools / name).read_text() for name in
                           ("backup_k3s.py", "service_migration_backup.py", "service_state.py", "qbittorrent_state.py")}}
    if p['action']=='allow-canonical-vip':payload['vip_ip']=p['vip_ip']
    program = (tools / "qbittorrent_handover_host.py").read_text()
    if p.get("scope") == "cluster":
        payload = {"action": p["action"], **ssh_python("agent.home.arpa", READ,
                   {"helper": payload["sources"]["backup_k3s.py"], "nas_root": p["nas_root"], "action": p["action"]})}
        payload["known_pod_uids"] = p.get("known_pod_uids", [])
        program = (tools / "qbittorrent_cluster_action.py").read_text()
    result = ssh_admin.run(p["host"], program, payload,
                           password=p.get("ssh_password"), timeout=2000 if p["action"] in {"stop-source", "stop-candidate"} else 300)
    helper = (tools / "backup_k3s.py").read_text()
    ssh_python("agent.home.arpa", ARCHIVE, {"helper": helper, "nas_root": p["nas_root"],
               "name": "handover-" + p["action"] + "-" + datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ") + ".json", "record": result})
    if result["returncode"]:raise RuntimeError("Downloader handover action failed; NAS receipt retained")
    report = json.loads(result["stdout"])
    if "api_zero_proof" in report:
        ssh_python("agent.home.arpa", ARCHIVE, {"helper": helper, "nas_root": p["nas_root"],
                   "name": "candidate-zero-proof.json", "record": report["api_zero_proof"]})
    if p["action"] == "activate":
        ssh_python("agent.home.arpa", ARCHIVE, {"helper": helper, "nas_root": p["nas_root"],
                   "name": "candidate-activation.json", "record": report})
        print(json.dumps({"candidate_ready": report["candidate_ready"], "pods": report["pods"]}), flush=True)
    elif "api_zero_proof" in report:
        print(json.dumps({"api_ready": True, "desired_replicas": 0, "pods_deleted": True}), flush=True)
    else:print(json.dumps(report), flush=True)

if __name__ == "__main__":main()
