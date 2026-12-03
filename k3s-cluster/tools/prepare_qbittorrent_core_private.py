"""Refresh exact controller fencing then prepare the CORE2 NAS restore privately."""
import datetime
import json
from pathlib import Path
from private_admin_input import read_request
from qbittorrent_handover_private import ARCHIVE,READ
from rollout_host_vpn import ssh_python
import ssh_admin
def main():
 p=read_request();tools=Path(__file__).parent;helper=(tools/'backup_k3s.py').read_text()
 def archive(name,value):return ssh_python('agent.home.arpa',ARCHIVE,{'helper':helper,'nas_root':p['nas_root'],'name':name,'record':value})
 context=ssh_python('agent.home.arpa',READ,{'helper':helper,'nas_root':p['nas_root'],'action':'assert-zero'})
 result=ssh_admin.run(p['controller'],(tools/'qbittorrent_cluster_action.py').read_text(),{'action':'assert-zero',**context},password=p['controller_password'],timeout=150)
 archive('core2-zero-controller.json',result)
 if result['returncode']:raise RuntimeError('Core controller fencing failed')
 archive('candidate-zero-proof.json',json.loads(result['stdout'])['api_zero_proof'])
 result=ssh_admin.run(p['host'],(tools/'prepare_qbittorrent_core.py').read_text(),{'nas_root':p['nas_root'],'renderer':(tools/'service_migration_qbittorrent.py').read_text()},password=p['ssh_password'],timeout=280)
 archive('core2-preparation-'+datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'.json',result)
 if result['returncode']:raise RuntimeError('Core preparation failed; protected NAS evidence retained')
 print(result['stdout'])
if __name__=='__main__':main()
