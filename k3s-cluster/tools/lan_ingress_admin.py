"""Prepare the official L2 load-balancer without allocating a LAN address.

Private stdin controller; vendor sources, exact live objects and receipts remain
on NAS. Address activation is a separate reviewed operation after reservation and
collision checks. No Kubernetes credentials are copied between hosts.
"""
import json
import ipaddress
from pathlib import Path

from private_admin_input import read_request
import rollout_host_vpn as archive
import ssh_admin

VENDOR_SHA256='e5f7c268f114c446dc60aaad71b7cabf861f637743e033e354d7d48592807c6d'

FETCH = r'''
import hashlib,json,re,subprocess,urllib.request
version='v0.16.2'
def get(url):
    request=urllib.request.Request(url,headers={'User-Agent':'homelab-ingress-preparation'})
    with urllib.request.urlopen(request,timeout=30) as response:
        value=response.read(4_000_001)
    if len(value)>4_000_000:raise RuntimeError('Vendor response too large')
    return value
ref=json.loads(get('https://api.github.com/repos/metallb/metallb/git/ref/tags/'+version))['object']
if ref['type']=='tag':
    ref=json.loads(get('https://api.github.com/repos/metallb/metallb/git/tags/'+ref['sha']))['object']
if ref['type']!='commit' or not re.fullmatch('[0-9a-f]{40}',ref['sha']):
    raise RuntimeError('Expected an immutable official release commit')
url='https://raw.githubusercontent.com/metallb/metallb/'+ref['sha']+'/config/manifests/metallb-native.yaml'
source=get(url)
p=subprocess.run(['k3s','kubectl','create','--dry-run=client','--validate=false','-f','-','-o','json'],
    input=source,capture_output=True,timeout=45)
if p.returncode:raise RuntimeError('Vendor manifest conversion failed')
decoder=json.JSONDecoder();remaining=p.stdout.decode().strip();items=[]
while remaining:
    item,offset=decoder.raw_decode(remaining)
    items.extend(item['items'] if item.get('kind')=='List' else [item])
    remaining=remaining[offset:].strip()
objects={'apiVersion':'v1','kind':'List','items':items}
if not items:raise RuntimeError('Expected vendor resources')
print(json.dumps({'version':version,'commit':ref['sha'],'url':url,
    'sha256':hashlib.sha256(source).hexdigest(),'source':source.decode(),
    'objects':objects}))
'''


INSTALL = r'''
import hashlib,json,subprocess,sys
p=json.load(sys.stdin)
def run(args,data=None,timeout=60):
    result=subprocess.run(args,input=data,capture_output=True,text=True,timeout=timeout)
    if result.returncode:raise RuntimeError('Ingress installation operation failed')
    return result.stdout
nodes=json.loads(run(['k3s','kubectl','get','nodes','-o','json']))['items']
selected=set(p['nodes'])
if len(selected)<2:raise RuntimeError('At least two ingress nodes required')
for node in nodes:
    if node['metadata']['name'] in selected:
        if node['metadata']['labels'].get('homelab.local/workloads')!='enabled':
            raise RuntimeError('Ingress host is not an approved application host')
        if not any(c['type']=='Ready' and c['status']=='True' for c in node['status']['conditions']):
            raise RuntimeError('Ingress host is not Ready')
if not selected.issubset({n['metadata']['name'] for n in nodes}):
    raise RuntimeError('Unknown ingress host')
if hashlib.sha256(p['source'].encode()).hexdigest()!=p['vendor_sha256']:
    raise RuntimeError('Vendor source changed before installation')
remaining=run(['k3s','kubectl','create','--dry-run=client','--validate=false','-f','-','-o','json'],p['source']).strip()
decoder=json.JSONDecoder();items=[]
while remaining:
    item,offset=decoder.raw_decode(remaining)
    items.extend(item['items'] if item.get('kind')=='List' else [item])
    remaining=remaining[offset:].strip()
objects={'apiVersion':'v1','kind':'List','items':items}
images=set()
for item in objects['items']:
    if item['kind'] not in ('Deployment','DaemonSet'):continue
    pod=item['spec']['template']['spec']
    pod['nodeSelector']={'kubernetes.io/os':'linux','homelab.local/ingress':'enabled'}
    for container in pod['containers']:
        image=container['image']
        if not image.startswith('quay.io/metallb/') or not image.endswith(':v0.16.2'):
            raise RuntimeError('Unexpected vendor image')
        pin=p['image_pins'].get(image)
        if not pin or not pin.startswith(image.rsplit(':',1)[0]+'@sha256:'):
            raise RuntimeError('Verified immutable ingress image is required')
        container['image']=pin
        images.add(pin)
        container['resources']={'requests':{'cpu':'50m','memory':'96Mi'},
                                'limits':{'cpu':'500m','memory':'256Mi'}}
    if item['kind']=='Deployment':
        item['spec']['template']['spec']['affinity']={'nodeAffinity':{
            'requiredDuringSchedulingIgnoredDuringExecution':{'nodeSelectorTerms':[
                {'matchExpressions':[{'key':'kubernetes.io/hostname','operator':'In','values':sorted(selected)}]}]}}}
for node in selected:
    run(['k3s','kubectl','label','node',node,'homelab.local/ingress=enabled','--overwrite'])
    original=next(n for n in nodes if n['metadata']['name']==node)
    if 'node.kubernetes.io/exclude-from-external-load-balancers' in original['metadata']['labels']:
        # Application eligibility was verified above. Never change Pi-voter
        # exclusions: their workload-disabled label prevents selection here.
        run(['k3s','kubectl','label','node',node,'node.kubernetes.io/exclude-from-external-load-balancers-'])
run(['k3s','kubectl','apply','--server-side','--field-manager=homelab-ingress','-f','-'],json.dumps(objects),timeout=120)
print(json.dumps({'installed_objects':objects,'images':sorted(images),
    'address_pools_created':False,'vendor_sha256':p['vendor_sha256'],
    'previous_exclusions':{n['metadata']['name']:n['metadata']['labels'].get('node.kubernetes.io/exclude-from-external-load-balancers')
                           for n in nodes if n['metadata']['name'] in selected}}))
'''


