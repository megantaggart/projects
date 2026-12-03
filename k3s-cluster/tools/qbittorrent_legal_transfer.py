"""Bounded official-Ubuntu transfer, with API secrets confined to maintenance.

Host helpers touch only a new NAS test directory's metadata. The API entrypoint
runs in the intended maintenance container, never exporting its password/cookie.
Its operational JSON must be captured privately on NAS by the host controller.
"""
from __future__ import annotations

import base64
import ctypes
import hashlib
import http.cookiejar
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys
import time
import uuid
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, HTTPCookieProcessor, ProxyHandler, Request, build_opener


OFFICIAL_TORRENT = 'https://releases.ubuntu.com/releases/26.04/ubuntu-26.04-desktop-amd64.iso.torrent'
MAX_METADATA = 2 * 1024 * 1024
MAX_BYTES = 16 * 1024 * 1024
RATE = 64 * 1024
MAX_SECONDS = 120
MIN_FREE = 256 * 1024 * 1024


class ProbeRefused(RuntimeError):
    """A fixed nonsecret reason for refusing before any application mutation."""
    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)


def network_fd(fd):
    mount = next(line.split()[1] for line in Path('/proc/self/fdinfo/' + str(fd)).read_text().splitlines() if line.startswith('mnt_id:'))
    for line in Path('/proc/self/mountinfo').read_text().splitlines():
        if line.split()[0] == mount:
            filesystem = line.partition(' - ')[2].split()[0]
            if filesystem in {'cifs', 'nfs', 'nfs4'}:
                return filesystem
            break
    raise RuntimeError('Transfer verification requires the actual NAS filesystem')


def identity(identifier, torrent_hash):
    if not re.fullmatch(r'[a-f0-9]{32}', identifier) or not re.fullmatch(r'[a-f0-9]{40}', torrent_hash):
        raise ValueError('One exact verification identity is required')
    name = '.homelab-verification-' + identifier
    return {'id': identifier, 'name': name, 'save_path': '/downloads/' + name,
            'tag': 'homelab-verification-' + identifier, 'torrent_hash': torrent_hash}


def prepare_directory(download_root, identifier, *, uid, gid):
    root = Path(download_root)
    if not root.is_absolute() or root.resolve(strict=True) != root or root.is_symlink():
        raise ValueError('Approved download root must be absolute and nonsymlink')
    name = identity(identifier, '0' * 40)['name']
    descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        filesystem = network_fd(descriptor)
        space = os.fstatvfs(descriptor)
        free = space.f_bavail * space.f_frsize
        if free < MIN_FREE:
            raise RuntimeError('Insufficient NAS free space for the bounded transfer')
        os.mkdir(name, mode=0o700, dir_fd=descriptor)
        child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
        try:
            assert network_fd(child) == filesystem
            info = os.fstat(child)
            if info.st_uid != uid or info.st_gid != gid:
                os.fchown(child, uid, gid)
            info = os.fstat(child)
            return {'download_root': str(root), 'name': name, 'id': identifier, 'filesystem': filesystem,
                    'device': info.st_dev, 'inode': info.st_ino, 'free_bytes_before': free,
                    'save_path': '/downloads/' + name}
        except BaseException:
            # No API has received it yet. Refuse to remove a replacement name;
            # this is a cooperative identity recheck, not compare-and-delete.
            try:
                opened = os.fstat(child)
                if not os.listdir(child):
                    network_fd(descriptor); network_fd(child)
                    current = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
                    if (stat.S_ISDIR(current.st_mode)
                            and (current.st_dev, current.st_ino) == (opened.st_dev, opened.st_ino)):
                        os.rmdir(name, dir_fd=descriptor)
            except OSError:
                pass  # Leave an empty directory rather than delete uncertain data.
            raise
        finally:
            os.close(child)
    finally:
        os.close(descriptor)


