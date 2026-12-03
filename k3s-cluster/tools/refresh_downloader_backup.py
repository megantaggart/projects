"""Refresh the existing protected backup after coordinated source/settings edits."""
import json
from pathlib import Path
import subprocess
import sys
import time


def main():
    request=json.load(sys.stdin)
    def run(*args,check=True,timeout=45):
        return subprocess.run(args,capture_output=True,text=True,check=check,timeout=timeout)
    timer='homelab-qbittorrent-backup.timer';job='homelab-qbittorrent-backup.service'
    active=run('systemctl','is-active','--quiet',timer,check=False).returncode==0
    run('systemctl','stop',timer)
    try:
        deadline=time.monotonic()+200
        while run('systemctl','show',job,'-p','ActiveState','--value').stdout.strip() in {'active','activating','reloading','deactivating'}:
            if time.monotonic()>=deadline:raise RuntimeError('Earlier backup did not finish')
            time.sleep(1)
        started=time.time();run('systemctl','start',job,timeout=195)
        receipt=json.loads(Path('/run/homelab-services/qbittorrent-backup.json').read_text())
        if receipt.get('healthy') is not True or receipt.get('timestamp',0)<started-2:
            raise RuntimeError('Fresh protected backup did not pass')
        sys.path.insert(0,'/usr/local/libexec/homelab-downloader')
        from service_state import NASStore
        with NASStore(request['nas_root'],'review/infrastructure/qbittorrent') as store:
            store.write_json('post-functional-change-backup.json',{'backup':receipt,'requested_after_settings_and_source_changes':True})
    finally:
        if active:run('systemctl','start',timer)
    print(json.dumps({'fresh_backup_healthy':True,'timer_restored':not active or run('systemctl','is-active','--quiet',timer,check=False).returncode==0}))


if __name__=='__main__':main()
