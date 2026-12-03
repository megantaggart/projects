"""Private-PTY controller; no password in shell source, argv or local records."""
import json
from pathlib import Path

from private_admin_input import read_request
import rollout_host_vpn
import ssh_admin


def main():
    request = read_request()
    tools = Path(__file__).resolve().parent
    result = ssh_admin.run(request['host'], (tools / 'qbittorrent_transfer_host.py').read_text(),
        {'nas_root': request['nas_root'], 'candidate_accepted': request.get('candidate_accepted') is True,
         'probe_source': (tools / 'qbittorrent_legal_transfer.py').read_text()},
        password=request.get('ssh_password'), timeout=500)
    rollout_host_vpn.archive(request['host'], 'legal-transfer-private-controller', result)
    try:
        summary = json.loads(result['stdout'])
    except ValueError:
        summary = {'accepted': False, 'controller_failed': True}
    # Host output is already restricted to counts/booleans/fixed refusal codes.
    print(json.dumps(summary), flush=True)
    if result['returncode'] or summary.get('accepted') is not True:
        raise SystemExit(2)


if __name__ == '__main__': main()
