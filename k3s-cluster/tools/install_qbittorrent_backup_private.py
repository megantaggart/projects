"""Private stdin controller for the no-restart downloader snapshot installation."""
import datetime
import json
from pathlib import Path
import sys

from private_admin_input import read_request
from rollout_host_vpn import ssh_python
import ssh_admin


def main():
    request = read_request()
    tools = Path(__file__).resolve().parent
    sources = {name: (tools / name).read_text() for name in
               ("backup_k3s.py", "service_migration_backup.py", "service_state.py", "qbittorrent_state.py")}
    installer = "activate_qbittorrent_backup.py" if "--complete" in sys.argv[1:] else "install_qbittorrent_backup.py"
    payload = {"sources": sources, "nas_root": request["nas_root"]}
    if "--prepare" in sys.argv[1:]:
        installer = "prepare_qbittorrent_candidate.py"
        payload = {key: request[key] for key in
                   ("nas_root", "node", "client_cidrs", "required_lan_prefix", "stage_images")}
        payload["renderer"] = (tools / "service_migration_qbittorrent.py").read_text()
    elif "--retention" in sys.argv[1:]:
        installer = "enable_qbittorrent_retention.py"
    elif "--pin-endpoint" in sys.argv[1:]:
        installer = "pin_qbittorrent_inner_endpoint.py"
        payload = {"nas_root": request["nas_root"],
                   "renderer": (tools / "service_migration_qbittorrent.py").read_text()}
    elif "--host-double" in sys.argv[1:]:
        installer = "prepare_qbittorrent_host_double.py"
        payload = {"nas_root": request["nas_root"],
                   "renderer": (tools / "service_migration_qbittorrent.py").read_text()}
        if "owner_generation" in request:payload["owner_generation"] = request["owner_generation"]
    elif "--host-wrapper" in sys.argv[1:]:
        installer = "prepare_qbittorrent_host_wrapper.py"
        payload = {"nas_root": request["nas_root"], "wrapper_module": (tools / "qbittorrent_host_wrapper.py").read_text()}
    elif "--complete-environment" in sys.argv[1:]:
        installer = "complete_qbittorrent_environment.py"
        payload = {"nas_root": request["nas_root"], "renderer": (tools / "service_migration_qbittorrent.py").read_text()}
    elif "--apply-search-patches" in sys.argv[1:]:
        installer = "apply_qbittorrent_search_patches.py"
        payload = {"nas_root": request["nas_root"], "renderer": (tools / "service_migration_qbittorrent.py").read_text()}
    result = ssh_admin.run(request["host"], (tools / installer).read_text(),
                           payload, password=request.get("ssh_password"), timeout=680)
    archive_program = '''import json,sys,os
p=json.load(sys.stdin);ns={'__name__':'nas_archive'};exec(p['helper'],ns)
fd=ns['open_destination'](p['nas_root'],['review','infrastructure','qbittorrent'])
try:ns['atomic_write'](fd,p['name'],[json.dumps(p['result'],indent=2).encode()])
finally:os.close(fd)
print(json.dumps({'archived':True}))
'''
    ssh_python(request["host"], archive_program, {"helper": sources["backup_k3s.py"],
               "nas_root": request["nas_root"], "result": result,
               "name": "backup-install-result-" + datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ") + ".json"})
    if result["returncode"]:
        raise RuntimeError("Downloader backup installation failed; private NAS receipt retained")
    print(json.dumps(json.loads(result["stdout"])), flush=True)


if __name__ == "__main__":
    main()
