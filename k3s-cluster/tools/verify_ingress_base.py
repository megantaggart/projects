"""Read-only MetalLB base/readiness and six directed memberlist TCP probes.

Private PTY stdin provides the existing controller SSH authentication. Peer IPs
come from the prepared NAS records; raw objects/results return to NAS only.
"""
import ipaddress
import json
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

from private_admin_input import read_request
import rollout_host_vpn as transport
import ssh_admin


PROGRAM = r'''
import json,re,subprocess
def get(resource,namespace=True):
 args=['k3s','kubectl','get',resource]
 if namespace:args+=['-n','metallb-system']
 result=subprocess.run(args+['-o','json'],capture_output=True,text=True,timeout=30)
 if result.returncode:raise RuntimeError('Ingress read-only inspection failed')
 return json.loads(result.stdout)
objects={key:get(resource,namespace) for key,resource,namespace in
 [('deployments','deployments',True),('daemonsets','daemonsets',True),('pods','pods',True),
  ('nodes','nodes',False),('pools','ipaddresspools.metallb.io',True),('advertisements','l2advertisements.metallb.io',True)]}
controller=next(item for item in objects['deployments']['items'] if item['metadata']['name']=='controller')
speaker=next(item for item in objects['daemonsets']['items'] if item['metadata']['name']=='speaker')
poditems=objects['pods']['items']
speakers=[item for item in poditems if any(c['name']=='speaker' for c in item['spec']['containers'])]
nodes={item['metadata']['name']:item for item in objects['nodes']['items']}
images=[c['image'] for item in [controller,speaker] for c in item['spec']['template']['spec']['containers']]
summary={'controller_one_ready':controller['spec'].get('replicas',1)==1 and controller['status'].get('readyReplicas',0)==1,
 'speakers_three_ready':speaker['status'].get('desiredNumberScheduled')==3 and speaker['status'].get('numberReady')==3,
 'speaker_three_distinct_cpu_hosts':len(speakers)==3 and len({item['spec']['nodeName'] for item in speakers})==3
 and all(nodes[item['spec']['nodeName']]['metadata']['labels'].get('homelab.local/workloads')=='enabled' for item in speakers),
 'digest_pinned_images':all(re.fullmatch(r'quay.io/metallb/[a-z-]+@sha256:[0-9a-f]{64}',image) for image in images),
 'native_no_frr':not any('frr' in c['name'].lower() or 'frr' in c['image'].lower() for item in [controller,speaker] for c in item['spec']['template']['spec']['containers']),
 'no_address_pools':not objects['pools']['items'], 'no_l2_advertisements':not objects['advertisements']['items']}
print(json.dumps({'summary':summary,'objects':objects}))
'''

PEER_SOURCE = r'''
import json,sys,os
p=json.load(sys.stdin);ns={'__name__':'nas_read'};exec(p['helper'],ns);out={}
for host in p['hosts']:
 node=host.split('.')[0]
 if not node.replace('-','').isalnum():raise ValueError('Invalid inspected node')
 fd=ns['open_destination']('/mnt/nas/Health/health-monitor',['review','infrastructure','vpn',node])
 try:
  names=sorted(name for name in os.listdir(fd) if name.startswith('ingress-host-prepare-') and name.endswith('.json'))
  with os.fdopen(os.open(names[-1],os.O_RDONLY|os.O_NOFOLLOW,dir_fd=fd)) as stream:result=json.load(stream)
  if result['returncode']:raise RuntimeError('Prepared host receipt failed')
  out[host]=json.loads(result['stdout'])['bind_ip']
 finally:os.close(fd)
print(json.dumps(out))
'''

PEER_PROBE = r'''
import json,sys,socket
p=json.load(sys.stdin);out=[]
for address in p['peers']:
 try:
  with socket.create_connection((address,7946),timeout=4):pass
  out.append({'peer':address,'tcp_connected':True})
 except OSError as error:out.append({'peer':address,'tcp_connected':False,'error_type':type(error).__name__})
print(json.dumps(out))
'''


def main():
    request = read_request()
    hosts = request["hosts"]
    if len(hosts) != 3 or len(set(hosts)) != 3:
        raise ValueError("Three distinct prepared CPU hosts are required")
    addresses = transport.ssh_python("agent.home.arpa", PEER_SOURCE,
        {"hosts": hosts, "helper": (Path(__file__).parent / "backup_k3s.py").read_text()})
    if any(not ipaddress.IPv4Address(value).is_private for value in addresses.values()):
        raise ValueError("Expected prepared private peer addresses")
    result = ssh_admin.run(request["controller"], PROGRAM,
                           password=request.get("ssh_password"), timeout=140)
    transport.archive(request["controller"], "ingress-base-verification", result)
    if result["returncode"]:
        raise RuntimeError("Ingress inspection failed; NAS evidence retained")
    record = json.loads(result["stdout"])
    def probe(host):
        peers = [value for other, value in addresses.items() if other != host]
        return {"host": host, "checks": transport.ssh_python(host, PEER_PROBE, {"peers": peers}, timeout=30)}
    with ThreadPoolExecutor(max_workers=3) as pool:
        peers = list(pool.map(probe, hosts))
    transport.archive(request["controller"], "ingress-peer-verification", {"peers": peers})
    checks = [item for source in peers for item in source["checks"]]
    print(json.dumps({**record["summary"], "directed_tcp_checks": len(checks),
                      "directed_tcp_passed": sum(item["tcp_connected"] for item in checks)}), flush=True)


if __name__ == "__main__":
    main()
