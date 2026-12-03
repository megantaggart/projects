"""Return only a fixed failure class from the private wrapper preparation receipt."""
import json
from pathlib import Path
from rollout_host_vpn import ssh_python

PROGRAM = '''import json,sys,os,re,time
p=json.load(sys.stdin);n={'__name__':'nas'};exec(p['helper'],n)
fd=n['open_destination']('/mnt/nas/Health/health-monitor',['review','infrastructure','qbittorrent'])
try:
 names=sorted(v for v in os.listdir(fd) if v.startswith('backup-install-result-'))
 with os.fdopen(os.open(names[-1],os.O_RDONLY|os.O_NOFOLLOW,dir_fd=fd)) as f:r=json.load(f)
 error=r['stderr'];classes={'Exactly one inspected':'loop_count','Startup wait must':'loop_endpoint','Nested or ambiguous':'loop_ending','wait body contains':'loop_body','argument-driven final':'final_exec'}
 result={'failure_class':next((v for k,v in classes.items() if k in error),'prerequisite_assertion' if 'AssertionError' in error else 'other'),
 'source_line':int(re.findall(r'File "<string>", line ([0-9]+)',error)[-1]) if re.findall(r'File "<string>", line ([0-9]+)',error) else None}
 with os.fdopen(os.open('candidate-wrapper-sentinel.json',os.O_RDONLY|os.O_NOFOLLOW,dir_fd=fd)) as f:sentinel=json.load(f)
 if sentinel['returncode']==0:
  probe=json.loads(sentinel['stdout']);result['sentinel']={k:probe[k] for k in ('accepted','phase','exit_codes','elapsed_seconds')}
 with os.fdopen(os.open('host-double-pod-guard-acceptance.json',os.O_RDONLY|os.O_NOFOLLOW,dir_fd=fd)) as f:guard=json.load(f)
 result['guard_test_age_seconds']=round(time.time()-guard['verified_at'])
 candidates=sorted(v for v in os.listdir(fd) if v.startswith('cutover-') and v.endswith('-verify-candidate.json'))
 if candidates:
  with os.fdopen(os.open(candidates[-1],os.O_RDONLY|os.O_NOFOLLOW,dir_fd=fd)) as f:vc=json.load(f)
  err=vc['stderr'];lines=re.findall(r'File "<string>", line ([0-9]+)',err)
  result['candidate_verification']={'returncode':vc['returncode'],'source_line':int(lines[-1]) if lines else None,
    'error_class':next((v for v in ('AssertionError','HTTPError','TimeoutExpired','KeyError','PermissionError','FileNotFoundError') if v in err),'other')}
 try:
  with os.fdopen(os.open('api-after.json',os.O_RDONLY|os.O_NOFOLLOW,dir_fd=fd)) as f:api=json.load(f)
  result['api_comparisons']=api['comparisons']
  result['companion_status']={k:api['result'].get(k) for k in ('browser_http_status','browser_http_responded','tor_socks5_greeting_ready')}
  with os.fdopen(os.open('api-before.json',os.O_RDONLY|os.O_NOFOLLOW,dir_fd=fd)) as f:before=json.load(f)
  result['differing_setting_keys']=[k for k,v in api['result']['settings_key_fingerprints'].items() if before['settings_key_fingerprints'].get(k)!=v]
 except FileNotFoundError:pass
 n['atomic_write'](fd,'wrapper-preparation-diagnosis.json',[json.dumps(result).encode()])
finally:os.close(fd)
print(json.dumps(result))
'''
if __name__=='__main__':
 print(json.dumps(ssh_python('agent.home.arpa',PROGRAM,{'helper':(Path(__file__).parent/'backup_k3s.py').read_text()})))
