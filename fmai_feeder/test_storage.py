import base64
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from server import App


class Persistence(unittest.TestCase):
    def setUp(self):
        self.assets=self.directory()
        self.data={'model':b'local weights','species':b'local species',
                   'profile':json.dumps({'K1':{'cells':[],'size':[1920,1080]}}).encode()}
        for name in ('model','species'):
            pin=patch('server.'+name.upper()+'_SHA',hashlib.sha256(self.data[name]).hexdigest())
            pin.start()
            self.addCleanup(pin.stop)
        self.app=App(self.directory(),self.assets)
        for name,value in self.data.items():
            self.upload(name,value)

    def directory(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        return Path(temp.name)

    def upload(self,name,data,final=True):
        self.app.post('/upload',dict(name=name,offset=0,final=final,
             sha256=hashlib.sha256(data).hexdigest(),data=base64.b64encode(data).decode()))

    def restart(self):
        self.app=App(self.directory(),self.assets)
        return self.app.info()

    def test_interrupt_and_restart(self):
        self.upload('images',b'photo')
        self.upload('model',b'partial',False)
        (self.assets/'model.pending').write_bytes(b'interrupted')
        self.assertEqual(set(self.restart()['ready']),set(self.data))
        self.assertEqual(set(p.name for p in self.assets.iterdir()),set(self.data))
        for k,v in self.data.items():
            self.assertEqual((self.app.folder/k).read_bytes(),v)

    def test_bad_replacement(self):
        with self.assertRaises(ValueError):
            self.upload('model',b'bad')
        with patch('storage.os.fsync',side_effect=OSError):
            with self.assertRaises(OSError):
                self.upload('profile',self.data['profile']+b' ')
        self.assertEqual(set(self.restart()['ready']),set(self.data))
        self.assertEqual((self.app.folder/'profile').read_bytes(),self.data['profile'])

    def test_corrupt_or_wrong_version(self):
        (self.assets/'profile').write_bytes(b'corrupt')
        with patch('server.MODEL_SHA','0'*64):
            status=self.restart()
        self.assertEqual(status['ready'],['species'])
        self.assertEqual(set(status['invalid']),{'profile','model'})

    def test_clear(self):
        self.app.post('/clear',{})
        self.assertEqual(self.restart()['ready'],[])
