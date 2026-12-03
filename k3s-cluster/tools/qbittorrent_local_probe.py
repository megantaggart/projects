"""In-place localhost API acceptance; secrets/cookies never leave this process.

Execute only in the existing intended maintenance container context, as its
configured nonroot identity. JSON stdin supplies just the local WebUI port.
Output contains counts, booleans and nonsecret configuration/session digests.
"""
import ctypes
import hashlib
import http.cookiejar
import json
import os
import ipaddress
from pathlib import Path, PurePosixPath
import resource
import socket
import sys
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, HTTPRedirectHandler, ProxyHandler, Request, build_opener
from urllib.error import HTTPError

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, file_pointer, code, message, headers, new_url):
        return None

def password_login_proven(prelogin_status, login_accepted, authenticated_api_usable):
    return prelogin_status in {401, 403} and login_accepted is True and authenticated_api_usable is True

def append_private_domain(domains, value):
    address = ipaddress.IPv4Address(value)
    assert address.is_private and str(address) == value and isinstance(domains, str)
    tokens = [item.strip() for item in domains.split(';') if item.strip()]
    if value in tokens or '*' in tokens:return domains, False
    return domains + ('' if not domains or domains.endswith(';') else ';') + value, True

def exact_domain_baseline(domains,value,expected_fingerprint):
    tokens=[item.strip() for item in domains.split(';') if item.strip()]
    assert tokens.count(value)==1 and domains.endswith(value)
    prefix=domains[:-len(value)]
    candidates={prefix}
    if prefix.endswith(';'):candidates.add(prefix[:-1])
    matches=[item for item in candidates if hashlib.sha256(json.dumps(item,sort_keys=True,separators=(',',':')).encode()).hexdigest()==expected_fingerprint]
    assert len(matches)==1
    return expected_fingerprint

def companion_checks(browser_port, tor_port):
    for value in (browser_port, tor_port):
        assert type(value) is int and 1024 <= value <= 65535
    http_status = None
    try:
        with unauthenticated.open('http://127.0.0.1:' + str(browser_port) + '/health', timeout=3) as response:
            http_status = response.status
    except HTTPError as error:
        http_status = error.code;error.close()
    except OSError:pass
    tor_ready = False
    try:
        with socket.create_connection(('127.0.0.1', tor_port), timeout=3) as connection:
            connection.sendall(b'\x05\x01\x00')
            reply = b''
            while len(reply) < 2:
                block = connection.recv(2 - len(reply))
                if not block:break
                reply += block
            tor_ready = reply == b'\x05\x00'
    except OSError:pass
    return {'browser_http_status': http_status, 'browser_http_responded': http_status is not None and 200 <= http_status < 500,
            'tor_socks5_greeting_ready': tor_ready, 'tor_internet_circuit_not_tested': True}

resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
libc = ctypes.CDLL(None)
assert libc.prctl(4, 0, 0, 0, 0) == 0 and libc.prctl(3, 0, 0, 0, 0) == 0
assert Path("/sys/fs/cgroup/memory.swap.max").read_text().strip() == "0"
assert Path("/sys/fs/cgroup/memory.swap.current").read_text().strip() == "0"
p = json.load(sys.stdin)
port = p["port"]
assert isinstance(port, int) and 1024 <= port <= 65535
base = "http://127.0.0.1:" + str(port)
jar = http.cookiejar.CookieJar()
opener = build_opener(ProxyHandler({}), HTTPCookieProcessor(jar))
unauthenticated = build_opener(ProxyHandler({}), NoRedirect())
try:
    with unauthenticated.open(Request(base + "/api/v2/app/version"), timeout=10) as response:
        prelogin_status = response.status
except HTTPError as error:
    prelogin_status = error.code
    error.close()
password = Path(os.environ["QB_PASSWORD_FILE"]).read_text().strip()
body = urlencode({"username": os.environ["QB_USERNAME"], "password": password}).encode()
headers = {"Referer": base, "Origin": base}
with opener.open(Request(base + "/api/v2/auth/login", data=body, headers=headers), timeout=10) as response:
    login_http = response.status
    login_response = response.read(1024).strip()
    # qBittorrent 5.2 emits 204 with an empty body and a session cookie. Older
    # releases emit 200/Ok. Subsequent authenticated GETs prove usable access.
    if not ((response.status == 200 and login_response == b"Ok.") or (response.status == 204 and not login_response)):
        print(json.dumps({"authenticated_api": False, "login_http": response.status,
            "login_response_class": "failed" if login_response == b"Fails." else "empty" if not login_response else "unexpected",
            "response_bytes": len(login_response), "dumpability_disabled": True, "memory_swap_zero": True}))
        raise SystemExit(2)
del password, body

def document(path):
    with opener.open(Request(base + path, headers=headers), timeout=15) as response:
        assert response.status == 200
        data = response.read(16 * 1024 * 1024 + 1)
        assert len(data) <= 16 * 1024 * 1024
        return json.loads(data)

def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

