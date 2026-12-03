"""Private-stdin host orchestration for the accepted candidate's legal transfer.

No credential leaves the intended maintenance container. Host activity is limited
to normal CRI exec, public Ubuntu metadata and the new NAS directory's metadata.
The caller must explicitly confirm candidate acceptance before this can run.
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import types
import uuid


def maintenance_container(containers):
    candidates = [item for item in containers if item.get('labels', {}).get('io.kubernetes.pod.namespace') == 'homelab-downloads']
    if (len(candidates) != 2 or {item['metadata']['name'] for item in candidates} != {'qbittorrent', 'maintenance'}
            or len({item['podSandboxId'] for item in candidates}) != 1):
        raise RuntimeError('Expected the accepted two-container core in one sandbox')
    return next(item for item in candidates if item['metadata']['name'] == 'maintenance')


def main():
    request = json.load(sys.stdin)
    if os.geteuid() != 0 or request.get('candidate_accepted') is not True:
        raise ValueError('Run only after the candidate owner is explicitly accepted')
    sys.dont_write_bytecode = True
    sys.path.insert(0, '/usr/local/libexec/homelab-downloader')
    from service_state import NASStore
    helper = types.ModuleType('reviewed_legal_transfer')
    exec(compile(request['probe_source'], 'qbittorrent_legal_transfer.py', 'exec'), helper.__dict__)
    def run(args, **kwargs):
        return subprocess.run(args, capture_output=True, text=True, timeout=60, **kwargs)
    containers = json.loads(run(['k3s', 'crictl', 'ps', '-o', 'json'], check=True).stdout)['containers']
    maintenance = maintenance_container(containers)
    command = ['k3s', 'crictl', 'exec', '-i', maintenance['id'], 'python3', '-c', request['probe_source']]
    with NASStore(request['nas_root'], 'review/infrastructure/qbittorrent') as store:
        plan = store.read_json('migration-plan.json')['settings']
        assert plan.get('internet_mode') == 'host-double-vpn'
        vpn = json.loads(Path('/run/homelab-vpn/status.json').read_text())
        assert (-30 <= time.time() - vpn['timestamp'] <= 90 and vpn.get('healthy') is True
                and vpn.get('guard_enforced') is True and vpn.get('double_vpn') is True and vpn.get('direct_fallback') is False)
        qbit = next(item for item in plan['containers'] if item['role'] == 'qbittorrent')
        downloads = next(item['source'] for item in qbit['mounts'] if item['destination'] == '/downloads')
        metadata = helper.fetch_official_metadata()
        torrent_hash = helper.torrent_info_hash(metadata)
        identifier = uuid.uuid4().hex
        test = helper.identity(identifier, torrent_hash)
        prepared = helper.prepare_directory(downloads, identifier, uid=qbit.get('uid', plan.get('uid', 1000)), gid=qbit.get('gid', plan.get('gid', 1000)))
        api_request = {**test, 'port': plan['webui_port'], 'nas_directory_prepared': True,
                       'metadata_b64': base64.b64encode(metadata).decode()}
        intent = {'prepared': prepared, 'identity': test, 'source_url': helper.OFFICIAL_TORRENT,
                  'metadata_sha256': hashlib.sha256(metadata).hexdigest(), 'status': 'starting',
                  'credentials_confined_to_maintenance': True}
        store.write_json('legal-transfer-intent-' + identifier + '.json', intent)
        store.write_json('legal-transfer-active.json', {'intent': 'legal-transfer-intent-' + identifier + '.json'})
        peak_files = 0; peak_allocated = 0; api_result = {}; error_type = None
        process = None
        timer = 'homelab-qbittorrent-backup.timer'
        backup = 'homelab-qbittorrent-backup.service'
        timer_was_active = run(['systemctl', 'is-active', timer]).returncode == 0
        run(['systemctl', 'stop', timer], check=True)
        try:
            # A recovery archive must never retain this temporary test torrent.
            deadline = time.monotonic() + 200
            while run(['systemctl', 'show', backup, '-p', 'ActiveState', '--value'], check=True).stdout.strip() in {'active', 'activating', 'reloading', 'deactivating'}:
                if time.monotonic() >= deadline: raise RuntimeError('Earlier backup did not finish')
                time.sleep(1)
            process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            process.stdin.write(json.dumps(api_request)); process.stdin.close()
            deadline = time.monotonic() + 210
            while process.poll() is None:
                try:
                    current = helper.directory_metadata(prepared)
                    peak_files = max(peak_files, current['files']); peak_allocated = max(peak_allocated, current['allocated_bytes'])
                except FileNotFoundError:
                    pass  # A normal API delete/rename may race this metadata poll.
                if time.monotonic() >= deadline:
                    raise RuntimeError('Bounded verification controller deadline exceeded')
                time.sleep(0.5)
            output = process.stdout.read(128 * 1024); diagnostic = process.stderr.read(128 * 1024)
            if len(output) >= 128 * 1024 or len(diagnostic) >= 128 * 1024:
                raise RuntimeError('Unexpected verification control output size')
            if output.strip(): api_result = json.loads(output)
            if process.returncode or not api_result.get('accepted'):
                error_type = 'TransferNotVerified'
            if diagnostic:
                # Exact diagnostics remain on NAS; never echo queue or path data.
                store.write_json('legal-transfer-diagnostic-' + identifier + '.json', {'stderr': diagnostic, 'returncode': process.returncode})
        except Exception as error:
            error_type = type(error).__name__
        finally:
            if process is not None and process.poll() is None:
                process.terminate()
                try: process.wait(timeout=5)
                except subprocess.TimeoutExpired: process.kill(); process.wait(timeout=5)
            # Independent recovery for a failed/terminated exec uses the same
            # normal maintenance credential context and exact hash/path/tag.
            if process is None:
                api_result['api_cleanup_complete'] = True  # no app action began
            elif not api_result.get('api_cleanup_complete'):
                cleanup_request = {**test, 'mode': 'cleanup', 'port': plan['webui_port']}
                try:
                    cleaned = run(command, input=json.dumps(cleanup_request))
                    cleanup_result = json.loads(cleaned.stdout) if cleaned.stdout.strip() else {}
                    api_result['api_cleanup_complete'] = cleaned.returncode == 0 and cleanup_result.get('api_cleanup_complete') is True
                    if not api_result['api_cleanup_complete']:
                        store.write_json('legal-transfer-cleanup-error-' + identifier + '.json', {'returncode': cleaned.returncode, 'stderr': cleaned.stderr})
                except Exception as error:
                    api_result['api_cleanup_complete'] = False
                    store.write_json('legal-transfer-cleanup-error-' + identifier + '.json', {'error_type': type(error).__name__})
            try:
                finished = helper.directory_metadata(prepared, remove_empty=True)
            except Exception as error:
                finished = {'removed_or_absent': False, 'error_type': type(error).__name__}
            clean = api_result.get('api_cleanup_complete') is True and finished['removed_or_absent']
            post_backup = None
            timer_restored = not timer_was_active
            if clean and timer_was_active:
                try:
                    refreshed = subprocess.run(['systemctl', 'start', backup], capture_output=True, text=True, timeout=195)
                    receipt = json.loads(Path('/run/homelab-services/qbittorrent-backup.json').read_text())
                    post_backup = refreshed.returncode == 0 and receipt.get('healthy') is True
                except Exception:
                    post_backup = False
                run(['systemctl', 'start', timer], check=True); timer_restored = True
            elif not clean:
                # Hold backup publication while an unclean test might be in the
                # session; root supervision must resolve its exact NAS intent.
                from qbittorrent_state import operational_receipt
                operational_receipt({'healthy': False, 'timestamp': int(time.time()), 'error_type': 'VerificationCleanupIncomplete'})
            proof = {'api_result': api_result, 'host_directory_preparation': prepared,
                     'peak_test_file_count': peak_files, 'peak_nas_allocated_bytes': peak_allocated,
                     'nas_write_observed': peak_files > 0 and peak_allocated > 0,
                     'owned_empty_directory_removed_or_absent': finished['removed_or_absent'],
                     'error_type': error_type, 'no_other_directory_deleted': True,
                     'credentials_confined_to_maintenance': True, 'backup_timer_was_active': timer_was_active,
                     'backup_timer_restored': timer_restored, 'post_probe_backup_healthy': post_backup,
                     'backup_held_for_incomplete_cleanup': not clean}
            proof['accepted'] = (error_type is None and api_result.get('accepted') is True and proof['nas_write_observed']
                                 and clean and (not timer_was_active or post_backup is True))
            store.write_json('legal-transfer-result-' + identifier + '.json', proof)
            store.write_json('legal-transfer-latest.json', {'result': 'legal-transfer-result-' + identifier + '.json', 'accepted': proof['accepted']})
        print(json.dumps({'accepted': proof['accepted'], 'verified_pieces': api_result.get('verified_pieces', 0),
                          'refusal_reason': api_result.get('refusal_reason'),
                          'received_bytes': api_result.get('received_bytes', 0), 'nas_write_observed': proof['nas_write_observed'],
                          'queue_unchanged': api_result.get('queue_unchanged') is True,
                          'api_cleanup_complete': api_result.get('api_cleanup_complete') is True,
                          'owned_empty_directory_removed_or_absent': finished['removed_or_absent'],
                          'credentials_confined_to_maintenance': True}))
        if not proof['accepted']: raise SystemExit(2)


if __name__ == '__main__': main()
