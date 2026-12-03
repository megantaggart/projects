import copy
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from render_lan_ingress import render


def config():
    return {'reservation_confirmed': True, 'lan_cidr': '192.168.48.0/22',
            'reserved_pool': '192.168.51.0/24',
            'occupied_addresses': ['192.168.50.1','192.168.50.10','192.168.50.11'],
            'dhcp_ranges': [['192.168.50.100','192.168.50.199']],
            'nodes': [{'name':'worker-a','interface':'eno1','address':'192.168.50.10','wired':True},
                      {'name':'worker-b','interface':'eth0','address':'192.168.50.11','wired':True}],
            'services': [{'namespace':'health','name':'dashboard-lan','selector':{'app':'dashboard'},
                          'address':'192.168.51.10','port':8074,'target_port':8080},
                         {'namespace':'monitoring','name':'wall-lan','selector':{'app':'wall'},
                          'address':'192.168.51.11','port':19091,'target_port':8080}]}


class LanIngressTests(unittest.TestCase):
    def test_dedicated_addresses_are_lan_only_without_application_node_ports(self):
        items=render(config())['items']
        pool=items[0]['spec']
        self.assertEqual(pool, {'addresses':['192.168.51.0/24'],'autoAssign':False})
        services=[x for x in items if x['kind']=='Service']
        self.assertEqual(len(services),2)
        for service, address in zip(services, ['192.168.51.10','192.168.51.11']):
            self.assertFalse(service['spec']['allocateLoadBalancerNodePorts'])
            self.assertEqual(service['spec']['externalTrafficPolicy'],'Local')
            self.assertEqual(service['spec']['loadBalancerSourceRanges'],['192.168.48.0/22'])
            self.assertEqual(service['metadata']['annotations']['metallb.io/loadBalancerIPs'],
                             address)
            self.assertNotIn('metallb.io/allow-shared-ip',service['metadata']['annotations'])

    def test_advertisements_are_pinned_to_each_wired_interface(self):
        ads=[x for x in render(config())['items'] if x['kind']=='L2Advertisement']
        self.assertEqual(len(ads),2)
        self.assertEqual(ads[0]['spec']['interfaces'],['eno1'])
        self.assertEqual(ads[1]['spec']['interfaces'],['eth0'])
        self.assertNotIn('serviceSelectors',ads[0]['spec'])

    def test_lan_ingress_does_not_relax_existing_egress_policies(self):
        policies=[x for x in render(config())['items'] if x['kind']=='NetworkPolicy']
        self.assertEqual(len(policies),2)
        for policy in policies:
            self.assertEqual(policy['spec']['policyTypes'],['Ingress'])
            self.assertNotIn('egress',policy['spec'])
            self.assertEqual(policy['spec']['ingress'][0]['from'],
                             [{'ipBlock':{'cidr':'192.168.48.0/22'}}])

    def test_missing_reservation_never_activates_an_apparently_free_ip(self):
        for value in (None, False, 'yes', 1):
            c=config();c['reservation_confirmed']=value
            with self.assertRaises(ValueError): render(c)

    def test_node_origin_policy_allows_exact_gateways_without_a_pod_subnet(self):
        c=config();c['node_client_cidrs']=['172.20.5.0/32','172.20.5.1/32']
        policies=[x for x in render(c)['items'] if x['kind']=='NetworkPolicy']
        self.assertEqual(policies[0]['spec']['ingress'][0]['from'],[
            {'ipBlock':{'cidr':'192.168.48.0/22'}},
            {'ipBlock':{'cidr':'172.20.5.0/32'}}, {'ipBlock':{'cidr':'172.20.5.1/32'}}])
        for invalid in ('172.20.5.0/24','8.8.8.8/32','::1/128'):
            c=config();c['node_client_cidrs']=[invalid]
            with self.assertRaises(ValueError):render(c)

    def test_rejects_dhcp_and_known_device_collisions(self):
        c=config();c['dhcp_ranges']=[['192.168.51.100','192.168.51.200']]
        with self.assertRaises(ValueError): render(c)
        c=config();c['occupied_addresses'].append('192.168.51.10')
        with self.assertRaises(ValueError): render(c)

    def test_rejects_public_off_lan_and_reserved_addresses(self):
        for ip in ('8.8.8.8','192.168.52.240','192.168.51.0','192.168.51.255'):
            c=config();c['services'][0]['address']=ip
            with self.assertRaises(ValueError): render(c)

    def test_rejects_duplicate_addresses_or_services(self):
        c=config();c['services'][1]['address']=c['services'][0]['address']
        with self.assertRaises(ValueError): render(c)
        c=config();c['services'].append(copy.deepcopy(c['services'][0]))
        with self.assertRaises(ValueError): render(c)

    def test_rejects_wifi_single_host_and_unsafe_interface(self):
        for change in ('wifi','single','injection','offlan'):
            c=config()
            if change=='wifi':c['nodes'][0]['wired']=False
            if change=='single':c['nodes']=c['nodes'][:1]
            if change=='injection':c['nodes'][0]['interface']='eth0;command'
            if change=='offlan':c['nodes'][0]['address']='192.168.52.2'
            with self.assertRaises(ValueError): render(c)


if __name__=='__main__':unittest.main()
