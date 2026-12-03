"""Prove guarded DNS error failover before minimally hot-reloading CoreDNS."""
import json
from pathlib import Path
import sys

from private_admin_input import read_request
import rollout_host_vpn as ctl
import ssh_admin


COMMON = r'''
import json,sys,subprocess,socket,struct,random,time,uuid,urllib.request,re
p=json.load(sys.stdin)
scope={'__name__':'dns_renderer'};exec(compile(p['renderer'],'<dns-renderer>','exec'),scope)
k=['k3s','kubectl']
def kubectl(args,**kw):return subprocess.run(k+args,capture_output=True,text=True,**kw)
def dns(ip,name,port=53):
 sock=socket.socket(socket.AF_INET,socket.SOCK_DGRAM);sock.settimeout(9)
 try:
  ident=random.randrange(1,65535);wire=struct.pack('!HHHHHH',ident,0x100,1,0,0,0)+b''.join(bytes([len(x)])+x.encode() for x in name.split('.'))+b'\0'+struct.pack('!HH',1,1)
  sock.sendto(wire,(ip,port));data,_=sock.recvfrom(4096);h=struct.unpack('!HHHHHH',data[:12]);return {'rcode':h[1]&15,'answers':h[3],'transaction_matches':h[0]==ident}
 except Exception as e:return {'error_type':type(e).__name__}
 finally:sock.close()
def metrics(ip):
 with urllib.request.urlopen('http://'+ip+':9153/metrics',timeout=4) as r:return r.read().decode()
def passed(result):return result.get('rcode')==0 and result.get('answers',0)>0 and result.get('transaction_matches')
'''

PREPARE = COMMON + r'''
nodes=json.loads(kubectl(['get','nodes','-l','homelab.local/workloads=enabled','-o','json'],check=True).stdout)['items'];assert len(nodes)==3
by_name={}
for node in nodes:
 addresses=[a['address'] for a in node['status']['addresses'] if a['type']=='InternalIP' and ':' not in a['address']];assert len(addresses)==1
 by_name[node['metadata']['name']]=addresses[0]
# Preserve the existing primary for a deterministic real primary-refusal test.
proxies=[by_name['k3s-worker-01']]+[by_name[n] for n in sorted(by_name) if n!='k3s-worker-01']
scope['validate_proxies'](proxies)
cm=json.loads(kubectl(['-n','kube-system','get','configmap','coredns','-o','json'],check=True).stdout)
core=cm['data']['Corefile']
if any(line.strip()=='forward . /etc/resolv.conf' for line in core.splitlines()):replacement=scope['replace_system_resolv'](core,proxies)
else:replacement=scope['replace_single_proxy'](core,proxies[0],proxies)
deployment=json.loads(kubectl(['-n','kube-system','get','deployment','coredns','-o','json'],check=True).stdout)
image=deployment['spec']['template']['spec']['containers'][0]['image']
pods=json.loads(kubectl(['-n','kube-system','get','pods','-l','k8s-app=kube-dns','-o','json'],check=True).stdout)['items'];assert len(pods)>=2
snap=[]
for pod in pods:
 assert any(c['type']=='Ready' and c['status']=='True' for c in pod['status']['conditions'])
 body=metrics(pod['status']['podIP'])
 snap.append({'name':pod['metadata']['name'],'uid':pod['metadata']['uid'],'ip':pod['status']['podIP'],'restarts':sum(c.get('restartCount',0) for c in pod['status']['containerStatuses']),'versions':[l for l in body.splitlines() if l.startswith('coredns_reload_version_info{')]})
print(json.dumps({'old_corefile':core,'new_corefile':replacement,'proxies':proxies,'pods':snap,'image':image,'node':'k3s-cp-01'}))
'''

