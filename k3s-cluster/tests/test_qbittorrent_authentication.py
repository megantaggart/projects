"""Synthetic exact-scope authentication changes; no credentials or host access."""
import copy
import hashlib
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import qbittorrent_authentication as auth


class Backend:
    def __init__(self, local=True, subnet=True):
        self.preferences = {"bypass_local_auth": local, "bypass_auth_subnet_whitelist_enabled": subnet,
                            "bypass_auth_subnet_whitelist": "192.168.55.0/24", "web_ui_username": "synthetic-user",
                            "web_ui_domain_list": "localhost;192.168.55.13", "web_ui_csrf_protection_enabled": True,
                            "web_ui_host_header_validation_enabled": True, "proxy_password": "synthetic-proxy-secret",
                            "web_ui_api_key": "synthetic-api-secret", "mail_notification_password": "synthetic-mail-secret",
                            "save_path": "/downloads", "dl_limit": 321}
        self.queue = [{"hash": "a" * 40, "save_path": "/downloads/example", "size": 42, "category": "example"}]
        self.posts = []; self.clients = 0; self.fail_fresh = False; self.cookie = True
        self.after_post = None; self.after_fresh = None; self.fail_before_apply = False

    def status(self, _port):
        return 200 if any(self.preferences[key] for key in auth.BYPASSES) else 403

    def client(self, _port, _username, _password):
        self.clients += 1
        number = self.clients
        backend = self
        if number > 1 and self.fail_fresh:
            raise auth.Refused("login_refused")
        class FakeClient:
            login_accepted = True
            session_cookie_present = backend.cookie
            def version(self):
                if number > 1 and backend.after_fresh:
                    callback, backend.after_fresh = backend.after_fresh, None
                    callback(backend)
                return True
            def document(self, path):
                return copy.deepcopy(backend.preferences if path.endswith("/preferences") else backend.queue)
            def set_preferences(self, values):
                backend.posts.append(dict(values))
                if backend.fail_before_apply:
                    backend.fail_before_apply = False
                    raise OSError("synthetic private diagnostic must never appear")
                backend.preferences.update(values)
                if backend.after_post:
                    callback, backend.after_post = backend.after_post, None
                    callback(backend)
        return FakeClient()


