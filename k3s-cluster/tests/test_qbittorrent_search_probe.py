import io
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
import qbittorrent_search_probe as probe
from qbittorrent_legal_transfer import queue_fingerprint


class Response(io.BytesIO):
    status=200
    def __enter__(self):return self
    def __exit__(self,*_):self.close()


class API:
    base='http://127.0.0.1:8080';headers={}
    def __init__(self,identifier=8):
        self.opener=self;self.identifier=identifier;self.actions=[];self.removed=False
    def open(self,request,timeout):return Response(json.dumps({'id':self.identifier}).encode())
    def document(self,path):
        if path.endswith('/preferences'):return {'proxy_type':0}
        if path.endswith('/plugins'):return [{'name':'synthetic_engine','enabled':True}]
        if path.endswith('/torrents/info'):return []
        if path.endswith('/search/status'):return [{'id':3,'status':'Stopped'}]
        if '/search/status?'in path:return [{'id':8,'status':'Stopped','total':1}]
        if '/search/results?'in path:return {'total':1,'results':[{'fileName':'synthetic','fileUrl':'magnet:synthetic'}]}
        raise AssertionError('Unexpected endpoint')
    def post(self,path,values):self.actions.append((path,values))


class SearchProbe(unittest.TestCase):
    def setUp(self):probe.legal={'queue_fingerprint':queue_fingerprint}
    def request(self):return {'engines':{'browser_search':'synthetic_engine'},'socks_port':9050}
    def test_search_returns_only_counts_and_deletes_only_its_new_job(self):
        api=API();result=probe.search(api,self.request(),sleep=lambda _:None)
        self.assertTrue(result['accepted']);self.assertEqual(result['search_result_count'],1)
        self.assertTrue(result['queue_unchanged']);self.assertTrue(result['other_search_jobs_preserved'])
        self.assertEqual([value['id'] for _,value in api.actions],[8,8])
        self.assertNotIn('synthetic',json.dumps(result))
    def test_existing_search_identifier_is_never_stopped_or_deleted(self):
        api=API(identifier=3);result=probe.search(api,self.request(),sleep=lambda _:None)
        self.assertFalse(result['accepted']);self.assertEqual(api.actions,[])


if __name__=='__main__':unittest.main()