def directory_metadata(prepared, *, remove_empty=False):
    root = os.open(prepared['download_root'], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        network_fd(root)
        try:
            child = os.open(prepared['name'], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root)
        except FileNotFoundError:
            return {'exists': False, 'files': 0, 'allocated_bytes': 0, 'removed_or_absent': True}
        try:
            network_fd(child); info = os.fstat(child)
            if (info.st_dev, info.st_ino) != (prepared['device'], prepared['inode']):
                raise RuntimeError('Verification directory identity changed')
            files = 0; allocated = 0
            def inspect(fd, depth=0):
                nonlocal files, allocated
                if depth > 8:
                    raise RuntimeError('Unexpected nested verification content')
                for item in os.scandir(fd):
                    details = item.stat(follow_symlinks=False)
                    if stat.S_ISREG(details.st_mode):
                        files += 1; allocated += details.st_blocks * 512
                        if files > 100:
                            raise RuntimeError('Unexpected verification file count')
                    elif stat.S_ISDIR(details.st_mode):
                        nested = os.open(item.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                        try: network_fd(nested); inspect(nested, depth + 1)
                        finally: os.close(nested)
                    else:
                        raise RuntimeError('Unexpected verification special file')
            inspect(child)
            empty = not os.listdir(child)
            removed = False
            if remove_empty and empty:
                network_fd(root); network_fd(child)
                try:
                    current = os.stat(prepared['name'], dir_fd=root, follow_symlinks=False)
                except FileNotFoundError:
                    removed = True
                else:
                    if (not stat.S_ISDIR(current.st_mode)
                            or (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino)):
                        raise RuntimeError('Refusing to remove a replacement verification directory')
                    # Keep the original child FD through this final nofollow
                    # check/rmdir. All writers must cooperate with cleanup.
                    os.rmdir(prepared['name'], dir_fd=root); removed = True
        finally:
            os.close(child)
        return {'exists': True, 'files': files, 'allocated_bytes': allocated,
                'removed_or_absent': removed}
    finally:
        os.close(root)


def torrent_info_hash(data):
    if not isinstance(data, bytes) or not 0 < len(data) <= MAX_METADATA:
        raise ValueError('Bounded torrent metadata required')
    span = None
    def parse(index, depth=0):
        nonlocal span
        if depth > 64 or index >= len(data): raise ValueError('Invalid torrent metadata')
        token = data[index:index + 1]
        if token == b'i':
            end = data.index(b'e', index); return int(data[index + 1:end]), end + 1
        if token in {b'l', b'd'}:
            result = [] if token == b'l' else {}; cursor = index + 1
            while data[cursor:cursor + 1] != b'e':
                key, cursor = parse(cursor, depth + 1)
                if token == b'l': result.append(key); continue
                if not isinstance(key, bytes) or key in result: raise ValueError('Invalid dictionary key')
                start = cursor; value, cursor = parse(cursor, depth + 1); result[key] = value
                if depth == 0 and key == b'info': span = (start, cursor)
            return result, cursor + 1
        colon = data.index(b':', index); length = int(data[index:colon]); start = colon + 1
        if length < 0 or start + length > len(data): raise ValueError('Invalid byte string')
        return data[start:start + length], start + length
    document, end = parse(0)
    if end != len(data) or not isinstance(document, dict) or span is None or not isinstance(document.get(b'info'), dict) or b'pieces' not in document[b'info']:
        raise ValueError('Expected one v1-compatible torrent info dictionary')
    info = document[b'info']; name = info.get(b'name')
    if (not isinstance(name, bytes) or not re.fullmatch(rb'[A-Za-z0-9][A-Za-z0-9_. -]{0,200}', name)
            or name in {b'.', b'..'} or b'files' in info or type(info.get(b'length')) is not int or info[b'length'] <= 0
            or type(info.get(b'piece length')) is not int or not 0 < info[b'piece length'] <= MAX_BYTES
            or not isinstance(info[b'pieces'], bytes) or not info[b'pieces'] or len(info[b'pieces']) % 20):
        raise ValueError('Verification requires safe single-file bounded-piece metadata')
    return hashlib.sha1(data[span[0]:span[1]]).hexdigest()


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_args): return None


def fetch_official_metadata():
    opener = build_opener(ProxyHandler({}), NoRedirect())
    with opener.open(Request(OFFICIAL_TORRENT), timeout=20) as response:
        if response.status != 200: raise RuntimeError('Official torrent metadata unavailable')
        data = response.read(MAX_METADATA + 1)
    torrent_info_hash(data)
    return data


def protect_api_process():
    import resource
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    libc = ctypes.CDLL(None)
    if libc.prctl(4, 0, 0, 0, 0) != 0 or libc.prctl(3, 0, 0, 0, 0) != 0:
        raise RuntimeError('Transfer API context must be non-dumpable')
    if (os.getuid() == 0 or Path('/sys/fs/cgroup/memory.swap.max').read_text().strip() != '0'
            or Path('/sys/fs/cgroup/memory.swap.current').read_text().strip() != '0'):
        raise RuntimeError('Use the intended nonroot maintenance context with zero swap')
    if resource.getrlimit(resource.RLIMIT_CORE) != (0, 0): raise RuntimeError('Core limit was not applied')
    return {'dumpable': 0, 'core_soft': 0, 'core_hard': 0, 'swap_max': '0', 'swap_current': '0'}


class API:
    def __init__(self, port):
        if type(port) is not int or not 1024 <= port <= 65535: raise ValueError('Invalid local API port')
        self.base = 'http://127.0.0.1:' + str(port)
        self.headers = {'Referer': self.base, 'Origin': self.base}
        self.opener = build_opener(ProxyHandler({}), NoRedirect(), HTTPCookieProcessor(http.cookiejar.CookieJar()))
        password = Path(os.environ['QB_PASSWORD_FILE']).read_text().strip()
        body = urlencode({'username': os.environ['QB_USERNAME'], 'password': password}).encode()
        with self.opener.open(Request(self.base + '/api/v2/auth/login', data=body, headers=self.headers), timeout=10) as response:
            reply = response.read(1024)
            if not ((response.status == 204 and not reply) or (response.status == 200 and reply.strip() == b'Ok.')):
                raise RuntimeError('Normal local API login was not accepted')
        del password, body

    def document(self, path):
        with self.opener.open(Request(self.base + path, headers=self.headers), timeout=10) as response:
            data = response.read(16 * 1024 * 1024 + 1)
            if response.status != 200 or len(data) > 16 * 1024 * 1024: raise RuntimeError('Bounded local API response required')
            return json.loads(data)

    def post(self, path, values):
        with self.opener.open(Request(self.base + path, data=urlencode(values).encode(), headers=self.headers), timeout=10) as response:
            if response.status not in {200, 204}: raise RuntimeError('Local API action was not accepted')
            response.read(1024)

    def add(self, metadata, test):
        boundary = 'homelab' + uuid.uuid4().hex
        # qBittorrent 5.2's AddTorrentParams explicitly overrides its global
        # temporary folder when autoTMM=false/useDownloadPath=true. Keep both
        # incomplete and complete content inside this one owned NAS directory.
        fields = {'savepath': test['save_path'], 'downloadPath': test['save_path'], 'useDownloadPath': 'true',
                  'tags': test['tag'], 'paused': 'true', 'stopped': 'true', 'root_folder': 'false',
                  'autoTMM': 'false', 'dlLimit': str(RATE), 'upLimit': str(RATE), 'sequentialDownload': 'true',
                  'firstLastPiecePrio': 'false', 'skip_checking': 'false'}
        chunks = []
        for key, value in fields.items():
            chunks.append(('--' + boundary + '\r\nContent-Disposition: form-data; name="' + key + '"\r\n\r\n' + value + '\r\n').encode())
        chunks.extend([('--' + boundary + '\r\nContent-Disposition: form-data; name="torrents"; filename="verification.torrent"\r\nContent-Type: application/x-bittorrent\r\n\r\n').encode(), metadata,
                       ('\r\n--' + boundary + '--\r\n').encode()])
        with self.opener.open(Request(self.base + '/api/v2/torrents/add', data=b''.join(chunks),
                headers={**self.headers, 'Content-Type': 'multipart/form-data; boundary=' + boundary}), timeout=15) as response:
            if response.status not in {200, 202, 204}: raise RuntimeError('Stopped verification torrent not accepted')
            response.read(4096)


def queue_fingerprint(items):
    records = sorted(({key: item.get(key) for key in ('hash', 'save_path', 'size', 'category')} for item in items), key=lambda item: item['hash'])
    return hashlib.sha256(json.dumps(records, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def matching_item(items, test):
    matches = [item for item in items if item.get('hash') == test['torrent_hash']]
    if not matches: return None
    if (len(matches) != 1 or str(matches[0].get('save_path', '')).rstrip('/') != test['save_path']
            or str(matches[0].get('download_path', '')).rstrip('/') != test['save_path']
            or test['tag'] not in {tag.strip() for tag in matches[0].get('tags', '').split(',')}):
        raise RuntimeError('Refusing to modify a torrent outside the exact verification path/tag')
    content = matches[0].get('content_path')
    if content and (PurePosixPath(content).parent != PurePosixPath(test['save_path'])
                    or '..' in PurePosixPath(content).parts):
        raise RuntimeError('Verification content escaped its exact directory')
    return matches[0]


def cleanup(api, test, *, sleep=time.sleep, observed=None):
    item = matching_item(api.document('/api/v2/torrents/info'), test)
    if item is not None:
        api.post('/api/v2/torrents/stop', {'hashes': test['torrent_hash']})
        for _ in range(10):
            current = matching_item(api.document('/api/v2/torrents/info'), test)
            if current is None or current.get('state') in {'pausedDL', 'stoppedDL', 'pausedUP', 'stoppedUP'}: break
            sleep(1)
        # An I/O-error state can remain "error" after stop. Once ownership is
        # revalidated, deleting this exact test item is safer than leaving it.
        if current is not None:
            if observed is not None:
                observed['received_bytes'] = max(observed.get('received_bytes', 0), int(current.get('downloaded', 0)), int(current.get('downloaded_session', 0)))
            # Give the host's metadata-only observer a stable flushed-file view.
            sleep(2)
            current = matching_item(api.document('/api/v2/torrents/info'), test)
        if current is not None:
            api.post('/api/v2/torrents/delete', {'hashes': test['torrent_hash'], 'deleteFiles': 'true'})
    for _ in range(15):
        remaining = api.document('/api/v2/torrents/info')
        if not any(item.get('hash') == test['torrent_hash'] for item in remaining): break
        sleep(1)
    else: raise RuntimeError('Verification torrent cleanup has not completed')
    if not any(test['tag'] in {tag.strip() for tag in item.get('tags', '').split(',')} for item in remaining):
        api.post('/api/v2/torrents/deleteTags', {'tags': test['tag']})
    return remaining


def transfer(api, request, *, clock=time.monotonic, sleep=time.sleep):
    test = identity(request['id'], request['torrent_hash'])
    if request['save_path'] != test['save_path'] or request.get('nas_directory_prepared') is not True:
        raise ValueError('Exact host-prepared NAS directory is required')
    metadata = base64.b64decode(request['metadata_b64'], validate=True)
    if torrent_info_hash(metadata) != test['torrent_hash']: raise ValueError('Torrent metadata identity mismatch')
    before = api.document('/api/v2/torrents/info')
    if any(item.get('hash') == test['torrent_hash'] for item in before):
        raise ProbeRefused('verification_torrent_already_queued')
    preferences = api.document('/api/v2/app/preferences')
    if preferences.get('preallocate_all') is not False:
        raise ProbeRefused('preallocation_not_disabled')
    if (preferences.get('export_dir') or preferences.get('export_dir_fin')
            or preferences.get('torrent_files_backup_enabled') is True
            or preferences.get('torrent_files_finished_backup_dir_enabled') is True):
        raise ProbeRefused('torrent_metadata_export_enabled')
    if any('autorun' in key and value is True for key, value in preferences.items()):
        raise ProbeRefused('torrent_autorun_enabled')
    result = {'verified_pieces': 0, 'received_bytes': 0, 'queue_before_fingerprint': queue_fingerprint(before),
              'rate_limit_bytes_per_second': RATE, 'maximum_seconds': MAX_SECONDS, 'maximum_bytes': MAX_BYTES,
              'preallocation_disabled': True, 'per_torrent_incomplete_path_confined': True,
              'api_cleanup_complete': False}
    added = False
    try:
        # Mark the attempt before the POST: a timeout may still mean the add ran.
        added = True; api.add(metadata, test)
        for _ in range(15):
            item = matching_item(api.document('/api/v2/torrents/info'), test)
            if item and item.get('state') in {'pausedDL', 'stoppedDL'}: break
            sleep(1)
        else: raise RuntimeError('Verification torrent was not confirmed stopped')
        api.post('/api/v2/torrents/setDownloadLimit', {'hashes': test['torrent_hash'], 'limit': RATE})
        api.post('/api/v2/torrents/setUploadLimit', {'hashes': test['torrent_hash'], 'limit': RATE})
        item = matching_item(api.document('/api/v2/torrents/info'), test)
        if item is None or item.get('dl_limit') != RATE: raise RuntimeError('Per-torrent rate bound was not applied')
        api.post('/api/v2/torrents/start', {'hashes': test['torrent_hash']})
        started = clock()
        while clock() - started <= MAX_SECONDS:
            item = matching_item(api.document('/api/v2/torrents/info'), test)
            if item is None: raise RuntimeError('Verification torrent disappeared')
            received = max(int(item.get('downloaded', 0)), int(item.get('downloaded_session', 0)))
            result['received_bytes'] = max(result['received_bytes'], received)
            if received >= MAX_BYTES: raise RuntimeError('Transfer exceeded its byte budget')
            pieces = api.document('/api/v2/torrents/pieceStates?' + urlencode({'hash': test['torrent_hash']}))
            if not isinstance(pieces, list) or any(type(value) is not int or value not in {0, 1, 2} for value in pieces):
                raise RuntimeError('Invalid piece verification response')
            result['verified_pieces'] = sum(value == 2 for value in pieces)
            if received > 0 and result['verified_pieces'] > 0: break
            sleep(1)
        result['elapsed_seconds'] = round(clock() - started, 3)
    except Exception as error:
        result['error_type'] = type(error).__name__
    finally:
        if added:
            try:
                after = cleanup(api, test, sleep=sleep, observed=result); result['api_cleanup_complete'] = True
                result['queue_after_fingerprint'] = queue_fingerprint(after)
                result['queue_unchanged'] = result['queue_before_fingerprint'] == result['queue_after_fingerprint']
            except Exception as error:
                result['cleanup_error_type'] = type(error).__name__
    result['accepted'] = (not result.get('error_type') and 0 < result['received_bytes'] < MAX_BYTES and result['verified_pieces'] > 0
                          and result['api_cleanup_complete'] and result.get('queue_unchanged') is True)
    return result


def main():
    protection = protect_api_process()  # before settings, request data, password or cookies
    request = json.load(sys.stdin)
    api = API(request['port'])
    if request.get('mode') == 'cleanup':
        test = identity(request['id'], request['torrent_hash'])
        if request['save_path'] != test['save_path']: raise ValueError('Invalid cleanup path')
        cleanup(api, test); result = {'api_cleanup_complete': True, 'accepted': True}
    else:
        try:
            result = transfer(api, request)
        except ProbeRefused as error:
            result = {'accepted': False, 'refusal_reason': error.reason,
                      'api_cleanup_complete': True, 'no_application_mutations': True}
    result['process_protection'] = protection
    print(json.dumps(result))
    if not result.get('accepted'): raise SystemExit(2)


if __name__ == '__main__': main()
