"""Public unit rendering and post-bootstrap capability verification only."""
import unittest
from tools import bangle_stored_service as service


class StoredServiceTests(unittest.TestCase):
    def test_system_scope_is_explicit_and_only_raw_startup_capability_is_granted(self):
        text=service.render_service('/home/megan/synthetic/.venv/bin/python','synthetic-gateway','/mnt/nas/synthetic/code','/mnt/nas/synthetic')
        self.assertTrue(text.startswith(service.HEADER))
        for expected in ('User=megan','Group=megan','AmbientCapabilities=CAP_NET_RAW','CapabilityBoundingSet=CAP_NET_RAW',
                         'NoNewPrivileges=yes','MemorySwapMax=0','LimitCORE=0','StandardOutput=null','StandardError=null','WantedBy=multi-user.target',
                         '--stored-key-proof'):
            self.assertIn(expected,text)
        self.assertNotIn('NET_ADMIN',text);self.assertNotIn('WantedBy=default.target',text)
        self.assertIn('ReadWritePaths="/mnt/nas/synthetic" "/run/user/1000"',text)
        self.assertIn('ReadOnlyPaths="/mnt/nas/synthetic/code"',text)
        self.assertIn('InaccessiblePaths=/tmp /var/tmp',text)
        self.assertEqual(service.UNIT_PATH,'/etc/systemd/system/health-monitor-bangle-stored-key.service')
        with self.assertRaises(ValueError):service.render_service('/home/megan/synthetic/.venv/bin/python','synthetic-gateway','/mnt/code','/')

    def test_effective_permitted_inheritable_and_ambient_must_all_be_zero(self):
        good='Uid:\t1000\t1000\t1000\t1000\nNoNewPrivs:\t1\n'+''.join(name+':\t00000000\n' for name in ('CapEff','CapPrm','CapInh','CapAmb'))
        self.assertTrue(service.verify_dropped_process_status(good,1000))
        for name in ('CapEff','CapPrm','CapInh','CapAmb'):
            with self.subTest(field=name),self.assertRaises(ValueError):service.verify_dropped_process_status(good.replace(name+':\t00000000',name+':\t00002000'),1000)
        with self.assertRaises(ValueError):service.verify_dropped_process_status(good.replace('NoNewPrivs:\t1','NoNewPrivs:\t0'),1000)


if __name__=='__main__':unittest.main()