torrents = document("/api/v2/torrents/info")
preferences = document("/api/v2/app/preferences")
domain_update = {}
if p.get('allow_webui_domain_ip') is not None:
    before = dict(preferences)
    domains = before['web_ui_domain_list']
    appended, changed = append_private_domain(domains, p['allow_webui_domain_ip'])
    expected_baseline=p['domain_baseline_fingerprint']
    if changed:assert digest(domains)==expected_baseline
    else:exact_domain_baseline(domains,p['allow_webui_domain_ip'],expected_baseline)
    if changed:
        body = urlencode({'json': json.dumps({'web_ui_domain_list': appended})}).encode()
        with opener.open(Request(base + '/api/v2/app/setPreferences', data=body, headers=headers), timeout=10) as response:
            assert response.status in {200,204};response.read(1024)
        preferences = document('/api/v2/app/preferences')
        assert [v.strip() for v in preferences['web_ui_domain_list'].split(';') if v.strip()] == [v.strip() for v in appended.split(';') if v.strip()]
    controls = ('web_ui_host_header_validation_enabled','web_ui_csrf_protection_enabled','bypass_local_auth',
                'bypass_auth_subnet_whitelist_enabled','bypass_auth_subnet_whitelist','web_ui_username')
    assert all(preferences.get(key) == before.get(key) for key in controls)
    baseline_verified=exact_domain_baseline(preferences['web_ui_domain_list'],p['allow_webui_domain_ip'],expected_baseline)
    domain_update = {'changed':changed,'before_fingerprint':baseline_verified,'after_fingerprint':digest(preferences['web_ui_domain_list']),
       'proof_method':'fresh-current-minus-exact-canonical-vip','exact_original_baseline_reconstructed':True,
       'existing_entries_preserved':True,'host_validation_unchanged':True,'csrf_unchanged':True,'authentication_policy_unchanged':True,
       'requested_ip_fingerprint':digest(p['allow_webui_domain_ip']),
       'requested_ip_present':p['allow_webui_domain_ip'] in [v.strip() for v in preferences['web_ui_domain_list'].split(';')]}
if p.get("set_interface") is not None:
    assert p["set_interface"] == "eth0" and "eth0" in {name for _, name in socket.if_nameindex()}
    body = urlencode({"json": json.dumps({"current_network_interface": "eth0", "current_interface_address": ""})}).encode()
    with opener.open(Request(base + "/api/v2/app/setPreferences", data=body, headers=headers), timeout=10) as response:
        assert response.status in {200, 204}
        response.read(1024)
    preferences = document("/api/v2/app/preferences")
    assert preferences["current_network_interface"] == "eth0" and preferences.get("current_interface_address", "") == ""
selected_keys = {"save_path", "temp_path", "temp_path_enabled", "current_network_interface",
    "current_interface_address", "listen_port", "web_ui_address", "web_ui_port", "web_ui_domain_list",
    "web_ui_host_header_validation_enabled", "web_ui_csrf_protection_enabled",
    "web_ui_auth_subnet_whitelist_enabled", "bypass_local_auth", "web_ui_auth_subnet_whitelist"}
selected = {key: value for key, value in preferences.items() if key in selected_keys}
session = sorted([{key: item.get(key) for key in ("hash", "save_path", "size", "category")}
                  for item in torrents], key=lambda item: item["hash"])
def within_downloads(value):
    if not isinstance(value, str) or "\\" in value or "\x00" in value:return False
    path = PurePosixPath(value)
    return path.is_absolute() and ".." not in path.parts and path.parts[:2] == ("/", "downloads")
paths_ok = all(within_downloads(item.get("save_path", "")) for item in session)
default_ok = within_downloads(selected.get("save_path", ""))
temp_ok = selected.get("temp_path_enabled") is not True or within_downloads(selected.get("temp_path", ""))
companions = companion_checks(p['browser_port'], p['tor_port']) if 'browser_port' in p else {}
proxy_type = preferences.get('proxy_type')
proxy_flags = {'proxy_enabled': proxy_type not in (None, 'None', 0),
    'proxy_is_socks5': proxy_type in ('SOCKS5', 2),
    'proxy_host_loopback': str(preferences.get('proxy_ip','')).lower() in {'localhost','127.0.0.1','::1'},
    'proxy_port_matches_retained_tor': preferences.get('proxy_port') == p.get('expected_tor_port'),
    'proxy_peer_connections_enabled': preferences.get('proxy_peer_connections') is True,
    'proxy_hostname_lookup_enabled': preferences.get('proxy_hostname_lookup') is True,
    'proxy_bittorrent_enabled': preferences.get('proxy_bittorrent') is True}
auth_fields=('bypass_local_auth','bypass_auth_subnet_whitelist_enabled','bypass_auth_subnet_whitelist',
             'web_ui_username','web_ui_host_header_validation_enabled','web_ui_csrf_protection_enabled')
print(json.dumps({"authenticated_api": True, "queue_count": len(session), "queue_fingerprint": digest(session),
    "settings_fingerprint": digest(selected), "download_paths_preserved_under_mount": paths_ok and default_ok and temp_ok,
    "settings_key_fingerprints": {key: digest(value) for key, value in selected.items()},
    "network_interface_is_pod_eth0": selected.get("current_network_interface") == "eth0",
    "interface_address_is_unpinned": selected.get("current_interface_address", "") == "",
    "temporary_download_path_enabled": selected.get("temp_path_enabled") is True,
    "login_http": login_http, "local_auth_bypass": selected.get("bypass_local_auth") is True,
    "prelogin_api_status": prelogin_status,
    "password_login_proven": password_login_proven(prelogin_status, True, True),
    "webui_host_header_validation_enabled":preferences.get('web_ui_host_header_validation_enabled') is True,
    "webui_csrf_protection_enabled":preferences.get('web_ui_csrf_protection_enabled') is True,
    "webui_domain_wildcard":'*' in [v.strip() for v in str(preferences.get('web_ui_domain_list','')).split(';')],
    "webui_alternative_ui_enabled":preferences.get('alternative_webui_enabled') is True,
    "domain_update":domain_update,
    "current_auth_policy_fingerprints":{key:digest(preferences[key]) for key in auth_fields if key in preferences},
    "nonsecret_settings_count": len(selected), "memory_swap_zero": True, "dumpability_disabled": True, **companions, **proxy_flags}))