SYNTHETIC = COMMON + r'''
plan=p['plan'];proxies=plan['proxies'];ns='homelab-vpn-test';name='dns-failover-proof'
base=scope['render_forward'](proxies)
core='.:1053 {\n template ANY ANY {\n  rcode REFUSED\n }\n}\n.:1054 {\n template ANY ANY {\n  rcode SERVFAIL\n }\n}\n'
for listen,bad in [(53,1053),(5354,1054),(5355,1055)]:
 block=base.replace('forward . ','forward . 127.0.0.1:'+str(bad)+' ',1)
 core+='.:g {\n'.replace('g',str(listen))
 if listen==53:core+=' prometheus :9153\n'
 core+=block+'\n}\n'
for index,proxy in enumerate(proxies):core+='.:x {\n forward . y\n}\n'.replace('x',str(5360+index)).replace('y',proxy)
objects=[{'apiVersion':'v1','kind':'Namespace','metadata':{'name':ns}},
 {'apiVersion':'v1','kind':'ConfigMap','metadata':{'name':name,'namespace':ns},'data':{'Corefile':core}},
 {'apiVersion':'v1','kind':'Pod','metadata':{'name':name,'namespace':ns},'spec':{'nodeName':plan['node'],'automountServiceAccountToken':False,'containers':[{'name':'dns','image':plan['image'],'args':['-conf','/etc/coredns/Corefile'],'securityContext':{'allowPrivilegeEscalation':False,'capabilities':{'add':['NET_BIND_SERVICE'],'drop':['ALL']},'readOnlyRootFilesystem':True,'runAsUser':1000,'runAsNonRoot':True},'resources':{'requests':{'cpu':'10m','memory':'32Mi'},'limits':{'cpu':'200m','memory':'96Mi'}},'readinessProbe':{'tcpSocket':{'port':53},'periodSeconds':2},'volumeMounts':[{'name':'config','mountPath':'/etc/coredns','readOnly':True}]}],'volumes':[{'name':'config','configMap':{'name':name}}]}}]
kubectl(['apply','-f','-'],input=json.dumps({'apiVersion':'v1','kind':'List','items':objects}),check=True)
r=kubectl(['-n',ns,'wait','--for=condition=Ready','pod/'+name,'--timeout=45s'],timeout=55)
report={'actual_image_syntax_supported':r.returncode==0}
if r.returncode:print(json.dumps(report));raise SystemExit
pod=json.loads(kubectl(['-n',ns,'get','pod',name,'-o','json'],check=True).stdout);ip=pod['status']['podIP']
report['refused_source']=dns(ip,'example.com',1053)['rcode']==5
report['servfail_source']=dns(ip,'example.com',1054)['rcode']==2
report['refused_failover']=passed(dns(ip,'example.com',53))
report['servfail_failover']=passed(dns(ip,'example.com',5354))
report['closed_port_failover']=passed(dns(ip,'example.com',5355))
report['home_arpa_failover']=passed(dns(ip,'k3s-cp-01.home.arpa',53))
report['individual_guarded_proxies']=[passed(dns(ip,'example.com',5360+i)) for i in range(3)]
body=metrics(ip)
report['refused_attempt_observed']=any('to="127.0.0.1:1053"' in l and 'rcode="REFUSED"' in l and not l.startswith('#') for l in body.splitlines())
report['passed']=all(v is True for key,v in report.items() if key!='individual_guarded_proxies') and all(report['individual_guarded_proxies'])
print(json.dumps(report))
'''

HOT_RELOAD = COMMON + r'''
plan=p['plan'];patch=[{'op':'test','path':'/data/Corefile','value':plan['old_corefile']},{'op':'replace','path':'/data/Corefile','value':plan['new_corefile']}]
kubectl(['-n','kube-system','patch','configmap','coredns','--type=json','--patch-file=/dev/stdin'],input=json.dumps(patch),check=True)
report={'rolled_out':False}
for _ in range(24):
 pods=json.loads(kubectl(['-n','kube-system','get','pods','-l','k8s-app=kube-dns','-o','json'],check=True).stdout)['items'];rows=[]
 for old in plan['pods']:
  now=next((pod for pod in pods if pod['metadata']['uid']==old['uid']),None);row={'same_uid':now is not None}
  if now:
   row['restarts_unchanged']=sum(c.get('restartCount',0) for c in now['status']['containerStatuses'])==old['restarts']
   try:
    body=metrics(old['ip']);versions=[l for l in body.splitlines() if l.startswith('coredns_reload_version_info{')]
    row['new_reload_version']=bool(versions) and versions!=old['versions']
    if row['new_reload_version']:
     row['public_dns']=passed(dns(old['ip'],'example.com'));row['home_arpa']=passed(dns(old['ip'],'k3s-cp-01.home.arpa'));row['cluster_dns']=passed(dns(old['ip'],'kubernetes.default.svc.cluster.local'))
   except Exception as error:row['error_type']=type(error).__name__
  rows.append(row)
 report['pods']=rows
 if all(all(row.get(key) is True for key in ['same_uid','restarts_unchanged','new_reload_version','public_dns','home_arpa','cluster_dns']) for row in rows):report['passed']=True;break
 time.sleep(7)
else:
 restore=[{'op':'test','path':'/data/Corefile','value':plan['new_corefile']},{'op':'replace','path':'/data/Corefile','value':plan['old_corefile']}]
 report['passed']=False;report['old_config_restored']=kubectl(['-n','kube-system','patch','configmap','coredns','--type=json','--patch-file=/dev/stdin'],input=json.dumps(restore)).returncode==0
print(json.dumps(report))
'''

