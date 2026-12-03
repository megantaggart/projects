import ast
import copy
from pathlib import Path
import unittest
source=Path(__file__).resolve().parents[1]/'tools'/'qbittorrent_handover_host.py'
node=next(v for v in ast.parse(source.read_text()).body if isinstance(v,ast.FunctionDef) and v.name=='valid_domain_exception')
scope={};exec(compile(ast.Module(body=[node],type_ignores=[]),str(source),'exec'),scope)
def receipt():return {'owner_generation':'owner-test','canonical_vip_fingerprint':'v'*64,'domain_update':{
 'changed':False,'proof_method':'fresh-current-minus-exact-canonical-vip','exact_original_baseline_reconstructed':True,
 'before_fingerprint':'b'*64,'after_fingerprint':'a'*64,'requested_ip_fingerprint':'v'*64,
 **{k:True for k in ('requested_ip_present','existing_entries_preserved','host_validation_unchanged','csrf_unchanged','authentication_policy_unchanged')}}}
class DomainException(unittest.TestCase):
 def valid(self,value):return scope['valid_domain_exception'](value,'b'*64,'a'*64,'owner-test','v'*64)
 def test_exact_owner_baseline_current_and_vip_mapping_passes(self):self.assertTrue(self.valid(receipt()))
 def test_wrong_owner_or_vip_rejected(self):
  for key in ('owner_generation','canonical_vip_fingerprint'):
   value=receipt();value[key]='different';self.assertFalse(self.valid(value))
 def test_changed_current_or_baseline_and_relaxed_security_rejected(self):
  for key in ('before_fingerprint','after_fingerprint','requested_ip_fingerprint'):
   value=receipt();value['domain_update'][key]='different';self.assertFalse(self.valid(value))
  for key in ('requested_ip_present','existing_entries_preserved','host_validation_unchanged','csrf_unchanged','authentication_policy_unchanged'):
   value=receipt();value['domain_update'][key]=False;self.assertFalse(self.valid(value))
 def test_historical_or_unproven_receipts_are_not_relabelled(self):
  value=receipt();value['domain_update'].pop('proof_method');self.assertFalse(self.valid(value))
  value=receipt();value['domain_update']['exact_original_baseline_reconstructed']=False;self.assertFalse(self.valid(value))
