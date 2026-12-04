"""Prepare pinned public ESPHome wheels on NAS; no compile, secrets or devices."""
import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import urllib.request
import uuid

from healthdb.build_guard import confine_build_writes, require_descendant_core_safety
from healthdb.runtime_guard import protect_process
from healthdb.storage import require_nas_path

VERSION = '2026.11.2'
WHEEL_SHA256 = '0514b5c5a275b88a230c4a216271cd7b4ad2d2150a3f9c2574bb01c1903b10ed'
SETUPTOOLS = 'setuptools-84.2.1-py3-none-any.whl'
SETUPTOOLS_SHA256 = 'ca140b45d5325a9478f880e351484f62fef15f336462e449ca0c03c873d589c2'
ESPTOOL_SOURCE = 'esptool-5.6.0.tar.gz'
ESPTOOL_SHA256 = '86c7249e9cc3a824e032ede9ba20abad057a2c49e231418cc4f02b177bb36f42'
ESPTOOL_URL = ('https://files.pythonhosted.org/packages/96/4c/'
               'a949409e527b87f863f237cea9f997d25644607f799293a3d247f1b40e67/' + ESPTOOL_SOURCE)
CRCMOD_SOURCE = 'crcmod-1.7.tar.gz'
CRCMOD_SHA256 = 'dc7051a0db5f2bd48665a990d3ec1cc305a466a77358ca4492826f41f283601e'
CRCMOD_URL = ('https://files.pythonhosted.org/packages/6b/b0/'
              'e595ce2a2527e169c3bcd6c33d2473c1918e0b7f6826a043ca1245dd4e5b/' + CRCMOD_SOURCE)
OUTPUTS = ('home', 'tmp', 'cache', 'data', 'config', 'wheels', 'bootstrap', 'sources',
           'public-progress.json', 'public-result.json', 'wheel-manifest.json',
           'public-archive-manifest.json', 'public-built-wheel.json', 'bootstrap-download.log',
           'bootstrap-install.log', 'esptool-wheel.log', 'installed-packages.json',
           'inventory-stderr.log', 'venv.log', 'download.log', 'install.log')


def zero_swap():
    if not sys.platform.startswith('linux') or os.geteuid() == 0 or not protect_process():
        raise RuntimeError('An ordinary protected Linux process is required')
    relative = next(line.split(':', 2)[2] for line in Path('/proc/self/cgroup').read_text().splitlines()
                    if line.startswith('0::'))
    root = Path('/sys/fs/cgroup')
    group = (root / relative.lstrip('/')).resolve(strict=True)
    if not group.is_relative_to(root) or any((group / name).read_text().strip() != '0'
                                           for name in ('memory.swap.max', 'memory.swap.current')):
        raise RuntimeError('A zero-swap cgroup is required')


def fresh_public_tools(requested=None):
    import pwd
    home = Path(pwd.getpwuid(os.geteuid()).pw_dir)
    parent = home / '.venvs'
    if home.parent != Path('/home') or home.resolve(strict=True) != home:
        raise ValueError('An ordinary local home is required')
    parent.mkdir(mode=0o700, exist_ok=True)
    if parent.resolve(strict=True) != parent or parent.stat().st_uid != os.geteuid():
        raise ValueError('The public environment parent requires review')
    target = Path(requested) if requested else parent / f'health-esphome-{VERSION}-{uuid.uuid4().hex}'
    if (target.parent != parent or not re.fullmatch(r'health-esphome-2026\.11\.2-[a-f0-9]{32}', target.name)
            or target.exists() or target.is_symlink()):
        raise ValueError('A fresh public compiler environment is required')
    target.mkdir(mode=0o700)
    return target


def public_python(tools):
    python = tools / 'bin/python'
    if (python.resolve(strict=True) != python or not python.is_file()
            or python.stat().st_uid != os.geteuid()):
        raise ValueError('The copied public interpreter requires review')
    return str(python)


