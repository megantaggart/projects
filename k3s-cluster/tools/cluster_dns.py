"""Render only guarded LAN DNS proxies, never raw public resolver fallback."""
import ipaddress


def validate_proxies(proxies):
    result = [str(ipaddress.IPv4Address(value)) for value in proxies]
    private = [ipaddress.ip_network(value) for value in
               ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16')]
    if not 1 <= len(result) <= 15 or len(set(result)) != len(result):
        raise ValueError('One to fifteen distinct controlled proxies required')
    if any(not any(ipaddress.ip_address(value) in network for network in private)
           for value in result):
        raise ValueError('Only private controlled LAN proxies are allowed')
    return result


def render_forward(proxies, indent='    '):
    proxies = validate_proxies(proxies)
    if not isinstance(indent,str) or any(value != ' ' for value in indent):
        raise ValueError('Indentation must contain only spaces')
    return '\n'.join([indent+'forward . '+' '.join(proxies)+' {',
                      indent+'    policy sequential',
                      indent+'    failover SERVFAIL REFUSED',
                      indent+'}'])


def replace_single_proxy(corefile, old_proxy, new_proxies):
    old = validate_proxies([old_proxy])[0]
    return _replace_line(corefile,'forward . '+old,new_proxies)


def replace_system_resolv(corefile,new_proxies):
    return _replace_line(corefile,'forward . /etc/resolv.conf',new_proxies)


def _replace_line(corefile,wanted,new_proxies):
    lines = corefile.splitlines()
    matches = [i for i,line in enumerate(lines) if line.strip()==wanted]
    if len(matches)!=1:
        raise ValueError('Expected exactly one existing controlled forward line')
    position=matches[0]
    indent=lines[position][:-len(lines[position].lstrip(' '))] if lines[position].startswith(' ') else ''
    lines[position]=render_forward(new_proxies,indent)
    return '\n'.join(lines)+'\n'
