"""Render individually pinned Nord OpenVPN profiles; never weaken TLS identity.

Input must be the official configuration belonging to the supplied endpoint.
Different server certificate names require different profiles, not extra remote
lines in one profile. All filesystem actions remain in the root runtime.
"""
from __future__ import annotations

import ipaddress
import re
import shlex

from vpn_policy import validate_config


_RUNTIME = '/usr/local/libexec/homelab-vpn/vpn_runtime.py'
_MANAGED_HOOKS = {
    'script-security': ['2'],
    'route-up': [f'/usr/bin/python3 {_RUNTIME} tunnel-up'],
    'down': [f'/usr/bin/python3 {_RUNTIME} tunnel-down'],
    'down-pre': [],
}
# Networking, transport/retry, logging and auth-file paths are supplied by us.
_CONTROLLED = {
    'dev', 'dev-type', 'proto', 'remote', 'remote-random', 'resolv-retry',
    'auth-user-pass', 'persist-tun', 'persist-key', 'redirect-gateway', 'route',
    'route-ipv6', 'dhcp-option', 'mark', 'verb', 'ping', 'ping-restart',
    'connect-retry', 'connect-retry-max', 'connect-timeout', 'remap-usr1',
    'auth-nocache', 'route-nopull',
}
_RETAINED = {
    'client', 'pull', 'nobind', 'tun-mtu', 'tun-mtu-extra', 'mssfix',
    'reneg-sec', 'comp-lzo', 'compress', 'allow-compression',
    'remote-cert-tls', 'verify-x509-name', 'cipher', 'auth', 'data-ciphers',
    'data-ciphers-fallback', 'tls-version-min', 'tls-version-max',
    'tls-cipher', 'tls-ciphersuites', 'key-direction', 'fast-io',
    'explicit-exit-notify', 'sndbuf', 'rcvbuf', 'txqueuelen', 'mute',
    'ping-timer-rem', 'tls-client', 'auth-retry', 'setenv',
}
_INLINE = {'ca', 'tls-auth', 'tls-crypt'}
_NORD_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9.-]*\.nordvpn\.com', re.IGNORECASE)


def _pinned_hostname(identity):
    # Current official profiles pin the full subject as "CN=host" with the
    # default subject mode; older ones may explicitly pin only the name. Keep
    # the original directive verbatim, including which comparison mode it uses.
    if len(identity) == 1 or len(identity) == 2 and identity[1] == 'subject':
        if not identity[0].startswith('CN='):
            raise ValueError('An exact Nord certificate subject is required')
        hostname = identity[0][3:]
    elif len(identity) == 2 and identity[1] == 'name':
        hostname = identity[0]
    else:
        raise ValueError('An exact Nord server certificate identity is required')
    if not _NORD_NAME.fullmatch(hostname):
        raise ValueError('An exact Nord server certificate identity is required')
    return hostname


def _parse(text, *, managed=False):
    if not isinstance(text, str) or '\x00' in text or len(text) > 200_000:
        raise ValueError('Invalid OpenVPN profile input')
    directives, blocks, ordered = {}, {}, []
    block, body = None, []
    for line in text.splitlines():
        stripped = line.strip()
        if block:
            if stripped == f'</{block}>':
                body.append(line)
                blocks[block] = '\n'.join(body)
                ordered.append(('inline', block, blocks[block]))
                block, body = None, []
            else:
                if stripped.startswith('<'):
                    raise ValueError('Nested or mismatched inline block')
                body.append(line)
            continue
        if not stripped or stripped.startswith(('#', ';')):
            continue
        if stripped.startswith('<'):
            match = re.fullmatch(r'<([a-z-]+)>', stripped)
            if not match or match[1] not in _INLINE or match[1] in blocks:
                raise ValueError('Unsupported or duplicate inline block')
            block, body = match[1], [line]
            continue
        tokens = shlex.split(stripped, comments=True)
        if not tokens:
            continue
        name, args = tokens[0], tokens[1:]
        if name in _MANAGED_HOOKS:
            if not managed or args != _MANAGED_HOOKS[name]:
                raise ValueError('External OpenVPN hooks are forbidden')
        elif name not in _CONTROLLED | _RETAINED:
            raise ValueError('Unsupported OpenVPN directive')
        if name == 'setenv' and args != ['CLIENT_CERT', '0']:
            raise ValueError('Unsupported OpenVPN environment setting')
        if name == 'remote':
            directives.setdefault('__remotes__', []).append(args)
        elif name in directives:
            raise ValueError('Duplicate OpenVPN directive')
        if name != 'remote' or name not in directives:
            directives[name] = args
        ordered.append(('directive', name, stripped))
    if block:
        raise ValueError('Unclosed inline block')
    if 'ca' not in blocks or '-----BEGIN CERTIFICATE-----' not in blocks['ca'] or '-----END CERTIFICATE-----' not in blocks['ca']:
        raise ValueError('An inline certificate authority is required')
    if directives.get('remote-cert-tls') != ['server']:
        raise ValueError('Server certificate verification is mandatory')
    identity = directives.get('verify-x509-name', [])
    _pinned_hostname(identity)
    return directives, blocks, ordered


