"""Scoped authentication repair inside the existing protected maintenance context.

Private JSON stdin only. Existing mounted credentials are verified, never changed
or returned. Full preference objects remain in protected memory; receipts contain
only operational booleans, counts and fingerprints with credential values omitted.
"""
from __future__ import annotations

import ctypes
import hashlib
import hmac
import http.cookiejar
import json
import os
from pathlib import Path
import re
import stat
import sys
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, HTTPCookieProcessor, ProxyHandler, Request, build_opener


BYPASSES = ("bypass_local_auth", "bypass_auth_subnet_whitelist_enabled")
MAX_RESPONSE = 16 * 1024 * 1024


class Refused(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def protect_process():
    import resource
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    libc = ctypes.CDLL(None)
    if libc.prctl(4, 0, 0, 0, 0) != 0 or libc.prctl(3, 0, 0, 0, 0) != 0:
        raise Refused("process_protection_failed")
    if (os.geteuid() == 0 or resource.getrlimit(resource.RLIMIT_CORE) != (0, 0)
            or Path("/sys/fs/cgroup/memory.swap.max").read_text().strip() != "0"
            or Path("/sys/fs/cgroup/memory.swap.current").read_text().strip() != "0"):
        raise Refused("process_protection_failed")
    return {"dumpable": 0, "core_soft": 0, "core_hard": 0, "swap_max": "0", "swap_current": "0"}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def credential_key(key):
    normalized = re.sub(r"[^a-z0-9]", "", key.lower())
    return any(part in normalized for part in ("password", "passphrase", "secret", "token", "credential",
               "authorization", "cookie", "username", "apikey", "privatekey", "sslkey", "httpskey", "customhttpheaders"))


def sanitized_preferences(preferences):
    # Omit values entirely, including API keys and credentials for unrelated
    # optional services. They must not contribute even indirectly to a receipt.
    def scrub(value):
        if isinstance(value, dict):
            return {key: scrub(item) for key, item in value.items() if not credential_key(key)}
        if isinstance(value, list):
            return [scrub(item) for item in value]
        return value
    return scrub(preferences)


def credential_fields(preferences):
    result = {}
    def collect(value, path=()):
        if isinstance(value, dict):
            for key, item in value.items():
                if credential_key(key): result[path + (key,)] = item
                else: collect(item, path + (key,))
        elif isinstance(value, list):
            for index, item in enumerate(value): collect(item, path + (index,))
    collect(preferences)
    return result


def queue_fingerprint(items):
    if not isinstance(items, list) or any(not isinstance(item, dict) or not isinstance(item.get("hash"), str) for item in items):
        raise Refused("invalid_queue_response")
    records = sorted(({key: item.get(key) for key in ("hash", "save_path", "size", "category")} for item in items),
                     key=lambda item: item["hash"])
    if len({item["hash"] for item in records}) != len(records):
        raise Refused("invalid_queue_response")
    return digest(records)


def bypass_values(preferences):
    if not isinstance(preferences, dict) or any(type(preferences.get(key)) is not bool for key in BYPASSES):
        raise Refused("invalid_bypass_preferences")
    return {key: preferences[key] for key in BYPASSES}


def read_mounted_credentials(request):
    expected_user, expected_password = request.get("expected_username"), request.get("expected_password")
    if any(not isinstance(value, str) or not value for value in (expected_user, expected_password)):
        raise Refused("invalid_request")
    user = os.environ.get("QB_USERNAME", "")
    path = Path(os.environ.get("QB_PASSWORD_FILE", ""))
    if not path.is_absolute():
        raise Refused("credential_file_unavailable")
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > 65536:
            raise Refused("credential_file_unavailable")
        password = stream.read(65537).decode().strip()
    return user, password


def mounted_credentials(request):
    user, password = read_mounted_credentials(request)
    expected_user, expected_password = request['expected_username'], request['expected_password']
    # Evaluate both comparisons; never return a digest of either credential.
    user_matches = hmac.compare_digest(user.encode(), expected_user.encode())
    password_matches = hmac.compare_digest(password.encode(), expected_password.encode())
    if not (user_matches & password_matches):
        raise Refused("credentials_mismatch")
    return user, password


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_args):
        return None


