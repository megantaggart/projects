import importlib.util
from pathlib import Path
import unittest

spec=importlib.util.spec_from_file_location('k3s_node',Path(__file__).parents[1]/'tools/k3s_node.py')
node=importlib.util.module_from_spec(spec);spec.loader.exec_module(node)


def fixture():
    return {'apiVersion':'v1','kind':'ConfigMap','metadata':{'name':'coredns','namespace':'kube-system'},
            'data':{'Corefile':'.:53 {\n forward . 192.168.50.1 192.168.50.2 {\n policy sequential\n failover SERVFAIL REFUSED\n }\n}\n'}}


class ManagedTests(unittest.TestCase):
    def test_initial_bootstrap_default_is_unchanged(self):
        self.assertIsNone(node.managed_coredns_content(None,'server'))
        self.assertIsNone(node.managed_coredns_content(None,'agent'))

    def test_replacement_server_payload_is_deterministic(self):
        self.assertEqual(node.managed_coredns_content(fixture(),'server'),node.managed_coredns_content(fixture(),'server'))

    def test_worker_or_unrelated_resource_is_rejected(self):
        with self.assertRaises(ValueError):node.managed_coredns_content(fixture(),'agent')
        bad=fixture();bad['kind']='Secret'
        with self.assertRaises(ValueError):node.managed_coredns_content(bad,'server')

    def test_public_resolver_or_no_rcode_failover_is_rejected(self):
        for old,new in [('192.168.50.1','1.1.1.1'),(' failover SERVFAIL REFUSED\n','')]:
            bad=fixture();bad['data']['Corefile']=bad['data']['Corefile'].replace(old,new)
            with self.assertRaises(ValueError):node.managed_coredns_content(bad,'server')


if __name__=='__main__':unittest.main()