def _endpoint(endpoint, policy):
    c = validate_config(policy)
    e = {'address': str(ipaddress.IPv4Address(endpoint['address'])),
         'port': int(endpoint['port']), 'protocol': endpoint['protocol']}
    if e not in [{k: item[k] for k in e} for item in c['vpn_endpoints']]:
        raise ValueError('Profile endpoint is outside the inspected policy')
    return e, c


def _check_remote(directives, endpoint):
    # Official Nord profiles can list several ports for the same identity.
    # Select one actual official transport; never combine identities/profiles.
    for remote in directives.get('__remotes__', []):
        if len(remote) not in (2, 3) or int(remote[1]) != endpoint['port']:
            continue
        try:
            address_matches = str(ipaddress.IPv4Address(remote[0])) == endpoint['address']
        except ipaddress.AddressValueError:
            address_matches = remote[0].lower() == _pinned_hostname(directives['verify-x509-name']).lower()
        proto = remote[2] if len(remote) == 3 else directives.get('proto', [''])[0]
        if address_matches and proto.startswith(endpoint['protocol']):
            return
    raise ValueError('No official remote matches the inspected endpoint')


def render_profile(config, endpoint, policy):
    e, c = _endpoint(endpoint, policy)
    directives, blocks, ordered = _parse(config)
    _check_remote(directives, e)
    result = [text for kind, name, text in ordered if kind == 'inline' or name in _RETAINED]
    result += [
        f'dev {c["tunnel_interface"]}', 'dev-type tun',
        'proto ' + ('udp4' if e['protocol'] == 'udp' else 'tcp4-client'),
        f'remote {e["address"]} {e["port"]}', 'route-nopull',
        'auth-user-pass /etc/homelab-vpn/nord-auth', 'auth-nocache',
        f'mark {c["direct_mark"]}', 'connect-retry 2 10', 'connect-timeout 10',
        'connect-retry-max 1', 'remap-usr1 SIGTERM', 'ping 10', 'ping-restart 45',
        'verb 3', 'script-security 2',
        f'route-up "/usr/bin/python3 {_RUNTIME} tunnel-up"',
        f'down "/usr/bin/python3 {_RUNTIME} tunnel-down"', 'down-pre',
    ]
    text = '\n'.join(result) + '\n'
    validate_rendered_profile(text, e, c)
    return text


def validate_rendered_profile(text, endpoint, policy):
    """Check a root-owned stored profile before copying it into runtime state."""
    e, c = _endpoint(endpoint, policy)
    directives, blocks, ordered = _parse(text, managed=True)
    _check_remote(directives, e)
    if len(directives['__remotes__']) != 1:
        raise ValueError('Stored profile must contain exactly one selected remote')
    required = {
        **_MANAGED_HOOKS,
        'dev': [c['tunnel_interface']], 'dev-type': ['tun'],
        'proto': ['udp4' if e['protocol'] == 'udp' else 'tcp4-client'],
        'remote': [e['address'], str(e['port'])],
        'route-nopull': [], 'auth-user-pass': ['/etc/homelab-vpn/nord-auth'],
        'auth-nocache': [], 'mark': [str(c['direct_mark'])],
        'connect-retry-max': ['1'], 'remap-usr1': ['SIGTERM'],
        'connect-timeout': ['10'], 'connect-retry': ['2', '10'],
        'ping': ['10'], 'ping-restart': ['45'], 'verb': ['3'],
    }
    if any(directives.get(key) != value for key, value in required.items()):
        raise ValueError('Stored profile does not match managed transport policy')
    if any(key in directives for key in _CONTROLLED - required.keys()):
        raise ValueError('Stored profile has an unmanaged network or transport setting')
    return True
