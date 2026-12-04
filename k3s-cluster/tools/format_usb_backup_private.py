"""Format the four user-cleared USB targets using a NAS-only identity ledger."""
import json
from pathlib import Path

from private_admin_input import read_request
import rollout_host_vpn as transport
import ssh_admin


LEDGER = r'''
import datetime,json,sys
sys.path.insert(0,'/usr/local/libexec/homelab-downloader')
from service_state import NASStore
p=json.load(sys.stdin)
with NASStore('/mnt/nas/Health/health-monitor','review/infrastructure/nas-backup') as store:
 plan=store.read_json('usb-plan-inspected.json')
 if p['action']=='load':
  print(json.dumps([d for d in plan['drives'] if d['host']==p['host']]))
 else:
  matches=[d for d in plan['drives'] if d['host']==p['host'] and d['expected_disk']['serial']==p['serial']]
  assert len(matches)==1
  matches[0].update(p['update'])
  matches[0]['updated_at']=datetime.datetime.now(datetime.timezone.utc).isoformat()
  plan['any_disk_formatted']=any(d.get('prepared',{}).get('formatted') is True for d in plan['drives'])
  store.write_json('usb-plan-inspected.json',plan)
  print(json.dumps({'ledger_updated':True}))
'''


def main():
    request = read_request()
    host = request['host']
    if host not in {'k3s-cp-01.home.arpa', 'k3s-worker-01.home.arpa'}:
        raise ValueError('Use an inspected USB backup host')
    hostname = host.split('.')[0]
    drives = transport.ssh_python('agent.home.arpa', LEDGER, {'action': 'load', 'host': hostname})
    if len(drives) != 2:
        raise ValueError('Expected exactly two inspected USB disks')
    code = (Path(__file__).parent / 'usb_backup_prepare.py').read_text()
    summaries = []
    for drive in drives:
        expected = drive['expected_disk']
        size_tb = round(expected['size'] / 10**12)
        disk_id = ('cp01-' if hostname == 'k3s-cp-01' else 'worker01-') + str(size_tb) + 'tb'
        if drive.get('prepared', {}).get('formatted') is True:
            summaries.append({'disk_id': disk_id, 'already_prepared': True})
            continue
        if drive.get('format_started') is True:
            raise RuntimeError('A partial preparation needs reviewed recovery, not another wipe')
        def ledger(update):
            return transport.ssh_python('agent.home.arpa', LEDGER, {
                'action': 'update', 'host': hostname, 'serial': expected['serial'], 'update': update})
        probe = ssh_admin.run(host, code, {'action': 'probe', 'expected': expected},
                              password=request.get('ssh_password'), timeout=90)
        transport.archive(host, 'usb-backup-before-format-' + disk_id, probe)
        if probe['returncode']:
            raise RuntimeError('USB pre-format identity check failed; NAS proof retained')
        proof = json.loads(probe['stdout'])
        ledger({'disk_id': disk_id, 'archived_probe': proof, 'format_started': True,
                'existing_contents_erase_authorized': True,
                'authorization_basis': 'User clarified all drives were wiped before attachment for NAS backups'})
        result = ssh_admin.run(host, code, {'action': 'format', 'expected': expected,
            'archived_probe': proof, 'nas_probe_archived': True, 'disk_id': disk_id},
            password=request.get('ssh_password'), timeout=360)
        transport.archive(host, 'usb-backup-formatted-' + disk_id, result)
        if result['returncode']:
            raise RuntimeError('USB preparation stopped; review the NAS receipt before recovery')
        prepared = json.loads(result['stdout'])
        ledger({'prepared': prepared, 'format_finished': True})
        summaries.append({'disk_id': disk_id, 'capacity_TB': size_tb,
                          'formatted': prepared['formatted'], 'mounted': prepared['mounted']})
    print(json.dumps({'host': hostname, 'drives': summaries}), flush=True)


if __name__ == '__main__': main()
