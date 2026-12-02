#!/usr/bin/env python3
"""Local Kodi startup/media guard; runtime configuration contains no passwords."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

CONFIG = Path('/etc/kodi-tv/media-mounts.json')
STATE = Path('/run/kodi-tv')


def write_state(name, state):
    STATE.mkdir(parents=True, exist_ok=True)
    temporary = STATE / (name + '.pending')
    temporary.write_text(json.dumps(dict(state, checked_at=time.time())))
    temporary.replace(STATE / name)


def display_connected(root=Path('/sys/class/drm')):
    return any(path.read_text().strip() == 'connected'
               for path in root.glob('*HDMI*/status'))


def valid_mount(document, target):
    for item in document.get('filesystems', []):
        if (item.get('target') == target and item.get('fstype') in ('cifs', 'nfs', 'nfs4')
                and 'ro' in item.get('options', '').split(',')):
            return True
    return False


def media_ready(config, repair=False):
    ready = []
    for mount in config['mounts']:
        if repair:
            for arguments in (['systemctl', 'reset-failed', mount['mount_unit']],
                              ['systemctl', 'start', mount['automount_unit']]):
                subprocess.run(arguments, capture_output=True, timeout=12, check=False)
        try:
            # Trigger automount without enumerating or logging private filenames.
            result = subprocess.run(
                [sys.executable, '-c',
                 'import os,sys; stream=os.scandir(sys.argv[1]); next(stream,None); stream.close()',
                 mount['target']], capture_output=True, timeout=10)
            observed = subprocess.run(
                ['findmnt', '--json', '--target', mount['target'], '--output', 'TARGET,FSTYPE,OPTIONS'],
                capture_output=True, text=True, timeout=5)
            ready.append(result.returncode == 0 and observed.returncode == 0
                         and valid_mount(json.loads(observed.stdout), mount['target']))
        except (OSError, ValueError, subprocess.TimeoutExpired):
            ready.append(False)
    return bool(ready) and all(ready)


def main():
    config = json.loads(CONFIG.read_text())
    if sys.argv[1:] == ['guard']:
        ready = media_ready(config, repair=True)
        write_state('media-state.json', {'media_ready': ready})
        # The periodic timer retries failures; no network interface is bounced.
        return 0
    while True:
        connected = display_connected()
        ready = media_ready(config)
        status = ('launching_kodi' if connected and ready else
                  'waiting_for_media' if not ready else 'waiting_for_hdmi')
        write_state('ui-state.json', {'status': status, 'display_connected': connected,
                                     'media_ready': ready})
        if connected and ready:
            # --standalone changes Kodi's quit action to host shutdown; omit it.
            os.execv('/usr/bin/kodi', ['kodi', '--windowing=gbm', '--fullscreen'])
        time.sleep(3)


if __name__ == '__main__':
    raise SystemExit(main())
