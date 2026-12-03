"""Read-only LAN ingress inventory; private details are archived on NAS only.

Launch under WSL in a PTY. The request supplies already-authorised SSH hosts and
optional sudo passwords through no-echo stdin. No credentials are discovered.
"""
import json
from concurrent.futures import ThreadPoolExecutor

from private_admin_input import read_request
import rollout_host_vpn
import ssh_admin


PROGRAM = r'''
import json, pathlib, shutil, socket, subprocess
def run(args):
    p=subprocess.run(args,capture_output=True,text=True,timeout=20)
    return {'code':p.returncode,'stdout':p.stdout,'stderr':p.stderr}
out={'hostname':socket.gethostname(),
 'addresses':run(['ip','-j','-4','address','show']),
 'routes':run(['ip','-j','-4','route','show','table','main']),
 'listeners':run(['ss','-lntup']),
 'ufw':run(['ufw','status','numbered']) if shutil.which('ufw') else None,
 'tools':{x:bool(shutil.which(x)) for x in ['helm','arping','nft','iptables']},
 'keepalived_installed':bool(shutil.which('keepalived')),
 'k3s_config':None}
p=pathlib.Path('/etc/rancher/k3s/config.yaml')
if p.exists():
    # Do not read tokens, credential files, arbitrary pod specs or application data.
    text=p.read_text()
    try:
        config=json.loads(text)
        out['k3s_config']={k:config.get(k) for k in
            ['node-name','node-ip','flannel-iface','disable','kube-proxy-arg']}
    except ValueError:
        out['k3s_config']={'json_config':False}
if pathlib.Path('/var/lib/rancher/k3s/server').exists():
    out['nodes']=run(['k3s','kubectl','get','nodes','-o','json'])
    out['services']=run(['k3s','kubectl','get','services','-A','-o','json'])
    out['networkpolicies']=run(['k3s','kubectl','get','networkpolicies','-A','-o','json'])
    out['daemonsets']=run(['k3s','kubectl','get','daemonsets','-A','-o','json'])
print(json.dumps(out))
'''


def main():
    request = read_request()
    def inspect(item):
        result = ssh_admin.run(item['host'], PROGRAM,
                               password=item.get('ssh_password'), timeout=140)
        rollout_host_vpn.archive(item['host'], 'ingress-preflight', result)
        if result['returncode']:
            raise RuntimeError('Ingress inspection failed; details retained on NAS')
        record=json.loads(result['stdout'])
        addresses=json.loads(record['addresses']['stdout'])
        up=[a for a in addresses if a.get('operstate')=='UP'
            and not a['ifname'].startswith(('lo','tun','docker','br-','cni','veth','flannel','hvupd'))]
        return {'lan_interfaces_up':len(up), 'tools':record['tools'],
                'keepalived_installed':record['keepalived_installed'],
                'cluster_inventory':record.get('nodes',{}).get('code')==0}
    with ThreadPoolExecutor(max_workers=3) as pool:
        outcomes=list(pool.map(inspect,request['hosts']))
    print(json.dumps({'inspected_hosts':len(outcomes),'results':outcomes}),flush=True)


if __name__=='__main__':
    main()
