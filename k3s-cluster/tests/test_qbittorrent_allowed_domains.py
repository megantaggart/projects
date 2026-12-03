import ast
import ipaddress
import hashlib
import json
from pathlib import Path
import unittest
source=Path(__file__).resolve().parents[1]/'tools'/'qbittorrent_local_probe.py'
node=next(v for v in ast.parse(source.read_text()).body if isinstance(v,ast.FunctionDef) and v.name=='append_private_domain')
scope={'ipaddress':ipaddress}
exec(compile(ast.Module(body=[node],type_ignores=[]),str(source),'exec'),scope)
class ExactAllowedHost(unittest.TestCase):
 def test_appends_only_exact_private_address_preserving_old_entries(self):
  self.assertEqual(scope['append_private_domain']('localhost;example.invalid','192.168.55.13'),('localhost;example.invalid;192.168.55.13',True))
 def test_existing_entry_and_existing_wildcard_are_not_expanded(self):
  for domains in ('localhost;192.168.55.13','*'):
   self.assertEqual(scope['append_private_domain'](domains,'192.168.55.13'),(domains,False))
 def test_public_or_noncanonical_input_rejected(self):
  for value in ('1.1.1.1','example.invalid','192.168.55.13;*'):
   with self.assertRaises((AssertionError,ValueError)):scope['append_private_domain']('localhost',value)

class FreshBaselineProof(unittest.TestCase):
 def proof(self,domains,baseline):
  tree=ast.parse(source.read_text());function=next(v for v in tree.body if isinstance(v,ast.FunctionDef) and v.name=='exact_domain_baseline')
  namespace={'hashlib':hashlib,'json':json};exec(compile(ast.Module(body=[function],type_ignores=[]),str(source),'exec'),namespace)
  digest=hashlib.sha256(json.dumps(baseline,sort_keys=True,separators=(',',':')).encode()).hexdigest()
  return namespace['exact_domain_baseline'](domains,'192.168.55.13',digest)
 def test_exact_removal_recovers_original_bytes_with_or_without_semicolon(self):
  self.proof('localhost;192.168.55.13','localhost')
  self.proof('localhost;192.168.55.13','localhost;')
 def test_other_domain_changes_duplicate_or_reordered_vip_fail(self):
  for value in ('localhost;extra.invalid;192.168.55.13','localhost;192.168.55.13;192.168.55.13','192.168.55.13;localhost'):
   with self.assertRaises(AssertionError):self.proof(value,'localhost')
