"""Synthetic private-build gates; no real secret generation or compiler."""
import errno
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from tools import radar_compile_private as worker


class PrivateBuildGateTests(unittest.TestCase):
    def test_separate_configs_share_only_nas_build_state_and_mutable_caches(self):
        work = Path('/synthetic-nas/run/private')
        environment = worker.private_environment(work, Path('/public-only/tools'), '/public-only/tools/bin/python')
        self.assertEqual(environment['ESPHOME_DATA_DIR'], str(work / 'data/esphome'))
        for name in ('HOME', 'TMPDIR', 'TMP', 'TEMP', 'XDG_CACHE_HOME', 'XDG_DATA_HOME',
                     'XDG_CONFIG_HOME', 'PIP_CACHE_DIR', 'UV_CACHE_DIR', 'CCACHE_DIR'):
            with self.subTest(variable=name):
                self.assertTrue(Path(environment[name]).is_relative_to(work))
        self.assertFalse(any('SECRET' in name or 'PASSWORD' in name for name in environment))

    def test_public_compiler_tampering_and_manifest_escape_fail_before_use(self):
        with tempfile.TemporaryDirectory(prefix='synthetic-compiler-fingerprint-') as temporary:
            root = Path(temporary)
            compiler = root / 'compiler'; compiler.write_bytes(b'public synthetic compiler')
            manifest = [{'path': 'compiler', 'size': compiler.stat().st_size,
                         'sha256': hashlib.sha256(compiler.read_bytes()).hexdigest()}]
            worker.verify_public_tools(root, manifest)
            compiler.write_bytes(b'public synthetic tampered')
            with self.assertRaises(ValueError): worker.verify_public_tools(root, manifest)
            for path in ('../outside', '/outside'):
                with self.subTest(path=path), self.assertRaises(ValueError):
                    worker.verify_public_tools(root, [{'path': path, 'size': 0, 'sha256': '0' * 64}])

    def test_every_internet_address_family_and_socket_kind_must_be_denied(self):
        with mock.patch.object(worker.socket, 'socket', side_effect=OSError(errno.EAFNOSUPPORT, 'synthetic policy')) as opened:
            self.assertTrue(worker.internet_sockets_denied())
        self.assertEqual(opened.call_count, 4)
        permitted = mock.Mock()
        with mock.patch.object(worker.socket, 'socket', return_value=permitted):
            with self.assertRaises(RuntimeError): worker.internet_sockets_denied()
        permitted.close.assert_called_once()
        with mock.patch.object(worker.socket, 'socket', side_effect=OSError(errno.EMFILE, 'synthetic exhaustion')):
            with self.assertRaises(RuntimeError): worker.internet_sockets_denied()

    def test_warmed_components_require_exact_source_and_nas_readback(self):
        with tempfile.TemporaryDirectory(prefix='synthetic-warmed-components-') as temporary:
            root = Path(temporary); source = root / 'public/components'; source.mkdir(parents=True)
            component = source / 'driver.c'; component.write_bytes(b'public synthetic component')
            expected = len(component.read_bytes()), hashlib.sha256(component.read_bytes()).hexdigest()
            manifest = [{'path': str(Path('components') / 'driver.c'), 'size': expected[0], 'sha256': expected[1]}]
            with mock.patch.object(worker, 'require_nas_path', side_effect=lambda path: path):
                destination = root / 'synthetic-nas-copy'
                self.assertEqual(worker.copy_warmed_tree(source, destination, root / 'public', manifest), 1)
                self.assertEqual((destination / 'driver.c').read_bytes(), component.read_bytes())
                with self.assertRaises(FileExistsError):
                    worker.copy_warmed_tree(source, destination, root / 'public', manifest)
                component.write_bytes(b'changed component')
                with self.assertRaises(ValueError):
                    worker.copy_warmed_tree(source, root / 'synthetic-tampered', root / 'public', manifest)
                component.write_bytes(b'public synthetic component')
                with mock.patch.object(worker, 'hash_file', side_effect=[expected, (expected[0], '0' * 64)]):
                    with self.assertRaises(OSError):
                        worker.copy_warmed_tree(source, root / 'synthetic-corrupt-readback', root / 'public', manifest)


if __name__ == '__main__': unittest.main()
