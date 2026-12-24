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

    def test_partial_squirrel(self):
        from packing import preview
        profile={f'K{i}':dict(size=[1280,720],cells=[['a',0,0,1280,720]]) for i in range(1,5)}
        for seen,other in [(0,2),(2,0)]:
            views=[dict(camera=k,dimensions=v['size'],pred=dict(bird=[],squirrel=[])) for k,v in profile.items()]
            views[other]['pred']=None
            reasons={views[other]['camera']:'class_or_box'}
            self.assertIsNone(preview(views,profile,reasons))
            views[seen]['pred']['squirrel']=[[.1,.1,.2,.2]]
            self.assertIsNone(preview(views,profile))
            result=preview(views,profile,reasons)
            self.assertEqual(result['estimate'],dict(bird=None,squirrel=1))
            self.assertEqual(result['unanswered'],list(reasons))
            self.assertTrue(result['partial'])
            self.assertFalse(result['verified'])
            self.assertIsNone(preview(views[:-1],profile,reasons))
            views[3]['pred']['squirrel']=[[.2,.2,.4,.4]]
            self.assertEqual(preview(views,profile,reasons)['estimate']['squirrel'],1)
            views[3]['pred']=dict(bird=[[.2,.2,.4,.4]],squirrel=[])
            self.assertIsNone(preview(views,profile,reasons))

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

    def test_snapshot_before_video_and_same_budget(self):
        events=[]
        def snap(entry,cam,stamp,cap,deadline):
            self.assertEqual(cam,'camera.k2')
            self.assertIsNone(stamp)
            events.append('image')
            return dict(data=b'jpeg',bytes=4,requested_ms=1,received_ms=2,sha256='1'*64)
        def analyze(folder,quick=False):
            events.append('quick' if quick else 'full')
            self.assertEqual((folder/'trigger.jpg').exists(),quick)
            return dict(pred=None,cpu_ms=2,peak_kib=4) if quick else dict(views=[])
        def clips(folder,profile,options,at,limits,review):
            self.assertEqual(at,10005)
            self.assertEqual(limits['K2'],4999996)
            self.assertTrue(options['clip'])
            events.append('video')
            return {}
        with patch('capture.get_frame',side_effect=snap), patch('server.execute',side_effect=analyze), \
                patch('server.time.sleep',side_effect=lambda _:events.append('wait')), \
                patch('capture.collect',side_effect=clips):
            c=dict(control=True,clip=True,review_key='d'*32,origin='K2',snapshot=True,live=True)
            r=self.app.post('/capture',c,lambda _:events.append('answer'))
            self.assertEqual(r['first']['state'],'uncertain')
            self.assertEqual(events,['image','quick','answer','wait','video','full'])
            self.assertEqual(self.app.post('/capture',c)['error'],'cooldown')

    def test_snapshot_failure_still_uses_four_clips(self):
        early=[]
        c=dict(control=True,clip=True,review_key='d'*32,origin='K3',snapshot=True)
        with patch('capture.get_frame',return_value=dict(error='source_http')), \
                patch('capture.collect',return_value={}) as clips,patch('server.execute',return_value={}):
            for bad in (c|dict(live=True,ordered_ms=1),c|dict(origin='K6'),c|dict(snapshot=1)):
                with self.assertRaises(ValueError):
                    self.app.post('/capture',bad)
            r=self.app.post('/capture',c,early.append)
            self.assertEqual(early[0]['first'],r['first'])
            self.assertEqual(r['first']['error'],'source')
            self.assertEqual(clips.call_args.args[4]['K3'],3000000)
            clips.assert_called_once()

    def test_saved_capacity_and_serial_queue(self):
        # Relative event times, with no spare capacity at startup.
        events = [0,446212,1386261,1590232,1681251,4821715,6438941,7241603,
                  8562843,8642667,10703801,10736839,10903341,10982311,14755610,15448830]
        with patch('server.time.monotonic', return_value=0) as mono:
            app = App(self.folder)
            end = 0
            waits = []
            for at in events:
                mono.return_value = max(end,at)/1000
                waits.append(max(0,end-at))
                args = ({'camera':{'burst':True}}, {'clip':False}, at, {}, False)
                self.assertTrue(app.reserve(args))
                self.assertFalse(app.reserve(args))
                end = at+47040
            self.assertEqual(max(waits),14002)

    def test_video_admission_keeps_original_target_and_cooldown(self):
        import capture,json
        def order():
            raw=json.dumps(self.profile).encode()
            (self.folder/'profile').write_bytes(raw)
            return self.claim | {'profile_sha256':hashlib.sha256(raw).hexdigest()}
        self.profile['K1']['clip']=True
        with self.assertRaises(ValueError):
            capture.admit(self.folder,order(),17000)
        for cam in self.profile.values():
            cam.update(clip=True,burst=True)
        body=order()
        args=capture.admit(self.folder,body,40000)
        self.assertTrue(args[1]['clip'])
        self.assertEqual(args[2],10000)
        for now in (9999,40001):
            with self.assertRaises(ValueError):
                capture.admit(self.folder,body,now)
        with patch('capture.clock',return_value=17000), patch('server.time.sleep') as sleep, \
                patch('capture.collect',return_value={'error':'incomplete'}) as collect:
            response=self.app.post('/capture',body)
            sleep.assert_called_once_with(23)
            self.assertEqual(collect.call_args.args[3],10000)
            self.assertEqual(response['capture']['admission_delay_ms'],7000)
            self.assertEqual(self.app.post('/capture',body)['error'],'cooldown')
            collect.assert_called_once()

    def test_burst_opt_in_and_recovery(self):
        import capture,json
        for v in self.profile.values():
            v['burst'] = True
        raw = json.dumps(self.profile).encode()
        (self.folder/'profile').write_bytes(raw)
        claim = self.claim | {'profile_sha256':hashlib.sha256(raw).hexdigest()}
        args = capture.admit(self.folder,claim,40000)
        with self.assertRaises(ValueError):
            capture.admit(self.folder,claim,40001)
        with patch('server.time.monotonic',return_value=0) as mono:
            app = App(self.folder)
            mono.return_value = 1000
            for i in range(3):
                mono.return_value += 30
                self.assertTrue(app.reserve((*args[:2],10000+i*30000,*args[3:])))
                self.assertFalse(app.reserve())
            mono.return_value += 30
            self.assertFalse(app.reserve((*args[:2],100000,*args[3:])))
            mono.return_value += 180
            self.assertTrue(app.reserve())
            self.assertFalse(app.reserve(args))

    def test_fourth_detail_does_not_add_model_input(self):
        from PIL import Image
        from packing import pack
        out=io.BytesIO()
        Image.new('RGB',(1920,1080)).save(out,'JPEG')
        self.profile['K3']['detail']=[[100*i,0,100,100] for i in range(4)]
        batch,tiles,_=pack(sorted(self.profile),[out.getvalue()]*4,self.profile)
        self.assertEqual(batch.shape,(3,3,640,640))
        self.assertEqual(tiles[-1][4].dest,(552,544,88,88))
        self.profile['K3']['detail'].append([0,0,100,100])
        batch,tiles,_=pack(sorted(self.profile),[out.getvalue()]*4,self.profile)
        self.assertEqual(batch.shape,(3,3,640,640))
        self.assertEqual(tiles[-1][5].dest,(552,128,88,88))
        self.profile["K3"]["detail"].append([0,0,100,100])
        batch,tiles,_=pack(sorted(self.profile),[out.getvalue()]*4,self.profile)
        self.assertEqual(batch.shape,(3,3,640,640))
        self.assertEqual(tiles[-1][6].dest,(552,320,88,88))
        self.profile["K3"]["detail"].append([0,0,100,100])
        with self.assertRaises(ValueError):
            pack(sorted(self.profile),[out.getvalue()]*4,self.profile)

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

    def test_lost_control_response(self):
        with patch('capture.collect',return_value=dict(thumbnails={'K3':b'jpeg','K2':b'jpeg'})) as collect, patch('server.execute',return_value=dict(verified=False)):
            control=dict(control=True,clip=True,review_key='a'*32)
            for invalid in [self.claim|dict(review_key='a'*32),control|dict(clip=False),
                            control|dict(review_key=None),control|dict(review_key='x'*32)]:
                with self.assertRaises(ValueError):
                    self.app.post('/capture',invalid)
            self.app.post('/capture',control)
            self.assertNotIn('a'*32,str(self.app.info()))
            with self.assertRaises(ValueError):
                self.app.post('/review',dict(key='b'*32,camera='K3'))
            self.assertEqual(self.app.post('/review',dict(key='a'*32,camera='K3'))['size'],4)
            with patch('time.monotonic',return_value=self.app.review['until']):
                with self.assertRaises(ValueError):
                    self.app.post('/review',dict(key='a'*32,camera='K2'))
            collect.assert_called_once()

    def test_ordered_two_steps_one_capture(self):
        key='d'*32
        control=dict(control=True,clip=True,review_key=key,origin='K3')
        early=[]
        first=dict(camera='K3',verified=False,state='uncertain',pred=None)
        def run(root,announce):
            self.assertEqual((root/'origin').read_text(),'K3')
            announce(first)
            return dict(first=first,verified=False)
        with patch('capture.collect',return_value={}) as collect, patch('server.execute',side_effect=run):
            for bad in [control|dict(origin='K9'),control|dict(clip=False),control|dict(origin=None)]:
                with self.assertRaises(ValueError):
                    self.app.post('/capture',bad)
            reply=self.app.post('/capture',control,early.append)
            self.assertEqual(early[0]['first'],reply['first'])
            self.assertEqual(self.app.info()['result'],reply)
            self.assertFalse((self.folder/'origin').exists())
            self.assertEqual(self.app.post('/capture',control)['error'],'cooldown')
            collect.assert_called_once()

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

    def test_illumination_is_manual_and_never_runs_the_model(self):
        import capture
        body=dict(control=True,illumination=True,ordered_ms=50000)
        with self.assertRaises(ValueError):
            capture.admit(self.folder,self.claim | {'illumination':True},10005)
        with self.assertRaises(ValueError):
            capture.admit(self.folder,body,51000)
        def frame(entry,camera,stamp,cap,deadline):
            return dict(data=b'video',sha256=hashlib.sha256(camera.encode()).hexdigest())
        times=[dict(luma=[[-2500,10,10,10,10]]) for _ in range(4)]
        with patch('capture.clock',return_value=85000), patch('capture.get_frame',side_effect=frame) as get, \
                patch('capture.decode_group',return_value=dict(times=times)),patch('server.execute') as run:
            r=self.app.post('/capture',body)
            self.assertTrue(r['capture']['illumination'])
            self.assertFalse(r['verified'])
            self.assertNotIn('review_key',r)
            self.assertEqual(get.call_count,4)
            self.assertEqual(set(c.args[2] for c in get.call_args_list),
                             {('1970-01-01T00:00:48.000Z','1970-01-01T00:00:51.000Z')})
            run.assert_not_called()
            self.assertEqual(self.app.post('/capture',body)['error'],'cooldown')

    def test_partial_diagnostic_is_not_a_successful_capture(self):
        import capture
        def frame(entry,camera,stamp,cap,deadline):
            return dict(data=b'video',sha256=hashlib.sha256(camera.encode()).hexdigest())
        times=[dict(luma=[[-2500,10,10,10,10]]) for _ in range(3)]+[dict(error='invalid time')]
        with patch('capture.clock',return_value=85000), patch('capture.get_frame',side_effect=frame), \
                patch('capture.decode_group',return_value=dict(times=times)),patch('server.execute') as run:
            result=self.app.post('/capture',dict(control=True,illumination=True,ordered_ms=50000))
            self.assertEqual(result['capture']['error'],'partial_illumination')
            self.assertEqual(result['capture']['frames']['K4']['error'],'invalid time')
            self.assertIn('luma',result['capture']['frames']['K2'])
            self.assertFalse(result['verified'])
            run.assert_not_called()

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

    def test_shift_moves_only_pinned_video_window(self):
        import capture
        profile,opt,at,limits,review=capture.admit(self.folder,dict(control=True,clip=True),101123)
        k=sorted(profile)[-1]
        profile[k]['video_shift_ms']=768
        with patch('capture.get_frame',side_effect=lambda *args:dict(error='transport')) as calls:
            r=capture.collect(self.folder,profile,opt,at,limits,review)
            self.assertEqual(r['ordered_ms'],at)
            self.assertEqual(r['frames'][k]['target_ms'],at+768)
            windows=[c.args[2] for c in calls.call_args_list]
            self.assertEqual(windows.count(('1970-01-01T00:01:11.268Z','1970-01-01T00:01:12.268Z')),1)
            self.assertEqual(windows.count(('1970-01-01T00:01:10.500Z','1970-01-01T00:01:11.500Z')),3)
            calls.reset_mock()
            for invalid in (-1251,1251,True,1.5,'500'):
                profile[k]['video_shift_ms']=invalid
                with self.assertRaises(ValueError):
                    capture.collect(self.folder,profile,opt,at,limits,review)
            calls.assert_not_called()
        with self.assertRaises(ValueError):
            capture.admit(self.folder,self.claim | {'video_shift_ms':1},10005)

    def test_untrusted_media(self):
        from clip import choose
        try:
            import av
        except ImportError:
            self.skipTest('runtime wheels required')
        with self.assertRaises(av.error.FFmpegError):
            choose(b'no video',[1920,1080],500)


