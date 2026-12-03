"""Sanitised read-only inspection of CoreDNS forwarding shape."""
import ipaddress
import json
import subprocess

cm=json.loads(subprocess.run(['k3s','kubectl','-n','kube-system','get','configmap','coredns','-o','json'],capture_output=True,text=True,check=True).stdout)
rows=[]
for line in cm['data']['Corefile'].splitlines():
    parts=line.split()
    if parts[:2]!=['forward','.']:
        continue
    ips=[]
    for word in parts[2:]:
        try:ips.append(ipaddress.ip_address(word))
        except ValueError:pass
    rows.append({'system_resolv':'/etc/resolv.conf' in parts,'address_count':len(ips),
                 'private_addresses_only':bool(ips) and all(ip.is_private for ip in ips),
                 'block':'{' in parts,'single_spaces':line.strip()==' '.join(parts)})
print(json.dumps({'forward_shapes':rows}))
