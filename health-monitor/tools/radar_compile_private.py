"""Compile the reviewed controller candidate with real keys only on protected NAS.

No device, upload, erase or flash command exists here. A separate reviewed
application-only maintenance action is required after the resulting evidence.
"""
import argparse
import base64
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import uuid

from healthdb import controller_image
from healthdb.build_guard import confine_build_writes, require_descendant_core_safety
from tools.ninja_response import keep_response_files
from healthdb.runtime_guard import protect_process
from healthdb.storage import data_root, require_nas_path
from tools.radar_build_public import child_environment, public_python, zero_swap
from tools.radar_compile_public import bounded_image, hash_file, read_json, save_json


def verify_public_tools(tools, manifest):
    if not isinstance(manifest, list) or not 1 <= len(manifest) <= 250000:
        raise ValueError('Complete public tool fingerprints are required')
    for row in manifest:
        relative = Path(row['path'])
        if relative.anchor or '..' in relative.parts:
            raise ValueError('Public tool fingerprint escaped its tree')
        path = tools / relative
        if 'symlink' in row:
            if not path.is_symlink() or os.readlink(path) != row['symlink']:
                raise ValueError('Public tool link changed')
        else:
            if path.is_symlink() or hash_file(path) != (row['size'], row['sha256']):
                raise ValueError('A public compiler dependency changed')


def copy_warmed_tree(source, destination, tools, manifest):
    """Copy only previously fingerprinted public dependencies, with NAS readback."""
    source = Path(source)
    if source.is_symlink() or not source.is_dir() or not source.is_relative_to(tools):
        raise ValueError('A warmed public dependency tree is required')
    records = {row['path']: row for row in manifest}
    if destination.exists():
        raise FileExistsError('Warmed dependency destination cannot be reused')
    require_nas_path(destination).mkdir(mode=0o700)
    files = 0
    for path in sorted(source.rglob('*')):
        if path.is_symlink():
            raise ValueError('Warmed dependencies cannot redirect outside their tree')
        relative = path.relative_to(source)
        target = require_nas_path(destination / relative)
        if path.is_dir():
            target.mkdir(mode=0o700)
        elif path.is_file():
            row = records.get(str(path.relative_to(tools)))
            if row is None or 'symlink' in row:
                raise ValueError('Warmed dependency lacks its completed-build fingerprint')
            expected = row['size'], row['sha256']
            if hash_file(path) != expected:
                raise ValueError('Warmed dependency changed before copying')
            with path.open('rb') as original, target.open('xb') as output:
                shutil.copyfileobj(original, output, 1048576)
                output.flush(); os.fsync(output.fileno())
            if hash_file(target) != expected:
                raise OSError('Warmed dependency NAS readback differs')
            files += 1
        else:
            raise ValueError('Warmed dependencies contain a special file')
    if not files:
        raise ValueError('Warmed dependency tree is empty')
    return files


def internet_sockets_denied():
    for family in (socket.AF_INET, socket.AF_INET6):
        for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
            try:
                descriptor = socket.socket(family, kind)
            except OSError as error:
                if error.errno not in (errno.EAFNOSUPPORT, errno.EACCES, errno.EPERM):
                    raise RuntimeError('Internet socket restriction is not proved') from error
            else:
                descriptor.close()
                raise RuntimeError('A private compiler could create an Internet socket')
    return True


def compile_command(arguments, environment, logfile, timeout=1800):
    with require_nas_path(logfile).open('xb') as output:
        result = subprocess.run(arguments, env=environment, cwd=require_nas_path(logfile.parent),
                                stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                                close_fds=True, timeout=timeout)
        output.flush(); os.fsync(output.fileno())
    if result.returncode:
        raise RuntimeError('The offline private compiler returned failure')


def private_environment(work, tools, python):
    environment = child_environment(work)
    environment.update(ESPHOME_ESP_IDF_PREFIX=str(tools / 'native-idf'),
                       ESPHOME_IDF_DEFAULT_TARGETS='esp32c6', PYTHONEXEPATH=python,
                       ESPHOME_DATA_DIR=str(work / 'data/esphome'),
                       IDF_CCACHE_ENABLE='0', ESPHOME_CCACHE_ENABLE='0',
                       CCACHE_DIR=str(work / 'cache/ccache'), UV_CACHE_DIR=str(work / 'cache/uv'),
                       CMAKE_BUILD_PARALLEL_LEVEL='4')
    return environment


