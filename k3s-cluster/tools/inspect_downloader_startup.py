"""Classify the mounted startup wrapper and candidate listeners without logs.

Run on the existing approved application host as root. No script source,
credential file or listener address is returned; detailed paths stay on NAS.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, '/usr/local/libexec/homelab-downloader')
from service_state import NASStore


def run(args):
    result = subprocess.run(args, capture_output=True, text=True, timeout=20)
    if result.returncode:
        raise RuntimeError('Downloader startup inspection failed')
    return result.stdout


p = json.load(sys.stdin)
with NASStore(p['nas_root'], 'review/infrastructure/qbittorrent') as store:
    plan = store.read_json('migration-plan.json')
    definition = next(item for item in plan['settings']['containers'] if item['role'] == 'qbittorrent')
    wrapper = Path(next(mount['source'] for mount in definition['mounts']
                        if mount['destination'] == '/app/start-qbittorrent.sh'))
    assert wrapper.resolve(strict=True) == wrapper and wrapper.is_file() and wrapper.stat().st_size < 65536
    source = wrapper.read_bytes()
    text = source.decode()
    result = {'references_tun0': 'tun0' in text,
              'has_wait_or_loop': bool(re.search(r'\b(?:while|until|sleep)\b', text)),
              'references_gluetun': 'gluetun' in text.lower(),
              'references_openvpn': 'openvpn' in text.lower(),
              'references_local_health_port': any(':' + str(port) in text for port in (8000, 9999)),
              'uses_curl': bool(re.search(r'\bcurl\b', text)),
              'uses_wget': bool(re.search(r'\bwget\b', text)),
              'uses_getent': bool(re.search(r'\bgetent\b', text)),
              'invokes_qbittorrent': 'qbittorrent' in text,
              'qbittorrent_within_loop': bool(re.search(r'\bwhile\b[\s\S]*?qbittorrent', text)),
              'candidate_present': False, 'webui_listening': False,
              'qbittorrent_process_present': False, 'sleep_process_present': False}
    loop_headers = [line for line in text.splitlines() if re.search(r'\b(?:while|until)\b', line)]
    result['local_http_wait'] = any(('127.0.0.1' in line or 'localhost' in line)
                                  and ('curl' in line or 'wget' in line) for line in loop_headers)
    containers = json.loads(run(['k3s', 'crictl', 'ps', '-o', 'json']))['containers']
    selected = [item for item in containers if item.get('labels', {}).get('io.kubernetes.pod.namespace') == 'homelab-downloads'
                and item['metadata']['name'] == 'qbittorrent']
    assert len(selected) <= 1
    if selected:
        result['candidate_present'] = True
        pid = json.loads(run(['k3s', 'crictl', 'inspect', selected[0]['id']]))['info']['pid']
        assert type(pid) is int and pid > 1
        namespace = os.stat('/proc/' + str(pid) + '/ns/pid').st_ino
        names = []
        for process in Path('/proc').iterdir():
            if not process.name.isdigit():
                continue
            try:
                if os.stat(process / 'ns/pid').st_ino == namespace:
                    names.append((process / 'comm').read_text().strip())
            except (FileNotFoundError, ProcessLookupError):
                pass
        result['qbittorrent_process_present'] = any('qbittorrent' in name for name in names)
        result['sleep_process_present'] = 'sleep' in names
        listeners = run(['nsenter', '-t', str(pid), '-n', 'ss', '-ltnH'])
        port = plan['settings']['webui_port']
        result['webui_listening'] = any(re.search(r':' + str(port) + r'\b', line) for line in listeners.splitlines())
    store.write_json('startup-wrapper-inspection.json', {'result': result, 'path': str(wrapper),
                     'sha256': hashlib.sha256(source).hexdigest(), 'loop_headers': loop_headers,
                     'final_executable_lines': [line for line in text.splitlines() if 'qbittorrent' in line]})
print(json.dumps(result))
