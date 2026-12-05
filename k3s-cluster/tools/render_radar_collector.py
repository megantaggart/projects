"""Render one low-resource Wi-Fi collector from private deployment inputs."""
import ipaddress
import json
from pathlib import PurePosixPath
import re
import sys


def resources(config):
    namespace='health-collectors';name='radar-collector'
    nodes=config['eligible_nodes'];image=config['image'];path=config['host_device_path']
    if (not isinstance(nodes,list)or len(set(nodes))!=len(nodes)or len(nodes)<2
            or any(not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,62}',n)for n in nodes)):
        raise ValueError('Two NAS-verified eligible hosts are required')
    if (not isinstance(image,str)or not re.fullmatch(r'[a-z0-9./:_-]+:k3s-[a-f0-9]{12,64}',image)):
        raise ValueError('A content-addressed local image is required')
    p=PurePosixPath(path)
    if not p.is_absolute()or '..'in p.parts or str(p)!=path or not path.startswith('/mnt/'):
        raise ValueError('An existing device-scoped NAS mount is required')
    lan=ipaddress.ip_network(config['lan_cidr'],strict=True)
    api=[ipaddress.ip_network(value,strict=True)for value in config['api_cidrs']]
    if not lan.is_private or not api or any(not item.is_private or item.prefixlen==0 for item in api):
        raise ValueError('Only explicit private LAN/API routes are allowed')
    service=ipaddress.ip_address(config['api_service_host'])
    if not service.is_private or not any(service.version==network.version and service in network for network in api):
        raise ValueError('The Kubernetes service address must be an allowed private route')
    if config.get('cross_node_nas_lock_verified')is not True:
        raise ValueError('Verify the NAS lock across hosts before enabling takeover')
    label={'app.kubernetes.io/name':name};meta={'name':name,'namespace':namespace}
    probe=lambda route:['python','-c',"import urllib.request;urllib.request.urlopen('http://127.0.0.1:8081/"+route+"',timeout=2).read()"]
    return {'apiVersion':'v1','kind':'List','items':[
        {'apiVersion':'v1','kind':'Namespace','metadata':{'name':namespace}},
        {'apiVersion':'v1','kind':'ServiceAccount','metadata':meta},
        # Create this once. The deployer must preserve any existing lease/RV.
        {'apiVersion':'coordination.k8s.io/v1','kind':'Lease','metadata':meta,
         'spec':{'leaseDurationSeconds':30}},
        {'apiVersion':'rbac.authorization.k8s.io/v1','kind':'Role','metadata':meta,
         'rules':[{'apiGroups':['coordination.k8s.io'],'resources':['leases'],
                   'resourceNames':[name],'verbs':['get','update']}]},
        {'apiVersion':'rbac.authorization.k8s.io/v1','kind':'RoleBinding','metadata':meta,
         'roleRef':{'apiGroup':'rbac.authorization.k8s.io','kind':'Role','name':name},
         'subjects':[{'kind':'ServiceAccount','name':name,'namespace':namespace}]},
        {'apiVersion':'networking.k8s.io/v1','kind':'NetworkPolicy','metadata':meta,
         'spec':{'podSelector':{'matchLabels':label},'policyTypes':['Ingress','Egress'],'ingress':[],
          'egress':[{'to':[{'ipBlock':{'cidr':str(lan)}}],'ports':[{'protocol':'TCP','port':6053}]},
                    {'to':[{'ipBlock':{'cidr':str(item)}}for item in api],
                     'ports':[{'protocol':'TCP','port':443},{'protocol':'TCP','port':6443}]}]}},
        {'apiVersion':'apps/v1','kind':'Deployment','metadata':meta,'spec':{
          'replicas':1,'revisionHistoryLimit':2,'strategy':{'type':'Recreate'},
          'selector':{'matchLabels':label},'template':{'metadata':{'labels':label},'spec':{
            'serviceAccountName':name,'enableServiceLinks':False,
            'terminationGracePeriodSeconds':45,
            'nodeSelector':{'homelab.local/workloads':'enabled'},
            'affinity':{'nodeAffinity':{'requiredDuringSchedulingIgnoredDuringExecution':{
                'nodeSelectorTerms':[{'matchExpressions':[{'key':'kubernetes.io/hostname','operator':'In','values':nodes}]}]}}},
            'tolerations':[{'key':key,'operator':'Exists','effect':'NoExecute','tolerationSeconds':30}
                           for key in ('node.kubernetes.io/not-ready','node.kubernetes.io/unreachable')],
            'securityContext':{'runAsNonRoot':True,'runAsUser':1000,'runAsGroup':1000,
                               'seccompProfile':{'type':'RuntimeDefault'}},
            'containers':[{'name':'collector','image':image,'imagePullPolicy':'Never',
              'env':[{'name':'HEALTHDB_WRITABLE_DATA_ROOT','value':'/mnt/radar'},
                     {'name':'HEALTHDB_RADAR_DIR','value':'/mnt/radar'},
                     {'name':'HEALTHDB_RADAR_PROFILE','value':'/mnt/radar/collector-profile.json'},
                     {'name':'POD_UID','valueFrom':{'fieldRef':{'fieldPath':'metadata.uid'}}},
                     {'name':'KUBERNETES_SERVICE_HOST','value':config['api_service_host']},
                     {'name':'KUBERNETES_SERVICE_PORT_HTTPS','value':'443'}],
              'resources':{'requests':{'cpu':'10m','memory':'64Mi'},'limits':{'cpu':'500m','memory':'256Mi'}},
              'securityContext':{'allowPrivilegeEscalation':False,'readOnlyRootFilesystem':True,'capabilities':{'drop':['ALL']}},
              'volumeMounts':[{'name':'sensor-data','mountPath':'/mnt/radar','mountPropagation':'HostToContainer'}],
              'startupProbe':{'exec':{'command':probe('healthz')},'periodSeconds':2,'timeoutSeconds':3,'failureThreshold':45},
              'readinessProbe':{'exec':{'command':probe('ready')},'periodSeconds':10,'timeoutSeconds':3,'failureThreshold':2},
              'livenessProbe':{'exec':{'command':probe('healthz')},'periodSeconds':20,'timeoutSeconds':3,'failureThreshold':3}}],
            'volumes':[{'name':'sensor-data','hostPath':{'path':path,'type':'Directory'}}]}}}}
    ]}


if __name__=='__main__':json.dump(resources(json.load(sys.stdin)),sys.stdout)
