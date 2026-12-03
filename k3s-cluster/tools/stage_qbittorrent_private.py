"""Server-validate/apply the approved ZERO-replica downloader candidate only.

Private settings are relayed in memory from NAS to the existing K3s controller.
No secret-file contents, kubeconfigs or application state are transferred.
"""
import datetime
import json
from pathlib import Path

from private_admin_input import read_request
from rollout_host_vpn import ssh_python
import ssh_admin


READ = r'''
import json,sys,os
p=json.load(sys.stdin);ns={'__name__':'nas_read'};exec(p['helper'],ns)
fd=ns['open_destination'](p['nas_root'],['review','infrastructure','qbittorrent'])
try:
 with os.fdopen(os.open('candidate-inactive.json',os.O_RDONLY|os.O_NOFOLLOW,dir_fd=fd)) as source:manifest=json.load(source)
finally:os.close(fd)
print(json.dumps(manifest))
'''

STAGE = r'''
import json,subprocess,sys
p=json.load(sys.stdin);manifest=p['manifest'];items=manifest['items']
assert {item['kind'] for item in items}=={'Namespace','Deployment','Service','NetworkPolicy'} and len(items)==4
namespace=next(item for item in items if item['kind']=='Namespace')
assert namespace['metadata']['name']=='homelab-downloads'
deployment=next(item for item in items if item['kind']=='Deployment')
assert deployment['metadata']['namespace']=='homelab-downloads' and deployment['metadata']['name']=='qbittorrent'
assert deployment['spec']['replicas']==0 and deployment['spec']['strategy']=={'type':'Recreate'}
pod=deployment['spec']['template']['spec']
assert not pod.get('hostNetwork') and pod['automountServiceAccountToken'] is False
expected={'qbittorrent','maintenance'} if deployment['spec']['template']['metadata']['annotations'].get('homelab.local/bundle-layout')=='core-with-search-service' else {'qbittorrent','maintenance','search-browser','search-tor'}
assert {item['name'] for item in pod['containers']}==expected and len(pod['containers'])==len(expected)
assert not pod.get('initContainers') and pod['dnsPolicy']=='ClusterFirst'
assert deployment['spec']['template']['metadata']['annotations']['homelab.local/internet-mode']=='host-double-vpn'
assert all(item['securityContext']['capabilities']=={'drop':['ALL']} for item in pod['containers'])
def run(args,data=None,check=True):
 result=subprocess.run(['k3s','kubectl',*args],input=data,capture_output=True,text=True,timeout=60)
 if check and result.returncode:raise RuntimeError('Downloader candidate API validation failed')
 return result
existing=run(['get','deployment','qbittorrent','-n','homelab-downloads','-o','json'],check=False)
if existing.returncode==0:assert json.loads(existing.stdout)['spec'].get('replicas',1)==0
else:assert 'NotFound' in existing.stderr
pods=run(['get','pods','-n','homelab-downloads','-l','app.kubernetes.io/name=qbittorrent','-o','json'])
assert not json.loads(pods.stdout)['items']
# Create only the namespace before server dry-run so namespace admission can be
# checked against the real target. There is still no Pod-producing controller.
run(['apply','-f','-'],json.dumps(namespace))
dryrun=run(['apply','--dry-run=server','--validate=strict','-f','-'],json.dumps(manifest))
applied=run(['apply','-f','-'],json.dumps(manifest))
actual=json.loads(run(['get','deployment','qbittorrent','-n','homelab-downloads','-o','json']).stdout)
pods=json.loads(run(['get','pods','-n','homelab-downloads','-l','app.kubernetes.io/name=qbittorrent','-o','json']).stdout)
assert actual['spec']['replicas']==0 and not pods['items']
print(json.dumps({'server_dry_run_passed':True,'candidate_applied':True,'replicas':0,'pods_started':0,
 'actual_deployment':actual,'dryrun_output':dryrun.stdout,'apply_output':applied.stdout}))
'''

ARCHIVE = r'''
import json,sys,os
p=json.load(sys.stdin);ns={'__name__':'nas_archive'};exec(p['helper'],ns)
fd=ns['open_destination'](p['nas_root'],['review','infrastructure','qbittorrent'])
try:ns['atomic_write'](fd,p['filename'],[json.dumps(p['record'],indent=2).encode()])
finally:os.close(fd)
print(json.dumps({'archived':True}))
'''


def main():
    request = read_request()
    helper = (Path(__file__).parent / "backup_k3s.py").read_text()
    manifest = ssh_python("agent.home.arpa", READ, {"helper": helper, "nas_root": request["nas_root"]})
    result = ssh_admin.run(request["controller"], STAGE, {"manifest": manifest},
                           password=request.get("ssh_password"), timeout=240)
    name = "candidate-stage-" + datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ") + ".json"
    ssh_python("agent.home.arpa", ARCHIVE, {"helper": helper, "nas_root": request["nas_root"],
                                          "filename": name, "record": result})
    if result["returncode"]:
        raise RuntimeError("Candidate staging failed; private NAS evidence retained")
    report = json.loads(result["stdout"])
    print(json.dumps({key: report[key] for key in
                      ("server_dry_run_passed", "candidate_applied", "replicas", "pods_started")}), flush=True)


if __name__ == "__main__":
    main()
