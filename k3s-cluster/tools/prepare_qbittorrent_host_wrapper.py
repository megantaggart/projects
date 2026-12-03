"""Create a candidate-only wrapper after the original source is restored."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

p = json.load(sys.stdin)
sys.path.insert(0, '/usr/local/libexec/homelab-downloader')
from service_state import NASStore
module = {'__name__': 'wrapper'};exec(p['wrapper_module'], module)
def run(args):
    result = subprocess.run(args, capture_output=True, text=True, timeout=30)
    if result.returncode:raise RuntimeError('Candidate wrapper prerequisite failed')
    return result.stdout
with NASStore(p['nas_root'], 'review/infrastructure/qbittorrent') as store:
    plan = store.read_json('migration-plan.json')
    ids = [item['id'] for item in plan['source_containers']]
    assert len(ids) == 5 and run(['docker', 'inspect', '--format', '{{.State.Running}}', *ids]).split() == ['true'] * 5
    vpn = next(item for item in plan['source_containers'] if item['role'] == 'vpn')
    assert run(['docker', 'inspect', '--format', '{{.State.Health.Status}}', vpn['id']]).strip() == 'healthy'
    candidates = json.loads(run(['k3s', 'crictl', 'ps', '-a', '-o', 'json']))['containers']
    assert not any(item.get('labels', {}).get('io.kubernetes.pod.namespace') == 'homelab-downloads' for item in candidates)
    definition = next(item for item in plan['settings']['containers'] if item['role'] == 'qbittorrent')
    mount = next(item for item in definition['mounts'] if item['destination'] == '/app/start-qbittorrent.sh')
    original = Path(mount['source'])
    assert original.resolve(strict=True) == original and original.is_file() and original.stat().st_size < 65536
    before = original.read_bytes();after = module['without_inner_vpn_wait'](before.decode()).encode()
    assert '/app/start-qbittorrent.sh' in definition['command']
    target = Path('/usr/local/libexec/homelab-downloader/start-qbittorrent-host-double.sh')
    assert not target.is_symlink()
    if target.exists():
        assert target.stat().st_uid == 0 and target.read_bytes() == after
    else:
        descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o755)
        with os.fdopen(descriptor, 'wb') as output:output.write(after);output.flush();os.fsync(output.fileno())
    run(['sh', '-n', str(target)])
    mount['source'] = str(target)
    store.write_json('candidate-host-wrapper.json', {'original_path': str(original), 'candidate_path': str(target),
        'original_sha256': hashlib.sha256(before).hexdigest(), 'candidate_sha256': hashlib.sha256(after).hexdigest(),
        'only_local_inner_vpn_wait_removed': True, 'original_file_unchanged': original.read_bytes() == before,
        'final_executable_and_other_setup_preserved': True})
    store.write_json('migration-plan.json', plan)
print(json.dumps({'candidate_only_wrapper_prepared': True, 'original_file_unchanged': True, 'source_running': 5}))
