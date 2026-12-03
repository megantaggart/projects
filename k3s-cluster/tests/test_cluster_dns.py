import importlib.util
from pathlib import Path
import unittest

spec=importlib.util.spec_from_file_location('cluster_dns',Path(__file__).parents[1]/'tools/cluster_dns.py')
dns=importlib.util.module_from_spec(spec);spec.loader.exec_module(dns)


class ClusterDnsTests(unittest.TestCase):
    def test_only_distinct_private_proxies_are_allowed(self):
        for proxies in [['1.1.1.1'],['127.0.0.1'],['192.168.50.1','192.168.50.1'],['100.64.0.1'],[]]:
            with self.subTest(proxies=proxies),self.assertRaises(ValueError):dns.validate_proxies(proxies)

    def test_explicit_error_failover_keeps_legitimate_negative_answers(self):
        text=dns.render_forward(['192.168.50.1','192.168.50.2','192.168.50.3'])
        self.assertIn('policy sequential',text)
        self.assertIn('failover SERVFAIL REFUSED',text)
        self.assertNotIn('NXDOMAIN',text)

    def test_minimal_replacement_preserves_other_plugins(self):
        before='.:53 {\n    kubernetes cluster.local\n    forward . 192.168.50.1\n    cache 30\n    reload\n}\n'
        after=dns.replace_single_proxy(before,'192.168.50.1',['192.168.50.1','192.168.50.2'])
        self.assertIn('    kubernetes cluster.local\n',after)
        self.assertIn('    cache 30\n    reload\n',after)
        self.assertIn('    forward . 192.168.50.1 192.168.50.2 {\n        policy sequential',after)

    def test_unexpected_or_duplicate_forward_source_is_rejected(self):
        for core in ['forward . /etc/resolv.conf\n','forward . 192.168.50.1\nforward . 192.168.50.1\n']:
            with self.assertRaises(ValueError):dns.replace_single_proxy(core,'192.168.50.1',['192.168.50.1','192.168.50.2'])

    def test_packaged_resolver_source_is_replaced_only_when_exactly_expected(self):
        before='.:53 {\n    forward . /etc/resolv.conf\n    reload\n}\n'
        after=dns.replace_system_resolv(before,['192.168.50.1','192.168.50.2'])
        self.assertNotIn('/etc/resolv.conf',after)
        self.assertIn('failover SERVFAIL REFUSED',after)
        with self.assertRaises(ValueError):dns.replace_system_resolv(before+before,['192.168.50.1','192.168.50.2'])


if __name__=='__main__':unittest.main()
