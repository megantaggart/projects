"""Rewrite only the retired loopback VPN waits in private addon launchers.

Launcher input/output belongs on NAS or in the authorised cluster, never in the
repository or a console. This source and its tests contain synthetic code only.
The host's installed fail-closed guard replaces the retired sidecar dependency.
"""
import ast
import hashlib
import re
from urllib.parse import urlsplit


def retired_url(value):
    if not isinstance(value, str):
        return False
    try:
        p = urlsplit(value)
        return (p.scheme == 'http' and p.hostname in {'127.0.0.1', 'localhost'}
                and p.port == 9999 and not p.username and not p.password
                and not p.query and not p.fragment)
    except ValueError:
        return False


def browser(source):
    tree = ast.parse(source)
    names = set()
    for statement in tree.body:
        if isinstance(statement, ast.Assign) and any(
                isinstance(n, ast.Constant) and retired_url(n.value)
                for n in ast.walk(statement.value)):
            names.update(n.id for target in statement.targets for n in ast.walk(target)
                         if isinstance(n, ast.Name))
    loops = [n for n in tree.body if isinstance(n, ast.While) and any(
        isinstance(v, ast.Constant) and retired_url(v.value)
        or isinstance(v, ast.Name) and v.id in names for v in ast.walk(n))]
    if len(loops) != 1:
        raise ValueError('Expected one explicit retired loopback-health wait')
    original_exec = [ast.dump(n) for n in ast.walk(tree) if isinstance(n, ast.Call)
                     and isinstance(n.func, ast.Attribute) and n.func.attr.startswith('exec')]
    if not original_exec:
        raise ValueError('Expected a retained application exec call')
    tree.body.remove(loops[0])
    remaining_loads = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
    # Retire an obsolete URL assignment only when no retained statement uses it.
    tree.body = [n for n in tree.body if not (
        isinstance(n, ast.Assign)
        and {v.id for target in n.targets for v in ast.walk(target) if isinstance(v, ast.Name)} <= names
        and not ({v.id for target in n.targets for v in ast.walk(target) if isinstance(v, ast.Name)} & remaining_loads))]
    if tree.body and isinstance(tree.body[0], ast.Expr) and isinstance(tree.body[0].value, ast.Constant) and isinstance(tree.body[0].value.value, str):
        tree.body.pop(0)
    tree.body.insert(0, ast.Expr(value=ast.Constant(value='Start the retained browser under the required host VPN guard.')))
    tree = ast.fix_missing_locations(tree)
    result = ast.unparse(tree) + '\n'
    compile(result, '<host-vpn-browser>', 'exec')
    assert original_exec == [ast.dump(n) for n in ast.walk(tree) if isinstance(n, ast.Call)
                             and isinstance(n.func, ast.Attribute) and n.func.attr.startswith('exec')]
    return result


def tor(source):
    lines = source.splitlines()
    starts = [i for i, line in enumerate(lines) if re.match(r'\s*(?:while|until)\b', line)]
    ends = [i for i, line in enumerate(lines) if re.match(r'\s*done\s*;?\s*$', line)]
    if len(starts) != 1 or len(ends) != 1 or ends[0] <= starts[0]:
        raise ValueError('Expected one bounded shell health-wait block')
    block = '\n'.join(lines[starts[0]:ends[0] + 1])
    urls = re.findall(r'http://[^\s\x27\x22;]+', block)
    if not urls or not all(retired_url(url) for url in urls):
        raise ValueError('Refuse to remove an unrelated shell wait')
    kept = lines[:starts[0]] + lines[ends[0] + 1:]
    execs = [i for i, line in enumerate(kept) if re.match(r'\s*exec\s+(?:tor|/(?:[A-Za-z0-9_.-]+/)*tor)\b', line)]
    if len(execs) != 1:
        raise ValueError('Expected the retained Tor exec')
    # The service bind is explicit, while the browser still uses localhost.
    kept[execs[0]] += ' --SocksPort "$HOMELAB_TOR_SOCKS_LISTEN"'
    return '\n'.join(kept) + '\n'


def rewrite(browser_source, tor_source):
    launchers = {'browser.py': browser(browser_source), 'tor.sh': tor(tor_source)}
    return {'launchers': launchers, 'retired_waits_removed': 2,
            'sha256': {name: hashlib.sha256(text.encode()).hexdigest()
                       for name, text in launchers.items()}}