def cookie_free_status(port):
    opener = build_opener(ProxyHandler({}), NoRedirect())
    try:
        with opener.open("http://127.0.0.1:" + str(port) + "/api/v2/app/version", timeout=10) as response:
            return response.status  # never consume an unauthenticated body
    except HTTPError as error:
        status_code = error.code
        error.close()
        return status_code


class Client:
    def __init__(self, port, username, password):
        self.base = "http://127.0.0.1:" + str(port)
        self.headers = {"Referer": self.base, "Origin": self.base}
        self.jar = http.cookiejar.CookieJar()
        self.opener = build_opener(ProxyHandler({}), NoRedirect(), HTTPCookieProcessor(self.jar))
        body = urlencode({"username": username, "password": password}).encode()
        with self.opener.open(Request(self.base + "/api/v2/auth/login", data=body, headers=self.headers), timeout=10) as response:
            reply = response.read(1025)
            self.login_accepted = ((response.status == 200 and reply.strip() == b"Ok.")
                                   or (response.status == 204 and not reply))
        if not self.login_accepted:
            raise Refused("login_refused")

    @property
    def session_cookie_present(self):
        return any(True for _cookie in self.jar)

    def document(self, path):
        with self.opener.open(Request(self.base + path, headers=self.headers), timeout=10) as response:
            data = response.read(MAX_RESPONSE + 1)
            if response.status != 200 or len(data) > MAX_RESPONSE:
                raise Refused("invalid_api_response")
            return json.loads(data)

    def version(self):
        with self.opener.open(Request(self.base + "/api/v2/app/version", headers=self.headers), timeout=10) as response:
            if response.status != 200 or len(response.read(4097)) > 4096:
                raise Refused("invalid_api_response")
        return True

    def set_preferences(self, values):
        if not values or set(values) - set(BYPASSES) or any(type(value) is not bool for value in values.values()):
            raise Refused("invalid_change_scope")
        body = urlencode({"json": json.dumps(values)}).encode()
        with self.opener.open(Request(self.base + "/api/v2/app/setPreferences", data=body, headers=self.headers), timeout=10) as response:
            if response.status not in {200, 204}:
                raise Refused("preference_change_failed")
            response.read(1024)


def snapshot(client):
    preferences = client.document("/api/v2/app/preferences")
    values = bypass_values(preferences)
    queue = client.document("/api/v2/torrents/info")
    queue_hash = queue_fingerprint(queue)
    public_hash = digest(sanitized_preferences(preferences))
    return preferences, {"before_fingerprint": digest({"preferences": public_hash, "queue": queue_hash}),
                         "preferences_fingerprint": public_hash, "queue_fingerprint": queue_hash,
                         "queue_count": len(queue), **values}


