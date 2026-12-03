"""Own the tested CoreDNS ConfigMap on all voters without replacing DNS pods."""
import hashlib
import json
from pathlib import Path
import sys

from private_admin_input import read_request
import rollout_host_vpn as ctl
import ssh_admin
import k3s_node


SNAPSHOT = r'''
import json
from pathlib import Path
folder=Path('/var/lib/rancher/k3s/server/manifests')
assert (folder/'coredns.yaml').is_file()
out={}
for name in ['coredns.yaml','coredns.yaml.skip','homelab-coredns-config.yaml']:
 path=folder/name;assert not path.is_symlink()
 out[name]={'exists':path.exists(),'text':path.read_text() if path.exists() else None}
print(json.dumps(out))
'''

CURRENT = r'''
import json,subprocess,hashlib
k=['k3s','kubectl','-n','kube-system']
cm=json.loads(subprocess.run(k+['get','configmap','coredns','-o','json'],capture_output=True,text=True,check=True).stdout)
resources={}
for kind,name in [('deployment','coredns'),('hpa','coredns-ha'),('pdb','coredns-ha')]:
 doc=json.loads(subprocess.run(k+['get',kind,name,'-o','json'],capture_output=True,text=True,check=True).stdout)
 resources[kind]=hashlib.sha256(json.dumps(doc['spec'],sort_keys=True).encode()).hexdigest()
manifest={'apiVersion':'v1','kind':'ConfigMap','metadata':{'name':'coredns','namespace':'kube-system'},'data':{'Corefile':cm['data']['Corefile']}}
print(json.dumps({'manifest':manifest,'resource_spec_hashes':resources}))
'''

WRITE = r'''
import json,sys,os,hashlib
from pathlib import Path
p=json.load(sys.stdin);folder=Path('/var/lib/rancher/k3s/server/manifests')
path=folder/p['name'];assert p['name'] in ['coredns.yaml.skip','homelab-coredns-config.yaml'] and not path.is_symlink()
if path.exists():
 assert path.read_text()==p['content'],'Existing unmanaged addon content requires review'
else:
 temporary=folder.parent/('.'+path.name+'.pending')
 with temporary.open('w') as f:
  os.fchmod(f.fileno(),0o600);f.write(p['content']);f.flush();os.fsync(f.fileno())
 temporary.replace(path)
print(json.dumps({'written':True,'sha256':hashlib.sha256(path.read_bytes()).hexdigest()}))
'''


def main():
    request=read_request();servers=request['servers'];assert len(servers)==3
    root=servers[0]
    current=ssh_admin.run(root['host'],CURRENT,password=root.get('ssh_password'),timeout=35)
    ctl.archive(root['host'],'dns-persistence-before-resources',current)
    assert current['returncode']==0
    before=json.loads(current['stdout']);manifest=k3s_node.managed_coredns_content(before['manifest'],'server')
    # All original files are archived before creating any skip/managed file.
    for server in servers:
        snapshot=ssh_admin.run(server['host'],SNAPSHOT,password=server.get('ssh_password'),timeout=25)
        ctl.archive(server['host'],'dns-persistence-before-files',snapshot)
        assert snapshot['returncode']==0
    for server in servers:
        result=ssh_admin.run(server['host'],WRITE,{'name':'coredns.yaml.skip','content':''},password=server.get('ssh_password'),timeout=25)
        ctl.archive(server['host'],'dns-persistence-skip',result);assert result['returncode']==0
    hashes=[]
    for server in servers:
        result=ssh_admin.run(server['host'],WRITE,{'name':'homelab-coredns-config.yaml','content':manifest},password=server.get('ssh_password'),timeout=25)
        ctl.archive(server['host'],'dns-persistence-managed-addon',result);assert result['returncode']==0
        hashes.append(json.loads(result['stdout'])['sha256'])
    after=ssh_admin.run(root['host'],CURRENT,password=root.get('ssh_password'),timeout=35)
    ctl.archive(root['host'],'dns-persistence-after-resources',after);assert after['returncode']==0
    actual=json.loads(after['stdout']);preserved=actual['resource_spec_hashes']==before['resource_spec_hashes']
    assert preserved and len(set(hashes))==1
    print(json.dumps({'three_server_skip_files':True,'managed_addons_identical':True,
                      'deployment_hpa_pdb_specs_unchanged':preserved}),flush=True)


if __name__=='__main__':main()
