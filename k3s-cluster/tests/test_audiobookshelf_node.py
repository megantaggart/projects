"""Synthetic single-owner/local-state/NAS-media deployment safeguards."""

import copy
import json
from pathlib import Path
import sys
import unittest
import tempfile
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import audiobookshelf_node
import service_state


class AudiobookshelfPlan(unittest.TestCase):
    def setUp(self):
        self.config = {"service":"audiobookshelf","node":"test-cpu","generation":"a"*32,
                       "config_path":"/var/lib/example/state/config","metadata_path":"/var/lib/example/state/metadata",
                       "database_relative_path":"absdatabase.sqlite","image":"audiobookshelf:k3s-"+"b"*64,
                       "guard_image":"guard:k3s-"+"c"*64,"application_argv":["tini","--","node","index.js"],
                       "media":[{"host_path":"/mnt/example/books","container_path":"/books"}],
                       "client_cidrs":["192.168.55.0/24"]}

    def objects(self, replicas=0):
        return {obj['kind']:obj for obj in audiobookshelf_node.manifest(self.config,replicas=replicas)['items']}

    def test_single_active_pinned_owner_and_recreate(self):
        spec=self.objects(1)['Deployment']['spec']
        self.assertEqual(spec['replicas'],1)
        self.assertEqual(spec['strategy'],{'type':'Recreate'})
        self.assertEqual(spec['template']['spec']['nodeSelector']['kubernetes.io/hostname'],'test-cpu')
        with self.assertRaises(ValueError):self.objects(2)

    def test_local_state_existing_only_and_media_readonly(self):
        pod=self.objects()['Deployment']['spec']['template']['spec']
        self.assertTrue(all(v.get('hostPath',{}).get('type')!='DirectoryOrCreate' for v in pod['volumes']))
        mounts=pod['containers'][0]['volumeMounts']
        self.assertTrue(next(v for v in mounts if v['mountPath']=='/books')['readOnly'])
        command=pod['initContainers'][0]['command'][-1]
        for check in ['_is_network_filesystem','ST_RDONLY','quick_check','memory.swap.max']:self.assertIn(check,command)
        self.assertFalse(pod['automountServiceAccountToken'])

    def test_unprivileged_port_and_suppressed_output(self):
        pod=self.objects()['Deployment']['spec']['template']['spec']
        self.assertEqual(pod['securityContext']['runAsUser'],1000)
        container=pod['containers'][0]
        self.assertIn('/dev/null 2>&1',container['command'][2])
        self.assertEqual(next(e['value'] for e in container['env'] if e['name']=='PORT'),'8080')

    def test_no_inline_api_credentials_or_unsafe_database_path(self):
        self.config['environment']={'API_TOKEN':'synthetic'}
        with self.assertRaises(ValueError):self.objects()
        self.config.pop('environment')
        for name in ['../outside.sqlite',"bad';code.sqlite"]:
            self.config['database_relative_path']=name
            with self.assertRaises(ValueError):self.objects()

    def test_former_owner_cannot_snapshot_or_publish_new_owner_state(self):
        store=mock.Mock()
        store.read_json.return_value={'node':'other-cpu','generation':'f'*32}
        with mock.patch.object(audiobookshelf_node,'sqlite_snapshot') as database:
            result=audiobookshelf_node.snapshot(self.config,store)
        self.assertEqual(result,{'status':'inactive_owner_skipped'})
        database.assert_not_called()
        store.archive.assert_not_called()
        store.write_json.assert_not_called()

    def test_backup_alarm_never_masks_failure_or_inactive_owner(self):
        previous={'last_success_at':'previous-success'}
        for status in ['backup_failed','inactive_owner_skipped','application_not_running_skipped']:
            result=audiobookshelf_node.backup_receipt({'status':status},previous,timestamp=2000000000)
            self.assertFalse(result['healthy'])
            self.assertEqual(result['timestamp'],2000000000)
            self.assertEqual(result['last_success_at'],'previous-success')
        complete=audiobookshelf_node.backup_receipt({'status':'backup_complete'},previous,timestamp=2000000000)
        self.assertTrue(complete['healthy'])
        self.assertEqual(complete['last_success_at'],complete['checked_at'])

    def test_socket_proxy_retains_protocol_and_lan_boundary(self):
        units=audiobookshelf_node.proxy_units({'bind_ip':'192.168.55.10','upstream_ip':'10.43.7.9','port':13378,'lan_cidr':'192.168.55.0/24'})
        self.assertIn('ListenStream=192.168.55.10:13378',units['homelab-audiobookshelf-proxy.socket'])
        self.assertIn('systemd-socket-proxyd',units['homelab-audiobookshelf-proxy.service'])
        self.assertIn('10.43.7.9:80',units['homelab-audiobookshelf-proxy.service'])
        self.assertIn('Requires=homelab-audiobookshelf-firewall.service',units['homelab-audiobookshelf-proxy.socket'])

    def test_supervisor_failure_replaces_success_without_losing_last_success(self):
        if not sys.platform.startswith('linux'):self.skipTest('Linux runtime receipt permissions')
        with tempfile.TemporaryDirectory() as name:
            directory=Path(name)
            audiobookshelf_node.write_operational_receipt({'status':'backup_complete'},directory)
            previous=json.loads((directory/'audiobookshelf-backup.json').read_text())
            audiobookshelf_node.write_operational_receipt({'status':'backup_failed','service_result':'oom-kill'},directory)
            failed=json.loads((directory/'audiobookshelf-backup.json').read_text())
            self.assertFalse(failed['healthy'])
            self.assertEqual(failed['last_success_at'],previous['last_success_at'])
            self.assertGreaterEqual(failed['timestamp'],previous['timestamp'])
        self.assertIn('ExecStopPost=',audiobookshelf_node.backup_units()['homelab-audiobookshelf-backup.service'])

    def test_unrestorable_snapshot_does_not_publish_manifest_or_latest_pointer(self):
        with tempfile.TemporaryDirectory() as name:
            root=Path(name).resolve();config_path=root/'config';metadata_path=root/'metadata'
            config_path.mkdir();metadata_path.mkdir()
            (config_path/'absdatabase.sqlite').write_bytes(b'synthetic-source')
            self.config.update(config_path=str(config_path),metadata_path=str(metadata_path))
            store=service_state.NASStore('/unused','state')
            with mock.patch.object(store,'path',side_effect=lambda name:root/name),mock.patch.object(store,'guard',side_effect=lambda path:path), \
                 mock.patch.object(store,'read_json',return_value={'node':self.config['node'],'generation':self.config['generation']}), \
                 mock.patch.object(store,'write_json') as publish, \
                 mock.patch.object(audiobookshelf_node,'require_local_directory',side_effect=Path), \
                 mock.patch.object(audiobookshelf_node,'sqlite_snapshot',return_value=b'12345'), \
                 mock.patch.object(service_state,'MAX_STATE_MEMBER_BYTES',4),mock.patch.object(service_state,'MAX_STATE_TOTAL_BYTES',6):
                with self.assertRaises(ValueError):audiobookshelf_node.snapshot(self.config,store)
                publish.assert_not_called()
            self.assertEqual(list(root.glob('state-*')),[])


if __name__=='__main__':unittest.main()
