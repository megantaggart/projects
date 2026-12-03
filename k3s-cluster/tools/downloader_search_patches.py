"""Generation-bound, stopped-owner-only search-consumer endpoint patches.

Run in a protected root systemd job. Exact source/before images/receipts stay on
the existing NAS; original host code/configuration is never changed.
"""
import ast
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from urllib.parse import urlsplit


SERVICE = 'torrent-search.homelab-download-search.svc.cluster.local'


def contract_replacements(contract):
    # The plugin sends its TOR_PROXY field to the browser, which interprets it
    # inside the addon pair. A direct core SOCKS client needs separate semantic
    # review; do not blindly relocate a proxy payload with the HTTP consumer.
    return {contract['original_browser_http_origin']: contract['browser_http_origin']}


def rewrite_origins(source, replacements):
    """Replace only complete loopback origins, never a prefix of another port."""
    changes = []
    output = source
    for old, new in replacements.items():
        parsed, target = urlsplit(old), urlsplit(new)
        if (parsed.scheme != 'http' or parsed.hostname not in {'127.0.0.1', 'localhost'}
                or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment
                or not parsed.port or target.hostname != SERVICE or target.scheme != parsed.scheme
                or target.port != parsed.port or target.username or target.password or target.path or target.query or target.fragment):
            raise ValueError('Only browser HTTP origins may change; direct SOCKS consumers require a separate classified phase')
        output, count = re.subn(re.escape(old) + r'''(?=[/?#'"\s]|$)''', lambda _: new, output)
        if count:
            changes.append({'old_origin': old, 'new_origin': new, 'count': count})
    ast.parse(output)
    return output, changes


def digest(value):
    return hashlib.sha256(value).hexdigest()


def regular_bytes(path, maximum=1024 * 1024):
    if not path.is_absolute() or path.resolve(strict=True) != path or path.is_symlink():
        raise RuntimeError('Expected an absolute existing nonsymlink code file')
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > maximum:
            raise RuntimeError('Expected a bounded regular Python source')
        data = stream.read(maximum + 1)
    if len(data) > maximum:
        raise RuntimeError('Source grew beyond its bound')
    return data, info


def atomic_code(path, data, *, mode, uid, gid):
    temporary = path.with_name('.' + path.name + '.search-patch-pending')
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            os.fchown(stream.fileno(), uid, gid); os.fchmod(stream.fileno(), mode)
            stream.write(data); stream.flush(); os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if temporary.exists():
            temporary.unlink()


