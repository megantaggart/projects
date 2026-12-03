"""Derive the retained plugin's browser protocol contract on NAS only."""
import ast
import json
import sys


def call_name(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return call_name(node.value) + '.' + node.attr
    return ''


def main():
    request = json.load(sys.stdin)
    sys.path.insert(0, '/usr/local/libexec/homelab-downloader')
    from service_state import NASStore
    with NASStore(request['nas_root'], 'review/infrastructure/qbittorrent') as store:
        inventory = store.read_json('feature-inventory.json')
        matches = []
        for item in inventory['sources']:
            if item['role'] != 'search-plugin':
                continue
            tree = ast.parse(item['source'])
            for function in ast.walk(tree):
                if not isinstance(function, ast.FunctionDef) or function.name != 'browser_get':
                    continue
                calls = sorted({call_name(node.func) for node in ast.walk(function) if isinstance(node, ast.Call)})
                dictionary_keys = sorted({key.value for node in ast.walk(function) if isinstance(node, ast.Dict)
                                          for key in node.keys if isinstance(key, ast.Constant) and isinstance(key.value, str)})
                lookup_keys = set()
                for node in ast.walk(function):
                    if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
                        lookup_keys.add(node.slice.value)
                    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == 'get' and node.args:
                        if isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                            lookup_keys.add(node.args[0].value)
                methods = sorted({keyword.value.value for node in ast.walk(function) if isinstance(node, ast.Call)
                                  for keyword in node.keywords if keyword.arg == 'method' and isinstance(keyword.value, ast.Constant)})
                data_arguments = any(keyword.arg == 'data' for node in ast.walk(function) if isinstance(node, ast.Call) for keyword in node.keywords)
                body = ast.unparse(function)
                matches.append({'source': item['origin'], 'source_sha256': item['sha256'],
                    'function_source': body, 'calls': calls, 'request_dictionary_keys': dictionary_keys,
                    'response_lookup_keys': sorted(lookup_keys), 'explicit_http_methods': methods,
                    'data_argument_present': data_arguments, 'json_response': any(name.endswith('.loads') for name in calls),
                    'loopback_consumers': item['loopback_consumers']})
        if len(matches) != 1:
            raise RuntimeError('Expected one retained browser_get implementation')
        store.write_json('search-browser-contract.json', {'implementations': matches,
                         'benign_page': 'https://www.debian.org/', 'benign_search_pattern': 'Debian Linux',
                         'only_operational_counts_status_to_console': True})
        print(json.dumps({'browser_contract_derived': True, 'matching_implementations': len(matches),
                          'exact_request_response_details_on_nas_only': True}))


if __name__ == '__main__':
    main()
