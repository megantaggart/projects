"""Prepare one inspected wired host for L2 ingress; never assigns an address.

JSON stdin: bind_ip, interface, peer_ips, optional collision_addresses. The latter
are duplicate-address probes only; absence of replies is not a DHCP exclusion.
"""
import ipaddress
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys


def run(arguments, *, timeout=45):
    return subprocess.run(arguments,capture_output=True,text=True,timeout=timeout,check=True)


def prepare(settings):
    from render_lan_ingress import private_ip
    bind=private_ip(settings['bind_ip'])
    peers=sorted({str(private_ip(ip)) for ip in settings['peer_ips']})
    if len(peers)<2 or str(bind) not in peers:
        raise ValueError('Expected distinct explicit ingress peers including this host')
    interface=settings['interface']
    if not re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9_.-]{0,14}',interface):
        raise ValueError('Invalid physical interface')
    device=Path('/sys/class/net')/interface
    if (device/'wireless').exists() or (device/'carrier').read_text().strip()!='1':
        raise ValueError('A connected wired LAN interface is required')
    addresses=json.loads(run(['ip','-j','-4','address','show','dev',interface]).stdout)
    networks=[ipaddress.IPv4Interface(a['local']+'/'+str(a['prefixlen'])).network
        for link in addresses for a in link.get('addr_info',[]) if a.get('local')==str(bind)]
    if len(networks)!=1 or any(private_ip(ip) not in networks[0] for ip in peers):
        raise ValueError('Peers must belong to the inspected connected LAN')
    targets=[str(private_ip(ip)) for ip in settings.get('collision_addresses',[])]
    if any(ipaddress.IPv4Address(ip) not in networks[0] or ip in peers for ip in targets):
        raise ValueError('Collision probes must target distinct addresses on this LAN')
    if targets and not shutil.which('arping'):
        run(['ip','netns','exec','homelab-update','apt-get','install','-y','iputils-arping'],timeout=240)
    checks=[]
    for ip in targets:
        result=subprocess.run(['arping','-D','-I',interface,'-c','3','-w','4',ip],
                              capture_output=True,text=True,timeout=10)
        checks.append({'address':ip,'code':result.returncode,
                       'stdout':result.stdout,'stderr':result.stderr})
        if result.returncode:raise RuntimeError('Address collision or failed ARP probe; no assignment made')
    # Only this service's gossip port; no general firewall enable/flush.
    rules='table inet homelab_ingress { chain input { type filter hook input priority -30; policy accept;\n'
    allowed=', '.join(['127.0.0.1',*peers])
    rules+='meta nfproto ipv4 tcp dport 7946 ip saddr != { '+allowed+' } drop\n'
    rules+='meta nfproto ipv4 udp dport 7946 ip saddr != { '+allowed+' } drop\n'
    rules+='meta nfproto ipv6 tcp dport 7946 ip6 saddr != ::1 drop\n'
    rules+='meta nfproto ipv6 udp dport 7946 ip6 saddr != ::1 drop\n}\n}\n'
    root=Path('/etc/homelab-ingress');root.mkdir(mode=0o700,exist_ok=True)
    rules_path=root/'peer-firewall.nft';rules_path.write_text(rules);rules_path.chmod(0o600)
    run(['nft','-c','-f',str(rules_path)])
    subprocess.run(['nft','add','table','inet','homelab_ingress'],capture_output=True)
    atomic='delete table inet homelab_ingress\n'+rules
    apply_path=root/'apply-peer-firewall.nft';apply_path.write_text(atomic);apply_path.chmod(0o600)
    unit=Path('/etc/systemd/system/homelab-ingress-firewall.service')
    # Ensure the table exists at boot; replace only our table in one transaction.
    unit.write_text('[Unit]\nDescription=Restrict LAN ingress membership to its inspected peers\nAfter=nftables.service\nBefore=k3s.service k3s-agent.service\n[Service]\nType=oneshot\nRemainAfterExit=yes\nExecStartPre=-/usr/sbin/nft add table inet homelab_ingress\nExecStart=/usr/sbin/nft -f /etc/homelab-ingress/apply-peer-firewall.nft\n[Install]\nWantedBy=multi-user.target\n')
    unit.chmod(0o644)
    if shutil.which('ufw'):
        for peer in peers:
            if peer==str(bind):continue
            for protocol in ('tcp','udp'):
                run(['ufw','allow','from',peer,'to',str(bind),'port','7946','proto',protocol])
    run(['systemctl','daemon-reload'])
    run(['systemctl','enable','--now','homelab-ingress-firewall.service'])
    return {'peer_firewall_active':True,'arp_checks':checks,
            'assigned_addresses':False,'interface':interface,'bind_ip':str(bind),'peer_ips':peers}


if __name__=='__main__':print(json.dumps(prepare(json.load(sys.stdin))))