def child_environment(run):
    return {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8',
            'HOME': str(run / 'home'), 'TMPDIR': str(run / 'tmp'),
            'TMP': str(run / 'tmp'), 'TEMP': str(run / 'tmp'),
            'XDG_CACHE_HOME': str(run / 'cache'), 'XDG_DATA_HOME': str(run / 'data'),
            'XDG_CONFIG_HOME': str(run / 'config'), 'PIP_CACHE_DIR': str(run / 'cache' / 'pip'),
            'PIP_CONFIG_FILE': '/dev/null', 'PIP_NO_INPUT': '1',
            'PIP_QUIET': '1', 'PIP_PROGRESS_BAR': 'off',
            'PIP_DISABLE_PIP_VERSION_CHECK': '1', 'PYTHONNOUSERSITE': '1',
            'PYTHONDONTWRITEBYTECODE': '1'}


def save_json(path, value, *, exclusive=False):
    with require_nas_path(path).open('x' if exclusive else 'w', encoding='utf-8') as output:
        json.dump(value, output, sort_keys=True, indent=2)
        output.write('\n')
        output.flush()
        os.fsync(output.fileno())


def command(run, environment, arguments, logfile, timeout, *, stderr_name=None):
    with ExitStack() as stack:
        output = stack.enter_context(require_nas_path(run / logfile).open('xb'))
        errors = (stack.enter_context(require_nas_path(run / stderr_name).open('xb'))
                  if stderr_name else subprocess.STDOUT)
        try:
            result = subprocess.run(arguments, cwd=require_nas_path(run), env=environment,
                                    stdin=subprocess.DEVNULL, stdout=output, stderr=errors,
                                    close_fds=True, check=False, timeout=timeout)
        finally:
            output.flush()
            os.fsync(output.fileno())
            if stderr_name:
                errors.flush()
                os.fsync(errors.fileno())
    require_nas_path(run / logfile)
    if result.returncode:
        raise RuntimeError('Public dependency subprocess failed')


def file_entry(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError('An ordinary archive file is required')
    path = require_nas_path(path)
    size = path.stat().st_size
    if not 0 < size <= 512 * 1024**2:
        raise ValueError('Archive size is outside the preparation bound')
    digest, count = hashlib.sha256(), 0
    with path.open('rb') as source:
        for chunk in iter(lambda: source.read(1024**2), b''):
            count += len(chunk)
            if count > size:
                raise ValueError('Archive changed while hashing')
            digest.update(chunk)
    if count != size or path.stat().st_size != size:
        raise ValueError('Archive changed while hashing')
    return {'filename': path.name, 'size': size, 'sha256': digest.hexdigest()}


def fetch_esptool(directory):
    """Only this pinned source archive; no pip metadata/build hooks before hashing."""
    return fetch_source(directory, ESPTOOL_SOURCE, ESPTOOL_URL, 532408, ESPTOOL_SHA256)


def fetch_crcmod(directory):
    """The checksum helper is also source-only on Linux; retain its exact release."""
    return fetch_source(directory, CRCMOD_SOURCE, CRCMOD_URL, 89670, CRCMOD_SHA256)


def fetch_source(directory, filename, url, expected_size, expected_hash):
    target = require_nas_path(directory / filename)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=60) as response, target.open('xb') as output:
        if response.geturl() != url:
            raise ValueError('Source archive URL changed')
        count = 0
        while chunk := response.read(65536):
            count += len(chunk)
            if count > expected_size:
                raise ValueError('Source archive exceeds its pinned size')
            require_nas_path(target)
            output.write(chunk)
        output.flush()
        os.fsync(output.fileno())
    entry = file_entry(target)
    if entry['size'] != expected_size or entry['sha256'] != expected_hash:
        raise ValueError('The pinned public source archive does not match')
    return dict(entry, source_url=url)


