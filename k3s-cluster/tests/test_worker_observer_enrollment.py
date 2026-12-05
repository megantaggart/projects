"""Adding one worker preserves voter roles and every unrelated private setting."""
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('worker_enrollment', Path(__file__).resolve().parents[1] / 'tools/worker_observer_enrollment.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class EnrollmentTests(unittest.TestCase):
    def setUp(self):
        self.config = {'expected_nodes': ['k3s-cp-01', 'k3s-cp-02', 'k3s-cp-03', 'k3s-worker-01'],
                       'expected_voters': ['k3s-cp-01', 'k3s-cp-02', 'k3s-cp-03'],
                       'frontends': {'synthetic': {'retained': True}}, 'future_field': ['preserved']}

    def test_enrollment_is_idempotent_and_preserves_unrelated_fields(self):
        result = module.enroll(self.config, 'k3s-worker-02')
        self.assertEqual(result['expected_nodes'], [*self.config['expected_nodes'], 'k3s-worker-02'])
        self.assertNotIn('k3s-worker-02', self.config['expected_nodes'])
        for key in self.config.keys() - {'expected_nodes'}:
            self.assertEqual(result[key], self.config[key])
        self.assertEqual(module.enroll(result, 'k3s-worker-02'), result)

    def test_enrollment_cannot_change_voters_or_accept_unknown_membership(self):
        for worker in ('k3s-cp-04', 'invalid;command'):
            with self.assertRaises(ValueError):
                module.enroll(self.config, worker)
        with self.assertRaises(ValueError):
            module.enroll({**self.config, 'expected_voters': []}, 'k3s-worker-02')

    def test_gpu_workstation_joins_roster_without_becoming_voter(self):
        result=module.enroll(self.config,'k3s-gpu-02')
        self.assertIn('k3s-gpu-02',result['expected_nodes'])
        self.assertEqual(result['expected_voters'],self.config['expected_voters'])


if __name__ == '__main__':
    unittest.main()
