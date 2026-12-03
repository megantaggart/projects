"""Synthetic length-framed browser protocol; no real browser or page data."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from kiosk_browser_probe import Marionette


def frame(document):
    body=json.dumps(document).encode()
    return str(len(body)).encode()+b':'+body


class Peer:
    def __init__(self,data):self.data=data;self.sent=[]
    def recv(self,size):
        value=self.data[:min(size,3)];self.data=self.data[len(value):];return value
    def sendall(self,data):self.sent.append(data)


class BrowserProtocol(unittest.TestCase):
    def hello(self):return {'applicationType':'gecko','marionetteProtocol':3}

    def test_fragmented_frames_and_matching_sequential_response(self):
        peer=Peer(frame(self.hello())+frame([1,1,None,{'value':True}]))
        browser=Marionette(peer)
        self.assertEqual(browser.command('Synthetic:Check',{'example':True}),{'value':True})
        length,body=peer.sent[0].split(b':',1)
        self.assertEqual(int(length),len(body))
        self.assertEqual(json.loads(body),[0,1,'Synthetic:Check',{'example':True}])

    def test_wrong_response_id_and_malformed_frames_rejected(self):
        peer=Peer(frame(self.hello())+frame([1,99,None,{}]))
        with self.assertRaises(RuntimeError):Marionette(peer).command('Synthetic:Check',{})
        for content in [b'x:',b'9999999999:',b'2000000:',b'10:{}']:
            with self.subTest(content=content),self.assertRaises((RuntimeError,ValueError)):
                Marionette(Peer(content))

    def test_protocol_error_never_exposes_message_or_stack(self):
        peer=Peer(frame(self.hello())+frame([1,1,{'error':'unknown command','message':'private-page-content','stacktrace':'private-stack'},None]))
        with self.assertRaises(RuntimeError) as caught:Marionette(peer).command('Synthetic:Check',{})
        self.assertIn('unknown command',str(caught.exception))
        self.assertNotIn('private',str(caught.exception))


if __name__=='__main__':unittest.main()