def execute(request, *, credentials=mounted_credentials, client_type=Client, status_fetch=cookie_free_status):
    mode, port = request.get("mode", "inspect"), request.get("port")
    if mode not in {"inspect", "apply", "verify"} or type(port) is not int or not 1024 <= port <= 65535:
        raise Refused("invalid_request")
    expected = request.get("expected_before_fingerprint")
    if mode == "apply" and (not isinstance(expected, str) or not re.fullmatch(r"[a-f0-9]{64}", expected)):
        raise Refused("expected_baseline_required")
    username, password = credentials(request)
    receipt = {"mode": mode, "accepted": False, "changed_keys": [], "rollback_attempted": False,
               "rollback_succeeded": False, "fresh_cookie_free_denied": False, "fresh_password_login_proven": False}
    before = None; old = None; changes = {}; mutation_attempted = False; fresh_verified = False
    try:
        denied_before = status_fetch(port) in {401, 403}
        old = client_type(port, username, password)  # always a new cookie jar
        old.version()
        before, baseline = snapshot(old)
        if not isinstance(before.get("web_ui_username"), str) or not hmac.compare_digest(before["web_ui_username"].encode(), username.encode()):
            raise Refused("application_username_mismatch")
        receipt.update(baseline, unrelated_preferences_unchanged=True, credential_fields_unchanged=True, queue_unchanged=True)
        receipt["fresh_cookie_free_denied"] = denied_before
        receipt["fresh_password_login_proven"] = bool(denied_before and old.login_accepted and old.session_cookie_present)
        if mode == "inspect":
            receipt["accepted"] = True
            return receipt
        receipt["fresh_password_login_proven"] = False
        if mode == "apply":
            if not hmac.compare_digest(expected, baseline["before_fingerprint"]):
                raise Refused("baseline_changed")
            changes = {key: False for key in BYPASSES if before[key] is True}
            receipt["changed_keys"] = sorted(changes)
            if changes:
                mutation_attempted = True  # a timed-out POST may still have applied
                old.set_preferences(changes)
        elif any(before[key] for key in BYPASSES):
            raise Refused("bypasses_not_disabled")
        after, after_receipt = snapshot(old)
        receipt.update(bypass_values(after))
        receipt["credential_fields_unchanged"] = credential_fields(before) == credential_fields(after)
        receipt["unrelated_preferences_unchanged"] = ({key: value for key, value in before.items() if key not in changes}
                                                      == {key: value for key, value in after.items() if key not in changes})
        receipt["queue_unchanged"] = baseline["queue_fingerprint"] == after_receipt["queue_fingerprint"]
        if not receipt["credential_fields_unchanged"]:
            raise Refused("credential_fields_changed")
        if not receipt["unrelated_preferences_unchanged"]:
            raise Refused("unrelated_preferences_changed")
        if not receipt["queue_unchanged"]:
            raise Refused("queue_changed")
        if any(after[key] for key in BYPASSES):
            raise Refused("bypasses_not_disabled")
        receipt["fresh_cookie_free_denied"] = status_fetch(port) in {401, 403}
        if not receipt["fresh_cookie_free_denied"]:
            raise Refused("cookie_free_access_not_denied")
        fresh = client_type(port, username, password)
        if not (fresh.login_accepted and fresh.session_cookie_present and fresh.version() is True):
            raise Refused("fresh_login_not_proven")
        fresh_verified = True  # never undo secure prefs after this point
        receipt["fresh_password_login_proven"] = True
        verified, final_receipt = snapshot(fresh)
        receipt["credential_fields_unchanged"] = credential_fields(before) == credential_fields(verified)
        receipt["unrelated_preferences_unchanged"] = ({key: value for key, value in before.items() if key not in changes}
                                                      == {key: value for key, value in verified.items() if key not in changes})
        receipt["queue_unchanged"] = final_receipt["queue_fingerprint"] == baseline["queue_fingerprint"]
        receipt.update(bypass_values(verified))
        if verified != after or final_receipt["queue_fingerprint"] != baseline["queue_fingerprint"]:
            raise Refused("state_changed_after_login")
        receipt.update({key: final_receipt[key] for key in ("preferences_fingerprint", "queue_fingerprint", "queue_count", *BYPASSES)})
        receipt["after_fingerprint"] = final_receipt["before_fingerprint"]
        receipt["accepted"] = True
    except Exception as error:
        receipt["error_code"] = error.code if isinstance(error, Refused) else "operation_failed"
        if mutation_attempted and not fresh_verified:
            try:
                try:
                    current = old.document("/api/v2/app/preferences")
                    restore = {key: before[key] for key in changes if current.get(key) != before[key]}
                except Exception:
                    restore = {key: before[key] for key in changes}
                if restore:
                    receipt["rollback_attempted"] = True
                    old.set_preferences(restore)
                restored = old.document("/api/v2/app/preferences")
                receipt["rollback_succeeded"] = all(restored.get(key) is before[key] for key in changes)
                receipt.update(bypass_values(restored))
            except Exception:
                receipt["rollback_succeeded"] = False
    return receipt


def main():
    try:
        protection = protect_process()  # before private stdin, files or cookies
        request = json.load(sys.stdin)
        if not isinstance(request, dict):
            raise Refused("invalid_request")
        if request.get('mode') == 'compare-credentials':
            user, password = read_mounted_credentials(request)
            result = {'accepted': True, 'mode': 'compare-credentials',
                      'requested_username_matches': hmac.compare_digest(user.encode(), request['expected_username'].encode()),
                      'requested_password_matches': hmac.compare_digest(password.encode(), request['expected_password'].encode())}
        elif request.get('mode') == 'inspect-current':
            result = execute({**request, 'mode': 'inspect'}, credentials=read_mounted_credentials)
            result['mode'] = 'inspect-current'
        else:
            result = execute(request)
        result["process_protection"] = protection
    except Exception as error:
        result = {"accepted": False, "error_code": error.code if isinstance(error, Refused) else "operation_failed"}
    print(json.dumps(result, allow_nan=False))
    if not result["accepted"]:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
