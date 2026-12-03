"""Render explicit, DHCP-reserved LAN load-balancer addresses and services.

Pure rendering only. Inputs containing actual addresses, interfaces and service
identities belong on NAS, never in this repository. No router changes are made.
"""
import ipaddress
import json
import re
import sys


PRIVATE = tuple(ipaddress.ip_network(n) for n in
                ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16'))
NAME = re.compile(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z')


def private_ip(value):
    address = ipaddress.IPv4Address(value)
    if not any(address in network for network in PRIVATE):
        raise ValueError('Only explicit RFC1918 IPv4 addresses are accepted')
    return address


def name(value):
    if not isinstance(value, str) or not NAME.fullmatch(value):
        raise ValueError('Expected a Kubernetes DNS label')
    return value


def render(config):
    if config.get('reservation_confirmed') is not True:
        raise ValueError('A DHCP exclusion/reservation must be confirmed before activation')
    network = ipaddress.IPv4Network(config['lan_cidr'], strict=True)
    if not any(network.subnet_of(n) for n in PRIVATE) or network.prefixlen > 29:
        raise ValueError('Expected an explicit private LAN subnet')
    pool = ipaddress.IPv4Network(config['reserved_pool'], strict=True)
    if not pool.subnet_of(network) or pool.prefixlen > 30:
        raise ValueError('Reserved service pool must be a subnet of the LAN')
    occupied = {private_ip(ip) for ip in config['occupied_addresses']}
    for bounds in config.get('dhcp_ranges', []):
        low, high = (private_ip(ip) for ip in bounds)
        if low not in network or high not in network or low > high:
            raise ValueError('Invalid DHCP range')
        if int(low) <= int(pool.broadcast_address) and int(high) >= int(pool.network_address):
            raise ValueError('Reserved pool overlaps the DHCP allocation range')
    nodes = config['nodes']
    if not isinstance(nodes, list) or len(nodes) < 2:
        raise ValueError('At least two wired ingress hosts are required')
    node_names = [name(n['name']) for n in nodes]
    if len(set(node_names)) != len(node_names):
        raise ValueError('Ingress hosts must be distinct')
    for node in nodes:
        if node.get('wired') is not True:
            raise ValueError('Only confirmed wired hosts may advertise this LAN address')
        if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,14}', node['interface']):
            raise ValueError('Expected an explicit Linux LAN interface')
        if private_ip(node['address']) not in network or private_ip(node['address']) in pool:
            raise ValueError('Ingress host must have a distinct address outside the service pool')
    objects = [{
        'apiVersion': 'metallb.io/v1beta1', 'kind': 'IPAddressPool',
        'metadata': {'name': 'homelab-lan', 'namespace': 'metallb-system'},
        'spec': {'addresses': [str(pool)], 'autoAssign': False},
    }]
    for node in nodes:
        objects.append({
            'apiVersion': 'metallb.io/v1beta1', 'kind': 'L2Advertisement',
            'metadata': {'name': 'homelab-lan-'+node['name'], 'namespace': 'metallb-system'},
            'spec': {'ipAddressPools': ['homelab-lan'],
                     'nodeSelectors': [{'matchLabels': {'kubernetes.io/hostname': node['name']}}],
                     'interfaces': [node['interface']]},
        })
    addresses = set()
    identities = set()
    services = config['services']
    if not services:
        raise ValueError('At least one explicit service is required')
    node_clients=[]
    for value in config.get('node_client_cidrs',[]):
        gateway=ipaddress.IPv4Network(value,strict=True)
        private_ip(str(gateway.network_address))
        if gateway.prefixlen!=32:
            raise ValueError('Node-origin access requires individual reviewed gateway /32s')
        node_clients.append(str(gateway))
    for service in services:
        namespace, service_name = name(service['namespace']), name(service['name'])
        identity = namespace, service_name
        if identity in identities:
            raise ValueError('Duplicate service identity')
        identities.add(identity)
        vip = private_ip(service['address'])
        if vip not in pool or vip in {pool.network_address, pool.broadcast_address}:
            raise ValueError('Service needs a usable address in the reserved pool')
        if vip in occupied or vip in addresses:
            raise ValueError('Service address conflicts with a device or another service')
        addresses.add(vip)
        port, target = service['port'], service['target_port']
        if any(isinstance(p, bool) or not isinstance(p, int) or not 1024 <= p <= 65535
               for p in (port, target)):
            raise ValueError('Expected explicit unprivileged TCP ports')
        selector = service['selector']
        if not isinstance(selector, dict) or not selector or any(
                not isinstance(k, str) or not isinstance(v, str) or not k or not v
                for k, v in selector.items()):
            raise ValueError('An existing application selector is required')
        objects.append({
            'apiVersion': 'v1', 'kind': 'Service',
            'metadata': {'name': service_name, 'namespace': namespace,
                         'annotations': {'metallb.io/address-pool': 'homelab-lan',
                                         'metallb.io/loadBalancerIPs': str(vip)}},
            'spec': {'type': 'LoadBalancer', 'allocateLoadBalancerNodePorts': False,
                     'externalTrafficPolicy': 'Local',
                     'loadBalancerSourceRanges': [str(network)],
                     'ipFamilyPolicy': 'SingleStack', 'ipFamilies': ['IPv4'],
                     'selector': selector,
                     'ports': [{'name': 'http', 'port': port, 'targetPort': target,
                                'protocol': 'TCP'}]},
        })
        objects.append({
            'apiVersion':'networking.k8s.io/v1','kind':'NetworkPolicy',
            'metadata':{'name':service_name,'namespace':namespace},
            'spec':{'podSelector':{'matchLabels':selector},'policyTypes':['Ingress'],
                    'ingress':[{'from':[{'ipBlock':{'cidr':c}} for c in
                                       [str(network),*sorted(set(node_clients))]],
                                'ports':[{'protocol':'TCP','port':target}]}]},
        })
    return {'apiVersion': 'v1', 'kind': 'List', 'items': objects}


def main():
    print(json.dumps(render(json.load(sys.stdin)), indent=2))


if __name__ == '__main__':
    main()