ACTUAL_FAILURE = COMMON + r'''
rows=[]
for pod in p['plan']['pods']:
 # Unique questions bypass the CoreDNS cache. Proxy metrics then prove the
 # refused primary was retried against a protected alternative.
 fresh=dns(pod['ip'],'dns-proof-'+uuid.uuid4().hex+'.example.com')
 body=metrics(pod['ip']);primary=p['plan']['proxies'][0]+':53'
 refused=any('to="'+primary+'"' in line and 'rcode="REFUSED"' in line and line.startswith('coredns_proxy_request_duration_seconds_count') and float(line.split()[-1])>0 for line in body.splitlines())
 alternate=any(any('to="'+ip+':53"' in line for ip in p['plan']['proxies'][1:]) and ('rcode="NOERROR"' in line or 'rcode="NXDOMAIN"' in line) and line.startswith('coredns_proxy_request_duration_seconds_count') and float(line.split()[-1])>0 for line in body.splitlines())
 rows.append({'fresh_public_response_valid':fresh.get('rcode') in (0,3),'primary_refused_observed':refused,'alternate_success_observed':alternate,'home_arpa':passed(dns(pod['ip'],'k3s-cp-01.home.arpa')),'cluster_dns':passed(dns(pod['ip'],'kubernetes.default.svc.cluster.local'))})
print(json.dumps({'pods':rows,'passed':all(all(row.values()) for row in rows)}))
'''

DELL = r'''
import json,sys,time,os,signal
p=json.load(sys.stdin);sys.path.insert(0,'/usr/local/libexec/homelab-vpn');import vpn_runtime as v
v.run(['systemctl',p['action'],'homelab-vpn-client.service'])
if p['action']=='start':
 for _ in range(35):
  time.sleep(2);status=v.check_status(v.config())
  if status['healthy']:break
else:status=v.check_status(v.config())
pid=int(v.run(['systemctl','show','-p','MainPID','--value','homelab-vpn-dns.service']).stdout.strip());assert pid>1;os.kill(pid,signal.SIGHUP)
print(json.dumps(status))
'''


def main():
    request=read_request();host=request['host'];password=request.get('ssh_password')
    common={'renderer':(Path(__file__).parent/'cluster_dns.py').read_text()}
    def stage(name,program,payload,timeout):
        result=ssh_admin.run(host,program,payload,password=password,timeout=timeout)
        ctl.archive(host,'dns-redundancy-'+name,result)
        if result['returncode']:raise RuntimeError('DNS stage failed; private NAS evidence retained')
        return json.loads(result['stdout'])
    plan=stage('before',PREPARE,common,35);payload={**common,'plan':plan}
    synthetic=stage('synthetic',SYNTHETIC,payload,90)
    print(json.dumps({'synthetic':synthetic}),flush=True)
    if not synthetic.get('passed'):return
    actual=stage('hot-reload',HOT_RELOAD,payload,290)
    print(json.dumps({'hot_reload':actual}),flush=True)
    if not actual.get('passed'):return
    worker=request['worker_host'];worker_password=request.get('worker_ssh_password')
    try:
        stopped=ssh_admin.run(worker,DELL,{'action':'stop'},password=worker_password,timeout=30)
        ctl.archive(host,'dns-redundancy-primary-stopped',stopped)
        assert stopped['returncode']==0
        failure=stage('actual-primary-failure',ACTUAL_FAILURE,payload,70)
        print(json.dumps({'primary_failure':failure}),flush=True)
    finally:
        recovery=ssh_admin.run(worker,DELL,{'action':'start'},password=worker_password,timeout=100)
        ctl.archive(host,'dns-redundancy-primary-recovered',recovery)
        if recovery['returncode']==0:
            print(json.dumps({'primary_recovered':json.loads(recovery['stdout'])['healthy']}),flush=True)
    cleanup="import subprocess,json;r=subprocess.run(['k3s','kubectl','delete','namespace','homelab-vpn-test','--wait=true','--timeout=30s'],capture_output=True,text=True);print(json.dumps({'synthetic_namespace_removed':r.returncode==0}))"
    stage('cleanup',cleanup,{},45)


if __name__=='__main__':main()
