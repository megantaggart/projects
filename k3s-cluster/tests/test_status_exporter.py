"""Synthetic operational receipts only; never read real infrastructure data."""
import importlib.util
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

spec = importlib.util.spec_from_file_location('status_exporter', Path(__file__).parents[1] / 'tools/status_exporter.py')
exporter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(exporter)


def config():
    return {'bind': '127.0.0.1', 'allow_clients': ['127.0.0.1/32'],
            'sources': {'vpn': {'path': '/run/synthetic/vpn.json', 'kind': 'vpn', 'max_age_seconds': 60}}}


def receipt(**overrides):
    return dict(timestamp=1000, healthy=True, connected=True, double_vpn=True,
                guard_enforced=True, direct_fallback=False, **overrides)


class StatusExporterTests(unittest.TestCase):
    def test_private_bind_and_explicit_clients_required(self):
        for bind in ['0.0.0.0', '8.8.8.8', '::', '::1']:
            with self.subTest(bind=bind), self.assertRaises(ValueError):
                exporter.validate_config(dict(config(), bind=bind))
        with self.assertRaises(ValueError):
            exporter.validate_config(dict(config(), allow_clients=[]))
        exporter.validate_config(config())

    def test_missing_receipt_is_not_healthy(self):
        def missing(_):
            raise FileNotFoundError()
        result = exporter.metrics(config(), now=1001, reader=missing)
        self.assertIn('homelab_status_source_fresh{source="vpn"} 0', result)
        self.assertIn('homelab_status_source_healthy{source="vpn"} 0', result)

    def test_stale_and_future_receipts_are_not_healthy(self):
        for now in [900, 1061]:
            result = exporter.metrics(config(), now=now, reader=lambda _: receipt())
            self.assertIn('homelab_status_source_fresh{source="vpn"} 0', result)
            self.assertIn('homelab_vpn_connected{source="vpn"} 0', result)

    def test_complete_fresh_receipt_exposes_only_allowlisted_metrics(self):
        value = receipt()
        value.update(secret='SYNTHETIC-NEVER-EXPOSE', weight='SYNTHETIC-MEDICAL')
        result = exporter.metrics(config(), now=1001, reader=lambda _: value)
        self.assertIn('homelab_status_source_healthy{source="vpn"} 1', result)
        self.assertIn('homelab_vpn_direct_fallback{source="vpn"} 0', result)
        self.assertNotIn('SYNTHETIC', result)
        self.assertNotIn('secret', result)

    def test_incomplete_vpn_state_is_unknown(self):
        result = exporter.metrics(config(), now=1001, reader=lambda _: {'timestamp': 1000, 'healthy': True})
        self.assertIn('homelab_status_source_present{source="vpn"} 0', result)

    def test_untrusted_writable_or_symlink_receipts_are_rejected(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'status.json'
            path.write_text(json.dumps(receipt()))
            path.chmod(0o644)
            self.assertTrue(exporter.read_receipt(path, trusted_uid=os.getuid())['healthy'])
            with self.assertRaises(ValueError):
                exporter.read_receipt(path, trusted_uid=os.getuid() + 1)
            path.chmod(0o666)
            with self.assertRaises(ValueError):
                exporter.read_receipt(path, trusted_uid=os.getuid())
            path.chmod(0o644)
            link = Path(directory) / 'link.json'
            link.symlink_to(path)
            with self.assertRaises(OSError):
                exporter.read_receipt(link, trusted_uid=os.getuid())

    def test_invalid_receipt_types_and_size_rejected(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'status.json'
            for value in [{'timestamp': True, 'healthy': True}, {'timestamp': 1000, 'healthy': 'true'}, ['bad']]:
                path.write_text(json.dumps(value)); path.chmod(0o644)
                with self.assertRaises(ValueError):
                    exporter.read_receipt(path, trusted_uid=os.getuid())
            path.write_text('x' * 8193)
            with self.assertRaises(ValueError):
                exporter.read_receipt(path, trusted_uid=os.getuid())


if __name__ == '__main__':
    unittest.main()