class Alignment(unittest.TestCase):
    def test_context_stops_only_after_grid_and_keeps_late_motion(self):
        import numpy as np
        from selection import complete
        def sample(t,x):
            return t,70,{'p':(np.array([x]),10)}
        track=[sample(t,0) for t in range(-400,200,50)]
        self.assertFalse(complete(track))
        self.assertTrue(complete(track+[sample(200,0)]))
        self.assertFalse(complete(track+[sample(200,8)]))
        self.assertTrue(complete(track+[sample(200,8),sample(350,9)]))

    def test_landing_must_be_on_same_side_in_matching_views(self):
        from selection import same_side
        marks=[{'p':(-20,20)},{},{'p':(-40,0)},{}]
        rows=lambda a,b:[(t,None,0) for t in (a,0,b,0)]
        self.assertFalse(same_side(marks,rows(-20,0)))
        self.assertFalse(same_side(marks,rows(20,-40)))
        self.assertTrue(same_side(marks,rows(-20,-40)))
        self.assertTrue(same_side(marks,rows(20,0)))

    def test_shared_motion_only(self):
        from selection import adjustments
        self.assertEqual(adjustments([{},dict(p=(0,40)),dict(p=(80,120)),{}]),
                         ([0,-40,40,0],True))
        for changes in [[{'p':(0,40)},{'p':(400,440)}],
                        [{'p':(0,40)},{'q':(80,120)}],
                        [{'p':(0,40),'q':(20,90)},{'p':(0,40)}]]:
            self.assertFalse(adjustments(changes)[1])

    def test_alignment_moves_only_matching_views(self):
        import numpy as np
        from selection import select,GRID
        def group(start):
            track=[(t,70,{'a':(np.array([30 if t>=start else 0]),10)})
                   for t in range(-400,401,100)]
            return track,{t:(t,None,t+1000) for t in GRID}
        groups=[group(700),group(0),group(200),group(700)]
        rows,errors,proof=select(groups)
        self.assertEqual([r[0] for r in rows],[0,-100,100,0])
        self.assertEqual(errors,[0]*4)
        self.assertTrue(proof['shared_motion'])
        groups[1][0][0]=( -400,20,groups[1][0][0][2])
        self.assertFalse(select(groups)[2]['shared_motion'])

    def test_invalid_dynamic_profile(self):
        from packing import validate_profile
        cam=dict(cells=[],size=[1920,1080],dynamic=True)
        for update in [dict(dynamic=False),dict(dynamic=1),dict(size=[4096,4096]),
                       dict(cells=[['p',0,0,1,1]]*2)]:
            with self.assertRaises(ValueError):
                validate_profile({'K1':cam,'K2':cam|update})

    def test_detail_only_resolves_same_animal_against_background(self):
        import numpy as np
        from packing import agrees
        fine=np.array([.03,.96,0,.01])
        coarse=np.array([.54,.46,0,0])
        self.assertTrue(agrees(coarse,fine,.65))
        self.assertFalse(agrees(coarse,fine,.49))
        self.assertFalse(agrees(coarse,np.array([.1,.89,.01,0]),.65))
        self.assertFalse(agrees(np.array([.05,.46,.49,0]),fine,.9))
        self.assertFalse(agrees(np.array([.54,0,.46,0]),fine,.9))
        self.assertFalse(agrees(np.array([.05,.46,0,.49]),fine,.9))

    def test_strong_detail_still_requires_spatial_agreement(self):
        from packing import agrees
        import numpy as np
        coarse=np.array([.55,.45,0,0])
        detail=np.array([.005,.995,0,0])
        self.assertFalse(agrees(coarse,detail,.399))
        self.assertTrue(agrees(coarse,detail,.45))
        self.assertFalse(agrees(np.array([.55,0,.45,0]),detail,.8))

    def test_detail_refusal_is_local_and_explained(self):
        import numpy as np
        from packing import Tile,unpack
        from detect import classify,overlap
        tiles=[[Tile(0,(552,32,88,88),(0,0,140,140),True)]]
        reasons={}
        pred=unpack(tiles,[[1920,1080],[1920,1080]],
                    np.array([[[550,40,630,100]]])/640,
                    np.array([[[0,1,0,0]]]),classify,overlap,reasons)
        self.assertEqual(reasons,{0:'clipped_detail'})
        self.assertEqual(pred,[None,dict(bird=[],squirrel=[])])