READ_VENDOR = r'''
import json,pathlib,sys
sys.dont_write_bytecode=True
root=pathlib.Path('/mnt/nas/Health/health-monitor')
arrival=json.loads((root/'devices/device-arrival-readiness.json').read_text())
sys.path.insert(0,arrival['bundle'])
from healthdb.storage import require_nas_path
records=sorted(require_nas_path(root/'review/infrastructure/vpn/k3s-cp-01').glob('ingress-vendor-*.json'))
if not records:raise RuntimeError('Prepared official vendor receipt missing')
receipt=json.loads(require_nas_path(records[-1]).read_text())
if receipt['returncode']:raise RuntimeError('Vendor preparation did not succeed')
print(receipt['stdout'])
'''

READ_PREFLIGHTS = r'''
import json,pathlib,sys
sys.dont_write_bytecode=True
root=pathlib.Path('/mnt/nas/Health/health-monitor')
arrival=json.loads((root/'devices/device-arrival-readiness.json').read_text())
sys.path.insert(0,arrival['bundle'])
from healthdb.storage import require_nas_path
request=json.load(sys.stdin);out={}
for host in request['hosts']:
    node=host.split('.')[0]
    if not node.replace('-','').isalnum():raise ValueError('Invalid node name')
    records=sorted(require_nas_path(root/'review/infrastructure/vpn'/node).glob('ingress-preflight-*.json'))
    receipt=json.loads(require_nas_path(records[-1]).read_text())
    if receipt['returncode']:raise RuntimeError('Preflight did not succeed')
    out[host]=json.loads(receipt['stdout'])
print(json.dumps(out))
'''

BEFORE_ACTIVATION = r'''
import json,subprocess,sys
p=json.load(sys.stdin)
def get(args):
    r=subprocess.run(['k3s','kubectl','get',*args,'-o','json','--ignore-not-found'],capture_output=True,text=True,timeout=20)
    if r.returncode:raise RuntimeError('Ingress rollback preflight failed')
    return json.loads(r.stdout) if r.stdout.strip() else None
previous=[]
for item in p['manifest']['items']:
    meta=item['metadata'];args=[item['kind'],meta['name'],'-n',meta['namespace']]
    old=get(args)
    if old is not None:raise RuntimeError('Inspect existing LAN ingress objects before replacing them')
    previous.append({'kind':item['kind'],'metadata':meta})
health=get(['deployment','health-dashboard','-n','health-dashboard'])
wall=get(['deployment','alarm-wall','-n','homelab-monitoring'])
for deployment in (health,wall):
    if deployment.get('status',{}).get('readyReplicas',0)<2:
        raise RuntimeError('Both dashboard replicas must be Ready before ingress cutover')
print(json.dumps({'health_deployment':health,'wall_deployment':wall,'previous_objects':previous}))
'''

