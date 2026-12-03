"""Root read-only inspection for a guard blocked by missing firewall tools."""
import json
from pathlib import Path
import shutil
import subprocess


def main():
    candidates = []
    for folder in [Path('/var/lib/rancher/k3s/data/current/bin'),
                   Path('/var/lib/rancher/k3s/data/current/bin/aux')]:
        if folder.is_dir():
            for path in folder.glob('*tables*'):
                if path.name in {'iptables', 'iptables-nft', 'iptables-legacy'} and path.is_file():
                    result = subprocess.run([str(path), '--version'], capture_output=True, text=True, timeout=5)
                    candidates.append({'name':path.name, 'works':result.returncode==0,
                                       'nft_backend':'nf_tables' in result.stdout,
                                       'legacy_backend':'legacy' in result.stdout})
    lines = subprocess.run(['journalctl','-u','homelab-vpn-guard.service','-n','40','--no-pager','-o','json'],capture_output=True,text=True).stdout.splitlines()
    messages = [json.loads(line).get('MESSAGE','') for line in lines]
    print(json.dumps({'native_iptables_available':shutil.which('iptables') is not None,
                      'missing_iptables_error':any('FileNotFoundError' in m and 'iptables' in m for m in messages),
                      'bundled_candidates':candidates}))


if __name__ == '__main__':
    main()
