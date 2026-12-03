"""Root-only VPN guard runtime. Private configuration is supplied by installer.

No global firewall flushes, provider credentials or health records are used here.
Stopping the tunnel leaves the guard and unreachable route in place.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import subprocess
import stat
import time

from vpn_policy import (render_nft, render_policy_routes, render_tunnel_route,
                        render_update_namespace, validate_config)

CONFIG = Path('/etc/homelab-vpn/policy.json')
STATE = Path('/run/homelab-vpn')


def run(args, *, check=True, input=None, timeout=25):
    result = subprocess.run(args, input=input, capture_output=True, text=True,
                            timeout=timeout)
    if check and result.returncode:
        # Commands may produce private endpoints; journal only a generic error.
        raise RuntimeError('VPN runtime action failed: ' + args[0])
    return result


def atomic(path, value, mode=0o600):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.pending')
    with temporary.open('w') as output:
        os.fchmod(output.fileno(), mode)
        output.write(value)
        output.flush()
        os.fsync(output.fileno())
    os.replace(temporary, path)


def config():
    st = CONFIG.stat()
    if st.st_uid != 0 or st.st_mode & 0o077:
        raise RuntimeError('Policy must be root-private')
    return validate_config(json.loads(CONFIG.read_text()))


def _private_text(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        st = os.fstat(descriptor)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or stat.S_IMODE(st.st_mode) != 0o600:
            raise RuntimeError('VPN profile state must be a root-only regular file')
        with os.fdopen(descriptor, 'r') as source:
            descriptor = None
            text = source.read(200_001)
        if len(text) > 200_000:
            raise RuntimeError('VPN profile state is too large')
        return text
    finally:
        if descriptor is not None:
            os.close(descriptor)


def select_profile(c):
    """Rotate exact TLS-pinned profiles on process restart, not tunnel hooks."""
    from vpn_profiles import validate_rendered_profile
    profiles = c.get('openvpn_profiles', [])
    if not isinstance(profiles, list) or not profiles or len(profiles) != len(c['vpn_endpoints']):
        raise RuntimeError('Every VPN endpoint requires its own pinned profile')
    contents = []
    for index, name in enumerate(profiles):
        path = Path(name)
        if not path.is_absolute() or path.parent != CONFIG.parent or path.name != f'profile-{index}.conf':
            raise RuntimeError('Invalid managed VPN profile path')
        content = _private_text(path)
        validate_rendered_profile(content, c['vpn_endpoints'][index], c)
        contents.append(content)
    state = STATE / 'profile-state.json'
    try:
        previous = json.loads(_private_text(state))
    except FileNotFoundError:
        previous = None
    if previous is None:
        index = 0
    else:
        if not isinstance(previous, dict) or type(previous.get('profile_index')) is not int:
            raise RuntimeError('Invalid profile rotation state')
        index = (previous['profile_index'] + 1) % len(contents)
    atomic(STATE / 'active.conf', contents[index], 0o600)
    atomic(state, json.dumps({'profile_index': index, 'profile_count': len(contents),
                             'selected_at': time.time()}) + '\n', 0o600)
    return index


def firewall(c):
    name = c['table_name']
    exists = run(['nft', 'list', 'table', 'inet', name], check=False).returncode == 0
    script = (f'delete table inet {name}\n' if exists else '') + render_nft(c)
    run(['nft', '--check', '-f', '-'], input=script)
    run(['nft', '-f', '-'], input=script)
    # Keep a semantic receipt, excluding changing rule handles/counters. Mere
    # table existence is insufficient evidence that the deny rules are present.
    proof = firewall_fingerprint(c)
    if proof is None:
        raise RuntimeError('Cannot verify installed VPN firewall')
    atomic(STATE / 'firewall-proof.json', json.dumps({'sha256': proof}) + '\n')


def _nft_semantics(value):
    if isinstance(value, list):
        return [_nft_semantics(item) for item in value
                if not isinstance(item, dict) or 'metainfo' not in item]
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if key == 'handle':
                continue
            if key == 'counter' and isinstance(item, dict):
                item = {k: v for k, v in item.items() if k not in {'packets', 'bytes'}}
            result[key] = _nft_semantics(item)
        return result
    return value


def firewall_fingerprint(c):
    result = run(['nft', '-j', 'list', 'table', 'inet', c['table_name']], check=False)
    if result.returncode:
        return None
    try:
        parsed = json.loads(result.stdout)
        if not isinstance(parsed.get('nftables'), list):
            return None
        canonical = json.dumps(_nft_semantics(parsed), sort_keys=True, separators=(',', ':'))
        return hashlib.sha256(canonical.encode()).hexdigest()
    except (ValueError, TypeError, AttributeError):
        return None


def firewall_verified(c):
    try:
        expected = json.loads((STATE / 'firewall-proof.json').read_text())['sha256']
    except (OSError, ValueError, KeyError, TypeError):
        return False
    actual = firewall_fingerprint(c)
    return actual is not None and actual == expected


def forwarding(c, *, remove=False):
    # UFW/Docker can independently reject forwarding despite an nft accept.
    # Our nft guard still restricts all traffic these early accepts permit.
    up, tun = c['update_host_interface'], c['tunnel_interface']
    rules = [
        (True, ['-i', up, '-j', 'ACCEPT']),
        (True, ['-o', up, '-m', 'conntrack', '--ctstate', 'ESTABLISHED,RELATED', '-j', 'ACCEPT']),
        (False, ['-o', tun, '-j', 'ACCEPT']),
        (False, ['-i', tun, '-m', 'conntrack', '--ctstate', 'ESTABLISHED,RELATED', '-j', 'ACCEPT']),
    ]
    for early, rule in rules:
        rule = rule[:-2] + ['-m', 'comment', '--comment', 'homelab-vpn', *rule[-2:]]
        exists = run(['iptables', '-w', '10', '-C', 'FORWARD', *rule], check=False).returncode == 0
        if remove and exists:
            run(['iptables', '-w', '10', '-D', 'FORWARD', *rule])
        elif not remove and not early:
            # Migrate any earlier head-of-chain pilot rule to the tail. Pod
            # NetworkPolicy chains must run before a VPN accept. If a host
            # firewall denies transit earlier, configure its scoped route rule.
            while exists:
                run(['iptables', '-w', '10', '-D', 'FORWARD', *rule])
                exists = run(['iptables', '-w', '10', '-C', 'FORWARD', *rule], check=False).returncode == 0
            run(['iptables', '-w', '10', '-A', 'FORWARD', *rule])
        elif not remove and not exists:
            run(['iptables', '-w', '10', '-I', 'FORWARD', '1', *rule])


def remove_rules(c):
    # Only this installation's exact reserved priorities are removed.
    expected = render_policy_routes(c)
    for family in ([], ['-6']):
        prefix = ['ip', *family, 'rule']
        for command in expected:
            if command[:len(prefix)] != prefix:
                continue
            exact = command.copy()
            exact[exact.index('add')] = 'del'
            while run(exact, check=False).returncode == 0:
                pass


def _integer(value):
    return value if isinstance(value, int) else int(str(value), 0)


def _rule_matches(command, actual):
    try:
        if actual.get('src') not in (None, 'all', '0.0.0.0/0', '::/0'):
            return False
        if any(actual.get(key) for key in ('iif', 'oif', 'not', 'invert')):
            return False
        if _integer(actual.get('priority', -1)) != int(command[command.index('priority') + 1]):
            return False
        if 'to' in command:
            destination = actual.get('dst', '0.0.0.0/0')
            # iproute2 versions emit either CIDR or separate dst/dstlen fields.
            if '/' not in destination and 'dstlen' in actual:
                destination = f'{destination}/{actual["dstlen"]}'
            if ipaddress.ip_network(destination) != ipaddress.ip_network(command[command.index('to') + 1]):
                return False
        elif actual.get('dst') not in (None, 'all', '0.0.0.0/0', '::/0'):
            return False
        if 'fwmark' in command:
            wanted_mark, wanted_mask = command[command.index('fwmark') + 1].split('/')
            if _integer(actual.get('fwmark', 0)) != _integer(wanted_mark):
                return False
            if _integer(actual.get('fwmask', 0xffffffff)) != _integer(wanted_mask):
                return False
        elif actual.get('fwmark') is not None:
            return False
        if 'lookup' in command:
            table = str(actual.get('table'))
            wanted = command[command.index('lookup') + 1]
            if wanted == 'main':
                return table in {'main', '254'}
            return table == wanted
        return 'prohibit' in command and actual.get('action', actual.get('type')) == 'prohibit'
    except (ValueError, TypeError):
        return False


def routing_verified(c):
    # The permanent unreachable default prevents falling through to WAN even
    # when an authenticated tunnel disappears. All reserved rules must exist.
    routes = run(['ip', '-j', 'route', 'show', 'table', str(c['vpn_table'])], check=False)
    try:
        parsed = json.loads(routes.stdout)
        if routes.returncode or not any(
            item.get('type') == 'unreachable' and item.get('dst') == 'default'
            and int(item.get('metric', 0)) == 32760 for item in parsed
        ):
            return False
        expected = render_policy_routes(c)
        for family in ([], ['-6']):
            prefix = ['ip', *family, 'rule']
            rules = run(['ip', '-j', *family, 'rule'], check=False)
            if rules.returncode:
                return False
            actual = json.loads(rules.stdout)
            for command in expected:
                if command[:len(prefix)] == prefix and not any(_rule_matches(command, item) for item in actual):
                    return False
        return True
    except (ValueError, TypeError, AttributeError):
        return False


def guard(c):
    firewall(c)  # Deny unexpected egress BEFORE manipulating routes.
    run(['sysctl', '-q', '-w', 'net.ipv4.ip_forward=1',
         'net.ipv4.conf.all.rp_filter=2',
         'net.ipv4.conf.default.rp_filter=2',
         'net.ipv4.conf.all.src_valid_mark=1'])
    # Guard starts before networking; a USB/Wi-Fi NIC need not exist yet.
    if Path('/proc/sys/net/ipv4/conf', c['uplink_interface'], 'rp_filter').exists():
        run(['sysctl', '-q', '-w', f'net.ipv4.conf.{c["uplink_interface"]}.rp_filter=2'])
    ns = c['update_namespace']
    resolver = '\n'.join('nameserver ' + value for value in c['update_dns']) + '\n'
    atomic(Path('/etc/netns') / ns / 'resolv.conf', resolver, 0o644)
    namespaces = run(['ip', 'netns', 'list']).stdout
    if not any(line.split()[0] == ns for line in namespaces.splitlines()):
        for command in render_update_namespace(c):
            run(command)
    remove_rules(c)
    for command in render_policy_routes(c):
        run(command)
    forwarding(c)


def check_status(c, *, egress=True):
    guard_present = firewall_verified(c) and routing_verified(c)
    route = run(['ip', '-j', 'route', 'get', '1.1.1.1'], check=False)
    route_vpn = False
    if route.returncode == 0:
        route_vpn = any(item.get('dev') == c['tunnel_interface'] for item in json.loads(route.stdout))
    active = run(['systemctl', 'is-active', 'homelab-vpn-client.service'], check=False).returncode == 0
    connected = False
    if guard_present and route_vpn and active and egress:
        probe = run(['curl', '--silent', '--show-error', '--fail', '--max-time', '10',
                     '--interface', c['tunnel_interface'], 'https://api.ipify.org'], check=False, timeout=15)
        try:
            connected = probe.returncode == 0 and ipaddress.ip_address(probe.stdout.strip()).is_global
        except ValueError:
            pass
    record = {'timestamp': time.time(), 'healthy': guard_present and connected,
              'connected': connected, 'double_vpn': bool(c.get('double_vpn_verified', False)),
              'guard_enforced': guard_present, 'direct_fallback': False}
    atomic(STATE / 'status.json', json.dumps(record) + '\n', 0o644)
    return record


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['guard', 'tunnel-up', 'tunnel-down', 'status', 'rollback', 'select-profile'])
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise SystemExit('Root required')
    STATE.mkdir(mode=0o755, exist_ok=True)
    with (STATE / 'runtime.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        c = config()
        if args.action == 'guard':
            guard(c)
            check_status(c, egress=False)
        elif args.action == 'select-profile':
            select_profile(c)
        elif args.action == 'tunnel-up':
            run(render_tunnel_route(c, healthy=True))
        elif args.action == 'tunnel-down':
            run(render_tunnel_route(c, healthy=False), check=False)
            check_status(c, egress=False)
        elif args.action == 'status':
            # Repair rules removed by an unrelated firewall reload, keeping the
            # persistent unreachable route. Do not fabricate a healthy state.
            firewall(c)
            forwarding(c)
            record = check_status(c)
            print(json.dumps(record))
        else:
            # Pilot safety timer only; cancelling it requires explicit acceptance.
            # Prevent an in-flight status job from reinstalling rules mid-rollback.
            # Stop it before releasing the lock for the client's down hook.
            run(['systemctl', 'disable', '--now', 'homelab-vpn-status.timer'], check=False)
            run(['systemctl', 'disable', '--now', 'homelab-vpn-bootstrap-rollback.timer'], check=False)
            run(['systemctl', 'stop', 'homelab-vpn-status.service'], check=False)
            # The client's down hook also takes this lock. Release before stop.
            fcntl.flock(lock, fcntl.LOCK_UN)
            for unit in ['homelab-vpn-client.service',
                         'homelab-vpn-dns.service', 'homelab-vpn-guard.service']:
                run(['systemctl', 'disable', '--now', unit], check=False)
            remove_rules(c)
            run(['ip', 'route', 'flush', 'table', str(c['vpn_table'])], check=False)
            forwarding(c, remove=True)
            run(['nft', 'delete', 'table', 'inet', c['table_name']], check=False)
            run(['ip', 'netns', 'del', c['update_namespace']], check=False)
            run(['ip', 'link', 'del', c['update_host_interface']], check=False)
            previous = json.loads(Path('/etc/homelab-vpn/previous-files.json').read_text())
            for name, entry in previous.items():
                path = Path(name)
                if path.exists() or path.is_symlink():
                    path.unlink()
                if entry['kind'] == 'symlink':
                    path.symlink_to(entry['target'])
                elif entry['kind'] == 'file':
                    atomic(path, entry['text'], entry['mode'])
            run(['nmcli', 'general', 'reload'], check=False)
            run(['systemctl', 'daemon-reload'])
            run(['resolvectl', 'flush-caches'], check=False)


if __name__ == '__main__':
    main()