class Species(unittest.TestCase):
    def test_unknown_and_competing_labels(self):
        import numpy as np
        from species import rank
        logits=np.zeros(707)
        self.assertIsNone(rank(logits)[0])
        logits[221]=12
        self.assertEqual(rank(logits)[0],'BLUE_TIT')
        logits[304]=12
        self.assertIsNone(rank(logits)[0])
        logits[638]=18
        self.assertIsNone(rank(logits)[0])
        logits[638]=np.nan
        with self.assertRaises(ValueError):
            rank(logits)

    def test_front_for_species_never_counts(self):
        from species import frontal
        from detect import overlap
        from packing import preview
        profile={f'K{i}':dict(size=[1280,720],cells=[['seat',0,0,640,720],['far',640,0,1280,720]]) for i in range(1,5)}
        profile['K1']['front']='seat'
        box=[.1,.1,.3,.3]
        views=[dict(camera=k,dimensions=v['size'],pred=dict(bird=[],squirrel=[])) for k,v in profile.items()]
        views[0]['pred']=None
        views[2]['pred']['bird']=[box]
        estimate=preview(views,profile,{'K1':'class_or_box'})
        good=(box,[.45,.55,0,0])
        def choose(props):
            return frontal(views,profile,estimate,{0:props},{0:'class_or_box'},overlap)
        self.assertEqual(choose([good]),(0,box,'seat'))
        for other in [(box,[0,.45,.55,0]),([.61,.1,.85,.3],good[1]),(box,[.63,.32,.05,0])]:
            self.assertIsNone(choose([other]))
            self.assertIsNone(choose([good,other]))
        self.assertIsNone(choose([]))
        self.assertIsNone(views[0]['pred'])
        self.assertEqual(estimate['support']['seat']['cameras'],['K3'])
        profile['K1']['front']='far'
        self.assertIsNone(choose([good]))

    def test_one_interior_bird_only(self):
        from species import candidate
        v=dict(dimensions=[1920,1080],pred=dict(bird=[],squirrel=[[.1,.1,.7,.8]]))
        self.assertIsNone(candidate([v]))
        v['pred']['bird']=[[0,0,.8,.8],[.1,.1,.11,.12]]
        self.assertIsNone(candidate([v]))
        v['pred']['bird'].append([.3,.3,.5,.6])
        self.assertEqual(candidate([v]),(0,[.3,.3,.5,.6]))

