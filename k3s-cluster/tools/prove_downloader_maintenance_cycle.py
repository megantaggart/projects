"""Observe the normal maintenance process/state-file metadata over its cycle.

No state file contents, process environment, logs or credentials are read. The
interval is derived from retained code and the reviewed nonsecret environment.
"""
import ast
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import time


def numeric_expression(node, names, environment):
    if isinstance(node, ast.Constant) and type(node.value) in {int, float, str}:
        return node.value
    if isinstance(node, ast.Name) and node.id in names:
        return names[node.id]
    if isinstance(node, ast.Call):
        name=node.func.id if isinstance(node.func,ast.Name) else node.func.attr if isinstance(node.func,ast.Attribute) else ''
        if name in {'get','getenv'} and node.args and isinstance(node.args[0],ast.Constant):
            key=node.args[0].value
            return environment.get(key,numeric_expression(node.args[1],names,environment) if len(node.args)>1 else None)
        values=[numeric_expression(value,names,environment) for value in node.args]
        if name=='number' and len(values)>=2:
            try:return float(environment.get(values[0],values[0]))
            except (ValueError,TypeError):return float(values[1])
        if name in {'float','int'}:return {'float':float,'int':int}[name](values[0])
        if name in {'max','min'}:return {'max':max,'min':min}[name](values)
    raise ValueError('Unsupported static numeric expression')


def main():
    request=json.load(sys.stdin)
    sys.path.insert(0,'/usr/local/libexec/homelab-downloader')
    from service_state import NASStore
    def run(*args):return subprocess.run(args,capture_output=True,text=True,check=True,timeout=40).stdout
    with NASStore(request['nas_root'],'review/infrastructure/qbittorrent') as store:
        plan=store.read_json('migration-plan.json');assert plan['owner_generation']==request['owner_generation']
        inventory=store.read_json('feature-inventory.json')
        definition=next(item for item in plan['settings']['containers'] if item['role']=='maintenance')
        script_mount=next(item for item in definition['mounts'] if item['destination']=='/app/maintenance.py')
        source=next(item['source'] for item in inventory['sources'] if item['origin']==script_mount['source'])
        tree=ast.parse(source);environment=definition.get('environment',{});names={}
        for _ in range(4):
            for node in ast.walk(tree):
                if isinstance(node,ast.Assign) and len(node.targets)==1 and isinstance(node.targets[0],ast.Name):
                    try:names[node.targets[0].id]=numeric_expression(node.value,names,environment)
                    except (ValueError,TypeError,KeyError):pass
        intervals=[]
        for node in ast.walk(tree):
            if (isinstance(node,ast.Call) and node.args
                    and ((isinstance(node.func,ast.Attribute) and node.func.attr in {'sleep','wait'})
                         or (isinstance(node.func,ast.Name) and node.func.id in {'sleep','wait'}))):
                try:
                    value=float(numeric_expression(node.args[0],names,environment))
                    if 0<value<=180:intervals.append(value)
                except (ValueError,TypeError,KeyError):pass
        if not intervals:raise RuntimeError('Could not derive a bounded configured maintenance interval')
        interval=max(intervals)
        paths={}
        for key in ['STATE_FILE','TRACKER_STATE_FILE']:
            value=environment.get(key)
            if value is None:
                for node in ast.walk(tree):
                    if (isinstance(node,ast.Call) and isinstance(node.func,ast.Attribute) and node.func.attr in {'get','getenv'}
                            and len(node.args)>=2 and isinstance(node.args[0],ast.Constant) and node.args[0].value==key):
                        try:value=numeric_expression(node.args[1],names,environment)
                        except (ValueError,TypeError,KeyError):pass
            if isinstance(value,str) and value.startswith('/state/') and '..' not in Path(value).parts:
                paths[key]=Path(plan['candidate_state_roots']['state'])/Path(value).relative_to('/state')
        if not paths:raise RuntimeError('No reviewed maintenance state metadata paths found')
        def core():
            rows=json.loads(run('k3s','crictl','ps','-o','json'))['containers']
            rows=[item for item in rows if item.get('labels',{}).get('io.kubernetes.pod.namespace')=='homelab-downloads']
            if len(rows)!=2 or {item['metadata']['name'] for item in rows}!={'qbittorrent','maintenance'}:raise RuntimeError('Core owner changed')
            item=next(item for item in rows if item['metadata']['name']=='maintenance')
            detail=json.loads(run('k3s','crictl','inspect',item['id']))
            pid=int(detail['info']['pid']);os.kill(pid,0)
            start=Path('/proc',str(pid),'stat').read_text().rpartition(') ')[2].split()[19]
            return item['id'],item['podSandboxId'],pid,start
        def metadata():
            out={}
            for key,path in paths.items():
                try:
                    info=path.stat(follow_symlinks=False)
                    if not stat.S_ISREG(info.st_mode):raise RuntimeError('Expected regular maintenance state metadata')
                    out[key]={'mtime_ns':info.st_mtime_ns,'size':info.st_size,'inode':info.st_ino}
                except FileNotFoundError:out[key]=None
            return out
        owner=core();before=metadata();started=time.monotonic();deadline=started+min(150,interval*2+10);after=before
        while time.monotonic()<deadline:
            time.sleep(1);after=metadata()
            if any(after[key] is not None and after[key]!=before[key] for key in paths):break
        same=core()==owner
        changed=sum(after[key] is not None and after[key]!=before[key] for key in paths)
        proof={'accepted':same and changed>0,'owner_generation':plan['owner_generation'],'configured_interval_seconds':interval,
               'observed_seconds':round(time.monotonic()-started,3),'state_metadata_files_changed':changed,
               'same_container_sandbox_pid_and_starttime':same,'state_payloads_logs_process_environment_and_credentials_not_read':True,
               'before':before,'after':after,'paths':{key:str(value) for key,value in paths.items()}}
        store.write_json('candidate-maintenance-cycle-acceptance.json',proof)
        print(json.dumps({key:proof[key] for key in ['accepted','configured_interval_seconds','observed_seconds','state_metadata_files_changed',
            'same_container_sandbox_pid_and_starttime','state_payloads_logs_process_environment_and_credentials_not_read']}))
        if not proof['accepted']:raise SystemExit(2)


if __name__=='__main__':main()
