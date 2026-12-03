"""Synthetic transfer identity/budget/cleanup tests; no trackers or app access."""
import base64
from email import policy
from email.parser import BytesParser
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
import qbittorrent_legal_transfer as probe


def metadata():
    info=b'd6:lengthi100e4:name4:test12:piece lengthi16e6:pieces20:12345678901234567890e'
    return b'd4:info'+info+b'e',hashlib.sha1(info).hexdigest()


class FakeAPI:
    def __init__(self,test,other=None):
        self.test=test;self.items=list(other or []);self.actions=[];self.started=False
        self.preferences={'preallocate_all':False,'temp_path_enabled':False,'export_dir':'','export_dir_fin':''}
    def document(self,path):
        if path=='/api/v2/app/preferences':return self.preferences
        if path.startswith('/api/v2/torrents/pieceStates'):return [2,0]
        if path=='/api/v2/torrents/info':
            for item in self.items:
                if item.get('hash')==self.test['torrent_hash'] and self.started:item.update(downloaded=100,downloaded_session=100)
            return [dict(item)for item in self.items]
        raise AssertionError('Unexpected path')
    def add(self,data,test):
        self.actions.append(('add',None));self.items.append({'hash':test['torrent_hash'],'save_path':test['save_path'],'download_path':test['save_path'],
            'tags':test['tag'],'state':'stoppedDL','dl_limit':probe.RATE,'downloaded':0,'downloaded_session':0,'size':100,'category':''})
    def post(self,path,values):
        self.actions.append((path,values))
        if path.endswith('/start'):self.started=True
        if path.endswith('/delete'):self.items=[i for i in self.items if i['hash']!=values['hashes']]


