"""Compile a public synthetic-key candidate to resolve public dependencies.

No upload/device command exists here. Only the reviewed public default layout,
template and synthetic keys may enter this local public compile. Originals,
private compatibility evidence, archives, logs and results remain on NAS.
"""
import argparse
import base64
from contextlib import contextmanager
import hashlib
import importlib.metadata
import inspect
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile

from healthdb import controller_image
from healthdb.build_guard import confine_build_writes, require_descendant_core_safety
from healthdb.storage import data_root, require_nas_path
from tools.radar_build_public import child_environment, public_python, zero_swap

PUBLIC_PARTITIONS = (b'# Name,Type,SubType,Offset,Size,Flags\n'
    b'otadata,0x1,0x0,0x9000,0x2000,\n'
    b'phy_init,0x1,0x1,0xb000,0x1000,\n'
    b'app0,0x0,0x10,0x10000,0x1c0000,\n'
    b'app1,0x0,0x11,0x1d0000,0x1c0000,\n'
    b'nvs,0x1,0x2,0x390000,0x6d000,\n')


def read_json(path):
    with require_nas_path(path).open('rb') as source:
        raw = source.read(16 * 1048576 + 1)
    if len(raw) > 16 * 1048576:
        raise ValueError('Build evidence exceeds bounds')
    return json.loads(raw)


def save_json(path, value):
    raw = json.dumps(value, ensure_ascii=True, allow_nan=False, indent=2).encode()
    with require_nas_path(path).open('xb') as output:
        output.write(raw); output.flush(); os.fsync(output.fileno())
    if require_nas_path(path).read_bytes() != raw:
        raise OSError('Build evidence readback differs')


def hash_file(path, limit=4 * 1024**3):
    digest, size = hashlib.sha256(), 0
    with Path(path).open('rb') as source:
        for chunk in iter(lambda: source.read(1048576), b''):
            size += len(chunk)
            if size > limit: raise ValueError('Public dependency exceeds bounds')
            digest.update(chunk)
    return size, digest.hexdigest()


def bounded_image(path, *, public_tools=None):
    path = Path(path)
    if public_tools is None:
        path = require_nas_path(path)
    elif path.resolve(strict=True) != path or not path.is_relative_to(public_tools):
        raise ValueError('Public artifact escaped its approved tool tree')
    expected = path.stat().st_size
    if not 1 <= expected <= 4 * 1048576:
        raise ValueError('C6 image size exceeds its published bound')
    with path.open('rb') as source:
        os.fsync(source.fileno())
        raw = source.read(4 * 1048576 + 1)
    if len(raw) != expected or path.stat().st_size != expected:
        raise ValueError('C6 image changed while reading')
    return raw


@contextmanager
def preserve_downloads(helpers, framework, archive_directory, tool_directory):
    """Retain verified-download return files before the upstream cleanup removes them."""
    original_download, original_alias = helpers.download_from_mirrors, framework.download_from_mirrors
    original_remove = framework.rmdir
    records, total = [], 0

    def retain(path, source=None):
        nonlocal total
        path = Path(path)
        if path.is_symlink() or not path.is_file():
            raise OSError('Public archive must be an ordinary complete file')
        size, digest = hash_file(path)
        total += size
        if total > 8 * 1024**3 or len(records) >= 512:
            raise OSError('Public archive retention exceeds bounds')
        destination = require_nas_path(archive_directory / (digest + '-' + path.name))
        if not destination.exists():
            with path.open('rb') as source_file, destination.open('xb') as output:
                shutil.copyfileobj(source_file, output, 1048576)
                output.flush(); os.fsync(output.fileno())
        if hash_file(require_nas_path(destination)) != (size, digest):
            raise OSError('Retained public archive differs')
        records.append({'filename': destination.name, 'length': size, 'sha256': digest,
                        'source_url': source if isinstance(source, str) else None})

    def download(*arguments, **keywords):
        result = original_download(*arguments, **keywords)
        path = arguments[2] if len(arguments) > 2 else keywords['target']
        retain(path, result)
        return result

    def remove(path, *arguments, **keywords):
        path = Path(path)
        if path == Path(tool_directory) / 'dist' and path.is_dir():
            for item in sorted(path.rglob('*')):
                if item.is_symlink(): raise OSError('Public archive cleanup contains a redirected file')
                if item.is_file(): retain(item)
        return original_remove(path, *arguments, **keywords)

    helpers.download_from_mirrors = download
    framework.download_from_mirrors = download
    framework.rmdir = remove
    try:
        yield records
    finally:
        try:
            # The local registry mirror retains managed-component ZIPs and
            # integrity indexes independently of the framework's downloader.
            mirror = Path(tool_directory) / 'component_mirror'
            if mirror.is_dir():
                for item in sorted(mirror.rglob('*')):
                    if item.is_symlink(): raise OSError('Public component mirror is redirected')
                    if item.is_file(): retain(item)
        finally:
            helpers.download_from_mirrors = original_download
            framework.download_from_mirrors = original_alias
            framework.rmdir = original_remove