ACTIVATE = r'''
import json,subprocess,sys,urllib.error,urllib.request
p=json.load(sys.stdin);old=p['before']['health_deployment']
def run(args,data=None,timeout=45):
    r=subprocess.run(['k3s','kubectl',*args],input=data,capture_output=True,text=True,timeout=timeout)
    if r.returncode:raise RuntimeError('LAN ingress operation failed')
    return r.stdout
old_env=old['spec']['template']['spec']['containers'][0]['env']
old_hosts=next(e['value'] for e in old_env if e['name']=='HEALTHDB_ALLOWED_HOSTS')
vip=next(s['address'] for s in p['config']['services'] if s['namespace']=='health-dashboard')
new_hosts=','.join(sorted(set(old_hosts.split(',')+[vip])))
manifest=p['manifest'];created=False;changed=False
try:
    # Admission dry-run before changing pod configuration or allocating addresses.
    run(['apply','--server-side','--dry-run=server','--field-manager=homelab-ingress','-f','-'],json.dumps(manifest))
    if old_hosts!=new_hosts:
        run(['set','env','deployment/health-dashboard','-n','health-dashboard','HEALTHDB_ALLOWED_HOSTS='+new_hosts])
        changed=True
        run(['rollout','status','deployment/health-dashboard','-n','health-dashboard','--timeout=120s'],timeout=130)
    # Mark before apply, so a partial failure still removes every new object.
    created=True
    run(['apply','--server-side','--field-manager=homelab-ingress','-f','-'],json.dumps(manifest))
    services=json.loads(run(['get','services','-A','-o','json']))['items']
    state=[s for s in services if (s['metadata']['namespace'],s['metadata']['name']) in
           {(x['namespace'],x['name']) for x in p['config']['services']}]
    print(json.dumps({'activated':True,'services':state,'allowed_host_updated':changed}))
except Exception:
    rollback=[]
    if created:
        for item in reversed(manifest['items']):
            meta=item['metadata']
            r=subprocess.run(['k3s','kubectl','delete',item['kind'],meta['name'],'-n',meta['namespace'],
                              '--ignore-not-found','--wait=false'],capture_output=True,text=True,timeout=20)
            rollback.append(r.returncode==0)
    if changed:
        try:
            run(['set','env','deployment/health-dashboard','-n','health-dashboard','HEALTHDB_ALLOWED_HOSTS='+old_hosts])
            run(['rollout','status','deployment/health-dashboard','-n','health-dashboard','--timeout=120s'],timeout=130)
            rollback.append(True)
        except Exception:rollback.append(False)
    print(json.dumps({'activated':False,'rollback_operations':rollback,'rollback_passed':all(rollback)}))
    raise SystemExit(1)
'''

EXTEND = r'''
import json,subprocess,sys
p=json.load(sys.stdin);service=p['service'];objects=p['objects']
def run(args,data=None,timeout=30):
    r=subprocess.run(args,input=data,capture_output=True,text=True,timeout=timeout)
    if r.returncode:raise RuntimeError('Application LAN address operation failed')
    return r.stdout
for item in objects:
    meta=item['metadata']
    old=run(['k3s','kubectl','get',item['kind'],meta['name'],'-n',meta['namespace'],'--ignore-not-found','-o','json'])
    if old.strip():raise RuntimeError('New application LAN objects already exist; inspect before replacing')
selector=','.join(k+'='+v for k,v in service['selector'].items())
pods=json.loads(run(['k3s','kubectl','get','pods','-n',service['namespace'],'-l',selector,'-o','json']))['items']
if not any(not pod['metadata'].get('deletionTimestamp') and any(c['type']=='Ready' and c['status']=='True'
    for c in pod.get('status',{}).get('conditions',[])) for pod in pods):
    raise RuntimeError('Application needs a Ready backend before LAN activation')
run(['arping','-D','-I',p['interface'],'-c','3','-w','4',service['address']],timeout=8)
manifest={'apiVersion':'v1','kind':'List','items':objects}
run(['k3s','kubectl','apply','--server-side','--dry-run=server','--field-manager=homelab-ingress','-f','-'],json.dumps(manifest))
try:
    run(['k3s','kubectl','apply','--server-side','--field-manager=homelab-ingress','-f','-'],json.dumps(manifest))
except Exception:
    for item in objects:
        meta=item['metadata']
        subprocess.run(['k3s','kubectl','delete',item['kind'],meta['name'],'-n',meta['namespace'],
                        '--ignore-not-found','--wait=false'],capture_output=True,timeout=20)
    raise
print(json.dumps({'activated':True,'objects':objects}))
'''

