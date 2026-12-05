"""Synthetic least-privilege radar workload manifests; no cluster inputs."""
import importlib.util
import json
from pathlib import Path
import unittest

spec=importlib.util.spec_from_file_location('render_radar_collector',Path(__file__).parents[1]/'tools/render_radar_collector.py')
renderer=importlib.util.module_from_spec(spec);spec.loader.exec_module(renderer)


def settings(**changes):
    config={'eligible_nodes':['synthetic-a','synthetic-b'],'image':'homelab/radar:k3s-'+'a'*12,
            'host_device_path':'/mnt/synthetic-radar','lan_cidr':'192.168.50.0/24',
            'api_cidrs':['10.43.0.1/32'],'api_service_host':'10.43.0.1','cross_node_nas_lock_verified':True,
            'private_sensor_key':'SYNTHETIC_DO_NOT_RENDER'}
    config.update(changes);return config


class RadarManifestTests(unittest.TestCase):
    def objects(self,config=None):return {v['kind']:v for v in renderer.resources(config or settings())['items']}

    def test_only_precreated_named_lease_get_update_rbac_and_pod_uid_identity(self):
        objects=self.objects();rules=objects['Role']['rules']
        self.assertEqual(rules,[{'apiGroups':['coordination.k8s.io'],'resources':['leases'],'resourceNames':['radar-collector'],'verbs':['get','update']}])
        self.assertEqual(objects['Lease']['spec'],{'leaseDurationSeconds':30})
        self.assertEqual(objects['RoleBinding']['subjects'],[{'kind':'ServiceAccount','name':'radar-collector','namespace':'health-collectors'}])
        pod=objects['Deployment']['spec']['template']['spec'];container=pod['containers'][0]
        environment={v['name']:v for v in container['env']}
        self.assertEqual(environment['POD_UID']['valueFrom']['fieldRef']['fieldPath'],'metadata.uid')
        self.assertNotIn('SYNTHETIC_DO_NOT_RENDER',json.dumps(objects))

    def test_nonroot_no_capabilities_no_host_namespaces_and_only_device_scoped_mount(self):
        deployment=self.objects()['Deployment'];pod=deployment['spec']['template']['spec'];container=pod['containers'][0]
        self.assertEqual(deployment['spec']['strategy'],{'type':'Recreate'});self.assertEqual(deployment['spec']['replicas'],1)
        self.assertTrue(pod['securityContext']['runAsNonRoot']);self.assertEqual(pod['securityContext']['runAsUser'],1000)
        self.assertEqual(pod['securityContext']['seccompProfile'],{'type':'RuntimeDefault'})
        self.assertFalse(container['securityContext']['allowPrivilegeEscalation']);self.assertTrue(container['securityContext']['readOnlyRootFilesystem']);self.assertEqual(container['securityContext']['capabilities'],{'drop':['ALL']})
        self.assertEqual(pod['volumes'],[{'name':'sensor-data','hostPath':{'path':'/mnt/synthetic-radar','type':'Directory'}}])
        self.assertEqual(len(container['volumeMounts']),1);self.assertEqual(container['volumeMounts'][0]['mountPath'],'/mnt/radar')
        self.assertTrue(all(not pod.get(key,False) for key in ('hostNetwork','hostPID','hostIPC')))
        self.assertEqual(container['imagePullPolicy'],'Never');self.assertEqual(container['resources']['requests']['cpu'],'10m')
        self.assertFalse(pod['enableServiceLinks'])

    def test_network_policy_denies_inbound_and_unrequested_internet_ports(self):
        policy=self.objects()['NetworkPolicy']['spec'];self.assertEqual(policy['ingress'],[])
        self.assertEqual(set(policy['policyTypes']),{'Ingress','Egress'})
        self.assertEqual(policy['egress'][0],{'to':[{'ipBlock':{'cidr':'192.168.50.0/24'}}],'ports':[{'protocol':'TCP','port':6053}]})
        self.assertEqual(policy['egress'][1],{'to':[{'ipBlock':{'cidr':'10.43.0.1/32'}}],'ports':[{'protocol':'TCP','port':443},{'protocol':'TCP','port':6443}]})
        container=self.objects()['Deployment']['spec']['template']['spec']['containers'][0]
        for field in ('startupProbe','readinessProbe','livenessProbe'):
            probe=container[field];self.assertIn('127.0.0.1:8081',probe['exec']['command'][2]);self.assertNotIn('SYNTHETIC',json.dumps(probe));self.assertLessEqual(probe['timeoutSeconds'],3)

    def test_requires_verified_multi_node_nas_and_confined_private_configuration(self):
        for changes in ({'eligible_nodes':['synthetic-a']},{'cross_node_nas_lock_verified':False},
                        {'host_device_path':'/'},{'host_device_path':'/etc'},{'host_device_path':'/mnt/radar/../all'},
                        {'image':'homelab/radar:latest'},{'api_cidrs':['0.0.0.0/0']},{'lan_cidr':'1.1.1.0/24'},
                        {'api_service_host':'8.8.8.8'}):
            with self.subTest(changes=changes),self.assertRaises(ValueError):self.objects(settings(**changes))


if __name__=='__main__':unittest.main()
