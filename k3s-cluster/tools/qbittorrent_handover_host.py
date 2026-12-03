"""Exact-owner downloader migration operations on its existing GPU host.

Private stdin only. Never transfers or prints secret material; localhost API
authentication runs inside the intended maintenance container with memory guards.
"""
import hashlib
import importlib
import json
import ipaddress
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid
from urllib.parse import urlsplit

p = json.load(sys.stdin)
sys.dont_write_bytecode = True
target = Path("/usr/local/libexec/homelab-downloader")
sys.path.insert(0, str(target))
from backup_k3s import open_destination, atomic_write, require_network_fd

def run(arguments, *, data=None, timeout=45, check=True):
    result = subprocess.run(arguments, input=data, capture_output=True, text=True, timeout=timeout)
    if check and result.returncode:
        if "fd" in globals():
            atomic_write(fd, "handover-operation-error.json", [json.dumps({"operation": arguments[:3],
                         "returncode": result.returncode, "stderr": result.stderr,
                         "stdout": result.stdout}, indent=2).encode()])
        raise RuntimeError("Downloader handover host operation failed")
    return result

fd = open_destination(p["nas_root"], ["review", "infrastructure", "qbittorrent"])
def read(name):
    descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
    with os.fdopen(descriptor) as source:return json.load(source)
def write(name, record):
    return atomic_write(fd, name, [json.dumps(record, indent=2).encode()])
def canonical_vip():
    from service_state import NASStore
    with NASStore(p['nas_root'],'review/infrastructure/ingress') as ingress:
        index=ingress.read_json('current.json')
    services=[item for item in index['config']['services'] if item['namespace']=='homelab-downloads'
        and item['selector'].get('app.kubernetes.io/name')=='qbittorrent']
    assert len(services)==1
    return services[0]['address']
def value_fingerprint(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':')).encode()).hexdigest()
def valid_domain_exception(receipt,before_fp,after_fp,owner,expected_vip_fp):
    change=receipt.get('domain_update',{})
    return (receipt.get('owner_generation')==owner and receipt.get('canonical_vip_fingerprint')==expected_vip_fp
        and change.get('proof_method')=='fresh-current-minus-exact-canonical-vip'
        and change.get('exact_original_baseline_reconstructed') is True and change.get('before_fingerprint')==before_fp
        and change.get('after_fingerprint')==after_fp and change.get('requested_ip_fingerprint')==expected_vip_fp
        and all(change.get(key) is True for key in ('requested_ip_present','existing_entries_preserved',
            'host_validation_unchanged','csrf_unchanged','authentication_policy_unchanged')))
plan = read("migration-plan.json")
assert plan["settings"]["internet_mode"] == "host-double-vpn"
roles = {item["role"]: item for item in plan["source_containers"]}
ids = [item["id"] for item in roles.values()]
assert len(ids) == 5
settings_path = Path("/etc/homelab-services/qbittorrent-backup.json")
settings = json.loads(settings_path.read_text())

def docker_metadata():
    values = run(["docker", "inspect", "--format", "{{.Id}} {{.State.Running}} {{.State.Pid}} {{.State.ExitCode}} {{.HostConfig.RestartPolicy.Name}}", *ids]).stdout
    return [line.split() for line in values.splitlines()]

def cri():
    values = json.loads(run(["k3s", "crictl", "ps", "-o", "json"]).stdout)["containers"]
    return [item for item in values if item.get("labels", {}).get("io.kubernetes.pod.namespace") == "homelab-downloads"]

def pause_backup():
    run(["systemctl", "stop", "homelab-qbittorrent-backup.timer"])
    deadline = time.monotonic() + 200
    while run(["systemctl", "show", "homelab-qbittorrent-backup.service", "-p", "ActiveState", "--value"]).stdout.strip() in {"active", "activating", "reloading"}:
        if time.monotonic() > deadline:raise RuntimeError("An earlier state backup has not finished")
        time.sleep(1)

def install_sources():
    assert set(p["sources"]) == {"backup_k3s.py", "service_migration_backup.py", "service_state.py", "qbittorrent_state.py"}
    for name, source in p["sources"].items():
        compile(source, name, "exec")
        destination = target / name
        temporary = target / ("." + name + ".handover")
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
        with os.fdopen(descriptor, "w") as output:output.write(source);output.flush();os.fsync(output.fileno())
        os.replace(temporary, destination)