def worker(request_path):
    sys.dont_write_bytecode = True
    sys.path.insert(0, '/usr/local/libexec/homelab-downloader')
    from qbittorrent_state import protect_backup_process
    protection = protect_backup_process()  # BEFORE private request, code or cloned config
    if os.geteuid() != 0:
        raise PermissionError('Root generation-bound patch job required')
    request = json.loads(Path(request_path).read_text())
    if request.get('core_controller_held_zero') is not True:
        raise RuntimeError('Core controller must be cooperatively held at zero')
    from service_state import NASStore
    def command(args):
        return subprocess.run(args, capture_output=True, text=True, check=True, timeout=45).stdout
    with NASStore(request['nas_root'], 'review/infrastructure/qbittorrent') as store:
        plan = store.read_json('migration-plan.json')
        generation = plan['owner_generation']
        if generation != request['owner_generation'] or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,100}', generation):
            raise RuntimeError('Candidate owner generation changed')
        plan_hash = digest(json.dumps(plan, sort_keys=True).encode())
        source_ids = [item['id'] for item in plan['source_containers']]
        if len(source_ids) != 5:
            raise RuntimeError('Expected all five retained former owners')
        def fence():
            containers = json.loads(command(['k3s', 'crictl', 'ps', '-a', '-o', 'json']))['containers']
            sandboxes = json.loads(command(['k3s', 'crictl', 'pods', '-o', 'json']))['items']
            containers = [item for item in containers if item.get('labels', {}).get('io.kubernetes.pod.namespace') == 'homelab-downloads']
            sandboxes = [item for item in sandboxes if item.get('metadata', {}).get('namespace') == 'homelab-downloads']
            rows = [line.split() for line in command(['docker', 'inspect', '--format', '{{.State.Running}} {{.State.Pid}} {{.HostConfig.RestartPolicy.Name}}', *source_ids]).splitlines()]
            if containers or sandboxes or len(rows) != 5 or any(row != ['false', '0', 'no'] for row in rows):
                raise RuntimeError('Refusing code changes while a former core runtime exists')
            if digest(json.dumps(store.read_json('migration-plan.json'), sort_keys=True).encode()) != plan_hash:
                raise RuntimeError('Candidate plan changed during endpoint patching')
            return {'core_all_state_containers': 0, 'core_sandboxes': 0, 'old_docker_pids': 0, 'old_restart_disabled': 5}
        before_fence = fence()
        inventory = store.read_json('feature-inventory.json')
        contract = store.read_json('addon-service-contract.json')
        replacements = request.get('replacements') or contract_replacements(contract)
        webui_port = plan['settings']['webui_port']
        if any(urlsplit(origin).port == webui_port for origin in replacements):
            raise RuntimeError('The core API must retain its localhost origin')
        original_config = next(item['Source'] for item in inventory['container_metadata']['qbittorrent']['mounts'] if item['Destination'] == '/config')
        cloned_root = Path(plan['candidate_state_roots']['config'])
        if cloned_root.resolve(strict=True) != cloned_root or not cloned_root.is_dir():
            raise RuntimeError('Expected the freshly restored candidate config root')
        prepared = []; original_hashes = {}; code_patches = []; plugins = []
        for item in inventory['sources']:
            if item['role'] not in {'maintenance', 'search-plugin'}:
                continue
            source = Path(item['origin'])
            original, original_info = regular_bytes(source)
            if digest(original) != item['sha256']:
                raise RuntimeError('Retained source changed since feature inventory')
            original_hashes[str(source)] = item['sha256']
            changed, changes = rewrite_origins(original.decode(), replacements)
            if not changes:
                continue
            record = {'role': item['role'], 'original_source': str(source), 'before_sha256': digest(original),
                      'after_sha256': digest(changed.encode()), 'replacements': changes}
            if item['role'] == 'search-plugin':
                relative = source.relative_to(Path(original_config))
                target = cloned_root / relative
                current, info = regular_bytes(target)
                if current != original:
                    raise RuntimeError('Cloned plugin is not the reviewed fresh source version')
                record['path'] = str(target)
                prepared.append((target, changed.encode(), info.st_mode & 0o777, info.st_uid, info.st_gid))
                plugins.append(record)
            else:
                definition = next(value for value in plan['settings']['containers'] if value['role'] == 'maintenance')
                mount = next(value for value in definition['mounts'] if value['source'] == str(source))
                directory = Path('/var/lib/homelab-services/downloader-code') / generation
                directory.mkdir(mode=0o755, parents=True, exist_ok=True)
                if directory.resolve(strict=True) != directory or directory.stat().st_uid != 0:
                    raise RuntimeError('Expected a root-owned nonsymlink versioned code directory')
                target = directory / (record['after_sha256'] + '.py')
                if target.exists():
                    raise RuntimeError('Versioned candidate code already exists')
                record.update(mount_destination=mount['destination'], new_source=str(target))
                prepared.append((target, changed.encode(), 0o644, 0, 0))
                code_patches.append(record)
        if not prepared:
            raise RuntimeError('No reviewed helper origin was found; do not publish a false patch acceptance')
        # Preserve exact source bytes on NAS before any candidate file changes.
        store.write_json('candidate-search-consumer-before-' + generation + '.json',
                         {'owner_generation': generation, 'sources': inventory['sources'], 'fence': before_fence})
        store.write_json('candidate-search-consumer-patches.json',
                         {'status': 'held_patch_in_progress', 'owner_generation': generation})
        for path, value, mode, uid, gid in prepared:
            fence()
            atomic_code(path, value, mode=mode, uid=uid, gid=gid)
            if regular_bytes(path)[0] != value:
                raise RuntimeError('Candidate source publication did not verify')
        after_fence = fence()
        if any(digest(regular_bytes(Path(path))[0]) != expected for path, expected in original_hashes.items()):
            raise RuntimeError('An original source unexpectedly changed')
        receipt = {'status': 'candidate_patched', 'owner_generation': generation,
                   'core_fenced_verified': True, 'target_service_fqdn': SERVICE,
                   'code_mount_patches': code_patches, 'cloned_plugin_patches': plugins,
                   'protected_execution': protection, 'original_sources_unchanged': True,
                   'plan_unchanged': True, 'before_fence': before_fence, 'after_fence': after_fence}
        store.write_json('candidate-search-consumer-patches.json', receipt)


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit('Expected a private tmpfs request path')
    try:
        worker(sys.argv[1])
    except Exception as error:
        # A failed/partial candidate stays held. Reassert protection before any
        # diagnostic request/state access; failed guards produce no private read.
        try:
            from qbittorrent_state import protect_backup_process
            protect_backup_process()
            request = json.loads(Path(sys.argv[1]).read_text())
            from service_state import NASStore
            with NASStore(request['nas_root'], 'review/infrastructure/qbittorrent') as store:
                store.write_json('candidate-search-consumer-patches.json',
                    {'status': 'held_patch_failed', 'owner_generation': request['owner_generation'],
                     'error_type': type(error).__name__, 'private_error': str(error)})
        except Exception:
            pass
        raise SystemExit(2)