READ_HEALTH_CLIENTS = r'''
import json,pathlib,sys
sys.dont_write_bytecode=True
root=pathlib.Path('/mnt/nas/Health/health-monitor')
arrival=json.loads((root/'devices/device-arrival-readiness.json').read_text())
sys.path.insert(0,arrival['bundle'])
from healthdb.storage import require_nas_path
config=json.loads(require_nas_path(root/'review/infrastructure/k3s/health-dashboard-k3s-input.json').read_text())
print(json.dumps({'client_cidrs':config['client_cidrs']}))
'''

APPLY_POLICIES = r'''
import json,subprocess,sys
p=json.load(sys.stdin)
manifest={'apiVersion':'v1','kind':'List','items':p['policies']}
before=[]
for item in p['policies']:
    meta=item['metadata']
    result=subprocess.run(['k3s','kubectl','get','networkpolicy',meta['name'],'-n',meta['namespace'],'-o','json'],capture_output=True,text=True,timeout=20,check=True)
    before.append(json.loads(result.stdout))
for extra in (['--dry-run=server'],[]):
    subprocess.run(['k3s','kubectl','apply','--server-side','--field-manager=homelab-ingress',*extra,'-f','-'],
                   input=json.dumps(manifest),capture_output=True,text=True,timeout=30,check=True)
print(json.dumps({'policy_count':len(p['policies']),'gateway_count':len(p['gateways']),
                  'before':before,'applied':manifest}))
'''


def prepare_hosts(request):
    from render_lan_ingress import render
    records=archive.ssh_python('agent.home.arpa',READ_PREFLIGHTS,
                              {'hosts':[h['host'] for h in request['hosts']]})
    network=ipaddress.IPv4Network(request['lan_cidr'],strict=True)
    nodes=[]
    for host,record in records.items():
        links=json.loads(record['addresses']['stdout'])
        candidates=[(link,a) for link in links if link.get('operstate')=='UP'
                    and not link['ifname'].startswith(('lo','tun','docker','br-','cni','veth','flannel','hvupd'))
                    for a in link.get('addr_info',[]) if ipaddress.IPv4Address(a['local']) in network]
        if len(candidates)!=1:raise RuntimeError('Expected one inspected wired LAN interface')
        link,address=candidates[0]
        node=record['k3s_config'].get('node-name') or record['hostname']
        nodes.append({'name':node,'host':host,'interface':link['ifname'],
                      'address':address['local'],'wired':True})
    plan={'reservation_confirmed':request['reservation_confirmed'],
          'lan_cidr':str(network),'reserved_pool':request['reserved_pool'],
          'dhcp_ranges':request['dhcp_ranges'],'nodes':nodes,
          'occupied_addresses':[n['address'] for n in nodes],
          'services':request['services']}
    manifest=render(plan)  # Validate everything before host mutations.
    tools=Path(__file__).parent
    renderer=(tools/'render_lan_ingress.py').read_text()
    program="import sys,types\nm=types.ModuleType('render_lan_ingress')\nexec("+repr(renderer)+",m.__dict__)\nsys.modules[m.__name__]=m\n"+(tools/'ingress_host.py').read_text()
    candidates=request.get('collision_addresses',[s['address'] for s in plan['services']])
    peers=[n['address'] for n in nodes]
    outcomes=[]
    for i,node in enumerate(nodes):
        connection=next(h for h in request['hosts'] if h['host']==node['host'])
        result=ssh_admin.run(node['host'],program,
            {'bind_ip':node['address'],'interface':node['interface'],'peer_ips':peers,
             'collision_addresses':candidates if i==0 else []},
            password=connection.get('ssh_password'),timeout=300)
        archive.archive(node['host'],'ingress-host-prepare',result)
        if result['returncode']:raise RuntimeError('Host preparation failed; NAS receipt retained')
        outcomes.append(json.loads(result['stdout']))
    archive.archive(request['hosts'][0]['host'],'ingress-plan',
                    {'returncode':0,'stdout':json.dumps({'config':plan,'manifest':manifest}),
                     'stderr':''})
    print(json.dumps({'prepared_hosts':len(outcomes),'arp_collision_checks_passed':len(candidates),
                      'addresses_assigned':False,'plan_saved_on_nas':True}),flush=True)