def native_compile_command(python, config_path):
    source_root = Path(__file__).resolve().parents[1]
    bootstrap = ('import sys;sys.path.insert(0,' + repr(str(source_root)) + ');'
                 'from tools.radar_compile_private import native_compile;'
                 'raise SystemExit(native_compile(sys.argv[1]))')
    return [python, '-B', '-I', '-c', bootstrap, str(config_path)]


def native_compile(config_path):
    """Same native compile, retaining response files on NAS for CIFS semantics."""
    protect_process(); zero_swap(); require_descendant_core_safety(); internet_sockets_denied()
    config_path = require_nas_path(config_path)
    work = require_nas_path(config_path.parent.parent); run = require_nas_path(work.parent)
    if (config_path.name != 'device.yaml' or config_path.parent.name not in ('synthetic', 'real')
            or work.name != 'private'
            or run.parent != require_nas_path(data_root() / 'devices/mr60bha2/controller-builds/runs')):
        raise ValueError('Only the reviewed NAS native compile configuration is allowed')
    confine_build_writes(run, block_tcp=True)
    prior = read_json(run / 'public-result.json'); tools = Path(prior['public_tools_directory'])
    artifact = read_json(run / 'native-public-artifact.json')
    public_project = Path(artifact['app']).parents[1]
    if not public_project.is_relative_to(tools):
        raise ValueError('Public build cache escaped verified tools')
    cache = public_project / 'build/CMakeCache.txt'
    pins = {row['path']: row for row in read_json(run / 'public-tool-files.json')}
    def verify(path):
        if path.resolve(strict=True) != path or not path.is_relative_to(tools):
            raise ValueError('Pinned native tool escaped its public directory')
        pin = pins.get(str(path.relative_to(tools)))
        if pin is None or 'symlink' in pin or hash_file(path) != (pin['size'], pin['sha256']):
            raise ValueError('Pinned native tool fingerprint differs')
    verify(cache)
    matches = re.findall(r'^CMAKE_MAKE_PROGRAM:FILEPATH=(.+)$', cache.read_text(), re.MULTILINE)
    if len(matches) != 1: raise ValueError('Exactly one pinned Ninja is required')
    ninja = Path(matches[0]); verify(ninja)
    version = subprocess.run([str(ninja), '--version'], stdin=subprocess.DEVNULL,
                             capture_output=True, text=True, timeout=10)
    if version.returncode or version.stdout.strip() != '1.12.1':
        raise ValueError('The reviewed native Ninja version differs')
    import importlib.metadata
    import inspect
    from esphome.__main__ import run_esphome
    from esphome.espidf import toolchain
    if (importlib.metadata.version('esphome') != '2026.11.2'
            or list(inspect.signature(toolchain.run_build_tool).parameters)
               != ['cmd', 'cwd', 'env', 'filter_lines', 'progress', 'log_path']
            or list(inspect.signature(toolchain._run_ninja).parameters)
               != ['targets', 'verbose', 'jobs', 'progress', 'extra_env']):
        raise ValueError('Installed ESPHome native invocation API differs')
    with keep_response_files(toolchain, ninja) as evidence:
        result = run_esphome(['esphome', 'compile', str(config_path), '--skip-bootloader'])
    save_json(work / ('ninja-response-policy-' + uuid.uuid4().hex + '.json'), {
              **evidence, 'response_files_retained_on_nas': True, 'ninja_fingerprint_verified': True,
              'esphome_source_unchanged': True, 'hardware_contact': False})
    if not evidence['ninja_calls_modified']:
        raise RuntimeError('The exact pinned Ninja invocation was not observed')
    return 0 if result in (None, 0) else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run_directory')
    args = parser.parse_args(argv)
    zero_swap(); require_descendant_core_safety(); internet_sockets_denied()
    os.umask(0o077)
    run = require_nas_path(Path(args.run_directory))
    if run.parent != require_nas_path(data_root() / 'devices/mr60bha2/controller-builds/runs'):
        raise ValueError('The exact approved build run is required')
    public_result = read_json(run / 'public-result.json')
    warm = read_json(run / 'native-public-result.json')
    if (public_result['summary']['public_dependencies_ready'] is not True
            or not all(warm.get(name) is True for name in
                       ('public_compile_ready', 'binary_layout_identical', 'app_fits_preserved_slots',
                        'public_tool_files_hashed', 'synthetic_keys_only'))):
        raise ValueError('A verified synthetic build with complete dependency evidence is required')
    tools = Path(public_result['public_tools_directory'])
    python = public_python(tools)
    if not read_json(run / 'native-archive-manifest.json'):
        raise ValueError('Retained public framework/tool archives are required')
    tool_manifest = read_json(run / 'public-tool-files.json')
    verify_public_tools(tools, tool_manifest)
    work = require_nas_path(run / 'private')
    if work.exists(): raise FileExistsError('Private build evidence cannot be reused or replaced')
    work.mkdir(mode=0o700)
    confine_build_writes(run, block_tcp=True)
    # Prove the public tree is read-only before generating any real secret.
    probe = tools / ('private-readonly-probe-' + uuid.uuid4().hex)
    try:
        with probe.open('xb') as output: output.write(b'public synthetic probe')
    except PermissionError:
        pass
    else:
        probe.unlink()
        raise RuntimeError('Private build unexpectedly permits local public-tree writes')
    phase = 'inputs'
    try:
        compatibility_root = require_nas_path(data_root() / 'devices/mr60bha2/controller-compatibility')
        compatibility = require_nas_path(read_json(compatibility_root / 'latest.json')['directory'])
        if compatibility.parent != require_nas_path(compatibility_root / 'runs'):
            raise ValueError('Preservation evidence scope differs')
        if read_json(compatibility / 'result.json')['saved_preference_exact_98_bytes_and_crcs'] is not True:
            raise ValueError('Preserved station preference proof is required')
        partitions = require_nas_path(compatibility / 'preserve-partitions.csv').read_bytes()
        synthetic = require_nas_path(work / 'synthetic'); synthetic.mkdir(mode=0o700)
        require_nas_path(synthetic / 'preserve-partitions.csv').write_bytes(partitions)
        source_root = Path(__file__).resolve().parents[1]
        template = require_nas_path(source_root / 'devices/mr60bha2/esphome-2026.11.2-no-ota.yaml').read_text()
        if template.count('\nesphome:\n') != 1: raise ValueError('Reviewed template structure differs')
        config = template.replace('\nesphome:\n', '\nesphome:\n  build_path: '
                                  + json.dumps(str(work / 'project')) + '\n  compile_process_limit: 4\n', 1)
        config_path = require_nas_path(synthetic / 'device.yaml'); config_path.write_text(config)
        for name in ('home', 'tmp', 'cache', 'data', 'config'):
            require_nas_path(work / name).mkdir(mode=0o700)
        environment = private_environment(work, tools, python)
        public_artifact = read_json(run / 'native-public-artifact.json')
        public_project = Path(public_artifact['app']).parents[1]
        if not public_project.is_relative_to(tools):
            raise ValueError('Public dependency lock escaped its source tree')
        lock = public_project / 'dependencies.lock'
        if not lock.is_file(): raise ValueError('A warmed exact dependency lock is required')
        key_path = require_nas_path(synthetic / 'secrets.yaml')
        synthetic_raw = ('mr60bha2_api_noise_psk: '
                         + json.dumps(base64.b64encode(b'\xA5' * 32).decode()) + '\n'
                         + 'mr60bha2_fallback_ap_psk: "synthetic-public-build-only-password"\n').encode()
        with key_path.open('xb') as output:
            output.write(synthetic_raw); output.flush(); os.fsync(output.fileno())
        phase = 'offline_synthetic_generation'
        compile_command([python, '-B', '-I', '-m', 'esphome', 'compile', str(config_path), '--only-generate'],
                        environment, work / 'synthetic-generate.log', 300)
        project = require_nas_path(work / 'project')
        shutil.copyfile(lock, require_nas_path(project / 'dependencies.lock'))
        phase = 'warmed_dependencies'
        managed_count = copy_warmed_tree(public_project / 'managed_components',
                         require_nas_path(project / 'managed_components'), tools, tool_manifest)
        # Match the cache location used by the public build. Framework/toolchain
        # sources remain read-only in the verified prefix; project outputs are NAS.
        cache = require_nas_path(work / 'cache/warmed-public')
        cache_count = copy_warmed_tree(tools / 'public-native-cache', cache, tools, tool_manifest)
        environment.update(XDG_CACHE_HOME=str(cache), PIP_CACHE_DIR=str(cache),
                           UV_CACHE_DIR=str(cache / 'uv'))
        phase = 'offline_synthetic_compile'
        compile_command(native_compile_command(python, config_path),
                        environment, work / 'synthetic-compile.log')
        save_json(work / 'offline-readiness.json', {'synthetic_offline_compile_succeeded': True,
                  'managed_component_files_verified': managed_count, 'cache_files_verified': cache_count,
                  'internet_socket_creation_denied': True, 'real_keys_generated': False})
        real = require_nas_path(work / 'real'); real.mkdir(mode=0o700)
        require_nas_path(real / 'preserve-partitions.csv').write_bytes(partitions)
        config_path = require_nas_path(real / 'device.yaml'); config_path.write_text(config)
        phase = 'keys_on_nas'
        api_bytes = secrets.token_bytes(32)
        if not any(api_bytes): raise RuntimeError('A nonzero random API key is required')
        api_key = base64.b64encode(api_bytes).decode()
        ap_key = secrets.token_urlsafe(32)
        if api_key == ap_key: raise RuntimeError('Distinct API and fallback keys are required')
        save_json(real / 'keys.json', {'api_noise_psk': api_key, 'fallback_ap_psk': ap_key,
                  'generated_on_nas': True, 'synthetic': False})
        raw = ('mr60bha2_api_noise_psk: ' + json.dumps(api_key) + '\n'
               'mr60bha2_fallback_ap_psk: ' + json.dumps(ap_key) + '\n').encode()
        key_path = require_nas_path(real / 'secrets.yaml')
        with key_path.open('xb') as output:
            output.write(raw); output.flush(); os.fsync(output.fileno())
        if key_path.read_bytes() != raw: raise OSError('NAS secret readback differs')
        save_json(work / 'started.json', {'real_keys_on_nas': True, 'internet_socket_creation_denied': True,
                  'public_tools_readonly': True, 'private_outputs_nas_only': True,
                  'hardware_contact': False, 'flash_programmed': False})
        phase = 'generate'
        compile_command([python, '-B', '-I', '-m', 'esphome', 'compile', str(config_path), '--only-generate'],
                        environment, work / 'generate.log', 300)
        phase = 'offline_compile'
        compile_command(native_compile_command(python, config_path),
                        environment, work / 'compile.log')
        phase = 'verification'
        provenance = read_json(compatibility / 'provenance.json')
        backup = require_nas_path(provenance['backup'])
        original = bounded_image(backup / 'pass-1.flash.bin')
        image_receipt = read_json(backup / 'images.json')
        if (image_receipt.get('backup_verified') is not True
                or hashlib.sha256(original).hexdigest() != image_receipt['passes'][0]['sha256']):
            raise ValueError('The preserved original no longer matches its complete receipt')
        expected_table = original[0x8000:0x8000 + controller_image.TABLE_BYTES]
        build = require_nas_path(project / 'build')
        table_path = require_nas_path(build / 'partition_table/partition-table.bin')
        if table_path.stat().st_size != controller_image.TABLE_BYTES or table_path.read_bytes() != expected_table:
            raise ValueError('Private binary layout differs from the preserved original')
        app_name = Path(public_artifact['app']).name
        app = require_nas_path(build / app_name); app_bytes = bounded_image(app)
        simulated = bytearray(b'\xff' * len(original))
        simulated[0x8000:0x8000 + len(expected_table)] = expected_table
        layout = controller_image.partition_table(bytes(simulated))
        slots = [entry for entry in layout['entries'] if entry['type'] == 0]
        if not slots or len(app_bytes) > min(entry['size'] for entry in slots):
            raise ValueError('Private app exceeds the preserved application slots')
        slot = slots[0]; simulated[slot['offset']:slot['offset'] + len(app_bytes)] = app_bytes
        app_metadata = controller_image.app_description(bytes(simulated), slot)
        save_json(work / 'artifact.json', {'app': str(app), 'length': len(app_bytes),
                  'sha256': hashlib.sha256(app_bytes).hexdigest(), 'metadata': app_metadata,
                  'real_keys': True, 'flash_review_required': True})
        api_embedded, ap_embedded = api_bytes in app_bytes, ap_key.encode() in app_bytes
        save_json(work / 'result.json', {'private_compile_complete': True, 'binary_layout_identical': True,
                  'app_fits_preserved_slots': True, 'image_integrity_verified': True,
                  'api_key_bytes_present_in_image': api_embedded, 'ap_key_present_in_image': ap_embedded,
                  'ready_for_flash_review': api_embedded and ap_embedded,
                  'hardware_contact': False, 'flash_programmed': False})
        return 0
    except BaseException as error:
        save_json(work / 'failure.json', {'phase': phase, 'error_type': type(error).__name__,
                  'error': str(error), 'private_partial_outputs_retained': True,
                  'hardware_contact': False, 'flash_programmed': False})
        return 1


if __name__ == '__main__': raise SystemExit(main())