def wheel_manifest(directory, expected_hash):
    entries, total, compiler = [], 0, False
    files = sorted(require_nas_path(directory).iterdir())
    if not 1 <= len(files) <= 256:
        raise ValueError('Wheel count is outside the preparation bound')
    for wheel in files:
        if wheel.is_symlink() or not wheel.is_file() or wheel.suffix != '.whl':
            raise ValueError('Only ordinary wheel files are allowed')
        entry = file_entry(wheel)
        total += entry['size']
        if total > 1024**3:
            raise ValueError('Wheel size is outside the preparation bound')
        if wheel.name == f'esphome-{VERSION}-py3-none-any.whl':
            if entry['sha256'] != expected_hash:
                raise ValueError('The pinned ESPHome wheel hash does not match')
            compiler = True
        entries.append(entry)
    if not compiler:
        raise ValueError('The pinned ESPHome wheel is missing')
    return {'schema': 'mr60bha2-public-wheels-v1', 'esphome': VERSION, 'wheels': entries}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run_directory')
    parser.add_argument('--public-tools-directory')
    args = parser.parse_args(argv)
    summary = {'public_dependencies_ready': False, 'swap_guarded': False,
               'descendant_core_safe': False, 'filesystem_writes_confined': False,
               'details_saved_on_nas': False}
    run, tools, phase = None, None, 'guard'
    try:
        zero_swap()
        summary['swap_guarded'] = True
        if not (3, 12) <= sys.version_info[:2] < (3, 16):
            raise RuntimeError('The pinned compiler requires supported Python 3.12 or newer')
        os.umask(0o077)
        requested = Path(args.run_directory)
        run = require_nas_path(requested)
        if (not requested.is_absolute() or run != requested or not run.is_dir()
                or any((run / name).exists() or (run / name).is_symlink() for name in OUTPUTS)):
            run = None
            raise ValueError('A fresh exact NAS build run is required')
        try:
            core_mode = require_descendant_core_safety()
            summary['descendant_core_safe'] = True
        except RuntimeError:
            core_mode = 'unsafe_for_private_descendants'
        tools = fresh_public_tools(args.public_tools_directory)
        confine_build_writes(run, public_tools_directory=tools)
        summary['filesystem_writes_confined'] = True
        pins = json.loads(require_nas_path(run / 'public-current-source-pins.json').read_text())
        if pins['esphome']['package_version'] != VERSION or pins['esphome']['wheel_sha256'] != WHEEL_SHA256:
            raise ValueError('The approved public source pins are required')
        for name in ('home', 'tmp', 'cache', 'data', 'config', 'wheels', 'bootstrap', 'sources'):
            require_nas_path(run / name).mkdir(mode=0o700)
        # CPython creates lib64->lib even with --copies unless lib64 exists.
        (tools / 'lib64').mkdir(mode=0o700)
        environment = child_environment(run)
        public_temp, public_cache = tools / 'public-package-tmp', tools / 'public-package-cache'
        public_temp.mkdir(mode=0o700); public_cache.mkdir(mode=0o700)
        environment.update(TMPDIR=str(public_temp), TMP=str(public_temp), TEMP=str(public_temp),
                           PIP_CACHE_DIR=str(public_cache), XDG_CACHE_HOME=str(public_cache))
        for phase, arguments, logfile, timeout in (
            ('venv', [sys.executable, '-B', '-I', '-m', 'venv', '--copies', str(tools)], 'venv.log', 120),
            ('bootstrap-download', [str(tools / 'bin/python'), '-B', '-I', '-m', 'pip', 'download',
                          '--only-binary=:all:', '--no-cache-dir', '--index-url', 'https://pypi.org/simple',
                          '--no-deps', '--dest', str(run / 'bootstrap'), 'setuptools==84.2.1'],
             'bootstrap-download.log', 300)):
            save_json(run / 'public-progress.json', {'phase': phase, 'core_policy': core_mode,
                      'public_tools_directory': str(tools)})
            if phase == 'bootstrap-download':
                public_python(tools)
            command(run, environment, arguments, logfile, timeout)
        phase = 'archive-manifest'
        save_json(run / 'public-progress.json', {'phase': phase})
        bootstrap = file_entry(run / 'bootstrap' / SETUPTOOLS)
        if bootstrap['sha256'] != SETUPTOOLS_SHA256 or len(list((run / 'bootstrap').iterdir())) != 1:
            raise ValueError('The pinned public build backend does not match')
        source_archives = [fetch_esptool(run / 'sources'), fetch_crcmod(run / 'sources')]
        save_json(run / 'public-archive-manifest.json', {'archives': [bootstrap, *source_archives]}, exclusive=True)
        python = public_python(tools)
        phase = 'bootstrap-install'
        save_json(run / 'public-progress.json', {'phase': phase})
        command(run, environment, [python, '-B', '-I', '-m', 'pip', 'install', '--no-index',
                '--no-deps', '--no-cache-dir', str(run / 'bootstrap' / SETUPTOOLS)], 'bootstrap-install.log', 120)
        phase = 'public-wheel-build'
        save_json(run / 'public-progress.json', {'phase': phase})
        # These temporary files contain only pinned public package source/code,
        # never a device configuration or keys. Avoid CIFS small-file overhead.
        package_environment = dict(environment, TMPDIR=str(public_temp), TMP=str(public_temp),
                                   TEMP=str(public_temp))
        command(run, package_environment, [python, '-B', '-I', '-m', 'pip', 'wheel', '--no-index',
                '--no-deps', '--no-build-isolation', '--no-cache-dir', '--wheel-dir', str(run / 'wheels'),
                str(run / 'sources' / ESPTOOL_SOURCE), str(run / 'sources' / CRCMOD_SOURCE)],
                'esptool-wheel.log', 300)
        built = list(require_nas_path(run / 'wheels').iterdir())
        if (len(built) != 2 or not any(x.name == 'esptool-5.6.0-py3-none-any.whl' for x in built)
                or not any(x.name.startswith('crcmod-1.7-') and x.suffix == '.whl' for x in built)):
            raise ValueError('Exactly the two reviewed public source wheels are required')
        save_json(run / 'public-built-wheel.json', {'wheels': [file_entry(x) for x in built],
                  'source_sha256': [ESPTOOL_SHA256, CRCMOD_SHA256],
                  'backend_sha256': SETUPTOOLS_SHA256}, exclusive=True)
        phase = 'download'
        save_json(run / 'public-progress.json', {'phase': phase})
        resolver_wheels = tools / 'public-resolver-wheels'
        resolver_wheels.mkdir(mode=0o700)
        for item in built:
            shutil.copyfile(require_nas_path(item), resolver_wheels / item.name)
        command(run, environment, [python, '-B', '-I', '-m', 'pip', 'download', '--only-binary=:all:',
                '--no-cache-dir', '--index-url', 'https://pypi.org/simple', '--find-links', str(resolver_wheels),
                '--dest', str(resolver_wheels), f'esphome=={VERSION}'], 'download.log', 1800)
        # Public resolver extraction/indexing stays local. Permanent originals
        # are copied, flushed and verified on NAS before installation/readiness.
        for item in sorted(resolver_wheels.iterdir()):
            if item.is_symlink() or item.suffix != '.whl' or not item.is_file():
                raise ValueError('Only resolved public wheels may be retained')
            target = require_nas_path(run / 'wheels' / item.name)
            if not target.exists():
                with item.open('rb') as source, target.open('xb') as output:
                    shutil.copyfileobj(source, output, 1048576)
                    output.flush(); os.fsync(output.fileno())
            local_digest = hashlib.sha256(item.read_bytes()).hexdigest()
            if file_entry(target)['sha256'] != local_digest:
                raise OSError('Resolved public wheel differs from its NAS original')
        phase = 'manifest'
        manifest = wheel_manifest(run / 'wheels', pins['esphome']['wheel_sha256'])
        save_json(run / 'wheel-manifest.json', manifest, exclusive=True)
        phase = 'install'
        save_json(run / 'public-progress.json', {'phase': phase, 'wheel_count': len(manifest['wheels'])})
        python = public_python(tools)
        command(run, environment, [python, '-B', '-I', '-m', 'pip', 'install', '--no-index',
                '--find-links', str(resolver_wheels), '--no-cache-dir', f'esphome=={VERSION}'], 'install.log', 600)
        phase = 'inventory'
        command(run, environment, [python, '-B', '-I', '-m', 'pip', 'list', '--format=json'],
                'installed-packages.json', 60, stderr_name='inventory-stderr.log')
        summary['public_dependencies_ready'] = True
        phase = 'ready'
    except BaseException as error:
        failure = {'phase': phase, 'error_type': type(error).__name__}
    else:
        failure = None
    if run is not None:
        try:
            receipt = dict(summary, details_saved_on_nas=True)
            save_json(run / 'public-result.json', {'phase': phase, 'summary': receipt, 'failure': failure,
                      'public_tools_directory': str(tools) if tools else None}, exclusive=True)
            summary['details_saved_on_nas'] = True
        except BaseException:
            summary['public_dependencies_ready'] = False
    print(json.dumps(summary, sort_keys=True))
    return 0 if summary['public_dependencies_ready'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