def in_place_api(kind):
    if kind == "docker":
        item = next(item for item in plan["settings"]["containers"] if item["role"] == "maintenance")
        process = next(row for row in docker_metadata() if row[0] == roles["maintenance"]["id"])
        relative = next(line.split(":", 2)[2] for line in Path("/proc/" + process[2] + "/cgroup").read_text().splitlines() if line.startswith("0::"))
        group = Path("/sys/fs/cgroup") / relative.lstrip("/")
        assert group.resolve().is_relative_to(Path("/sys/fs/cgroup"))
        maximum = group / "memory.swap.max"
        write("source-api-memory-before.json", {"swap_max": maximum.read_text().strip()})
        if maximum.read_text().strip() != "0":maximum.write_text("0")
        assert maximum.read_text().strip() == "0" and (group / "memory.swap.current").read_text().strip() == "0"
        command = ["docker", "exec", "-i", "--user", str(item["uid"]) + ":" + str(item["gid"]), roles["maintenance"]["id"], "python3", "-c", p["probe"]]
    else:
        maintenance = [item for item in cri() if item["metadata"]["name"] == "maintenance"]
        assert len(maintenance) == 1
        command = ["k3s", "crictl", "exec", "-i", maintenance[0]["id"], "python3", "-c", p["probe"]]
    request = {"port": plan["settings"]["webui_port"]}
    if plan["settings"].get("bundle_layout") != "core-with-search-service":
        browser = next(item for item in plan["settings"]["containers"] if item["role"] == "search-browser")["environment"]
        proxy = urlsplit(browser["PROXY_URL"])
        assert proxy.hostname in {"127.0.0.1", "localhost"} and proxy.port
        request.update(browser_port=int(browser["PORT"]), tor_port=proxy.port)
    else:request["expected_tor_port"] = plan["search"]["socks_port"]
    if kind == "cri" and p['action'] != 'allow-canonical-vip':request["set_interface"] = "eth0"
    if p['action'] == 'allow-canonical-vip':
        request['allow_webui_domain_ip'] = p['vip_ip']
        request['domain_baseline_fingerprint'] = read('api-before.json')['settings_key_fingerprints']['web_ui_domain_list']
    result = run(command, data=json.dumps(request), timeout=60)
    return json.loads(result.stdout)

def new_settings():
    result = dict(settings)
    result.update(backend="cri", namespace="homelab-downloads", node=plan["settings"]["node"],
                  owner_generation=plan["owner_generation"], owner_record_required=True,
                  state_roots=plan["candidate_state_roots"],
                  machine_id_sha256=hashlib.sha256(Path("/etc/machine-id").read_bytes()).hexdigest())
    return result

def zero_proof():
    proof = read("candidate-zero-proof.json")
    assert proof["namespace"] == "homelab-downloads" and proof["deployment"] == "qbittorrent"
    assert proof["desired_replicas"] == 0 and proof["pods_deleted"] is True and proof["api_ready"] is True
    assert proof["deployment_uid"] == plan["deployment_uid"]
    assert proof["controllers_observed_zero"] is True and proof["stable_observations"] >= 2
    assert proof["deployment_observed_generation"] >= proof["deployment_generation"]
    assert all(value == 0 for value in proof["deployment_status_counts"].values())
    assert all(item["desired"] == item["current"] == 0 and item["observed_generation"] >= item["generation"] for item in proof["owned_replica_sets"])
    assert all(value == 0 for item in proof["owned_replica_sets"] for value in item["status_counts"].values())
    assert 0 <= time.time() - proof["verified_at"] <= 30
    return proof

def prepared_state_absent():
    candidate = Path(plan["candidate_state_directory"])
    assert candidate.is_absolute() and candidate.parent == Path("/var/lib/homelab-services/qbittorrent")
    assert not candidate.exists() and not candidate.is_symlink()
    return prepared_wrapper_valid()

