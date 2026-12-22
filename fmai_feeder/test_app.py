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


class Capture(unittest.TestCase):
    def setUp(self):
        import json
        d=tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.folder=Path(d.name)
        self.app=App(self.folder)
        (self.folder/'model').touch()
        self.profile={f'K{i}':dict(size=[1920,1080],cells=[],entry='demo',entity=f'camera.k{i}') for i in range(1,5)}
        raw=json.dumps(self.profile).encode()
        (self.folder/'profile').write_bytes(raw)
        self.options=dict(entry='demo',cameras=['camera.'+k.lower() for k in self.profile])
        self.claim=dict(round=10000,limits=dict.fromkeys(self.profile,100),profile_sha256=hashlib.sha256(raw).hexdigest())
        for context in (
                        patch('server.available',return_value=1200000),
                        patch('capture.clock',return_value=10005)):
            context.start()
            self.addCleanup(context.stop)

    def test_bad_admission_before_network(self):
        with patch('capture.collect') as collect:
            for alteration in [dict(round=5004),dict(round=10006),dict(limits={}),
                               dict(profile_sha256='wrong'),dict(entry='foreign')]:
                with self.assertRaises(ValueError):
                    self.app.post('/capture',self.claim | alteration)
            import json
            self.profile['K1']['entity']='camera.foo/../bar'
            (self.folder/'profile').write_text(json.dumps(self.profile))
            with self.assertRaises(ValueError):
                self.app.post('/capture',self.claim)
            collect.assert_not_called()

    def test_control_review_once(self):
        with patch('capture.collect',return_value=dict(thumbnails={'K1':b'jpeg'})), \
                patch('server.execute',return_value=dict(verified=False)) as run:
            reply=self.app.post('/capture',dict(control=True))
            self.assertNotIn('review_key',self.app.info()['result'])
            body=dict(key=reply['review_key'],camera='K1')
            self.assertEqual(self.app.post('/review',body)['jpeg'],'anBlZw==')
            with self.assertRaises(KeyError):
                self.app.post('/review',body)
            self.assertEqual(self.app.post('/capture',self.claim)['error'],'cooldown')
            run.assert_called_once()

    def test_failed_round_no_inference(self):
        with patch('capture.collect',return_value=dict(error='incomplete')), patch('time.sleep') as wait, patch('server.execute') as run:
            self.assertEqual(self.app.post('/capture',self.claim)['capture']['error'],'incomplete')
            self.assertEqual(self.app.post('/capture',self.claim)['error'],'cooldown')
            run.assert_not_called()
            wait.assert_called_once_with(29.995)

    def test_order_and_limits(self):
        import capture
        profile,options,stamp,limits,review=capture.admit(self.folder,self.claim,10005)
        self.assertEqual(options,self.options | {'clip':False})
        self.assertEqual(limits,self.claim['limits'])
        self.assertFalse(review)
        self.assertEqual(stamp,10000)
        profile['K2']['entity']=profile['K1']['entity']
        with self.assertRaises(ValueError):
            capture.inventory(profile)

    def test_control_time_window(self):
        import capture
        _,_,stamp,_,review=capture.admit(self.folder,dict(control=True),100999)
        self.assertTrue(review)
        self.assertEqual(stamp,70000)
        for bad in [100000, 100000000, -100000000, '90000']:
            with self.assertRaises(ValueError):
                capture.admit(self.folder,dict(control=True,ordered_ms=bad),100999)

    def test_clip_opt_in_and_intervals(self):
        import capture
        profile,options,stamp,limits,review=capture.admit(self.folder,dict(control=True,clip=True),101123)
        def missing(entry,camera,stamp,cap,deadline):
            return {'error':'source_http','status':404}
        with patch('capture.get_frame',side_effect=missing) as get:
            r=capture.collect(self.folder,profile,options,stamp,limits,review)
            self.assertEqual(r['error'],'incomplete')
            self.assertEqual(get.call_count,4)
            self.assertEqual(set(c.args[2] for c in get.call_args_list),
                             {('1970-01-01T00:01:10.500Z','1970-01-01T00:01:11.500Z')})
        with self.assertRaises(ValueError):
            capture.admit(self.folder,self.claim | {'clip':True},10005)

    def test_untrusted_media(self):
        from clip import choose
        try:
            import av
        except ImportError:
            self.skipTest('runtime wheels required')
        with self.assertRaises(av.error.FFmpegError):
            choose(b'no video',[1920,1080],500)
