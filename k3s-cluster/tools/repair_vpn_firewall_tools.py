"""Finish an interrupted fresh VPN install after adding native iptables.

Uses the already isolated update namespace. Never enables ordinary WAN fallback
and never reboots or restarts application services.
"""
import importlib
import ipaddress
import json
import os
from pathlib import Path
import shutil
import socket
import sys
import time


def main():
    if os.geteuid() != 0:
        raise RuntimeError('Root required')
    sys.path.insert(0, '/usr/local/libexec/homelab-vpn')
    import vpn_runtime as v
    c = v.config()
    v.run(['systemctl','restart','homelab-vpn-bootstrap-rollback.timer'])
    assert v.run(['systemctl','is-active','homelab-vpn-bootstrap-rollback.timer']).returncode == 0
    # APT is deliberately allowed direct only inside this namespace.
    probe = ['ip','netns','exec',c['update_namespace'],'curl','-4','-sSf',
             '--max-time','6','https://api.ipify.org']
    direct = v.run(probe, check=False, timeout=10).returncode == 0
    bundled_used = False
    if not direct:
        candidates = [Path('/var/lib/rancher/k3s/data/current/bin/iptables'),
                      Path('/var/lib/rancher/k3s/data/current/bin/aux/iptables')]
        bundled = next((path for path in candidates if path.is_file() and
                        'nf_tables' in v.run([str(path),'--version'],check=False).stdout), None)
        if bundled is None:
            raise RuntimeError('No matching bundled nftables compatibility tool')
        original = os.environ.get('PATH','')
        try:
            os.environ['PATH'] = str(bundled.parent) + os.pathsep + original
            # Only the existing updater and tunnel rules owned by this runtime.
            v.forwarding(c)
            bundled_used = True
        finally:
            os.environ['PATH'] = original
        assert v.run(probe, check=False, timeout=10).returncode == 0
    v.run(['ip','netns','exec',c['update_namespace'],'apt-get',
           '-o','DPkg::Lock::Timeout=120','install','-y','--no-install-recommends',
           'iptables'], timeout=240)
    native = shutil.which('iptables')
    assert native and 'nf_tables' in v.run([native,'--version']).stdout
    v.run(['systemctl','reset-failed','homelab-vpn-guard.service'],check=False)
    v.run(['systemctl','start','homelab-vpn-guard.service'])
    assert v.firewall_verified(c) and v.routing_verified(c)
    v.run(['systemctl','start','homelab-vpn-dns.service'])
    # Original files were backed up by the interrupted installer. Complete only
    # its remaining DNS/client steps; do not recreate the installation directory.
    previous = json.loads(Path('/etc/homelab-vpn/previous-files.json').read_text())
    assert '/etc/resolv.conf' in previous
    cluster = json.loads(Path('/etc/rancher/k3s/config.yaml').read_text())
    own = str(ipaddress.IPv4Address(cluster['node-ip']))
    resolver = Path('/etc/resolv.conf')
    if resolver.is_symlink():
        resolver.unlink()
    v.atomic(resolver, 'nameserver 127.0.0.55\nnameserver '+own+
             '\nsearch home.arpa\noptions timeout:2 attempts:2\n', 0o644)
    if Path('/etc/NetworkManager').is_dir():
        v.atomic(Path('/etc/NetworkManager/conf.d/95-homelab-vpn-dns.conf'),
                 '[main]\ndns=none\nrc-manager=unmanaged\n', 0o644)
        v.run(['nmcli','general','reload'], check=False)
    v.run(['systemctl','start','homelab-vpn-client.service','homelab-vpn-status.timer'])
    for _ in range(35):
        time.sleep(2)
        status = v.check_status(c)
        if status['healthy']:
            break
    report = {'native_iptables_installed':True,'bundled_tool_needed':bundled_used,
              'vpn':status,'updates_direct':v.run(probe,check=False,timeout=10).returncode==0,
              'local_dns_available':bool(socket.getaddrinfo('k3s-cp-01.home.arpa',6443)),
              'kodi_active':v.run(['systemctl','is-active','kodi-tv.service'],check=False).returncode==0,
              'k3s_active':v.run(['systemctl','is-active','k3s.service'],check=False).returncode==0,
              'clock_synchronized':'Normal' in v.run(['chronyc','tracking'],check=False).stdout}
    print(json.dumps(report))


if __name__ == '__main__':
    main()
