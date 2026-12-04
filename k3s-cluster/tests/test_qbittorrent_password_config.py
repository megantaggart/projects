"""Synthetic byte-preserving manual password administration; no live data."""
import base64
import hashlib
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import qbittorrent_password_config as config


SALT = base64.b64encode(b"s" * 16)
OLD_KEY = base64.b64encode(b"k" * 64)
OLD = SALT + b":" + OLD_KEY


def fixture(newline=b"\n", quote=b'"'):
    return newline.join((b"; retained comment", b"[BitTorrent]", b"Session\\Port=12345", b"[Preferences]",
                         b"WebUI\\Username=synthetic-user", b"# untouched UTF-8: \xc2\xa3",
                         b" \tWebUI\\Password_PBKDF2 \t= " + quote + b"@ByteArray(" + OLD + b")" + quote + b" \t",
                         b"WebUI\\LocalHostAuth=false", b"[RSS]", b"value=unchanged")) + newline


def modern_fixture(newline=b"\n", quote=b'"'):
    return (fixture(newline, quote).replace(b"[Preferences]", b"[WebUI]")
            .replace(b"WebUI\\Username", b"Username").replace(config.KEY, b"Password_PBKDF2")
            .replace(b"WebUI\\LocalHostAuth", b"LocalHostAuth"))


