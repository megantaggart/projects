"""Private-PTY controller: inspect/search only through intended maintenance."""
import json
from pathlib import Path
from private_admin_input import read_request
import rollout_host_vpn
import ssh_admin


HOST = r'''
import ast,json,sys,subprocess
from pathlib import Path
p=json.load(sys.stdin);assert p['mode'] in {'inspect','search'}
sys.dont_write_bytecode=True;sys.path.insert(0,'/usr/local/libexec/homelab-downloader')
from service_state import NASStore
with NASStore(p['nas_root'],'review/infrastructure/qbittorrent') as store:
 plan=store.read_json('migration-plan.json');assert plan['owner_generation']==p['owner_generation']
 inventory=store.read_json('feature-inventory.json')
 engines={};optional=0
 for item in inventory['sources']:
  if item['role']!='search-plugin':continue
  tree=ast.parse(item['source']);functions={node.name for node in ast.walk(tree) if isinstance(node,ast.FunctionDef)}
  if 'browser_get' in functions:engines['browser_search']=Path(item['origin']).stem
  elif functions:
   optional+=1;engines['optional_'+str(optional)]=Path(item['origin']).stem
 assert 'browser_search' in engines
 rows=json.loads(subprocess.run(['k3s','crictl','ps','-o','json'],capture_output=True,text=True,check=True,timeout=30).stdout)['containers']
 rows=[item for item in rows if item.get('labels',{}).get('io.kubernetes.pod.namespace')=='homelab-downloads']
 assert len(rows)==2 and {item['metadata']['name'] for item in rows}=={'qbittorrent','maintenance'} and len({item['podSandboxId'] for item in rows})==1
 maintenance=next(item for item in rows if item['metadata']['name']=='maintenance')
 bootstrap="n={'__name__':'shared_legal_api'}\nexec("+repr(p['legal_source'])+",n)\nq={'__name__':'__main__','legal':n}\nexec("+repr(p['search_source'])+",q)\n"
 request={'mode':p['mode'],'port':plan['settings']['webui_port'],'engines':engines,'socks_port':plan['search']['socks_port']}
 result=subprocess.run(['k3s','crictl','exec','-i',maintenance['id'],'python3','-c',bootstrap],input=json.dumps(request),capture_output=True,text=True,timeout=180)
 value=json.loads(result.stdout) if result.stdout.strip() else {'probe_failed':True}
 store.write_json('candidate-search-'+('feature-inspection' if p['mode']=='inspect' else 'acceptance')+'.json',
  {'owner_generation':plan['owner_generation'],'engine_mapping':engines,'result':value,'returncode':result.returncode,'private_stderr':result.stderr})
 print(json.dumps(value))
 if result.returncode:raise SystemExit(2)
'''


def main():
    request = read_request()
    tools = Path(__file__).parent
    payload = {key: request[key] for key in ['mode', 'nas_root', 'owner_generation']}
    payload.update(legal_source=(tools / 'qbittorrent_legal_transfer.py').read_text(),
                   search_source=(tools / 'qbittorrent_search_probe.py').read_text())
    result = ssh_admin.run(request['host'], HOST, payload, password=request.get('ssh_password'), timeout=230)
    rollout_host_vpn.archive(request['host'], 'candidate-search-' + request['mode'], result)
    if result['stdout'].strip():
        print(json.dumps(json.loads(result['stdout'])), flush=True)
    if result['returncode']:
        raise SystemExit(2)


if __name__ == '__main__':
    main()