class LegalTransfer(unittest.TestCase):
    def request(self):
        data,info=metadata();test=probe.identity('a'*32,info)
        return {**test,'metadata_b64':base64.b64encode(data).decode(),'nas_directory_prepared':True},test

    def test_info_hash_uses_original_encoded_info_bytes(self):
        data,expected=metadata();self.assertEqual(probe.torrent_info_hash(data),expected)
        for bad in [b'',b'd4:infoi1ee',b'd4:info'+b'le'+b'e',data+b'extra']:
            with self.assertRaises((ValueError,IndexError)):probe.torrent_info_hash(bad)

    def test_exact_identity_prevents_foreign_cleanup(self):
        request,test=self.request();api=FakeAPI(test,[{'hash':test['torrent_hash'],'save_path':'/downloads/user-files','tags':test['tag']}])
        with self.assertRaises(RuntimeError):probe.cleanup(api,test)
        self.assertEqual(api.actions,[])
        for identifier,torrent_hash in [('../escape','f'*40),('a'*32,'all'),('a'*32,'f'*40+'|other')]:
            with self.assertRaises(ValueError):probe.identity(identifier,torrent_hash)

    def test_legal_piece_download_is_removed_without_touching_existing_queue(self):
        request,test=self.request();other={'hash':'f'*40,'save_path':'/downloads/owned','size':500,'category':'existing','tags':''}
        api=FakeAPI(test,[other]);result=probe.transfer(api,request,sleep=lambda _:None)
        self.assertTrue(result['accepted']);self.assertTrue(result['queue_unchanged'])
        self.assertEqual(result['verified_pieces'],1)
        self.assertEqual(api.items,[other])
        for path,values in api.actions:
            if values and 'hashes'in values:self.assertEqual(values['hashes'],test['torrent_hash'])

    def test_existing_official_torrent_and_unsafe_preferences_are_never_mutated(self):
        request,test=self.request()
        api=FakeAPI(test,[{'hash':test['torrent_hash']}])
        with self.assertRaises(RuntimeError):probe.transfer(api,request)
        self.assertEqual(api.actions,[])
        for key,value,reason in [('preallocate_all',True,'preallocation_not_disabled'),
                                 ('export_dir','/outside','torrent_metadata_export_enabled'),
                                 ('torrent_files_backup_enabled',True,'torrent_metadata_export_enabled'),
                                 ('autorun_on_torrent_added_enabled',True,'torrent_autorun_enabled')]:
            api=FakeAPI(test);api.preferences[key]=value
            with self.assertRaises(probe.ProbeRefused) as refused:probe.transfer(api,request)
            self.assertEqual(refused.exception.reason,reason)
            self.assertEqual(api.actions,[])

    def test_global_temporary_folder_is_preserved_with_owned_per_torrent_override(self):
        request,test=self.request();api=FakeAPI(test)
        api.preferences.update(temp_path_enabled=True,temp_path='/downloads/existing-temporary')
        before=dict(api.preferences)
        result=probe.transfer(api,request,sleep=lambda _:None)
        self.assertTrue(result['accepted']);self.assertTrue(result['per_torrent_incomplete_path_confined'])
        self.assertEqual(api.preferences,before)
        self.assertFalse(any(path.endswith('/setPreferences') for path,_ in api.actions))

    def test_real_add_request_overrides_both_paths_and_starts_stopped(self):
        request,test=self.request();api=object.__new__(probe.API)
        api.base='http://127.0.0.1:8080';api.headers={};api.opener=MagicMock()
        response=api.opener.open.return_value.__enter__.return_value
        response.status=204;response.read.return_value=b''
        data,_=metadata();api.add(data,test)
        outgoing=api.opener.open.call_args.args[0]
        envelope=b'Content-Type: '+outgoing.headers['Content-type'].encode()+b'\r\n\r\n'+outgoing.data
        message=BytesParser(policy=policy.default).parsebytes(envelope)
        fields={part.get_param('name',header='content-disposition'):part.get_payload(decode=True) for part in message.iter_parts()}
        self.assertEqual(fields['savepath'],test['save_path'].encode())
        self.assertEqual(fields['downloadPath'],test['save_path'].encode())
        self.assertEqual(fields['useDownloadPath'],b'true')
        self.assertEqual(fields['autoTMM'],b'false');self.assertEqual(fields['stopped'],b'true')

    def test_wrong_incomplete_or_content_path_cannot_start_or_delete_data(self):
        request,test=self.request()
        for field,value in [('download_path','/downloads/existing-temporary'),
                            ('content_path','/downloads/someone-else/verification.iso')]:
            api=FakeAPI(test);add=api.add
            def outside(data,identity):
                add(data,identity);api.items[-1][field]=value
            api.add=outside
            result=probe.transfer(api,request,sleep=lambda _:None)
            self.assertFalse(result['accepted']);self.assertFalse(result['api_cleanup_complete'])
            self.assertFalse(any(path.endswith('/start') or path.endswith('/delete') for path,_ in api.actions))

    def test_byte_budget_failure_still_performs_exact_cleanup(self):
        request,test=self.request();api=FakeAPI(test)
        with patch.object(probe,'MAX_BYTES',50):result=probe.transfer(api,request,sleep=lambda _:None)
        self.assertFalse(result['accepted']);self.assertTrue(result['api_cleanup_complete']);self.assertEqual(api.items,[])

    def test_no_verified_piece_times_out_without_leaving_a_test_torrent(self):
        request,test=self.request();api=FakeAPI(test);original=api.document
        api.document=lambda path:[0,1] if 'pieceStates'in path else original(path)
        clock=Mock(side_effect=[0,0,121,122])
        result=probe.transfer(api,request,clock=clock,sleep=lambda _:None)
        self.assertFalse(result['accepted']);self.assertEqual(result['verified_pieces'],0)
        self.assertTrue(result['api_cleanup_complete']);self.assertEqual(api.items,[])

    def test_errored_own_torrent_is_deleted_even_if_stop_state_stays_error(self):
        request,test=self.request();api=FakeAPI(test);add=api.add
        def errored(data,value):
            add(data,value);api.items[-1]['state']='error'
        api.add=errored
        result=probe.transfer(api,request,sleep=lambda _:None)
        self.assertFalse(result['accepted']);self.assertTrue(result['api_cleanup_complete'])
        self.assertEqual(api.items,[])

    def test_local_directory_is_not_a_nas_fallback(self):
        if not sys.platform.startswith('linux'):self.skipTest('Linux mountinfo')
        with tempfile.TemporaryDirectory() as name:
            with self.assertRaises(RuntimeError):probe.prepare_directory(name,'a'*32,uid=os.getuid(),gid=os.getgid())
            self.assertEqual(list(Path(name).iterdir()),[])

    def test_directory_finish_removes_only_own_empty_directory(self):
        if not sys.platform.startswith('linux'):self.skipTest('Linux directory descriptors')
        with tempfile.TemporaryDirectory() as name,patch.object(probe,'network_fd',return_value='cifs'):
            prepared=probe.prepare_directory(name,'a'*32,uid=os.getuid(),gid=os.getgid())
            child=Path(name)/prepared['name'];(child/'synthetic').write_bytes(b'proof')
            self.assertFalse(probe.directory_metadata(prepared,remove_empty=True)['removed_or_absent'])
            self.assertTrue((child/'synthetic').exists())
            (child/'synthetic').unlink()
            self.assertTrue(probe.directory_metadata(prepared,remove_empty=True)['removed_or_absent'])
            self.assertFalse(child.exists())

    def test_privacy_failure_precedes_password_or_api_access(self):
        with patch.object(probe,'protect_api_process',side_effect=RuntimeError('synthetic')),patch.object(probe,'API') as api:
            with self.assertRaises(RuntimeError):probe.main()
        api.assert_not_called()

    def test_replacement_between_empty_check_and_remove_is_preserved(self):
        if not sys.platform.startswith('linux'):self.skipTest('Linux directory descriptors')
        with tempfile.TemporaryDirectory() as name,patch.object(probe,'network_fd',return_value='cifs'):
            prepared=probe.prepare_directory(name,'a'*32,uid=os.getuid(),gid=os.getgid())
            child=Path(name)/prepared['name'];old=Path(name)/'original-open-directory';original_listdir=os.listdir
            def replaced(fd):
                result=original_listdir(fd)
                child.rename(old);child.mkdir()
                return result
            with patch.object(probe.os,'listdir',side_effect=replaced):
                with self.assertRaises(RuntimeError):probe.directory_metadata(prepared,remove_empty=True)
            self.assertTrue(child.is_dir());self.assertTrue(old.is_dir())

    def test_prepare_exception_never_removes_a_replacement_directory(self):
        if not sys.platform.startswith('linux'):self.skipTest('Linux directory descriptors')
        with tempfile.TemporaryDirectory() as name,patch.object(probe,'network_fd',return_value='cifs'):
            child=Path(name)/('.homelab-verification-'+'a'*32);old=Path(name)/'original-open-directory'
            def fail_ownership(*_args):
                child.rename(old);child.mkdir();raise PermissionError('synthetic')
            with patch.object(probe.os,'fchown',side_effect=fail_ownership):
                with self.assertRaises(PermissionError):probe.prepare_directory(name,'a'*32,uid=os.getuid()+1,gid=os.getgid())
            self.assertTrue(child.is_dir());self.assertTrue(old.is_dir())


if __name__=='__main__':unittest.main()
