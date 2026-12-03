"""Read-only fleet verification using private stdin credentials; NAS evidence."""
from concurrent.futures import ThreadPoolExecutor
import json

from private_admin_input import read_request
import rollout_host_vpn as ctl
import ssh_admin


PROGRAM = r'''
import sys,json,socket,subprocess
sys.path.insert(0,'/usr/local/libexec/homelab-vpn');import vpn_runtime as v
p=json.load(sys.stdin);c=v.config()
gps={x[4][0] for x in socket.getaddrinfo('pi-gps.home.arpa',123)}
sources=v.run(['chronyc','-n','sources']).stdout.splitlines()
timers=v.run(['systemctl','list-units','--type=timer','--state=active','--no-legend','--no-pager']).stdout.splitlines()
r={'vpn':v.check_status(c),'clock_synchronized':'Normal' in v.run(['chronyc','tracking']).stdout,
 'gps_selected':any(line.split()[0]=='^*' and line.split()[1] in gps for line in sources if len(line.split())>1),
 'active_vpn_rollback_timers':sum('homelab-vpn' in line and ('rollback' in line or 'rpf-restore' in line) for line in timers)}
if p.get('cluster'):
 nodes=json.loads(v.run(['k3s','kubectl','--request-timeout=5s','get','nodes','-o','json']).stdout)['items']
 r['ready_count']=sum(any(x['type']=='Ready' and x['status']=='True' for x in n['status']['conditions']) for n in nodes)
 r['voter_count']=sum(any(x['type']=='EtcdIsVoter' and x['status']=='True' for x in n['status']['conditions']) for n in nodes)
print(json.dumps(r))
'''


def main():
    request=read_request()
    def inspect(item):
        result=ssh_admin.run(item['host'],PROGRAM,{'cluster':item.get('cluster',False)},
                            password=item.get('ssh_password'),timeout=45)
        ctl.archive(item['host'],'fleet-final-verification',result)
        if result['returncode']:
            raise RuntimeError('Fleet verification failed; NAS receipt retained')
        return json.loads(result['stdout'])
    with ThreadPoolExecutor(max_workers=3) as pool:
        records=list(pool.map(inspect,request['hosts']))
    print(json.dumps({'host_count':len(records),
      'healthy_required_vpns':sum(r['vpn']['healthy'] and r['vpn']['guard_enforced'] and not r['vpn']['direct_fallback'] for r in records),
      'synchronized_clocks':sum(r['clock_synchronized'] for r in records),
      'gps_selected_hosts':sum(r['gps_selected'] for r in records),
      'active_vpn_rollback_timers':sum(r['active_vpn_rollback_timers'] for r in records),
      'ready_nodes':next(r['ready_count'] for r in records if 'ready_count' in r),
      'voters':next(r['voter_count'] for r in records if 'voter_count' in r)}),flush=True)


if __name__=='__main__':
    main()