class PasswordINI(unittest.TestCase):
    def test_only_payload_changes_and_kdf_verifies_new_short_password(self):
        original = fixture()
        with patch.object(config.secrets, "token_bytes", return_value=b"n" * 16) as random:
            changed = config.rotate_password_ini(original, "short")
        random.assert_called_once_with(16)
        payload = re.search(rb"@ByteArray\(([^)]+)\)", changed)[1]
        salt, derived = (base64.b64decode(part, validate=True) for part in payload.split(b":"))
        self.assertEqual((len(salt), len(derived)), (16, 64))
        self.assertEqual(derived, hashlib.pbkdf2_hmac("sha512", b"short", salt, 100000, dklen=64))
        self.assertEqual(changed.replace(payload, OLD, 1), original)
        self.assertEqual(changed.replace(payload, b"<payload>", 1), original.replace(OLD, b"<payload>", 1))

    def test_lf_crlf_and_quoted_or_unquoted_values_preserve_all_other_bytes(self):
        for newline in (b"\n", b"\r\n"):
            for quote in (b"", b'"'):
                with self.subTest(newline=newline, quote=quote):
                    original = fixture(newline, quote)
                    changed = config.rotate_password_ini(original, "synthetic-new")
                    payload = re.search(rb"@ByteArray\(([^)]+)\)", changed)[1]
                    self.assertEqual(changed.replace(payload, OLD, 1), original)
        original = fixture().rstrip(b"\n")
        self.assertFalse(config.rotate_password_ini(original, "short").endswith(b"\n"))

    def test_fresh_random_salts_make_repeated_rotations_distinct(self):
        self.assertNotEqual(config.rotate_password_ini(fixture(), "short"), config.rotate_password_ini(fixture(), "short"))

    def test_modern_webui_schema_preserves_layout_quotes_newlines_and_username(self):
        for newline in (b"\n", b"\r\n"):
            for quote in (b"", b'"'):
                original = modern_fixture(newline, quote)
                changed = config.rotate_password_ini(original, "short")
                payload = re.search(rb"@ByteArray\(([^)]+)\)", changed)[1]
                salt, derived = (base64.b64decode(value, validate=True) for value in payload.split(b":"))
                self.assertEqual(changed.replace(payload, OLD, 1), original)
                self.assertEqual(derived, hashlib.pbkdf2_hmac("sha512", b"short", salt, 100000, dklen=64))
                self.assertNotIn(b"[Preferences]", changed)

    def test_exactly_one_password_across_both_schemas_and_no_aliases(self):
        modern_line = b"Password_PBKDF2=@ByteArray(" + OLD + b")\n"
        legacy_line = b"WebUI\\Password_PBKDF2=@ByteArray(" + OLD + b")\n"
        for data in (fixture() + b"[WebUI]\n" + modern_line,
                     modern_fixture() + b"[Preferences]\n" + legacy_line,
                     modern_fixture().replace(b"[WebUI]", b"[webui]"),
                     modern_fixture().replace(b"[WebUI]", b"[WebUI/Other]"),
                     modern_fixture().replace(b"Password_PBKDF2 \t=", b"%50assword_PBKDF2 \t="),
                     modern_fixture().replace(b"Password_PBKDF2", config.KEY)):
            with self.subTest(data_length=len(data)), self.assertRaises(ValueError):
                config.rotate_password_ini(data, "short")
        # Both groups may contain unrelated settings; only the password is unique.
        for original in (modern_fixture() + b"[Preferences]\nOther=retained\n",
                         fixture() + b"[WebUI]\nOther=retained\n"):
            changed = config.rotate_password_ini(original, "short")
            payload = re.search(rb"@ByteArray\(([^)]+)\)", changed)[1]
            self.assertEqual(changed.replace(payload, OLD, 1), original)

    def test_missing_duplicate_or_malformed_sections_and_keys_are_refused(self):
        original = fixture()
        cases = [original.replace(b"[Preferences]", b"[Other]"),
                 original + b"[Preferences]\n", original + b"[preferences]\n",
                 original.replace(b"[Preferences]", b"[Preferences"),
                 original.replace(b"[Preferences]", b"[Preferences] unexpected"),
                 original.replace(b"[Preferences]", b"[Preferences/WebUI]"),
                 original.replace(b"[Preferences]", b"[%50references]"),
                 original.replace(b"WebUI\\Password_PBKDF2", b"WebUI/Password_PBKDF2"),
                 original.replace(b"WebUI\\Password_PBKDF2", b"%57ebUI\\Password_PBKDF2"),
                 original.replace(b"WebUI\\Password_PBKDF2", b"WebUI\\Other"),
                 original + b"[Extra]\nWebUI\\Password_PBKDF2=@ByteArray(" + OLD + b")\n",
                 original + b"[General]\n%50references%5C%57ebUI%5CPassword_PBKDF2=@ByteArray(" + OLD + b")\n",
                 original + b"[General]\nPreferences%5C%U0057ebUI%5CPassword_PBKDF2=@ByteArray(" + OLD + b")\n",
                 original.replace(b"[RSS]", b"WebUI\\Password_PBKDF2=@ByteArray(" + OLD + b")\n[RSS]")]
        for data in cases:
            with self.subTest(data_length=len(data)), self.assertRaises(ValueError):
                config.rotate_password_ini(data, "short")

    def test_incompatible_or_noncanonical_password_serializations_are_refused(self):
        cases = [b"not-base64:" + OLD_KEY, SALT + b":" + base64.b64encode(b"k" * 63),
                 base64.b64encode(b"s" * 15) + b":" + OLD_KEY,
                 SALT + b":" + OLD_KEY + b"=", SALT[:-2] + b"===" + b":" + OLD_KEY,
                 OLD + b":extra", OLD.replace(b"=", b"\\x3d", 1)]
        for payload in cases:
            with self.subTest(payload_length=len(payload)), self.assertRaises(ValueError):
                config.rotate_password_ini(fixture().replace(OLD, payload), "short")
        with self.assertRaises(ValueError):
            config.rotate_password_ini(fixture().replace(b'"@ByteArray(', b"'@ByteArray(").replace(b')"', b")'"), "short")

    def test_ambiguous_encoding_or_password_text_is_refused(self):
        for data in (fixture().decode().encode("utf-16"), b"\xef\xbb\xbf" + fixture(), fixture() + b"\xff",
                     fixture().replace(b"\n", b"\r", 1), fixture() + b"\x00"):
            with self.assertRaises(ValueError): config.rotate_password_ini(data, "short")
        for password in ("", "new\ntext", "new\rtext", "new\x00text", "\ud800", b"short", None):
            with self.assertRaises(ValueError): config.rotate_password_ini(fixture(), password)


if __name__ == "__main__": unittest.main()