class FloorAndTime(unittest.TestCase):
    def test_never_promote_rock_or_conflicting_class(self):
        from focus import candidate,reconcile
        from detect import overlap
        import numpy as np
        box=[.2,.2,.4,.4]
        area=[.1,.1,.5,.5]
        rough=[(box,np.array([.55,.1,.35,0]))]
        fine=[(box,np.array([.02,0,.98,0]))]
        self.assertTrue(candidate(rough,area,overlap))
        self.assertEqual(reconcile(rough,fine,overlap),dict(bird=[],squirrel=[box]))
        for p in ([.55,0,.05,.40],[0,.8,.2,0],[.05,0,.05,.9]):
            blocked=[(box,np.array(p))]
            self.assertIsNone(reconcile(blocked,fine,overlap))
        self.assertIsNone(reconcile(rough,[(box,np.array([.02,.98,0,0]))],overlap))
        other=[.3,.3,.48,.48]
        self.assertIsNone(reconcile(rough,fine+[(other,fine[0][1])],overlap))
        self.assertFalse(candidate(rough+[(other,fine[0][1])],area,overlap))

    def test_focus_is_private_and_bounded(self):
        from focus import regions
        cam=dict(size=[1920,1080],cells=[['a',700,500,800,600]],focus=['a',0,250,300])
        self.assertEqual(len(regions({'K1':cam})),1)
        for bad in (['a',0,-1,300],['a',0,250,700],['a',2,250,300],['b',0,250,300]):
            with self.assertRaises(ValueError):
                regions({'K1':cam|dict(focus=bad)})
        with self.assertRaises(ValueError):
            regions({'K1':cam,'K3':cam})

    def test_slow_arrival_requires_settling(self):
        import numpy as np
        from selection import edges
        def trace(values,step=200):
            return [(-380+i*step,80,{'middle':(np.array([v]),0)}) for i,v in enumerate(values)]
        self.assertEqual(edges(trace([0,0,4,15,22])),{'middle':(20,220)})
        for values in ([0,0,4,15,2],[0,0,4,6,22],[0,0,4,4,4]):
            self.assertFalse(edges(trace(values)))
        self.assertFalse(edges(trace([0,0,4,15,22],300)))

    def test_recovered_box_serializes_through_real_model_output_type(self):
        import json
        import numpy as np
        from focus import reconcile
        from detect import overlap
        from packing import Tile
        tile=Tile(2,(80,40,480,240),(440,798,928,464),True)
        pos=tile.restore(np.array([220,90,340,180],dtype=np.float32),(2688,1512))
        pred=reconcile([(pos,np.array([.5,.1,.4,0]))],
                       [(pos,np.array([.02,0,.98,0]))],overlap)
        encoded=json.dumps(dict(views=[dict(pred=pred)]),allow_nan=False)
        self.assertEqual(json.loads(encoded)['views'][0]['pred']['squirrel'],[pos])


