"""Restore one inspected nonsecret entrypoint parameter omitted by preparation."""
import json
from pathlib import Path
import subprocess
import sys
sys.path.insert(0, '/usr/local/libexec/homelab-downloader')
from service_state import NASStore
p=json.load(sys.stdin)
def run(args):
 r=subprocess.run(args,capture_output=True,text=True,timeout=30)
 if r.returncode:raise RuntimeError('Original nonsecret downloader parameter inspection failed')
 return r.stdout
with NASStore(p['nas_root'],'review/infrastructure/qbittorrent') as store:
 plan=store.read_json('migration-plan.json')
 source=next(v for v in plan['source_containers'] if v['role']=='qbittorrent')
 assert run(['docker','inspect','--format','{{.State.Running}}',source['id']]).strip()=='true'
 # Read this one named public port, not the complete environment or any secret.
 value=run(['docker','exec',source['id'],'sh','-c','printf "%s" "${QBT_TORRENTING_PORT-}"']).strip()
 assert value.isdecimal() and 1024<=int(value)<=65535
 definition=next(v for v in plan['settings']['containers'] if v['role']=='qbittorrent')
 definition['environment']['QBT_TORRENTING_PORT']=value
 renderer={'__name__':'renderer'};exec(p['renderer'],renderer)
 manifest=renderer['render'](plan['settings'])
 store.write_json('candidate-environment-restoration.json',{'field':'QBT_TORRENTING_PORT','source_id':source['id'],
  'value':value,'source_unchanged':True,'other_environment_fields_unchanged':True})
 store.write_json('migration-plan.json',plan)
 store.write_json('candidate-inactive.json',manifest)
print(json.dumps({'nonsecret_torrenting_port_restored':True,'source_unchanged':True,'replicas':0}))