def save_index():
    from render_lan_ingress import render
    plan=archive.ssh_python('agent.home.arpa',READ_VENDOR.replace('ingress-vendor-','ingress-plan-'))
    vendor=archive.ssh_python('agent.home.arpa',READ_VENDOR)
    pins=archive.ssh_python('agent.home.arpa',READ_VENDOR.replace('ingress-vendor-','ingress-image-cache-'))
    record={'schema_version':1,'config':plan['config'],'manifest':render(plan['config']),
            'vendor':{k:vendor[k] for k in ('version','commit','url','sha256')},
            'image_pins':pins['pins'],
            'evidence_directory':'review/infrastructure/vpn/k3s-cp-01',
            'note':'Original endpoints retained. See external and failover acceptance receipts; node DHCP reservations and resilient API access remain separate.'}
    helper=(Path(__file__).parent/'backup_k3s.py').read_text()
    program="""
import datetime,ipaddress,json,os,sys
sys.dont_write_bytecode=True
ns={'__name__':'ingress_nas_archive'}
exec(HELPER,ns)
p=json.load(sys.stdin)
p['updated_at']=datetime.datetime.now(datetime.timezone.utc).isoformat()
fd=ns['open_destination']('/mnt/nas/Health/health-monitor',['review','infrastructure','ingress'])
try:ns['atomic_write'](fd,'current.json',[json.dumps(p,indent=2).encode()])
finally:os.close(fd)
fd=ns['open_destination']('/mnt/nas/Health/health-monitor',['review','infrastructure','k3s'])
try:
    name='health-dashboard-k3s-input.json'
    source=os.open(name,os.O_RDONLY|os.O_NOFOLLOW,dir_fd=fd)
    with os.fdopen(source,'rb') as stream:original=stream.read()
    config=json.loads(original)
    backup='health-dashboard-k3s-input.before-lan-ingress.json'
    try:os.stat(backup,dir_fd=fd,follow_symlinks=False)
    except FileNotFoundError:ns['atomic_write'](fd,backup,[original])
    health=next(s for s in p['config']['services'] if s['namespace']=='health-dashboard')
    config['allowed_hosts']=sorted(set(config['allowed_hosts']+[health['address']]))
    lan=ipaddress.ip_network(p['config']['lan_cidr'])
    config['client_cidrs']=sorted(set([c for c in config['client_cidrs']
        if not ipaddress.ip_network(c).subnet_of(lan)]+[str(lan)]))
    ns['atomic_write'](fd,name,[json.dumps(config,indent=2).encode()])
finally:os.close(fd)
print(json.dumps({'saved':True,'health_recovery_input_updated':True}))
""".replace('HELPER',repr(helper))
    print(json.dumps(archive.ssh_python('agent.home.arpa',program,record)),flush=True)