class AlbumVisit(unittest.TestCase):
    def test_single_reservation_and_reply_before_video(self):
        import json
        import capture
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            profile={f'K{i}':dict(entry='test',entity=f'camera.view_{i}',clip=True) for i in range(1,5)}
            raw=json.dumps(profile).encode()
            (root/'profile').write_bytes(raw)
            for name in ('images','model'):
                (root/name).write_bytes(b'abc')
            now=capture.clock()
            from datetime import datetime,timezone
            stamp=datetime.fromtimestamp(now/1000,timezone.utc).isoformat(
                timespec='milliseconds').replace('+00:00','Z').replace(':','-')
            with zipfile.ZipFile(root/'images','w') as archive:
                archive.writestr('K2-'+stamp+'.jpg',b'abc')
            order=dict(origin='K2',round=now,profile_sha256=hashlib.sha256(raw).hexdigest(),
                       limits=dict.fromkeys(profile,5000000),album_sha256=hashlib.sha256((root/'images').read_bytes()).hexdigest())
            app=App(root)
            photo=dict(views=[dict(camera='K2')])
            sent=[]
            def collect(*args):
                self.assertEqual(sent[0]['photograph'],photo)
                self.assertFalse((root/'images').exists())
                self.assertEqual(args[3],now)
                return dict(ordered_ms=now)
            with patch('server.available',return_value=1100000),patch('time.sleep'),patch(
                    'capture.collect',side_effect=collect) as get,patch('server.execute',side_effect=[photo,dict(views=[])]):
                self.assertEqual(app.post('/capture',dict(order,album_sha256='0'*64))['error'],'changed_group')
                with self.assertRaises(ValueError):
                    app.post('/capture',dict(order,control=True))
                result=app.post('/capture',order,sent.append)
                self.assertEqual(result['album_sha256'],order['album_sha256'])
                self.assertIs(result['verified'],False)
                self.assertEqual(app.post('/capture',order)['error'],'cooldown')
                get.assert_called_once()

    def test_zoom_does_not_add_duplicates_or_squirrels(self):
        from detect import overlap
        from focus import recover_birds
        from PIL import Image
        import numpy as np
        data=io.BytesIO()
        Image.new('RGB',(1920,1080)).save(data,format='JPEG')
        preds=[dict(bird=[[.1,.6,.2,.7]],squirrel=[])]
        boxes=np.array([[[.3,.325,.6,.5],[.7,.8,.95,1],[.71,.8,.94,1],[.06,.3,.2,.6]]])
        scores=np.array([[[.01,.99,0,0]]*3+[[0,0,1,0]]])
        r=recover_birds({'K1':dict(search=[0,440])},['K1'],[data.getvalue()],[[1920,1080]],
                        preds,lambda a:(boxes,scores),overlap)
        self.assertEqual(r['added'],1)
        self.assertEqual(preds[0]['bird'][1][3],1)

