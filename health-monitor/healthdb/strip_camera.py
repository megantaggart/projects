"""Read-only UVC arrival inventory; no image capture or clinical interpretation."""

from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import subprocess

from .storage import data_root, require_nas_path


def inspect_camera():
    root = data_root()
    directory = require_nas_path(root/'devices'/'strip-camera')
    directory.mkdir(parents=True, exist_ok=True)
    nodes = []
    container_tools = False
    if not shutil.which('v4l2-ctl') and shutil.which('docker'):
        container_tools = subprocess.run(['docker','image','inspect','health-monitor-camera-tools:local'],capture_output=True,timeout=10).returncode == 0
    for item in sorted(Path('/sys/class/video4linux').glob('video*')):
        name = (item/'name').read_text().strip() if (item/'name').exists() else None
        node = Path('/dev')/item.name
        record = {'node': str(node), 'name': name, 'sysfs': str(item.resolve())}
        if shutil.which('v4l2-ctl') or container_tools:
            checks = {}
            for label, option in [('capabilities','--all'),('formats','--list-formats-ext'),('controls','--list-ctrls-menus')]:
                command = ['v4l2-ctl','--device',str(node),option]
                if not shutil.which('v4l2-ctl'):
                    command = ['docker','run','--rm','--network','none','--read-only','--cap-drop','ALL',
                               '--security-opt','no-new-privileges','--log-driver','none','--device',str(node),
                               '--group-add',str(node.stat().st_gid),'health-monitor-camera-tools:local',*command]
                result = subprocess.run(command,capture_output=True,text=True,timeout=15)
                checks[label] = {'exit_code': result.returncode, 'output': result.stdout+result.stderr}
            record['inspection'] = checks
        nodes.append(record)
    report = {'checked_at': datetime.now(timezone.utc).isoformat(),'nodes':nodes,
              'v4l2_available':bool(shutil.which('v4l2-ctl')),'ffmpeg_available':bool(shutil.which('ffmpeg')),
              'isolated_camera_tools_available':container_tools,
              'images_captured':False,'controls_changed':False,'calibration_verified':False}
    require_nas_path(directory/'arrival-inventory.json').write_text(json.dumps(report,indent=2))
    return {'status':'camera_inventory_saved','video_nodes':len(nodes),
            'v4l2_available':report['v4l2_available'],'ffmpeg_available':report['ffmpeg_available'],
            'isolated_camera_tools_available':container_tools,
            'images_captured':False,'details_saved_on_nas':True}
