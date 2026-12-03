"""Controlled L2-announcer withdrawal with independent root label restoration.

Run under WSL using private PTY stdin. HTTP sampling occurs on that workstation,
not a cluster host. Only status codes from healthz/operational wall are retained.
No host, K3s process, workload, VPN or Docker container is stopped.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import datetime
import ipaddress
import json
from pathlib import Path
import subprocess
import threading
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
import uuid

from private_admin_input import read_request
from rollout_host_vpn import ssh_python
import ssh_admin


REMOTE = r'''
import json,os,pathlib,re,subprocess,sys,time
p=json.load(sys.stdin);key='node.kubernetes.io/exclude-from-external-load-balancers'
def kubectl(args,data=None):
 r=subprocess.run(['k3s','kubectl',*args],input=data,capture_output=True,text=True,timeout=40)
 if r.returncode:raise RuntimeError('Ingress acceptance Kubernetes operation failed')
 return r.stdout
def get(args):return json.loads(kubectl(['get',*args,'-o','json']))
def snapshot():
 nodes=get(['nodes'])['items'];services=get(['services','-A'])['items']
 slices=get(['endpointslices.discovery.k8s.io','-A'])['items']
 statuses=get(['servicel2statuses.metallb.io','-n','metallb-system'])['items']
 speakers=get(['pods','-n','metallb-system'])['items']
 ready_speakers={x['spec']['nodeName'] for x in speakers if any(c['name']=='speaker' for c in x['spec']['containers'])
  and any(c['type']=='Ready' and c['status']=='True' for c in x['status'].get('conditions',[]))}
 selected={};outnodes={}
 for x in nodes:
  name=x['metadata']['name'];labels=x['metadata']['labels'];ready=any(c['type']=='Ready' and c['status']=='True' for c in x['status']['conditions'])
  outnodes[name]={'labels':labels,'ready':ready,'speaker_ready':name in ready_speakers}
 for role,target in p['services'].items():
  matches=[x for x in services if target['ip'] in [a.get('ip') for a in x.get('status',{}).get('loadBalancer',{}).get('ingress',[])]]
  if len(matches)!=1:raise RuntimeError('Expected exactly one allocated service for each acceptance VIP')
  service=matches[0];ns=service['metadata']['namespace'];name=service['metadata']['name']
  endpoints=[e for s in slices if s['metadata']['namespace']==ns and s['metadata']['labels'].get('kubernetes.io/service-name')==name for e in s['endpoints']]
  ready={e['nodeName'] for e in endpoints if e.get('nodeName') and e.get('conditions',{}).get('ready') is not False and not e.get('conditions',{}).get('terminating')}
  eligible={n for n in ready if n in outnodes and outnodes[n]['ready'] and outnodes[n]['speaker_ready']
   and outnodes[n]['labels'].get('homelab.local/ingress')=='enabled' and outnodes[n]['labels'].get('homelab.local/workloads')=='enabled' and key not in outnodes[n]['labels']}
  announcing={x.get('status',{}).get('node') for x in statuses if x.get('status',{}).get('serviceName')==name and x.get('status',{}).get('serviceNamespace')==ns}
  announcing.discard(None)
  selected[role]={'namespace':ns,'name':name,'spec':service['spec'],'local_ready_nodes':sorted(ready),
   'eligible_ready_nodes':sorted(eligible),'announcing_nodes':sorted(announcing),'endpoints':endpoints}
 return {'nodes':outnodes,'services':selected,'timestamp':time.time()}
action=p['action']
if action=='snapshot':out=snapshot()
elif action=='enable-cp01':
 node=get(['node','k3s-cp-01']);labels=node['metadata']['labels']
 assert labels.get('homelab.local/ingress')=='enabled' and labels.get('homelab.local/workloads')=='enabled'
 before=labels.get(key);present=key in labels
 if present:kubectl(['label','node','k3s-cp-01',key+'-'])
 out={'removed_default_exclusion':present,'old_value':before,'snapshot':snapshot()}
elif action=='arm':
 node=p['node'];token=p['token'];assert re.fullmatch(r'k3s-[a-z0-9-]+',node) and re.fullmatch(r'test-[0-9a-f]{16}',token)
 labels=get(['node',node])['metadata']['labels'];assert key not in labels
 assert labels.get('homelab.local/ingress')=='enabled' and labels.get('homelab.local/workloads')=='enabled'
 root=pathlib.Path('/run/homelab-ingress-acceptance');root.mkdir(mode=0o700,exist_ok=True)
 path=root/(token+'.py');unit='homelab-ingress-label-restore-'+token
 script="import json,subprocess\nnode="+repr(node)+"\nkey="+repr(key)+"\ntoken="+repr(token)+"\n"
 script+="r=subprocess.run(['k3s','kubectl','get','node',node,'-o','json'],capture_output=True,text=True,timeout=30)\nassert r.returncode==0\nlabels=json.loads(r.stdout)['metadata']['labels']\n"
 script+="if labels.get(key)==token:\n r=subprocess.run(['k3s','kubectl','label','node',node,key+'-'],capture_output=True,text=True,timeout=30)\n assert r.returncode==0\nelse:\n assert key not in labels\n"
 fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
 with os.fdopen(fd,'w') as output:output.write(script);output.flush();os.fsync(output.fileno())
 r=subprocess.run(['systemd-run','--unit='+unit,'--on-active=180s','--timer-property=AccuracySec=1s','/usr/bin/python3',str(path)],capture_output=True,text=True,timeout=20)
 assert r.returncode==0
 active=subprocess.run(['systemctl','is-active','--quiet',unit+'.timer']).returncode==0
 assert active;out={'timer_active':True,'unit':unit,'node':node,'token':token}
elif action=='withdraw':
 node=p['node'];token=p['token'];unit='homelab-ingress-label-restore-'+token
 assert subprocess.run(['systemctl','is-active','--quiet',unit+'.timer']).returncode==0
 labels=get(['node',node])['metadata']['labels'];assert key not in labels
 kubectl(['label','node',node,key+'='+token])
 out={'withdrawn':get(['node',node])['metadata']['labels'].get(key)==token,'timestamp':time.time()}
elif action=='restore':
 node=p['node'];token=p['token'];assert re.fullmatch(r'test-[0-9a-f]{16}',token)
 unit='homelab-ingress-label-restore-'+token;path=pathlib.Path('/run/homelab-ingress-acceptance')/(token+'.py')
 result=subprocess.run(['/usr/bin/python3',str(path)],capture_output=True,text=True,timeout=50)
 assert result.returncode==0 and key not in get(['node',node])['metadata']['labels']
 subprocess.run(['systemctl','stop',unit+'.timer',unit+'.service'],capture_output=True,text=True,timeout=20)
 inactive=subprocess.run(['systemctl','is-active','--quiet',unit+'.timer']).returncode!=0
 assert inactive;path.unlink();out={'restored':True,'timer_inactive':True,'timestamp':time.time()}
else:raise ValueError('Unknown bounded ingress acceptance action')
print(json.dumps(out))
'''

ARCHIVE = r'''
import json,sys,os
p=json.load(sys.stdin);ns={'__name__':'nas_archive'};exec(p['helper'],ns)
fd=ns['open_destination'](p['nas_root'],['review','infrastructure','ingress','acceptance'])
try:ns['atomic_write'](fd,p['name'],[json.dumps(p['record'],indent=2).encode()])
finally:os.close(fd)
print(json.dumps({'archived':True}))
'''


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def status_sample(url):
    started = time.monotonic()
    try:
        with build_opener(ProxyHandler({}), NoRedirect()).open(Request(url, method="GET"), timeout=1.5) as response:
            code = response.status  # deliberately never read a response body
        return {"timestamp": time.time(), "code": code, "elapsed": time.monotonic() - started}
    except HTTPError as error:
        return {"timestamp": time.time(), "code": error.code, "elapsed": time.monotonic() - started}
    except OSError as error:
        return {"timestamp": time.time(), "code": 0, "error_type": type(error).__name__, "elapsed": time.monotonic() - started}


def windows_neighbors(addresses):
    quoted = ",".join("'" + str(ipaddress.IPv4Address(value)) + "'" for value in addresses)
    script = "Get-NetNeighbor -AddressFamily IPv4 -IPAddress " + quoted + " -ErrorAction SilentlyContinue | Select-Object IPAddress,LinkLayerAddress,State,InterfaceIndex | ConvertTo-Json -Compress"
    result = subprocess.run(["/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe", "-NoProfile", "-Command", script], capture_output=True, text=True, timeout=12)
    if result.returncode or not result.stdout.strip():
        return []
    value = json.loads(result.stdout)
    return value if isinstance(value, list) else [value]


def neighbor_macs(entries, address):
    return {item["LinkLayerAddress"].replace("-", ":").lower() for item in entries
            if item.get("IPAddress") == address and item.get("LinkLayerAddress")
            and item["LinkLayerAddress"].replace("-", "").replace(":", "") not in {"000000000000", "ffffffffffff"}}


def main():
    request = read_request()
    services = request["services"]
    if set(services) != {"health", "alarms"}:
        raise ValueError("Only the two agreed read-only service probes are accepted")
    for role, service in services.items():
        parsed = urlsplit(service["url"])
        expected = "/healthz" if role == "health" else "/api/status"
        if parsed.scheme != "http" or parsed.path != expected or parsed.query or parsed.username or parsed.password or parsed.hostname != service["ip"]:
            raise ValueError("Expected fixed unauthenticated operational endpoints")
        ipaddress.IPv4Address(service["ip"])
    helper = (Path(__file__).parent / "backup_k3s.py").read_text()
    run_id = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    evidence = {"started_at": time.time(), "cycles": [], "http_payloads_read": False, "host_processes_stopped": False}
    def archive(name, record):
        ssh_python("agent.home.arpa", ARCHIVE, {"helper": helper, "nas_root": request["nas_root"],
                   "name": run_id + "-" + name + ".json", "record": record})
    def remote(action, **extra):
        result = ssh_admin.run(request["controller"], REMOTE, {"action": action, "services": services, **extra},
                               password=request.get("ssh_password"), timeout=160)
        archive("action-" + action + "-" + uuid.uuid4().hex[:6], result)
        if result["returncode"]:
            raise RuntimeError("Ingress acceptance action failed; private evidence retained")
        return json.loads(result["stdout"])
    before = remote("snapshot")
    evidence["original"] = before
    exclude = "node.kubernetes.io/exclude-from-external-load-balancers"
    if exclude in before["nodes"]["k3s-cp-01"]["labels"]:
        enabled = remote("enable-cp01")
        evidence["cp01_ingress_enable"] = enabled
        time.sleep(2)
        before = remote("snapshot")
    assert all(len(item["eligible_ready_nodes"]) >= 2 and len(item["announcing_nodes"]) == 1
               and item["spec"]["externalTrafficPolicy"] == "Local" for item in before["services"].values())
    archive("before", before)
    print(json.dumps({"phase": "preflight", "services_with_two_eligible_local_endpoints": 2}), flush=True)
    targets = sorted({item["announcing_nodes"][0] for item in before["services"].values()})
    for index, node in enumerate(targets):
        cycle = {"node": node, "samples": [], "before": remote("snapshot")}
        cycle["baseline"] = {role: status_sample(service["url"]) for role, service in services.items()}
        assert all(item["code"] == 200 for item in cycle["baseline"].values())
        cycle["neighbors_before"] = windows_neighbors([item["ip"] for item in services.values()])
        token = "test-" + uuid.uuid4().hex[:16]
        armed = False
        stop_samples = threading.Event()
        sample_phase = ["baseline"]
        sample_start_time = time.monotonic()
        def sample_continuously():
            with ThreadPoolExecutor(max_workers=2) as pool:
                while not stop_samples.is_set():
                    started = time.monotonic()
                    phase = sample_phase[0]
                    values = list(pool.map(status_sample, [item["url"] for item in services.values()]))
                    cycle["samples"].append({"phase": phase, "since_start": time.monotonic() - sample_start_time,
                                             "services": dict(zip(services, values))})
                    stop_samples.wait(max(0, 0.5 - (time.monotonic() - started)))
        sampler = None
        try:
            cycle["armed"] = remote("arm", node=node, token=token)
            armed = True
            sampler = threading.Thread(target=sample_continuously, daemon=True)
            sampler.start()
            time.sleep(3)
            start = time.monotonic()
            sample_phase[0] = "withdrawing"
            cycle["withdraw_call_started_at"] = time.time()
            cycle["withdrawal"] = remote("withdraw", node=node, token=token)
            assert cycle["withdrawal"]["withdrawn"]
            sample_phase[0] = "withdrawn"
            affected = [role for role, item in cycle["before"]["services"].items() if node in item["announcing_nodes"]]
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                neighbors = windows_neighbors([item["ip"] for item in services.values()])
                changed = {role: bool(neighbor_macs(cycle["neighbors_before"], services[role]["ip"]))
                           and bool(neighbor_macs(neighbors, services[role]["ip"]))
                           and neighbor_macs(cycle["neighbors_before"], services[role]["ip"]) != neighbor_macs(neighbors, services[role]["ip"])
                           for role in affected}
                if all(changed.values()):
                    cycle["arp_changed_within_seconds"] = time.monotonic() - start
                    cycle["neighbors_at_change"] = neighbors
                    break
                time.sleep(0.5)
            time.sleep(max(0, 25 - (time.monotonic() - start)))
            cycle["withdrawn_snapshot"] = remote("snapshot")
            cycle["neighbors_withdrawn"] = windows_neighbors([item["ip"] for item in services.values()])
            cycle["changed_announcers"] = {role: cycle["withdrawn_snapshot"]["services"][role]["announcing_nodes"] != cycle["before"]["services"][role]["announcing_nodes"]
                                           and node not in cycle["withdrawn_snapshot"]["services"][role]["announcing_nodes"]
                                           and len(cycle["withdrawn_snapshot"]["services"][role]["announcing_nodes"]) == 1 for role in affected}
            assert cycle["changed_announcers"] and all(cycle["changed_announcers"].values())
        finally:
            if armed:
                sample_phase[0] = "restoring"
                cycle["restoration"] = remote("restore", node=node, token=token)
                sample_phase[0] = "restored"
                time.sleep(4)
            stop_samples.set()
            if sampler is not None:
                sampler.join(timeout=10)
            evidence["cycles"].append(cycle)
            archive("cycle-" + str(index + 1), cycle)
        time.sleep(2)
        cycle["after"] = remote("snapshot")
        cycle["after_http"] = {role: status_sample(service["url"]) for role, service in services.items()}
        cycle["neighbors_after"] = windows_neighbors([item["ip"] for item in services.values()])
        assert all(item["code"] == 200 for item in cycle["after_http"].values())
        failures = sum(sample["services"][role]["code"] != 200 for sample in cycle["samples"] for role in services)
        print(json.dumps({"phase": "cycle-restored", "cycle": index + 1, "announcer_changed": True,
                          "http_samples": len(cycle["samples"]) * 2, "http_failures": failures,
                          "continuous_across_label_update": any(item["phase"] == "withdrawing" for item in cycle["samples"]),
                          "arp_mac_changed": "arp_changed_within_seconds" in cycle,
                          "arp_change_observed_within_seconds": round(cycle.get("arp_changed_within_seconds", 0), 3),
                          "independent_timer_cancelled_after_restore": True}), flush=True)
    after = remote("snapshot")
    evidence["final"] = after
    for node in ("k3s-cp-02", "k3s-cp-03"):
        assert evidence["original"]["nodes"][node]["labels"] == after["nodes"][node]["labels"]
    assert all(len(item["eligible_ready_nodes"]) >= 2 for item in after["services"].values())
    evidence["finished_at"] = time.time()
    archive("result", evidence)
    print(json.dumps({"phase": "complete", "withdrawal_cycles": len(evidence["cycles"]),
                      "both_services_recovered": True, "pi_labels_unchanged": True,
                      "host_or_application_processes_stopped": False, "clinical_payloads_read": False}), flush=True)


if __name__ == "__main__":
    main()