def prepared_wrapper_valid():
    wrapper = read("candidate-host-wrapper.json")
    definition = next(item for item in plan["settings"]["containers"] if item["role"] == "qbittorrent")
    assert next(item["source"] for item in definition["mounts"] if item["destination"] == "/app/start-qbittorrent.sh") == wrapper["candidate_path"]
    script = Path(wrapper["candidate_path"])
    assert script.stat().st_uid == 0 and not script.stat().st_mode & 0o022 and not script.is_symlink()
    assert hashlib.sha256(script.read_bytes()).hexdigest() == wrapper["candidate_sha256"]
    sentinel = read("candidate-wrapper-sentinel.json")
    assert sentinel["returncode"] == 0
    sentinel = json.loads(sentinel["stdout"])
    assert sentinel["accepted"] is True and sentinel["candidate_wrapper_sha256"] == wrapper["candidate_sha256"]
    startup = read("candidate-wrapper-real-startup.json")
    assert startup["accepted"] is True and startup["candidate_wrapper_sha256"] == wrapper["candidate_sha256"] and startup["webui_http200"] is True
    return wrapper

def no_core_runtime():
    containers = json.loads(run(["k3s", "crictl", "ps", "-a", "-o", "json"]).stdout)["containers"]
    sandboxes = json.loads(run(["k3s", "crictl", "pods", "-o", "json"]).stdout)["items"]
    assert not any(item.get("labels", {}).get("io.kubernetes.pod.namespace") == "homelab-downloads" for item in containers)
    assert not any(item.get("metadata", {}).get("namespace") == "homelab-downloads" for item in sandboxes)

def host_guard_ready():
    receipt = json.loads(Path("/run/homelab-vpn/status.json").read_text())
    assert receipt["healthy"] and receipt["guard_enforced"] and receipt["double_vpn"] and not receipt["direct_fallback"]
    for field in ("Requires", "After"):
        assert "homelab-vpn-guard.service" in run(["systemctl", "show", "k3s-agent.service", "-p", field, "--value"]).stdout.split()
    proof = read("host-double-pod-guard-acceptance.json")
    verified_at = proof["verified_at"]
    if "revalidated_at" in proof:
        assert proof["test_verified_at"] == verified_at and proof["revalidation_healthy"] is True
        assert proof["revalidated_at"] >= verified_at
        verified_at = proof["revalidated_at"]
    assert proof["accepted"] is True and 0 <= time.time() - verified_at <= 3600
    assert proof["node"] == plan["settings"]["node"] and proof["internet_mode"] == "host-double-vpn"
    assert proof["machine_id_sha256"] == hashlib.sha256(Path("/etc/machine-id").read_bytes()).hexdigest()
    assert proof["policy_sha256"] == hashlib.sha256(Path("/etc/homelab-vpn/policy.json").read_bytes()).hexdigest()
    assert proof["boot_guard_dependency_verified"] is True
    proof["effective_verified_at"] = verified_at
    return proof