def public_tree_manifest(directory):
    records, total = [], 0
    for path in sorted(directory.rglob('*')):
        if len(records) > 250000: raise ValueError('Public tool tree exceeds bounds')
        if path.is_symlink():
            records.append({'path': str(path.relative_to(directory)), 'symlink': os.readlink(path)})
        elif path.is_file():
            size, digest = hash_file(path)
            total += size
            if total > 20 * 1024**3: raise ValueError('Public tool tree exceeds bounds')
            records.append({'path': str(path.relative_to(directory)), 'size': size, 'sha256': digest})
    return records


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run_directory')
    args = parser.parse_args(argv)
    zero_swap()
    require_descendant_core_safety()
    os.umask(0o077)
    run = require_nas_path(Path(args.run_directory))
    if run.parent != require_nas_path(data_root() / 'devices/mr60bha2/controller-builds/runs'):
        raise ValueError('An exact approved public dependency run is required')
    prior = read_json(run / 'public-result.json')
    if prior['summary']['public_dependencies_ready'] is not True:
        raise ValueError('Resolved public Python dependencies are required')
    tools = Path(prior['public_tools_directory'])
    public_python(tools)
    prefix = tools / 'native-idf'
    work = tools / 'public-native'
    if work.exists(): raise FileExistsError('Public compile run cannot be reused')
    work.mkdir(mode=0o700)
    archives = require_nas_path(run / 'native-archives'); archives.mkdir(mode=0o700)
    confine_build_writes(run, public_tools_directory=tools)
    environment = child_environment(run)
    public_temporary, public_cache = tools / 'public-native-tmp', tools / 'public-native-cache'
    public_temporary.mkdir(mode=0o700); public_cache.mkdir(mode=0o700)
    environment.update(ESPHOME_ESP_IDF_PREFIX=str(prefix), ESPHOME_IDF_DEFAULT_TARGETS='esp32c6',
                       PYTHONEXEPATH=str(tools / 'bin/python'), IDF_CCACHE_ENABLE='0',
                       ESPHOME_CCACHE_ENABLE='0', CCACHE_DIR=str(run / 'cache/ccache'),
                       UV_CACHE_DIR=str(run / 'cache/uv'), CMAKE_BUILD_PARALLEL_LEVEL='4')
    environment.update(TMPDIR=str(public_temporary), TMP=str(public_temporary), TEMP=str(public_temporary),
                       PIP_CACHE_DIR=str(public_cache), XDG_CACHE_HOME=str(public_cache),
                       UV_CACHE_DIR=str(public_cache / 'uv'))
    os.environ.clear(); os.environ.update(environment)
    logfile = require_nas_path(run / 'native-public.log').open('xb', buffering=0)
    os.dup2(logfile.fileno(), 1); os.dup2(logfile.fileno(), 2)
    phase, retained = 'configuration', []
    try:
        compatibility_root = require_nas_path(data_root() / 'devices/mr60bha2/controller-compatibility')
        compatibility = require_nas_path(read_json(compatibility_root / 'latest.json')['directory'])
        if compatibility.parent != require_nas_path(compatibility_root / 'runs'):
            raise ValueError('Preservation evidence scope differs')
        preserved = read_json(compatibility / 'result.json')
        if preserved['saved_preference_exact_98_bytes_and_crcs'] is not True:
            raise ValueError('Saved station schema evidence is required')
        csv = require_nas_path(compatibility / 'preserve-partitions.csv').read_bytes()
        if csv != PUBLIC_PARTITIONS:
            raise ValueError('Actual layout does not equal the pinned public default')
        (work / 'preserve-partitions.csv').write_bytes(PUBLIC_PARTITIONS)
        source_root = Path(__file__).resolve().parents[1]
        template = require_nas_path(source_root / 'devices/mr60bha2/esphome-2026.11.2-no-ota.yaml').read_text()
        if template.count('\nesphome:\n') != 1:
            raise ValueError('The reviewed template structure differs')
        config = template.replace('\nesphome:\n', '\nesphome:\n  build_path: '
                                  + json.dumps(str(work / 'project')) + '\n  compile_process_limit: 4\n', 1)
        config_path = work / 'device.yaml'; config_path.write_text(config)
        (work / 'secrets.yaml').write_text(
            'mr60bha2_api_noise_psk: ' + json.dumps(base64.b64encode(b'\xA5' * 32).decode()) + '\n'
            'mr60bha2_fallback_ap_psk: "synthetic-public-build-only-password"\n')
        if importlib.metadata.version('esphome') != '2026.11.2':
            raise ValueError('The current compiler package version differs')
        from esphome import framework_helpers
        from esphome.espidf import framework, toolchain
        from esphome.__main__ import parse_args, run_esphome
        from esphome.core import CORE
        if (list(inspect.signature(framework_helpers.download_from_mirrors).parameters)[2:3]
                != ['target'] or not callable(framework.rmdir)
                or not callable(toolchain.tree_skips_bootloader)
                or parse_args(['esphome', 'compile', str(config_path), '--skip-bootloader']).skip_bootloader is not True):
            raise ValueError('Installed public native build API differs from review')
        phase = 'public_dependency_resolution_and_compile'
        save_json(run / 'native-public-started.json', {'synthetic_keys_only': True,
                  'hardware_contact': False, 'current_core_policy_safe': True})
        with preserve_downloads(framework_helpers, framework, archives, prefix) as retained:
            code = run_esphome(['esphome', 'compile', str(config_path), '--skip-bootloader'])
            if code not in (None, 0): raise RuntimeError('Native public compilation failed')
        phase = 'artifact_verification'
        provenance = read_json(compatibility / 'provenance.json')
        backup = require_nas_path(provenance['backup'])
        images = read_json(backup / 'images.json')
        result = read_json(backup / 'result.json')
        rows = images.get('passes', [])
        size = images['expected_size']
        if (size != 4 * 1048576 or result.get('status') != 'controller_backup_saved'
                or result.get('backup_verified') is not True or result.get('originals_agree') is not True
                or result.get('usb_state_restored') is not True or result.get('usb_cleanup_required') is not False
                or images.get('backup_verified') is not True or images.get('two_passes_match') is not True
                or len(rows) != 2 or rows[0].get('sha256') != rows[1].get('sha256')
                or any(row.get('complete') is not True or row.get('readback_verified') is not True
                       or row.get('length') != size for row in rows)):
            raise ValueError('Original backup is no longer a verified clean source')
        original = bounded_image(backup / 'pass-1.flash.bin')
        if len(original) != size or hashlib.sha256(original).hexdigest() != rows[0]['sha256']:
            raise ValueError('Original backup image differs from its verified digest')
        expected_table = original[0x8000:0x8000 + controller_image.TABLE_BYTES]
        build = Path(CORE.relative_build_path('build'))
        if build.resolve(strict=True) != build or not build.is_relative_to(work):
            raise ValueError('Public build tree escaped its approved public directory')
        table_path = build / 'partition_table/partition-table.bin'
        if table_path.stat().st_size != controller_image.TABLE_BYTES:
            raise ValueError('Generated binary partition table size differs')
        table = table_path.read_bytes()
        if len(table) != controller_image.TABLE_BYTES or table != expected_table:
            raise ValueError('Generated binary table differs from preserved original')
        app = build / (CORE.name + '.bin')
        app_bytes = bounded_image(app, public_tools=tools)
        simulated = bytearray(b'\xff' * size); simulated[0x8000:0x8000 + len(table)] = table
        layout = controller_image.partition_table(bytes(simulated))
        slots = [e for e in layout['entries'] if e['type'] == 0]
        if not slots or len(app_bytes) > min(e['size'] for e in slots):
            raise ValueError('The new app does not fit the preserved application slots')
        slot = slots[0]; simulated[slot['offset']:slot['offset'] + len(app_bytes)] = app_bytes
        app_metadata = controller_image.app_description(bytes(simulated), slot)
        save_json(run / 'native-public-artifact.json', {'app': str(app),
                  'app_sha256': hashlib.sha256(app_bytes).hexdigest(), 'metadata': app_metadata,
                  'synthetic_keys_only': True, 'deployable': False,
                  'binary_layout_identical': True, 'bootloader_skipped': toolchain.tree_skips_bootloader(build)})
        phase = 'tool_inventory'
        managed_python = prefix / 'penvs/5.5.6/bin/python'
        with require_nas_path(run / 'native-idf-python-packages.json').open('xb') as output:
            result = subprocess.run([str(managed_python), '-B', '-I', '-m', 'pip', 'list', '--format=json'],
                                    stdin=subprocess.DEVNULL, stdout=output, stderr=logfile,
                                    close_fds=True, timeout=90)
            output.flush(); os.fsync(output.fileno())
        if result.returncode: raise RuntimeError('Managed public Python dependency inventory failed')
        # Keep package-download bodies/metadata too; the extracted public tools
        # may remain local, but their build inputs remain available from NAS.
        cache_archive = require_nas_path(run / 'native-public-package-cache.tar')
        with tarfile.open(cache_archive, 'x', dereference=False) as archive:
            archive.add(public_cache, arcname='public-package-cache')
        with cache_archive.open('rb') as source: os.fsync(source.fileno())
        save_json(run / 'native-public-cache-archive.json', {
                  'filename': cache_archive.name, 'length': cache_archive.stat().st_size,
                  'sha256': hash_file(cache_archive)[1]})
        save_json(run / 'public-tool-files.json', public_tree_manifest(tools))
    except BaseException as error:
        save_json(run / 'native-public-failure.json', {'phase': phase,
                  'error_type': type(error).__name__, 'error': str(error),
                  'partial_outputs_retained': True, 'private_keys_generated': False})
        return 1
    finally:
        save_json(run / 'native-archive-manifest.json', retained)
        logfile.flush(); os.fsync(logfile.fileno()); logfile.close()
    save_json(run / 'native-public-result.json', {'public_compile_ready': True,
              'binary_layout_identical': True, 'app_fits_preserved_slots': True,
              'public_tool_files_hashed': True, 'synthetic_keys_only': True,
              'private_keys_generated': False, 'hardware_contact': False, 'flash_programmed': False})
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