class RecoveryRegression(unittest.TestCase):
    def test_two_distinct_neighbours_do_not_become_one(self):
        from detect import overlap
        from focus import reconcile
        import numpy as np
        boxes=[[.2,.2,.4,.4],[.26,.2,.46,.4]]
        for a,b in [(.45,.04),(.04,.45)]:
            rough=[(box,np.array([.50,a,b,.01])) for box in boxes]
            fine=[(box,np.array([.01,.97,.01,.01] if a>b else [.01,.01,.97,.01])) for box in boxes]
            self.assertIsNone(reconcile(rough,fine,overlap))

    def test_fragment_whole_and_separate(self):
        from detect import overlap
        from focus import recover_birds
        from PIL import Image
        import numpy as np
        data=io.BytesIO()
        Image.new('RGB',(1920,1080)).save(data,format='JPEG')
        preds=[dict(bird=[[100/1920,550/1080,150/1920,600/1080]],squirrel=[])]
        boxes=np.array([[[80,60,300,310],[400,100,500,200]]])/640
        scores=np.array([[[.01,.99,0,0],[.02,.98,0,0]]])
        answer=recover_birds({'K1':dict(search=[0,440])},['K1'],[data.getvalue()],[[1920,1080]],
                             preds,lambda a:(boxes,scores),overlap)
        self.assertEqual(answer['added'],1)
        self.assertAlmostEqual(preds[0]['bird'][1][0],400/1920)

