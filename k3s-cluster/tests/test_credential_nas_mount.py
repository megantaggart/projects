"""Synthetic mount plans and credentials-reference metadata; no live mounts."""
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import credential_nas_mount as mount


def backing(**extra):
    return {"source": "//example.invalid/share", "target": "/mnt/example", "fsroot": "/", "fstype": "cifs",
            "options": "rw,vers=3.1.1,sec=ntlmssp,username=synthetic,uid=1000,file_mode=0777,dir_mode=0777", **extra}


class PrivateCredentialMount(unittest.TestCase):
    def test_find_mount_selects_actual_fd_mount_id_among_overlapping_nested_entries(self):
        if not sys.platform.startswith("linux"): self.skipTest("Linux mount identity")
        directory = "/mnt/example/credentials"
        selected = backing(id="84", target=directory, source="//example.invalid/share/private")
        hidden = backing(id=12, target=directory, children=[selected])
        document = {"filesystems": [hidden, backing(id=99, target=directory)]}
        with patch.object(mount.os, "open", return_value=91) as opened, \
             patch.object(mount.os, "close") as closed, \
             patch.object(mount.Path, "read_text", return_value="pos:\t0\nmnt_id:\t84\n") as fdinfo, \
             patch.object(mount, "run", return_value=json.dumps(document)) as run:
            self.assertEqual(mount.find_mount(directory), selected)
            opened.assert_called_once_with(directory, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW)
            closed.assert_called_once_with(91)
            fdinfo.assert_called_once_with()
            self.assertIn("ID,SOURCE,TARGET,FSROOT,FSTYPE,OPTIONS", run.call_args.args[0])
            for ambiguous in ({"filesystems": [backing(id=999, target=directory)]},
                              {"filesystems": [backing(id=84, children=[selected])]}):
                run.return_value = json.dumps(ambiguous)
                with self.assertRaises(mount.MountRefused): mount.find_mount(directory)

    def test_same_share_prefix_uses_fsroot_and_relative_directory_once(self):
        self.assertEqual(mount.remote_directory(backing(fsroot="/private/base"), "/mnt/example/credentials"),
                         "//example.invalid/share/private/base/credentials")
        self.assertEqual(mount.remote_directory(backing(source="//example.invalid/share[/private/base]", fsroot="/private/base"),
                                               "/mnt/example/credentials"), "//example.invalid/share/private/base/credentials")
        self.assertEqual(mount.remote_directory(backing(source="//example.invalid/share/private/base"), "/mnt/example/credentials"),
                         "//example.invalid/share/private/base/credentials")

    def test_ambiguous_sources_and_broad_or_escaping_targets_are_refused(self):
        for record, directory in ((backing(), "/mnt/example"), (backing(), "/mnt/elsewhere/credentials"),
                                  (backing(), "/mnt/example/../elsewhere"), (backing(fstype="ext4"), "/mnt/example/credentials"),
                                  (backing(source="//user:password@example.invalid/share"), "/mnt/example/credentials"),
                                  (backing(source="//example.invalid/share/other", fsroot="/different"), "/mnt/example/credentials")):
            with self.assertRaises(mount.MountRefused): mount.remote_directory(record, directory)

    def test_only_existing_protected_file_reference_is_accepted(self):
        self.assertEqual(mount.credential_reference("credentials=/etc/example-credentials,vers=3.1.1"), Path("/etc/example-credentials"))
        for value in ("username=synthetic,password=synthetic", "guest", "credentials=relative", "credentials=/etc/example,password=synthetic",
                      "credentials=/etc/example,username=synthetic", "credentials=/etc/example,sec=none", "rw,uid=1000",
                      "credentials=/etc/first,credentials=/etc/second"):
            with self.assertRaises(mount.MountRefused): mount.credential_reference(value)

    def test_fstab_fallback_matches_exact_mount_and_does_not_parse_credential_contents(self):
        body = "# retained\n//example.invalid/share /mnt/example cifs credentials=/etc/example,vers=3.1.1 0 0\n"
        self.assertEqual(mount.fstab_options(body, "/mnt/example"), "credentials=/etc/example,vers=3.1.1")
        for text in (body + body, body.replace("/mnt/example", "/mnt/other")):
            with self.assertRaises(mount.MountRefused): mount.fstab_options(text, "/mnt/example")

    def test_strict_flags_do_not_inherit_broad_permissions_or_inline_identity(self):
        result = mount.options(mount.strict_options(Path("/etc/example"), 1000, 1000, backing()["options"], "credentials=/etc/example"))
        self.assertTrue({"ro", "perm", "nounix", "forceuid", "forcegid", "nosuid", "nodev", "noexec"} <= set(result))
        self.assertEqual((result["file_mode"], result["dir_mode"], result["vers"], result["sec"]), ("0600", "0700", "3.1.1", "ntlmssp"))
        self.assertNotIn("username", result); self.assertNotIn("noperm", result); self.assertNotIn("rw", result)

    def test_unit_network_ordering_is_on_mount_and_automount_never_expires(self):
        mounted, auto = mount.render_units("/mnt/example/private", "//example.invalid/share/private", "ro,perm,credentials=/etc/example")
        self.assertIn("After=network-online.target", mounted)
        self.assertNotIn("network-online", auto)
        self.assertIn("DirectoryMode=0700", auto); self.assertIn("TimeoutIdleSec=0", auto)
        self.assertIn("WantedBy=multi-user.target", auto)

    def test_actual_projection_requires_exact_remote_directory_and_private_modes(self):
        source = "//example.invalid/share/private/credentials"
        flags = mount.strict_options(Path("/etc/example"), 1000, 1000, backing()["options"], "credentials=/etc/example")
        actual = backing(source=source, target="/mnt/example/credentials", options=flags)
        details = Mock(st_uid=1000, st_gid=1000, st_mode=stat.S_IFDIR | 0o700)
        mount.verify_projection(actual, "/mnt/example/credentials", 1000, 1000, source, details)
        for changed in ({"source": "//example.invalid/share/other"}, {"target": "/mnt/example"},
                        {"fstype": "ext4"}, {"options": flags + ",noperm"},
                        {"options": flags.replace("file_mode=0600", "file_mode=0777")},
                        {"options": flags.replace("file_mode=0600", "file_mode=invalid")}):
            with self.assertRaises(mount.MountRefused):
                mount.verify_projection({**actual, **changed}, "/mnt/example/credentials", 1000, 1000, source, details)
        with self.assertRaises(mount.MountRefused):
            mount.verify_projection(actual, "/mnt/example/credentials", 1000, 1000, source,
                                    Mock(st_uid=1000, st_gid=1000, st_mode=stat.S_IFDIR | 0o777))

    def test_reference_metadata_allows_root_or_admin_and_never_reads_file(self):
        path = Path("/synthetic/private/credential")
        with patch.object(mount.Path, "resolve", side_effect=lambda strict=True: path), \
             patch.object(mount.Path, "stat", return_value=Mock(st_mode=stat.S_IFREG | 0o600, st_uid=1000)), \
             patch.object(mount.Path, "read_text") as read, patch.object(mount.Path, "open") as opened:
            self.assertTrue(mount.protected_reference(path, 1000))
        read.assert_not_called(); opened.assert_not_called()
        for owner, mode in ((65534, 0o600), (0, 0o644)):
            with patch.object(mount.Path, "resolve", return_value=path), \
                 patch.object(mount.Path, "stat", return_value=Mock(st_mode=stat.S_IFREG | mode, st_uid=owner)):
                with self.assertRaises(mount.MountRefused): mount.protected_reference(path, 1000)

    def test_atomic_unit_publication_is_private_and_never_overwrites(self):
        if not sys.platform.startswith("linux"): self.skipTest("Linux publication semantics")
        with tempfile.TemporaryDirectory() as temporary, patch.object(mount.os, "fchown"):
            path = Path(temporary) / "example.mount"
            mount.atomic_unit(path, "[Mount]\nType=cifs\n")
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            with self.assertRaises(FileExistsError): mount.atomic_unit(path, "replacement")
            self.assertEqual(path.read_text(), "[Mount]\nType=cifs\n")
            self.assertEqual(list(Path(temporary).iterdir()), [path])


if __name__ == "__main__": unittest.main()