action = p["action"]
try:
    if action == "prepared-core-proof":
        assert plan["settings"]["bundle_layout"] == "core-with-search-service"
        zero_proof();no_core_runtime()
        import qbittorrent_state
        assert qbittorrent_state.source_stopped(ids)
        from service_state import require_local_directory
        assert set(plan["candidate_state_roots"]) == {"config", "state"}
        for path in plan["candidate_state_roots"].values():require_local_directory(path)
        restored = read("owner4-state-restore.json")
        assert restored["target"] == plan["candidate_state_directory"] and restored["restored_files"] > 0
        assert restored["process_protection"]["dumpable"] == 0
        patches = read("candidate-search-consumer-patches.json")
        assert patches["status"] == "candidate_patched" and patches["owner_generation"] == plan["owner_generation"]
        assert plan["search_consumer_patches"]["accepted"] and plan["search_consumer_patches"]["owner_generation"] == plan["owner_generation"]
        wrapper = prepared_wrapper_valid();guard = host_guard_ready()
        assert time.time() - guard["effective_verified_at"] < 3300
        downloads = next(mount["source"] for definition in plan["settings"]["containers"] if definition["role"] == "qbittorrent"
                         for mount in definition["mounts"] if mount["destination"] == "/downloads")
        descriptor = os.open(downloads, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:require_network_fd(descriptor)
        finally:os.close(descriptor)
        install_sources()
        out = {"source_stopped": 5, "restart_disabled": 5, "final_snapshot_verified": True,
               "candidate_cri_running": 0, "verified_at": time.time(), "prepared_state_restored_from_nas": True,
               "owner_generation": plan["owner_generation"], "host_guard_policy_sha256": guard["policy_sha256"],
               "host_guard_node": guard["node"], "host_guard_validation_at": guard["effective_verified_at"],
               "candidate_wrapper_sha256": wrapper["candidate_sha256"]}
        write("source-stop-proof.json", out)
    elif action == "preflight":
        prepared_state_absent();host_guard_ready()
        assert not cri()
        rows = docker_metadata();assert len(rows) == 5 and all(row[1] == "true" for row in rows)
        assert run(["docker", "inspect", "--format", "{{.State.Health.Status}}", roles["vpn"]["id"]]).stdout.strip() == "healthy"
        for definition in plan["settings"]["containers"]:
            for mount in definition["mounts"]:
                if mount["destination"].startswith("/run/secrets/"):
                    uid = str(definition.get("uid", 0));gid = str(definition.get("gid", 0))
                    run(["docker", "exec", "--user", uid + ":" + gid, roles[definition["role"]]["id"], "test", "-r", mount["destination"]])
        downloads = next(mount["source"] for definition in plan["settings"]["containers"] if definition["role"] == "qbittorrent"
                         for mount in definition["mounts"] if mount["destination"] == "/downloads")
        descriptor = os.open(downloads, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:require_network_fd(descriptor)
        finally:os.close(descriptor)
        api = in_place_api("docker");assert api["authenticated_api"] and api["download_paths_preserved_under_mount"]
        assert api["browser_http_responded"] and api["tor_socks5_greeting_ready"]
        write("api-before.json", api)
        write("handover-preflight.json", {"source": rows, "secret_files_readable_as_intended_users": True, "nas_downloads_verified": True})
        out = {"source_running": 5, "candidate_cri_running": 0, "authenticated_api": True,
               "queue_count": api["queue_count"], "secret_file_permissions_verified": True, "nas_downloads_verified": True}
    elif action == "inspect-candidate":
        values = json.loads(run(["k3s", "crictl", "ps", "-a", "-o", "json"]).stdout)["containers"]
        selected = [item for item in values if item.get("labels", {}).get("io.kubernetes.pod.namespace") == "homelab-downloads"]
        status = []
        for item in selected:
            entry = {"role": item["metadata"]["name"], "state": item["state"]}
            details = json.loads(run(["k3s", "crictl", "inspect", item["id"]]).stdout)["status"]
            entry.update(exit_code=details.get("exitCode"), reason=details.get("reason"))
            if entry["role"] == "vpn":
                log_result = run(["k3s", "crictl", "logs", "--tail=80", item["id"]], check=False)
                logs = log_result.stdout + log_result.stderr
                low = logs.lower()
                entry.update(permission_error="operation not permitted" in low or "permission denied" in low,
                             tun_error="/dev/net/tun" in low or "tuntap" in low,
                             configuration_error="invalid" in low or "not found" in low,
                             dns_error="lookup" in low or "dns" in low,
                             tls_error="tls error" in low or "tls handshake" in low)
                safe = [line for line in logs.splitlines() if any(word in line.lower() for word in ("error", "not permitted", "denied"))
                        and not any(word in line.lower() for word in ("password", "token", "cookie", "secret", "username", "auth-user-pass"))]
                write("candidate-vpn-errors.json", {"selected_operational_error_lines": safe,
                      "runtime_message": details.get("message"), "log_read_code": log_result.returncode})
            status.append(entry)
        write("candidate-runtime-status.json", status)
        out = {"containers": status}
    elif action == "verify-source":
        assert not cri()
        rows = docker_metadata();assert len(rows) == 5 and all(row[1] == "true" for row in rows)
        assert run(["docker", "inspect", "--format", "{{.State.Health.Status}}", roles["vpn"]["id"]]).stdout.strip() == "healthy"
        mappings = [(int(key.split("/", 1)[0]), binding) for key, bindings in roles["vpn"]["published_ports"].items()
                    if key.endswith("/tcp") for binding in bindings or [] if ":" not in binding["HostIp"]]
        assert mappings and all(port == plan["settings"]["webui_port"] for port, binding in mappings)
        ports = {int(binding["HostPort"]) for port, binding in mappings}
        assert len(ports) == 1 and all(binding["HostIp"] != "127.0.0.1" for port, binding in mappings)
        policy = json.loads(Path("/etc/homelab-vpn/policy.json").read_text())
        base = "http://" + policy["dns_redirect_ipv4"] + ":" + str(ports.pop())
        write("original-endpoint.json", {"service": "qbittorrent", "owner": "original-docker",
              "webui_url": base + "/", "probe_url": base + "/api/v2/app/version", "expected_unauthenticated_statuses": [401, 403]})
        run(["systemctl", "start", "homelab-qbittorrent-backup.service"], timeout=200)
        receipt = json.loads(Path("/run/homelab-services/qbittorrent-backup.json").read_text())
        assert receipt["healthy"] and receipt["retention_healthy"]
        write("source-restoration-acceptance.json", {"source": rows, "backup": receipt, "vpn_healthy": True, "candidate_cri_running": 0})
        out = {"source_running": 5, "source_vpn_healthy": True, "candidate_cri_running": 0,
               "backup_healthy": True, "retention_healthy": True, "endpoint_metadata_saved": True}
    elif action == "verify-source-companions":
        rows = docker_metadata();assert len(rows) == 5 and all(row[1] == "true" for row in rows)
        api = in_place_api("docker")
        assert api["authenticated_api"] and api["browser_http_responded"] and api["tor_socks5_greeting_ready"]
        write("source-companion-acceptance.json", api)
        out = {"source_running": 5, "authenticated_api_usable": True, "queue_count": api["queue_count"],
               "browser_http_status": api["browser_http_status"], "tor_socks5_greeting_ready": True,
               "tor_internet_circuit_not_tested": True, "password_login_proven": api["password_login_proven"]}
    elif action == "stop-source":
        wrapper_proof = prepared_state_absent();guard_proof = host_guard_ready()
        assert time.time() - guard_proof["effective_verified_at"] < 3300
        zero_proof()
        assert not cri()
        rows = docker_metadata();assert len(rows) == 5 and all(row[1] == "true" for row in rows)
        api = in_place_api("docker")
        assert api["authenticated_api"] and api["download_paths_preserved_under_mount"]
        write("api-before.json", api)
        pause_backup();install_sources()
        write("source-before-cutover.json", {"source": rows, "original_restart_policies": roles})
        run(["docker", "update", "--restart=no", *ids])
        for role in ("maintenance", "search-browser", "search-tor", "qbittorrent", "vpn"):
            seconds = 1800 if role == "qbittorrent" else 30
            run(["docker", "stop", "--time", str(seconds), roles[role]["id"]], timeout=seconds + 30)
        import qbittorrent_state
        assert qbittorrent_state.source_stopped(ids) and not cri()
        script_path = Path("/run/homelab-services") / ("qbit-final-" + uuid.uuid4().hex + ".py")
        final_script = "import json,sys,os\nsys.path.insert(0," + repr(str(target)) + ")\nimport qbittorrent_state as q\n"
        final_script += "protection=q.protect_backup_process()\nsettings=json.loads(open(" + repr(str(settings_path)) + ").read())\n"
        final_script += "result=q.stopped_snapshot(settings," + repr(ids) + ")\nresult['process_protection']=protection\n"
        final_script += "from service_state import NASStore\nwith NASStore(settings['nas_root'],'review/infrastructure/qbittorrent') as s:s.write_json('final-source-snapshot.json',result)\n"
        final_script += "from service_state import restore_archive\n"
        app = next(item for item in plan["settings"]["containers"] if item["role"] == "qbittorrent")
        final_script += "with NASStore(settings['nas_root'],settings['relative_directory']) as s:\n manifest=s.read_json(result['manifest'])\n restore=restore_archive(s,manifest['archive']," + repr(plan["candidate_state_directory"]) + ",manifest,uid=" + str(app["uid"]) + ",gid=" + str(app["gid"]) + ",allowed_prefixes=('config','state'))\n"
        final_script += "from pathlib import Path\nfor path in " + repr(list(plan["candidate_state_roots"].values())) + ":\n Path(path).mkdir(mode=0o700,exist_ok=True)\n os.chown(path," + str(app["uid"]) + "," + str(app["gid"]) + ")\n"
        final_script += "with NASStore(settings['nas_root'],'review/infrastructure/qbittorrent') as s:s.write_json('candidate-state-restore.json',restore)\n"
        descriptor = os.open(script_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "w") as output:output.write(final_script);output.flush();os.fsync(output.fileno())
        transient = "homelab-qbittorrent-final-" + uuid.uuid4().hex[:16]
        try:
            run(["systemd-run", "--unit=" + transient, "--wait", "--collect",
                 "--property=Type=oneshot", "--property=MemorySwapMax=0", "--property=MemoryMax=2G",
                 "--property=LimitCORE=0", "--property=StandardOutput=null", "--property=StandardError=null",
                 "--property=TimeoutStartSec=180", "/usr/bin/python3", str(script_path)], timeout=200)
            final = read("final-source-snapshot.json")
            assert final["process_protection"]["dumpable"] == 0 and final["process_protection"]["memory_swap_max"] == "0"
        finally:script_path.unlink()
        write("final-source-snapshot.json", final)
        owner = new_settings()
        from service_state import NASStore
        with NASStore(settings["nas_root"], settings["relative_directory"]) as store:
            store.write_json("owner.json", {key: owner[key] for key in ("backend", "node", "owner_generation", "machine_id_sha256")})
        write("handover-source-stopped.json", {"source": docker_metadata(), "final_snapshot": final, "candidate_cri_running": 0})
        out = {"source_stopped": 5, "restart_disabled": 5, "final_snapshot_verified": final["healthy"],
               "final_snapshot_files": final["files"], "candidate_cri_running": 0, "verified_at": time.time(),
               "host_guard_policy_sha256": guard_proof["policy_sha256"], "host_guard_node": guard_proof["node"]}
        out["host_guard_validation_at"] = guard_proof["effective_verified_at"]
        out["candidate_wrapper_sha256"] = wrapper_proof["candidate_sha256"]
        write("source-stop-proof.json", out)
    elif action == 'allow-canonical-vip':
        address = ipaddress.IPv4Address(p['vip_ip'])
        assert str(address)==canonical_vip()
        policy = json.loads(Path('/etc/homelab-vpn/policy.json').read_text())
        assert any(address in ipaddress.IPv4Network(value) for value in policy['lan_ipv4_cidrs'])
        assert {item['metadata']['name'] for item in cri()} == {'qbittorrent','maintenance'}
        result = in_place_api('cri')
        assert result['authenticated_api'] and result['domain_update']['authentication_policy_unchanged']
        changed_now=result['domain_update']['changed']
        result.update(owner_generation=plan['owner_generation'],canonical_vip_fingerprint=value_fingerprint(str(address)),verified_at=time.time())
        baseline=read('api-before.json')['settings_key_fingerprints']['web_ui_domain_list']
        assert valid_domain_exception(result,baseline,result['settings_key_fingerprints']['web_ui_domain_list'],plan['owner_generation'],value_fingerprint(str(address)))
        write('canonical-vip-domain-append.json',result)
        plan.setdefault('intentional_settings_changes',{})['web_ui_domain_list']={
            'before_fingerprint':baseline,'after_fingerprint':result['domain_update']['after_fingerprint'],
            'reason':'exact-canonical-vip-host-header','receipt':'canonical-vip-domain-append.json'}
        write('migration-plan.json',plan)
        out = {'authenticated_api':True,'exact_vip_domain_addition_verified':True,
            'current_call_changed_domain':changed_now,
            'existing_domains_preserved':True,'host_validation_enabled':result['webui_host_header_validation_enabled'],
            'csrf_enabled':result['webui_csrf_protection_enabled'],'authentication_policy_unchanged':True}
    elif action == "verify-candidate":
        import qbittorrent_state
        assert qbittorrent_state.source_stopped(ids)
        expected = {"qbittorrent", "maintenance"} if plan["settings"].get("bundle_layout") == "core-with-search-service" else {"qbittorrent", "maintenance", "search-browser", "search-tor"}
        running = cri();assert len(running) == len(expected) and {item["metadata"]["name"] for item in running} == expected
        assert len({item["podSandboxId"] for item in running}) == 1
        api = in_place_api("cri");before = read("api-before.json")
        comparisons = {key: api[key] == before[key] for key in ("queue_count", "queue_fingerprint")}
        interface_fields = {"current_network_interface", "current_interface_address"}
        domain_allowed=False
        before_domain=before['settings_key_fingerprints'].get('web_ui_domain_list')
        after_domain=api['settings_key_fingerprints'].get('web_ui_domain_list')
        if before_domain!=after_domain:
            domain_allowed=valid_domain_exception(read('canonical-vip-domain-append.json'),before_domain,after_domain,
                plan['owner_generation'],value_fingerprint(canonical_vip()))
            assert domain_allowed
            interface_fields.add('web_ui_domain_list')
            comparisons['exact_canonical_vip_domain_append_verified']=True
        comparisons["other_settings_preserved"] = ({key: value for key, value in api["settings_key_fingerprints"].items() if key not in interface_fields}
            == {key: value for key, value in before["settings_key_fingerprints"].items() if key not in interface_fields})
        comparisons["pod_interface_explicitly_selected"] = api["network_interface_is_pod_eth0"] and api["interface_address_is_unpinned"]
        write("api-after.json", {"result": api, "comparisons": comparisons})
        assert api["authenticated_api"] and api["download_paths_preserved_under_mount"] and all(comparisons.values())
        if len(expected) == 4:assert api["browser_http_responded"] and api["tor_socks5_greeting_ready"]
        cfg = new_settings()
        temporary = settings_path.with_suffix(".pending")
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "w") as output:json.dump(cfg, output, indent=2);output.flush();os.fsync(output.fileno())
        os.replace(temporary, settings_path)
        run(["systemctl", "start", "homelab-qbittorrent-backup.service"], timeout=200)
        result = json.loads(Path("/run/homelab-services/qbittorrent-backup.json").read_text())
        assert result["healthy"] and result["retention_healthy"]
        run(["systemctl", "start", "homelab-qbittorrent-backup.timer"])
        out = {"single_cri_pod": True, "running_namespace_members": len(expected), "old_docker_stopped": 5,
               "authenticated_api": True, "queue_preserved": True, "other_settings_preserved": True,
               "only_interface_fields_changed": not domain_allowed, "authorized_canonical_domain_added":domain_allowed,
               "search_acceptance_pending": len(expected) == 2,
               "queue_count": api["queue_count"], "new_owner_backup_healthy": True, "retention_healthy": True}
        out.update({key:value for key,value in api.items() if key.startswith('proxy_')})
        plan.update(status="core-api-backup-accepted-search-ingress-pending", api_backup_verified_at=time.time(),
                    old_docker_retained_stopped=True, legal_transfer_acceptance_pending=True)
        write("migration-plan.json", plan)
    elif action == "cleanup-candidate":
        proof = zero_proof()
        allowed = set(proof["known_pod_uids"])
        containers = json.loads(run(["k3s", "crictl", "ps", "-a", "-o", "json"]).stdout)["containers"]
        selected = [item for item in containers if item.get("labels", {}).get("io.kubernetes.pod.namespace") == "homelab-downloads"]
        assert all(item["labels"].get("io.kubernetes.pod.uid") in allowed and item["state"] == "CONTAINER_EXITED" for item in selected)
        for item in selected:run(["k3s", "crictl", "rm", item["id"]])
        sandboxes = json.loads(run(["k3s", "crictl", "pods", "-o", "json"]).stdout)["items"]
        selected_pods = [item for item in sandboxes if item.get("metadata", {}).get("namespace") == "homelab-downloads"]
        assert all(item["metadata"]["uid"] in allowed and item["state"] == "SANDBOX_NOTREADY" for item in selected_pods)
        for item in selected_pods:run(["k3s", "crictl", "rmp", item["id"]])
        out = {"exited_candidate_containers_removed": len(selected), "terminated_sandboxes_removed": len(selected_pods)}
    elif action == "canonical-endpoint":
        # The new project uses its stable cluster Service/VIP as its canonical
        # endpoint. No node-specific compatibility listener is provisioned.
        import qbittorrent_state
        assert qbittorrent_state.source_stopped(ids) and len(cri()) in {2, 4}
        out = {"legacy_proxy_intentionally_skipped": True, "canonical_cluster_ingress_pending": True}
        plan["canonical_endpoint_mode"] = "cluster-vip"
        write("migration-plan.json", plan)
        write("canonical-endpoint-decision.json", out)
    elif action == "rollback-source":
        # The downloader is intentionally unused during this reorganisation.
        # After fencing, keep the prepared new state for repair instead of
        # repeatedly restarting the retired legacy stack.
        zero_proof()
        all_containers = json.loads(run(["k3s", "crictl", "ps", "-a", "-o", "json"]).stdout)["containers"]
        all_sandboxes = json.loads(run(["k3s", "crictl", "pods", "-o", "json"]).stdout)["items"]
        assert not any(item.get("labels", {}).get("io.kubernetes.pod.namespace") == "homelab-downloads" for item in all_containers)
        assert not any(item.get("metadata", {}).get("namespace") == "homelab-downloads" for item in all_sandboxes)
        import qbittorrent_state
        assert qbittorrent_state.source_stopped(ids)
        pause_backup()
        plan.update(status="new-owner-repair-held-both-stopped", canonical_endpoint_mode="cluster-vip", legacy_restart_held=True)
        write("migration-plan.json", plan)
        qbittorrent_state.operational_receipt({"healthy": False, "timestamp": int(time.time()), "reason": "migration-repair-hold", "files": 0})
        out = {"both_owners_stopped": True, "legacy_restart_intentionally_held": True, "candidate_cri_running": 0}
    elif action == "restore-legacy-source":
        zero_proof()
        all_containers = json.loads(run(["k3s", "crictl", "ps", "-a", "-o", "json"]).stdout)["containers"]
        all_sandboxes = json.loads(run(["k3s", "crictl", "pods", "-o", "json"]).stdout)["items"]
        assert not any(item.get("labels", {}).get("io.kubernetes.pod.namespace") == "homelab-downloads" for item in all_containers)
        assert not any(item.get("metadata", {}).get("namespace") == "homelab-downloads" for item in all_sandboxes)
        assert not cri()
        pause_backup()
        for line in run(["systemctl", "list-unit-files", "--type=socket", "--no-legend"]).stdout.splitlines():
            unit_name = line.split()[0]
            if unit_name.startswith("homelab-qbittorrent-original-") and unit_name.endswith(".socket"):
                run(["systemctl", "disable", "--now", unit_name])
                run(["systemctl", "stop", unit_name[:-7] + ".service"], check=False)
        for role in ("vpn", "qbittorrent", "search-tor", "search-browser", "maintenance"):
            run(["docker", "start", roles[role]["id"]])
            if role == "vpn":
                deadline = time.monotonic() + 120
                while time.monotonic() < deadline:
                    health = run(["docker", "inspect", "--format", "{{.State.Health.Status}}", roles[role]["id"]]).stdout.strip()
                    if health == "healthy":break
                    time.sleep(2)
                assert health == "healthy"
            policy = roles[role]["restart_policy"]
            value = policy["Name"]
            if value == "on-failure" and policy.get("MaximumRetryCount"):value += ":" + str(policy["MaximumRetryCount"])
            run(["docker", "update", "--restart=" + value, roles[role]["id"]])
        old = read("backup-installation.json")["settings"]
        old.update(backend="docker", node=plan["settings"]["node"], owner_record_required=True,
                   machine_id_sha256=hashlib.sha256(Path("/etc/machine-id").read_bytes()).hexdigest())
        from service_state import NASStore
        with NASStore(old["nas_root"], old["relative_directory"]) as store:
            store.write_json("owner.json", {key: old[key] for key in ("backend", "node", "owner_generation", "machine_id_sha256")})
        settings_path.write_text(json.dumps(old, indent=2));os.chmod(settings_path, 0o600)
        run(["systemctl", "start", "homelab-qbittorrent-backup.timer"])
        plan.update(status="rolled-back-original-docker-active", old_docker_retained_stopped=False,
                    candidate_accepted=False, rollback_verified_at=time.time())
        write("migration-plan.json", plan)
        out = {"source_restored": 5, "candidate_cri_running": 0}
    else:raise ValueError("Unknown bounded handover action")
    write("handover-" + action + "-latest.json", out)
    print(json.dumps(out))
finally:os.close(fd)
