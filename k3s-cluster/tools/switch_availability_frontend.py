"""Change only an enrolled downloader observer's fixed operational URL.

Private root stdin supplies the accepted URL. Configuration and full results are
returned to the protected caller for NAS archival; no application API bodies,
credentials, exporter configuration or application processes are accessed.
"""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import time


NAMES = ('frontend_qbittorrent', 'qbittorrent_authentication')


def changed_configuration(configuration, url, checked_endpoint, *, known_lan_authentication_bypass=None):
    if known_lan_authentication_bypass is not None and type(known_lan_authentication_bypass) is not bool:
        raise ValueError('The reviewed external authentication flag must be boolean')
    changed = json.loads(json.dumps(configuration))
    for name, kind in zip(NAMES, ('qbittorrent', 'qbittorrent_authentication')):
        current = changed['frontends'][name]
        if current.get('kind') != kind:
            raise ValueError('Only the two already enrolled downloader checks may change')
        current['url'] = checked_endpoint(kind, url)
    if known_lan_authentication_bypass is not None:
        changed['frontends']['qbittorrent_authentication']['known_lan_authentication_bypass'] = known_lan_authentication_bypass
    return changed


def main():
    if os.geteuid() != 0:
        raise PermissionError('Root operational configuration change required')
    request = json.load(sys.stdin)
    if request.get('endpoint_accepted') is not True:
        raise ValueError('Use only a separately accepted service endpoint')
    spec = importlib.util.spec_from_file_location('installed_availability', '/usr/local/libexec/homelab-availability-probe.py')
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    path = Path('/etc/homelab-monitoring/availability.json')
    previous = path.read_bytes(); properties = path.stat()
    before = json.loads(previous)
    configuration = changed_configuration(before, request['url'], module.checked_endpoint,
        known_lan_authentication_bypass=request.get('known_lan_authentication_bypass'))
    module.validate(configuration)
    def run(*args, check=True):
        return subprocess.run(args, capture_output=True, text=True, check=check, timeout=55)
    def write(value):
        pending = path.with_suffix('.endpoint-pending')
        with pending.open('wb') as stream:
            os.fchmod(stream.fileno(), properties.st_mode & 0o777)
            os.fchown(stream.fileno(), properties.st_uid, properties.st_gid)
            stream.write(value); stream.flush(); os.fsync(stream.fileno())
        os.replace(pending, path)
    timer = 'homelab-availability-probe.timer'
    job = 'homelab-availability-probe.service'
    active = run('systemctl', 'is-active', '--quiet', timer, check=False).returncode == 0
    run('systemctl', 'stop', timer)
    installed = False
    try:
        deadline = time.monotonic() + 55
        while run('systemctl', 'show', job, '-p', 'ActiveState', '--value').stdout.strip() in {'active', 'activating', 'reloading', 'deactivating'}:
            if time.monotonic() >= deadline:
                raise RuntimeError('Previous observer job did not finish')
            time.sleep(0.25)
        write(json.dumps(configuration).encode()); installed = True
        run('systemctl', 'start', job)
        receipts = {name: json.loads((Path('/run/homelab-status') / (name + '.json')).read_text()) for name in NAMES}
        now = time.time()
        if (receipts[NAMES[0]].get('healthy') is not True
                or any(type(value.get('healthy')) is not bool or not -30 <= now - value['timestamp'] <= 60 for value in receipts.values())):
            raise RuntimeError('Accepted endpoint did not produce fresh availability receipts')
        # A separate status-only acceptance observation records this node's
        # origin path, which can differ from an external LAN client's path.
        observer_http_status = module.unauthenticated_status(request['url'])
        observer_root_status = module.unauthenticated_root_status(request['url'])
        if observer_http_status not in {200, 401, 403} or observer_root_status != 200:
            raise RuntimeError('Observer endpoint no longer responds as expected')
    except BaseException:
        if installed:
            write(previous)
            run('systemctl', 'start', job, check=False)
        raise
    finally:
        if active:
            run('systemctl', 'start', timer)
    print(json.dumps({'before': before, 'configuration': configuration, 'receipts': receipts,
                      'observer_http_status': observer_http_status,
                      'observer_root_status': observer_root_status,
                      'only_downloader_endpoints_changed': True, 'timer_restored': not active or run('systemctl', 'is-active', '--quiet', timer, check=False).returncode == 0}))


if __name__ == '__main__':
    main()
