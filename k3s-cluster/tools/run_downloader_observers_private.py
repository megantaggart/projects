"""Switch one observer using the accepted canonical NAS ingress metadata."""
import json
from pathlib import Path
from private_admin_input import read_request
import rollout_host_vpn
import ssh_admin


def main():
    request=read_request()
    if request.get('endpoint_accepted') is not True:
        raise ValueError('Parent external acceptance is required')
    program="""import sys,json
sys.path.insert(0,'/usr/local/libexec/homelab-downloader')
from service_state import NASStore
with NASStore('/mnt/nas/Health/health-monitor','review/infrastructure/ingress') as store:
 config=store.read_json('current.json')['config']
 matches=[item for item in config['services'] if item['namespace']=='homelab-downloads']
 assert len(matches)==1
 item=matches[0]
 print(json.dumps({'url':'http://'+item['address']+':'+str(item['port'])+'/api/v2/app/version'}))
"""
    metadata=rollout_host_vpn.ssh_python('agent.home.arpa',program)
    settings={'url':metadata['url'],'endpoint_accepted':True}
    if 'known_lan_authentication_bypass' in request:
        settings['known_lan_authentication_bypass']=request['known_lan_authentication_bypass']
    result=ssh_admin.run(request['host'],(Path(__file__).parent/'switch_availability_frontend.py').read_text(),
        settings,password=request.get('ssh_password'),timeout=150)
    rollout_host_vpn.archive(request['host'],'downloader-observer-vip-switch',result)
    if result['returncode']:
        print(json.dumps({'observer_switched':False,'private_diagnostic_on_nas':True}));raise SystemExit(2)
    value=json.loads(result['stdout'])
    print(json.dumps({'observer_switched':True,'root_http_status':value['observer_root_status'],
        'api_http_status':value['observer_http_status'],'app_available':value['receipts']['frontend_qbittorrent']['healthy'],
        'node_origin_authentication_healthy':value['receipts']['qbittorrent_authentication']['healthy'],
        'timer_restored':value['timer_restored']}),flush=True)


if __name__=='__main__':main()