class AuthenticationRepair(unittest.TestCase):
    def test_comparison_mode_returns_only_matches_and_never_calls_api(self):
        request={'mode':'compare-credentials','expected_username':'synthetic-user','expected_password':'requested-synthetic-password'}
        with patch.object(auth,'protect_process',return_value={'protected':True}), \
             patch.object(auth.json,'load',return_value=request), \
             patch.object(auth,'read_mounted_credentials',return_value=('synthetic-user','different-synthetic-password')), \
             patch.object(auth,'execute') as execute, patch('builtins.print') as output:
            auth.main()
        execute.assert_not_called()
        result=json.loads(output.call_args.args[0])
        self.assertTrue(result['requested_username_matches'])
        self.assertFalse(result['requested_password_matches'])
        self.assertNotIn('synthetic-user',json.dumps(result))
        self.assertNotIn('different-synthetic-password',json.dumps(result))

    def test_current_credentials_inspection_forces_read_only_mode(self):
        with patch.object(auth,'protect_process',return_value={'protected':True}), \
             patch.object(auth.json,'load',return_value={'mode':'inspect-current','port':8080}), \
             patch.object(auth,'execute',return_value={'accepted':True}) as execute, patch('builtins.print'):
            auth.main()
        self.assertEqual(execute.call_args.args[0]['mode'],'inspect')
        self.assertIs(execute.call_args.kwargs['credentials'],auth.read_mounted_credentials)

    def request(self, mode="inspect", **extra):
        return {"mode": mode, "port": 8080, "expected_username": "synthetic-user",
                "expected_password": "synthetic-password", **extra}

    def run_probe(self, backend, mode="inspect", **extra):
        return auth.execute(self.request(mode, **extra), credentials=lambda _request: ("synthetic-user", "synthetic-password"),
                            client_type=backend.client, status_fetch=backend.status)

    def apply(self, backend):
        inspected = self.run_probe(backend)
        backend.clients = 0
        return self.run_probe(backend, "apply", expected_before_fingerprint=inspected["before_fingerprint"])

    def test_inspect_is_read_only_and_has_no_credential_values_or_hashes(self):
        backend = Backend(); result = self.run_probe(backend)
        self.assertTrue(result["accepted"]); self.assertFalse(result["fresh_password_login_proven"])
        self.assertEqual(backend.posts, [])
        output = json.dumps(result)
        for value in ("synthetic-user", "synthetic-password", "synthetic-proxy-secret", "synthetic-api-secret", "synthetic-mail-secret"):
            self.assertNotIn(value, output); self.assertNotIn(hashlib.sha256(value.encode()).hexdigest(), output)
        before = auth.digest(auth.sanitized_preferences(backend.preferences))
        backend.preferences["web_ui_api_key"] = "different synthetic secret"
        self.assertEqual(before, auth.digest(auth.sanitized_preferences(backend.preferences)))

    def test_apply_changes_only_true_bypass_booleans_and_preserves_everything_else(self):
        backend = Backend(); before = copy.deepcopy(backend.preferences); result = self.apply(backend)
        self.assertTrue(result["accepted"]); self.assertTrue(result["fresh_password_login_proven"])
        self.assertEqual(backend.posts, [{key: False for key in auth.BYPASSES}])
        self.assertEqual(backend.preferences, {**before, **{key: False for key in auth.BYPASSES}})
        self.assertTrue(result["credential_fields_unchanged"]); self.assertTrue(result["queue_unchanged"])
        self.assertFalse(result["rollback_attempted"])

    def test_nested_credential_values_are_omitted_from_digests_but_compared_in_memory(self):
        before = {"extension": {"token": "synthetic-first", "ordinary": 7}}
        after = {"extension": {"token": "synthetic-second", "ordinary": 7}}
        self.assertEqual(auth.digest(auth.sanitized_preferences(before)), auth.digest(auth.sanitized_preferences(after)))
        self.assertNotEqual(auth.credential_fields(before), auth.credential_fields(after))

    def test_existing_false_values_are_never_posted_and_second_apply_is_idempotent(self):
        backend = Backend(local=False); first = self.apply(backend)
        self.assertTrue(first["accepted"])
        self.assertEqual(backend.posts, [{"bypass_auth_subnet_whitelist_enabled": False}])
        backend.posts = []; second = self.apply(backend)
        self.assertTrue(second["accepted"]); self.assertEqual(backend.posts, [])

    def test_missing_or_nonboolean_bypass_is_refused_before_mutation(self):
        for value in (None, 0, "false"):
            backend = Backend(); backend.preferences[auth.BYPASSES[0]] = value
            result = self.run_probe(backend)
            self.assertEqual(result["error_code"], "invalid_bypass_preferences"); self.assertEqual(backend.posts, [])
        backend = Backend(); backend.preferences.pop(auth.BYPASSES[1])
        self.assertFalse(self.run_probe(backend)["accepted"]); self.assertEqual(backend.posts, [])

    def test_apply_requires_archived_matching_baseline_before_any_post(self):
        backend = Backend()
        with self.assertRaises(auth.Refused): self.run_probe(backend, "apply")
        result = self.run_probe(backend, "apply", expected_before_fingerprint="0" * 64)
        self.assertEqual(result["error_code"], "baseline_changed"); self.assertEqual(backend.posts, [])

    def test_unrelated_or_credential_change_fails_and_rollback_is_only_bypasses(self):
        for field, value, code in (("dl_limit", 999, "unrelated_preferences_changed"),
                                   ("proxy_password", "changed synthetic secret", "credential_fields_changed")):
            backend = Backend(); backend.after_post = lambda state: state.preferences.update({field: value})
            result = self.apply(backend)
            self.assertFalse(result["accepted"]); self.assertEqual(result["error_code"], code)
            self.assertTrue(result["rollback_attempted"]); self.assertTrue(result["rollback_succeeded"])
            self.assertTrue(all(set(post) <= set(auth.BYPASSES) for post in backend.posts))
            self.assertEqual(backend.preferences[field], value)  # never replay full preferences

    def test_queue_change_is_detected_without_queue_mutation(self):
        backend = Backend(); backend.after_post = lambda state: state.queue.append({"hash": "b" * 40})
        result = self.apply(backend)
        self.assertEqual(result["error_code"], "queue_changed"); self.assertFalse(result["queue_unchanged"])
        self.assertTrue(result["rollback_succeeded"])

    def test_fresh_denial_cookie_and_normal_login_are_required(self):
        backend = Backend(); backend.fail_fresh = True
        result = self.apply(backend)
        self.assertFalse(result["accepted"]); self.assertTrue(result["rollback_succeeded"])
        backend = Backend(); backend.cookie = False
        result = self.apply(backend)
        self.assertEqual(result["error_code"], "fresh_login_not_proven"); self.assertTrue(result["rollback_succeeded"])
        backend = Backend(); backend.status = lambda _port: 200
        result = self.apply(backend)
        self.assertEqual(result["error_code"], "cookie_free_access_not_denied"); self.assertTrue(result["rollback_succeeded"])

    def test_no_rollback_after_fresh_login_has_been_proven(self):
        backend = Backend(); backend.after_fresh = lambda state: state.preferences.update(dl_limit=777)
        result = self.apply(backend)
        self.assertEqual(result["error_code"], "state_changed_after_login")
        self.assertTrue(result["fresh_password_login_proven"]); self.assertFalse(result["rollback_attempted"])
        self.assertFalse(result["unrelated_preferences_unchanged"])
        self.assertTrue(all(backend.preferences[key] is False for key in auth.BYPASSES))

    def test_failed_post_that_did_not_apply_does_not_write_a_needless_rollback(self):
        backend = Backend(); backend.fail_before_apply = True
        result = self.apply(backend)
        self.assertFalse(result["accepted"]); self.assertFalse(result["rollback_attempted"])
        self.assertTrue(result["rollback_succeeded"]); self.assertEqual(len(backend.posts), 1)
        self.assertNotIn("synthetic private diagnostic", json.dumps(result))

    def test_verify_is_read_only_and_requires_both_bypasses_disabled(self):
        backend = Backend(); self.assertFalse(self.run_probe(backend, "verify")["accepted"])
        self.assertEqual(backend.posts, [])
        backend = Backend(False, False); result = self.run_probe(backend, "verify")
        self.assertTrue(result["accepted"]); self.assertTrue(result["fresh_password_login_proven"])
        self.assertEqual(backend.posts, [])

    def test_credentials_compare_both_values_and_never_emit_them(self):
        class Reader(io.BytesIO):
            def fileno(self): return 91
        details = Mock(st_mode=0o100600, st_size=18)
        with patch.dict(auth.os.environ, {"QB_USERNAME": "synthetic-user", "QB_PASSWORD_FILE": "/synthetic/mounted"}), \
             patch.object(auth.os, "open", return_value=91), patch.object(auth.os, "fdopen", return_value=Reader(b"synthetic-password")), \
             patch.object(auth.os, "fstat", return_value=details), patch.object(auth.hmac, "compare_digest", wraps=auth.hmac.compare_digest) as compare:
            with self.assertRaises(auth.Refused) as refused:
                auth.mounted_credentials(self.request(expected_username="different-user"))
            self.assertEqual(refused.exception.code, "credentials_mismatch"); self.assertEqual(compare.call_count, 2)

    def test_privacy_failure_precedes_stdin_or_credentials(self):
        with patch.object(auth, "protect_process", side_effect=auth.Refused("process_protection_failed")), \
             patch.object(auth.json, "load") as read, patch.object(auth, "execute") as execute, patch("builtins.print") as output:
            with self.assertRaises(SystemExit): auth.main()
        read.assert_not_called(); execute.assert_not_called()
        self.assertEqual(json.loads(output.call_args.args[0]), {"accepted": False, "error_code": "process_protection_failed"})


if __name__ == "__main__": unittest.main()
