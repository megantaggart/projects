"""Read-only source/feature inventory for the retained downloader containers.

Inspect mount and command metadata plus Python application/plugin source only.
Never open application configuration, password files, session data or downloads.
Exact source and helper URL consumers are archived only to the guarded NAS.
"""
import ast
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
from urllib.parse import urlsplit


def main():
    if os.geteuid() != 0:
        raise PermissionError('Existing source-container inspection needs root')
    request = json.load(sys.stdin)
    sys.dont_write_bytecode = True
    sys.path.insert(0, '/usr/local/libexec/homelab-downloader')
    from service_state import NASStore
    def command(args):
        return subprocess.run(args, capture_output=True, text=True, timeout=45, check=True).stdout
    def describe(source, origin, role):
        tree = ast.parse(source)
        functions = [item.name for item in ast.walk(tree) if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))]
        imports = sorted({item.module or '' for item in ast.walk(tree) if isinstance(item, ast.ImportFrom)}
                         | {alias.name for item in ast.walk(tree) if isinstance(item, ast.Import) for alias in item.names})
        urls = []
        for line, value in enumerate(source.splitlines(), 1):
            for match in re.finditer(r'https?://(?:127\.0\.0\.1|localhost):[0-9]+[^\s\"\'<>]*', value):
                url = urlsplit(match.group())
                urls.append({'line': line, 'origin': url.scheme + '://' + url.netloc,
                             'path': url.path, 'query_present': bool(url.query)})
        return {'role': role, 'origin': origin, 'sha256': hashlib.sha256(source.encode()).hexdigest(),
                'functions': functions, 'imports': imports, 'loopback_consumers': urls, 'source': source}
    with NASStore(request['nas_root'], 'review/infrastructure/qbittorrent') as store:
        plan = store.read_json('migration-plan.json')
        records = []; metadata = {}
        for definition in plan['source_containers']:
            role = definition['role']
            if role not in {'qbittorrent', 'maintenance', 'search-browser', 'search-tor'}:
                continue
            identifier = definition['id']
            # Format selectors deliberately exclude environment/password data.
            details = json.loads(command(['docker', 'inspect', '--format',
                '{"mounts":{{json .Mounts}},"working_dir":{{json .Config.WorkingDir}},"entrypoint":{{json .Config.Entrypoint}},"command":{{json .Config.Cmd}}}', identifier]))
            metadata[role] = details
            scripts = set()
            for item in details['mounts']:
                if item['Destination'] in {'/app/maintenance.py', '/app/public_trackers.py'}:
                    path = Path(item['Source'])
                    if path.is_symlink() or not path.is_file() or path.stat().st_size > 1024 * 1024:
                        raise RuntimeError('Expected a bounded retained application source file')
                    records.append(describe(path.read_text(), str(path), role))
                if role == 'qbittorrent' and item['Destination'] == '/config':
                    root = Path(item['Source'])
                    for relative in ['qBittorrent/nova3/engines', 'qBittorrent/data/nova3/engines',
                                     'data/nova3/engines', 'nova3/engines', '.local/share/qBittorrent/nova3/engines']:
                        plugins = root / relative
                        if not plugins.is_dir():
                            continue
                        for path in plugins.glob('*.py'):
                            if path.is_symlink() or not path.is_file() or path.stat().st_size > 1024 * 1024:
                                raise RuntimeError('Expected a bounded retained Python search plugin')
                            if len(records) >= 100:
                                raise RuntimeError('Unexpected plugin source count')
                            records.append(describe(path.read_text(), str(path), 'search-plugin'))
            if role == 'search-browser':
                for value in (details['entrypoint'] or []) + (details['command'] or []):
                    if isinstance(value, str) and value.endswith('.py') and not value.startswith('-'):
                        scripts.add(str(Path(value) if value.startswith('/') else Path(details['working_dir'] or '/') / value))
                    if isinstance(value, str) and re.fullmatch(r'[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+(?::[A-Za-z_]\w*)?', value):
                        module = value.partition(':')[0].replace('.', '/')
                        scripts.add(str(Path(details['working_dir'] or '/') / (module + '.py')))
                for path in sorted(scripts):
                    process = subprocess.Popen(['docker', 'cp', identifier + ':' + path, '-'], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                    payload = process.stdout.read(2 * 1024 * 1024 + 1)
                    if len(payload) > 2 * 1024 * 1024:
                        process.kill(); process.wait(); raise RuntimeError('Application source archive exceeded its bound')
                    process.wait(timeout=20)
                    if process.returncode:
                        continue
                    with tarfile.open(fileobj=io.BytesIO(payload), mode='r:*') as archive:
                        for member in archive:
                            if member.isfile() and member.name.endswith('.py') and member.size <= 1024 * 1024:
                                records.append(describe(archive.extractfile(member).read().decode(), identifier + ':' + path, role))
        result = {'sources': records, 'container_metadata': metadata,
                  'source_container_count': len(metadata), 'source_file_count': len(records),
                  'loopback_consumer_count': sum(len(item['loopback_consumers']) for item in records),
                  'configuration_password_session_and_download_files_not_opened': True,
                  'no_source_container_started_or_changed': True}
        try:
            store.read_json('feature-inventory-initial.json')
        except FileNotFoundError:
            try:
                store.write_json('feature-inventory-initial.json', store.read_json('feature-inventory.json'))
            except FileNotFoundError:
                pass
        store.write_json('feature-inventory.json', result)
        print(json.dumps({key: result[key] for key in ['source_container_count', 'source_file_count', 'loopback_consumer_count',
                         'configuration_password_session_and_download_files_not_opened', 'no_source_container_started_or_changed']}))


if __name__ == '__main__':
    main()