def main():
    request=read_request()
    phase=request['phase']
    if phase=='prepare-hosts':
        prepare_hosts(request)
        return
    if phase=='save-index':
        save_index()
        return
    if phase=='fetch':
        program,payload=FETCH,{}
    elif phase=='cache-images':
        program=(Path(__file__).parent/'cache_ingress_images.py').read_text()
        payload={}
    elif phase=='show-vendor':
        vendor=archive.ssh_python('agent.home.arpa',READ_VENDOR)
        images=sorted({c['image'] for item in vendor['objects']['items']
            if item['kind'] in ('Deployment','DaemonSet')
            for c in item['spec']['template']['spec']['containers']})
        print(json.dumps({'images':images}),flush=True)
        return
    elif phase=='install-base':
        vendor=archive.ssh_python('agent.home.arpa',READ_VENDOR)
        import hashlib
        if (hashlib.sha256(vendor['source'].encode()).hexdigest()!=VENDOR_SHA256
                or vendor['sha256']!=VENDOR_SHA256):
            raise RuntimeError('Prepared official source digest mismatch')
        pins=archive.ssh_python('agent.home.arpa',READ_VENDOR.replace('ingress-vendor-', 'ingress-image-cache-'))
        program,payload=INSTALL,{'nodes':request['nodes'],'source':vendor['source'],
                                 'vendor_sha256':vendor['sha256'],'image_pins':pins['pins']}
    elif phase=='activate':
        from render_lan_ingress import render
        plan=archive.ssh_python('agent.home.arpa',READ_VENDOR.replace('ingress-vendor-','ingress-plan-'))
        manifest=render(plan['config'])
        before=ssh_admin.run(request['host'],BEFORE_ACTIVATION,{'manifest':manifest},
                            password=request.get('ssh_password'),timeout=120)
        archive.archive(request['host'],'ingress-before-activation',before)
        if before['returncode']:raise RuntimeError('Ingress activation preflight failed; no changes made')
        program,payload=ACTIVATE,{'manifest':manifest,'config':plan['config'],
                                  'before':json.loads(before['stdout'])}
    elif phase=='extend-service':
        from render_lan_ingress import render
        service=request['service']
        if service['namespace'] not in ('audiobookshelf','homelab-downloads'):
            raise ValueError('Only the current media/download migrations may extend LAN access')
        plan=archive.ssh_python('agent.home.arpa',READ_VENDOR.replace('ingress-vendor-','ingress-plan-'))
        config=plan['config'];config['services'].append(service)
        manifest=render(config)
        objects=[x for x in manifest['items'] if x['kind'] in ('Service','NetworkPolicy')
                 and x['metadata']['namespace']==service['namespace'] and x['metadata']['name']==service['name']]
        node=next(n for n in config['nodes'] if n['host']==request['host'])
        program,payload=EXTEND,{'service':service,'objects':objects,'interface':node['interface']}
    elif phase=='node-access':
        from render_lan_ingress import render
        plan=archive.ssh_python('agent.home.arpa',READ_VENDOR.replace('ingress-vendor-','ingress-plan-'))
        config=plan['config'];lan=ipaddress.ip_network(config['lan_cidr'])
        clients=archive.ssh_python('agent.home.arpa',READ_HEALTH_CLIENTS)['client_cidrs']
        gateways=[c for c in clients if ipaddress.ip_network(c).prefixlen==32
                  and not ipaddress.ip_network(c).subnet_of(lan)]
        if not gateways:raise RuntimeError('Reviewed node gateway addresses are missing')
        config['node_client_cidrs']=gateways
        manifest=render(config)
        program,payload=APPLY_POLICIES,{'policies':[x for x in manifest['items'] if x['kind']=='NetworkPolicy'],
                                       'gateways':gateways}
    else:
        raise ValueError('Expected fetch or install-base phase')
    result=ssh_admin.run(request['host'],program,payload,
                         password=request.get('ssh_password'),timeout=400)
    archive.archive(request['host'],{'fetch':'ingress-vendor','cache-images':'ingress-image-cache',
                     'install-base':'ingress-base-install','activate':'ingress-activation',
                     'extend-service':'ingress-service-extension','node-access':'ingress-node-access'}[phase],result)
    if result['returncode']:raise RuntimeError('Ingress operation failed; NAS receipt retained')
    record=json.loads(result['stdout'])
    if phase in ('extend-service','node-access'):
        archive.archive(request['host'],'ingress-plan',{'returncode':0,
                        'stdout':json.dumps({'config':config,'manifest':manifest}),'stderr':''})
        save_index()
        print(json.dumps({'policy_count':record['policy_count'],'gateway_count':record['gateway_count']}
                         if phase=='node-access' else {'activated':record['activated'],'added_services':1}),flush=True)
    elif phase=='activate':
        print(json.dumps({'activated':record['activated'],'service_count':len(record['services']),
                          'allowed_host_updated':record['allowed_host_updated']}),flush=True)
    elif phase=='cache-images':
        print(json.dumps({'pins':record['pins']}),flush=True)
    elif phase=='fetch':
        print(json.dumps({'official_version':record['version'],'commit':record['commit'],
                          'sha256':record['sha256'],'objects':len(record['objects']['items'])}),flush=True)
    else:
        print(json.dumps({'installed_objects':len(record['installed_objects']['items']),
                          'images':record['images'],'address_pools_created':False}),flush=True)


if __name__=='__main__':main()
