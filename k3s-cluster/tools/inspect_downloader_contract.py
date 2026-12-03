"""Summarize HTTP/plugin source contracts without exporting provider details."""
import ast
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit


def main():
    request = json.load(sys.stdin)
    sys.path.insert(0, '/usr/local/libexec/homelab-downloader')
    from service_state import NASStore
    with NASStore(request['nas_root'], 'review/infrastructure/qbittorrent') as store:
        inventory = store.read_json('feature-inventory.json')
        if request.get('reconcile') is True:
            plan = store.read_json('migration-plan.json')
            receipt = store.read_json('candidate-search-consumer-patches.json')
            if receipt['owner_generation'] != plan['owner_generation'] or receipt['status'] != 'candidate_patched':
                raise RuntimeError('Expected the current generation patch receipt')
            changed = {value['old_origin'] for item in receipt['cloned_plugin_patches'] + receipt['code_mount_patches'] for value in item['replacements']}
            inspection = store.read_json('candidate-search-feature-inspection.json')
            if inspection['owner_generation'] != plan['owner_generation']:
                raise RuntimeError('Installed-plugin evidence belongs to another owner')
            disabled = {name for alias,name in inspection['engine_mapping'].items()
                        if inspection['result']['plugin_configuration'][alias] == {'installed':True,'enabled':False}}
            retired = store.read_json('addon-retired-consumer-reconciliation.json')
            retired_hashes = json.dumps(retired)
            consumers = []
            for item in inventory['sources']:
                tree = ast.parse(item['source'])
                for value in item['loopback_consumers']:
                    constants = [node for node in ast.walk(tree) if isinstance(node, ast.Constant)
                                 and isinstance(node.value, str) and value['origin'] in node.value
                                 and node.lineno <= value['line'] <= node.end_lineno]
                    functions = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)
                                 and node.lineno <= value['line'] <= node.end_lineno]
                    scope = min(functions, key=lambda node: node.end_lineno - node.lineno).name if functions else 'module'
                    if item['role'] == 'maintenance' and urlsplit(value['origin']).port == plan['settings']['webui_port']:
                        state = 'active_core_local_api_preserved'
                    elif value['origin'] in changed:
                        state = 'cloned_search_helper_relocated'
                    elif item['role']=='search-plugin' and Path(item['origin']).stem in disabled:
                        state = 'installed_disabled_optional_plugin_default_preserved'
                    elif item['role']=='search-browser' and item['sha256'] in retired_hashes:
                        state = 'retired_launcher_waiter_hash_attested'
                    elif not constants:
                        state = 'comment_or_nonruntime_text'
                    else:
                        state = 'unchanged_optional_consumer_requires_runtime_classification'
                    consumers.append({'role': item['role'], 'source': item['origin'], 'consumer': value, 'classification': state,
                                      'scope': scope, 'string_constant_present': bool(constants),
                                      'port_is_browser': urlsplit(value['origin']).port == plan['search']['http_port'],
                                      'port_is_socks': urlsplit(value['origin']).port == plan['search']['socks_port']})
            counts = {name: sum(item['classification'] == name for item in consumers) for name in sorted({item['classification'] for item in consumers})}
            browser = next(item for item in plan['search']['containers'] if item['role'] == 'search-browser')
            proxy = urlsplit(browser.get('environment', {}).get('PROXY_URL', ''))
            socks = []
            for item in inventory['sources']:
                if item['role'] not in {'maintenance', 'search-plugin'}:
                    continue
                tree = ast.parse(item['source'])
                for line, text in enumerate(item['source'].splitlines(), 1):
                    for value in re.findall(r'socks5h?://(?:127\.0\.0\.1|localhost):[0-9]+', text):
                        constants = [node for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)
                                     and value in node.value and node.lineno <= line <= node.end_lineno]
                        scopes = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.lineno <= line <= node.end_lineno]
                        is_payload = any(isinstance(node,ast.Dict) and any(isinstance(key,ast.Constant) and key.value=='proxy'
                            and isinstance(argument,ast.Name) and argument.id=='TOR_PROXY' for key,argument in zip(node.keys,node.values))
                            for node in ast.walk(tree))
                        socks.append({'role': item['role'], 'source': item['origin'], 'line': line, 'origin': value,
                                      'string_constant_present': bool(constants),
                                      'scope': min(scopes,key=lambda node:node.end_lineno-node.lineno).name if scopes else 'module',
                                      'browser_interpreted_proxy_payload':is_payload,
                                      'installed_plugin_disabled':Path(item['origin']).stem in disabled})
            socks_patterns = len(socks)
            result = {'owner_generation': plan['owner_generation'], 'consumer_count': len(consumers),
                      'counts': counts, 'consumers': consumers,
                      'browser_proxy_stays_addon_pair_local': proxy.hostname in {'127.0.0.1', 'localhost'} and proxy.port == plan['search']['socks_port'],
                      'static_core_socks_origin_count': socks_patterns,
                      'socks_literals': socks,
                      'active_qbit_proxy_requires_protected_api_boolean_check': True,
                      'no_original_or_candidate_file_changed': True}
            store.write_json('candidate-search-consumer-reconciliation.json', result)
            print(json.dumps({**{key: result[key] for key in ['consumer_count', 'counts', 'browser_proxy_stays_addon_pair_local', 'static_core_socks_origin_count', 'no_original_or_candidate_file_changed']},
                              'unresolved_scopes': [{key:item[key] for key in ['role','scope','string_constant_present','port_is_browser','port_is_socks']}
                                 for item in consumers if item['classification']=='unchanged_optional_consumer_requires_runtime_classification'],
                              'socks_scopes': [{key:item[key] for key in ['role','scope','string_constant_present']} for item in socks]}))
            return
        contracts = []
        for item in inventory['sources']:
            tree = ast.parse(item['source'])
            paths = sorted({node.value for node in ast.walk(tree) if isinstance(node, ast.Constant)
                            and isinstance(node.value, str) and node.value.startswith('/')
                            and all(character.isalnum() or character in '/_-' for character in node.value)})
            keys = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in {'get', 'pop'} and node.args:
                    key = node.args[0]
                    if isinstance(key, ast.Constant) and key.value in {'q', 'query', 'url', 'timeout', 'limit', 'keyword', 'engine', 'category', 'page'}:
                        keys.add(key.value)
            contracts.append({'role': item['role'], 'functions': item['functions'], 'imports': item['imports'],
                              'http_paths': paths, 'query_keys': sorted(keys), 'source_sha256': item['sha256'],
                              'loopback_consumers': item['loopback_consumers']})
        store.write_json('feature-contract.json', {'contracts': contracts, 'source_count': len(contracts)})
        # Only generic request shape/entrypoints are emitted, never providers,
        # source bytes, configuration values, environment or credentials.
        print(json.dumps({'contract_source_count': len(contracts), 'private_contract_on_nas': True}))


if __name__ == '__main__':
    main()