class VisitDisplay(unittest.TestCase):
    def test_private_read_only_and_expiring(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            (root/'profile').write_bytes(b'{}')
            app=App(root)
            import hashlib
            from PIL import Image
            thumbs={}
            for i in range(1,5):
                buf=io.BytesIO()
                Image.new('RGB',(160,90),(i*45,0,0)).save(buf,'JPEG')
                thumbs[f'K{i}']=buf.getvalue()
            frames={k:dict(image_sha256=k[-1]*64,size=[1920,1080]) for k in thumbs}
            report=dict(capture=dict(frames=frames),views=[dict(camera=k) for k in thumbs])
            bindings={k:dict(camera=k,source=frames[k]['image_sha256'],original=[1920,1080],preview=[160,90],
                             sha256=hashlib.sha256(data).hexdigest(),bytes=len(data))
                      for k,data in thumbs.items()}
            app.keep_visit(report,dict(thumbs,K3=thumbs['K4'],K4=thumbs['K3']),True,bindings)
            self.assertIsNone(app.visit)
            app.keep_visit(report,thumbs,True,{})
            self.assertIsNone(app.visit)
            app.keep_visit(report,thumbs,True,bindings)
            first=app.read_visit()['visit']
            self.assertNotIn('images',first)
            self.assertNotIn('bindings',first)
            self.assertEqual(app.read_visit(first['id'])['visit']['bindings'],bindings)
            self.assertTrue(first['control'])
            self.assertNotIn('visit',app.info())
            self.assertEqual(len(app.read_visit(first['id'])['visit']['images']),4)
            app.keep_visit(report,thumbs,False,bindings)
            self.assertIsNone(app.read_visit(first['id'])['visit'])
            app.keep_visit(report,thumbs,True,bindings)
            self.assertFalse(app.read_visit()['visit']['control'])
            with patch('time.monotonic',return_value=app.visit['until']):
                self.assertIsNone(app.read_visit()['visit'])
            app.keep_visit(report,thumbs,False,bindings)
            app.post('/clear',{})
            self.assertIsNone(app.read_visit()['visit'])

    def test_incomplete_not_retained(self):
        with tempfile.TemporaryDirectory() as d:
            app=App(Path(d))
            app.keep_visit({'capture':{'error':'incomplete'}},{},False)
            self.assertIsNone(app.read_visit()['visit'])
