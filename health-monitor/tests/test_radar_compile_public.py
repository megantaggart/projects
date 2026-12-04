"""Synthetic public archive retention; no compiler, network, keys or device."""
import hashlib
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from tools import radar_compile_public as worker


class ArchiveRetentionTests(unittest.TestCase):
    def test_download_and_constraint_alias_are_retained_before_caller_cleanup(self):
        with tempfile.TemporaryDirectory(prefix='synthetic-native-download-') as temporary:
            root = Path(temporary)
            archives, tools = root / 'nas-archives', root / 'public-tools'
            archives.mkdir(); tools.mkdir()
            def original(mirrors, substitutions, target):
                path = target
                path.write_bytes(b'synthetic-public-archive')
                return 'https://public.example/archive'
            helpers = SimpleNamespace(download_from_mirrors=original)
            framework = SimpleNamespace(download_from_mirrors=original, rmdir=shutil.rmtree)
            with mock.patch.object(worker, 'require_nas_path', side_effect=Path):
                with worker.preserve_downloads(helpers, framework, archives, tools) as records:
                    for alias, name in ((helpers, 'framework.tar.xz'), (framework, 'constraints.txt')):
                        source = tools / name
                        self.assertEqual(alias.download_from_mirrors(mirrors=[], substitutions={}, target=source),
                                         'https://public.example/archive')
                        source.unlink()
                    dist = tools / 'dist'; dist.mkdir()
                    (dist / 'compiler.zip').write_bytes(b'synthetic-public-compiler')
                    framework.rmdir(dist)
                    self.assertFalse(dist.exists())
                    self.assertEqual(len(records), 3)
                    for entry in records:
                        retained = archives / entry['filename']
                        self.assertEqual(hashlib.sha256(retained.read_bytes()).hexdigest(), entry['sha256'])
                self.assertIs(helpers.download_from_mirrors, original)
                self.assertIs(framework.download_from_mirrors, original)
                self.assertIs(framework.rmdir, shutil.rmtree)

    def test_component_mirror_archives_and_integrity_indexes_are_retained_on_failure(self):
        with tempfile.TemporaryDirectory(prefix='synthetic-component-mirror-') as temporary:
            root = Path(temporary); archives, tools = root / 'archives', root / 'tools'
            archives.mkdir(); tools.mkdir()
            mirror = tools / 'component_mirror'; mirror.mkdir()
            (mirror / 'library.zip').write_bytes(b'public-synthetic-component')
            (mirror / 'index.json').write_bytes(b'{"public":"synthetic-index"}')
            original = mock.Mock()
            helpers = SimpleNamespace(download_from_mirrors=original)
            framework = SimpleNamespace(download_from_mirrors=original, rmdir=shutil.rmtree)
            with mock.patch.object(worker, 'require_nas_path', side_effect=Path):
                with self.assertRaises(RuntimeError):
                    with worker.preserve_downloads(helpers, framework, archives, tools) as records:
                        raise RuntimeError('Synthetic public compile failure')
            self.assertEqual(len(records), 2)
            self.assertTrue(all((archives / entry['filename']).is_file() for entry in records))
            self.assertIs(framework.download_from_mirrors, original)

    def test_nas_retention_failure_stops_dist_cleanup_and_restores_wrappers(self):
        with tempfile.TemporaryDirectory(prefix='synthetic-native-failure-') as temporary:
            root = Path(temporary); archives, tools = root / 'archives', root / 'tools'
            archives.mkdir(); tools.mkdir()
            dist = tools / 'dist'; dist.mkdir()
            (dist / 'compiler.zip').write_bytes(b'synthetic-public-source')
            original = mock.Mock()
            cleanup = mock.Mock(side_effect=shutil.rmtree)
            helpers = SimpleNamespace(download_from_mirrors=original)
            framework = SimpleNamespace(download_from_mirrors=original, rmdir=cleanup)
            def unavailable(path):
                if Path(path).parent == archives: raise OSError('Synthetic NAS unavailable')
                return Path(path)
            with mock.patch.object(worker, 'require_nas_path', side_effect=unavailable):
                with self.assertRaises(OSError):
                    with worker.preserve_downloads(helpers, framework, archives, tools):
                        framework.rmdir(dist)
            cleanup.assert_not_called()
            self.assertTrue((dist / 'compiler.zip').is_file())
            self.assertIs(framework.rmdir, cleanup)


if __name__ == '__main__': unittest.main()
