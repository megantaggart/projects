"""Enrolling a known monitored fault must preserve its unhealthy result."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from availability_node import validate_initial_receipts


class InitialAvailabilityReceipts(unittest.TestCase):
    def test_known_auth_fault_is_enrolled_without_claiming_all_healthy(self):
        records={'frontend_qbittorrent':{'healthy':True,'timestamp':1000},
                 'qbittorrent_authentication':{'healthy':False,'timestamp':1000}}
        with self.assertRaises(RuntimeError):validate_initial_receipts(records,now=1001)
        self.assertFalse(validate_initial_receipts(records,require_all_healthy=False,now=1001))
        self.assertFalse(records['qbittorrent_authentication']['healthy'])
        records['qbittorrent_authentication']['healthy']=True
        self.assertTrue(validate_initial_receipts(records,now=1001))

    def test_fault_enrollment_still_rejects_stale_or_malformed_receipts(self):
        for receipt in [{'healthy':False,'timestamp':900},{'healthy':0,'timestamp':1000},
                        {'healthy':False,'timestamp':float('nan')},{'healthy':False}]:
            with self.subTest(receipt=receipt),self.assertRaises(RuntimeError):
                validate_initial_receipts({'synthetic':receipt},require_all_healthy=False,now=1001)
        with self.assertRaises(RuntimeError):validate_initial_receipts({},require_all_healthy=False,now=1001)


if __name__=='__main__':unittest.main()
