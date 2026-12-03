"""Repair one cloned plugin constant interpreted by the remote browser addon.

This is a bounded source-only phase for a running, otherwise accepted owner. It
does not alter the strict stopped-owner fence of the general patch worker.
"""
import ast
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys


def worker(request_path):
    sys.dont_write_bytecode = True
    sys.path.insert(0, '/usr/local/libexec/homelab-downloader')
    from qbittorrent_state import protect_backup_process
    protection = protect_backup_process()
    request = json.loads(Path(request_path).read_text())
    helper = {'__name__': 'reviewed_patch_helpers'}
    exec(compile(request['patch_helper_source'], 'downloader_search_patches.py', 'exec'), helper)
    from service_state import NASStore
    def run(args, **kwargs):
        return subprocess.run(args, capture_output=True, text=True, timeout=45, check=True, **kwargs)
    def sha(value):
        return hashlib.sha256(value).hexdigest()
    with NASStore(request['nas_root'], 'review/infrastructure/qbittorrent') as store:
        plan = store.read_json('migration-plan.json')
        if plan['owner_generation'] != request['owner_generation']:
            raise RuntimeError('Candidate generation changed')
        plan_hash = sha(json.dumps(plan, sort_keys=True).encode())
        prior = store.read_json('candidate-search-consumer-patches.json')
        if prior['owner_generation'] != plan['owner_generation'] or prior['status'] != 'candidate_patched' or len(prior['cloned_plugin_patches']) != 1:
            raise RuntimeError('Expected one matching accepted cloned plugin patch')
        contract = store.read_json('addon-service-contract.json')
        def core():
            rows = json.loads(run(['k3s', 'crictl', 'ps', '-o', 'json']).stdout)['containers']
            rows = [item for item in rows if item.get('labels', {}).get('io.kubernetes.pod.namespace') == 'homelab-downloads']
            if len(rows) != 2 or {item['metadata']['name'] for item in rows} != {'qbittorrent', 'maintenance'} or len({item['podSandboxId'] for item in rows}) != 1:
                raise RuntimeError('Expected the same accepted two-container core')
            return rows[0]['podSandboxId'], next(item['id'] for item in rows if item['metadata']['name'] == 'maintenance')
        sandbox, maintenance = core()
        def idle():
            bootstrap = "import json,sys\nn={'__name__':'shared_legal_api'}\nexec(" + repr(request['legal_source']) + ",n)\nn['protect_api_process']()\na=n['API'](" + repr(plan['settings']['webui_port']) + ")\ns=a.document('/api/v2/search/status')\nprint(json.dumps({'active':sum(v.get('status')=='Running' for v in s)}))\n"
            result = json.loads(run(['k3s', 'crictl', 'exec', maintenance, 'python3', '-c', bootstrap]).stdout)
            if result['active'] != 0 or core() != (sandbox, maintenance):
                raise RuntimeError('A search is active or the core sandbox changed')
            if sha(json.dumps(store.read_json('migration-plan.json'), sort_keys=True).encode()) != plan_hash:
                raise RuntimeError('Owner plan changed during repair')
        idle()
        record = prior['cloned_plugin_patches'][0]
        path = Path(record['path'])
        path.relative_to(Path(plan['candidate_state_roots']['config']))
        data, info = helper['regular_bytes'](path)
        if sha(data) != record['after_sha256']:
            raise RuntimeError('Cloned source no longer matches the accepted exact SHA')
        source = data.decode(); tree = ast.parse(source)
        assignments = [node for node in tree.body if isinstance(node, ast.Assign)
                       and any(isinstance(target, ast.Name) and target.id == 'TOR_PROXY' for target in node.targets)]
        if len(assignments) != 1:
            raise RuntimeError('Expected exactly one reviewed TOR_PROXY assignment')
        values = [node for node in ast.walk(assignments[0]) if isinstance(node, ast.Constant)
                  and node.value == contract['tor_socks_origin']]
        if len(values) != 1 or contract['browser_http_origin'] not in source:
            raise RuntimeError('Expected one wrong proxy payload constant and retained HTTP Service origin')
        value = values[0]
        if value.lineno != value.end_lineno:
            raise RuntimeError('Expected one single-line constant')
        lines = source.splitlines(keepends=True); line = lines[value.lineno - 1]
        lines[value.lineno - 1] = line[:value.col_offset] + repr(contract['original_tor_socks_origin']) + line[value.end_col_offset:]
        changed = ''.join(lines); compile(changed, str(path), 'exec')
        value.value = contract['original_tor_socks_origin']
        if ast.dump(tree, include_attributes=False) != ast.dump(ast.parse(changed), include_attributes=False):
            raise RuntimeError('Repair changed more than the reviewed constant')
        store.write_json('candidate-browser-proxy-payload-before.json', {'owner_generation': plan['owner_generation'],
                         'path': str(path), 'source': source, 'sha256': sha(data)})
        idle()
        helper['atomic_code'](path, changed.encode(), mode=info.st_mode & 0o777, uid=info.st_uid, gid=info.st_gid)
        idle()
        if helper['regular_bytes'](path)[0] != changed.encode():
            raise RuntimeError('Repair publication did not verify')
        record['after_sha256'] = sha(changed.encode())
        record['replacements'] = [item for item in record['replacements'] if not item['old_origin'].startswith('socks')]
        prior['payload_proxy_repair_receipt'] = 'candidate-browser-proxy-payload-repair.json'
        store.write_json('candidate-search-consumer-patches.json', prior)
        store.write_json('candidate-browser-proxy-payload-repair.json', {'accepted': True,
            'owner_generation': plan['owner_generation'], 'before_sha256': sha(data), 'after_sha256': sha(changed.encode()),
            'one_constant_repaired': True, 'http_service_origin_retained': True, 'browser_proxy_pair_local': True,
            'active_search_jobs_before_after': 0, 'same_core_sandbox_before_after': True,
            'original_sources_unchanged': True, 'protected_execution': protection})


if __name__ == '__main__':
    worker(sys.argv[1])
