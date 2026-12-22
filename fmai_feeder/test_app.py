import base64
import hashlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from detect import read_group
from server import App, execute


class Safety(unittest.TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.folder=Path(d.name)
        self.app=App(self.folder)

    def upload(self,name='images',offset=0):
        return self.app.post('/upload',dict(name=name,offset=offset,data=base64.b64encode(b'abc').decode(),
                             sha256=hashlib.sha256(b'abc').hexdigest(),final=True))

    def test_model_pin(self):
        with self.assertRaises(ValueError):
            self.upload('model')
        self.assertFalse(self.app.info()['ready'])

    def test_bad_offset(self):
        with self.assertRaises(ValueError):
            self.upload(offset=10)

    def test_memory_floor(self):
        with patch('server.available',return_value=640000):
            self.assertEqual(execute(self.folder)['error'],'low_memory')

    def test_one_shot(self):
        self.upload()
        (self.folder/'model').touch()
        with patch('server.execute',return_value={'verified':False}) as worker:
            self.assertFalse(self.app.post('/run',{})['verified'])
            self.assertFalse((self.folder/'images').exists())
            self.assertEqual(self.app.post('/run',{})['error'],'cooldown')
            worker.assert_called_once()

    def test_expiry(self):
        self.upload()
        self.app.expiry=0
        self.app.cleanup()
        self.assertFalse(self.app.info()['ready'])

    def test_mixed_duplicate_and_traversal(self):
        for name,data in [('K2-2026-12-22T12-07-41.000Z.jpg',b'b'),('K2-2026-12-22T12-07-40.000Z.jpg',b'a'),
                          ('../K2-2026-12-22T12-07-40.000Z.jpg',b'b')]:
            buf=io.BytesIO()
            with zipfile.ZipFile(buf,'w') as z:
                z.writestr('K1-2026-12-22T12-07-40.000Z.jpg',b'a')
                z.writestr(name,data)
            with self.assertRaises(ValueError):
                read_group(buf)
