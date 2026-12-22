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

    def test_changed_group(self):
        self.upload()
        (self.folder/'model').touch()
        self.assertEqual(self.app.post('/run',{'images_sha256':'bad'})['error'],'changed_group')
        self.assertTrue((self.folder/'images').exists())

    def test_preview(self):
        from packing import preview,validate_profile
        profile={f'K{i}':dict(size=[1280,720],cells=[['a',0,0,640,720],['b',640,0,1280,720]]) for i in range(1,5)}
        validate_profile(profile)
        box=[.1,.1,.2,.2]
        views=[dict(camera=k,dimensions=v['size'],pred=dict(bird=[box],squirrel=[])) for k,v in profile.items()]
        views[0]['pred']['bird'].append([.6,.2,.7,.3])
        self.assertEqual(preview(views,profile)['estimate'],dict(bird=2,squirrel=0))
        views[1]['pred']=dict(bird=[],squirrel=[box])
        self.assertIsNone(preview(views,profile))
        views[1]['pred']=dict(bird=[box,box],squirrel=[])
        self.assertIsNone(preview(views,profile))
        profile['K1']['detail']=[[1200,0,100,100]]
        with self.assertRaises(ValueError):
            validate_profile(profile)

    def test_detail_projection(self):
        from packing import Tile
        t=Tile(2,(552,32,88,88),(0,0,200,200),True)
        self.assertEqual(t.restore((574,54,618,98),(1000,500)),[.05,.1,.15,.3])
        self.assertIsNone(t.restore((552,54,618,98),(1000,500)))

    def test_only_calibrated_pair_shares_input(self):
        from packing import paired_views
        cams=['K1','K2','K3','K4']
        sizes=[[1920,1080]]*4
        profile={'K3':dict(detail=[[0,0,120,120]])}
        self.assertEqual(paired_views(cams,sizes,profile),{2})
        self.assertFalse(paired_views(cams,sizes,{}))
        self.assertFalse(paired_views(cams[:3],sizes[:3],profile))
        self.assertFalse(paired_views(cams,[[1600,1200]]*4,profile))
