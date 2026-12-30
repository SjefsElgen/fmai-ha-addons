"""Single-request HA Ingress service. Historical JPEG reads via Core only."""
import base64
import secrets
import storage
import re
import capture
import quick as trigger
import hashlib
import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import platform
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

from detect import MODEL_SHA
from species import SPECIES_SHA
from packing import validate_profile

LIMITS = {'model':37428908,'images':20500000,'profile':32768,'species':21950811}
INGRESS = '172.30.32.2'


def available():
    for line in Path('/proc/meminfo').read_text().splitlines():
        if line.startswith('MemAvailable:'):
            return int(line.split()[1])
    return 0


def swapped():
    return sum(int(s.split()[1]) for s in Path('/proc/vmstat').read_text().splitlines()
               if s.startswith(('pswpin ','pswpout ')))


def execute(folder, notify=None, *, quick=False):
    start,free,swap = time.monotonic(),available(),swapped()
    if free < 950*1024:
        return dict(error='low_memory',available_kib=free)
    with subprocess.Popen([sys.executable,'-I','-B','detect.py',str(folder)]+(['--quick'] if quick else []),
            stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
            env={k:os.environ[k] for k in ('OPENBLAS_NUM_THREADS','OMP_NUM_THREADS') if k in os.environ}) as p:
        low = free
        try:
            while True:
                try:
                    data,_ = p.communicate(timeout=.1)
                    break
                except subprocess.TimeoutExpired:
                    if notify and (folder/'first').is_file():
                        notify(json.loads((folder/'first').read_bytes()))
                        notify=None
                    low = min(low,available())
                    if low<320*1024 or swapped()!=swap or time.monotonic()-start>(10 if quick else 45):
                        return dict(error='capacity_guard',lowest_kib=low)
            if p.returncode:
                return dict(error='invalid_batch_or_runtime')
            return dict(json.loads(data),available_kib=free,lowest_kib=low,
                        wall_ms=round(1000*(time.monotonic()-start)),energy_wh=None)
        finally:
            if p.poll() is None:
                p.kill()


class App:
    def __init__(self,folder,assets=None):
        self.assets=assets
        self.errors=[] if assets is None else storage.restore(
            assets,folder,dict(model=MODEL_SHA,species=SPECIES_SHA),LIMITS,self.validate)
        self.folder = folder
        self.visit = None
        self.report = None
        self.review = {}
        self.last = -1000
        self.last_event = None
        self.credit = 180
        self.updated = time.monotonic()
        self.expiry = 0

    @staticmethod
    def validate(profile):
        validate_profile(profile)
        if any("entry" in v or "entity" in v for v in profile.values()):
            capture.inventory(profile)

    def reserve(self, args=None):
        # One slot initially, one earned per three minutes, at most three
        # saved. A control consumes all accumulated burst allowance.
        now = time.monotonic()
        stamp = None
        if (args and not args[-1] and not args[1].get('clip') and
                all(c.get('burst') is True for c in args[0].values())):
            stamp = args[2]
        credit = min(540, self.credit + now - self.updated)
        if stamp is None or self.last_event is None:
            if now-self.last < 180:
                return False
        elif stamp-self.last_event < 30000:
            return False
        if credit < 180:
            return False
        self.credit = credit-180 if stamp is not None else 0
        self.last_event = stamp
        self.last = self.updated = now
        return True

    def keep_visit(self, report, thumbs, control, bindings=None):
        # Independent of one-time diagnostics. Retain one complete, read-only
        # group. Never combine a previous estimate with newer frames.
        if (report.get('error') or report['capture'].get('error') or
                len(thumbs)!=4 or len(report.get('views',[]))!=4 or
                {v['camera'] for v in report['views']}!=set(thumbs) or
                any(not data or len(data)>300000 for data in thumbs.values())):
            return
        from io import BytesIO
        from PIL import Image
        frames = report['capture'].get('frames', {})
        if not bindings or set(bindings) != set(thumbs) or len(set(thumbs.values())) != 4:
            return
        for k, data in thumbs.items():
            try:
                with Image.open(BytesIO(data), formats=['JPEG']) as im:
                    preview = list(im.size)
            except (OSError, ValueError, Image.DecompressionBombError):
                return
            original = frames.get(k, {}).get('size')
            if (not original or preview[0]>800 or preview[1]>450 or
                    abs(preview[0]*original[1]-preview[1]*original[0])>max(original)):
                return
            source = frames.get(k, {}).get('image_sha256')
            if (not isinstance(source, str) or not re.fullmatch('[0-9a-f]{64}', source)
                    or bindings[k] != dict(camera=k, source=source, original=original, preview=preview,
                                           sha256=hashlib.sha256(data).hexdigest(), bytes=len(data))):
                return
        if self.visit and control and not self.visit['control']:
            return
        self.visit=dict(id=secrets.token_hex(16),control=control,
            profile=hashlib.sha256((self.folder/'profile').read_bytes()).hexdigest(),
            report=report,bindings=bindings,images=dict(thumbs),until=time.monotonic()+86400)

    def read_visit(self, key=None):
        self.cleanup()
        v=self.visit
        if not v or (key is not None and not secrets.compare_digest(key,v['id'])):
            return dict(visit=None)
        out={k:v[k] for k in ('id','control','profile','report')}
        if key is not None:
            out['bindings']=v['bindings']
            out['images']={k:base64.b64encode(data).decode() for k,data in v['images'].items()}
        return dict(visit=out)

    def cleanup(self):
        if self.visit and time.monotonic()>=self.visit['until']:
            self.visit=None
        if time.monotonic() >= self.review.get("until", 0):
            self.review = {}
        if time.monotonic()>=self.expiry:
            for name in ('images','model.part','species.part','images.part','profile.part'):
                (self.folder/name).unlink(missing_ok=True)
            self.report = None

    def info(self):
        path=self.folder/'profile'
        cameras=sorted(json.loads(path.read_bytes())) if path.is_file() else []
        return dict(persistent=self.assets is not None,invalid=self.errors,cameras=cameras,version='0.5.9',machine=platform.machine(),available_kib=available(),
                    cooldown_s=max(0,180-int(time.monotonic()-self.last)),
                    ready=[k for k in LIMITS if (self.folder/k).is_file()],
                    offsets={k:p.stat().st_size if (p:=self.folder/(k+'.part')).exists() else 0 for k in LIMITS},
                    result=self.report)

    def post(self,path,body,notify=None):
        if path=='/review':
            key = body.get('key')
            if (not self.review or time.monotonic() >= self.review['until']
                    or type(key) is not str or not re.fullmatch('[a-f0-9]{32}',key)
                    or not secrets.compare_digest(key,self.review['key'])):
                raise ValueError()
            thumb = self.review['images'][body['camera']]
            start = body.get('offset', 0)
            if type(start) is not int or not 0 <= start < len(thumb):
                raise ValueError()
            part = thumb[start:start+24000]
            if start+len(part) == len(thumb):
                del self.review['images'][body['camera']]
            return dict(jpeg=base64.b64encode(part).decode(), size=len(thumb))
        if path=='/capture':
            if self.last_event is None and time.monotonic()-self.last < 180:
                return dict(error='cooldown')
            state = self.info()
            if set(state['ready']) - ({'species','images'} if 'album_sha256' in body else {'species'}) != {'profile', 'model'} or any(state['offsets'].values()):
                return dict(error='not_ready')
            if available() < 950*1024:
                return dict(error='low_memory')
            received = capture.clock()
            share=body.get('share_visit',False)
            if 'share_visit' in body:
                if (share is not True or body.get('control') is not True or body.get('clip') is not True
                        or 'ordered_ms' not in body or body.get('illumination')):
                    raise ValueError('visit')
                body={k:v for k,v in body.items() if k!='share_visit'}
            review_key = None
            if 'review_key' in body:
                review_key = body['review_key']
                if (body.get('control') is not True or body.get('clip') is not True
                        or type(review_key) is not str or not re.fullmatch('[a-f0-9]{32}',review_key)):
                    raise ValueError()
                body = {k:v for k,v in body.items() if k!='review_key'}
            snapshot=body.get('snapshot',False)
            live=body.get('live',False)
            if type(snapshot)!=bool or type(live)!=bool or (live and
                    (not snapshot or not review_key or 'ordered_ms' in body)):
                raise ValueError()
            body={k:v for k,v in body.items() if k not in ('snapshot','live')}
            origin=body.get('origin')
            if snapshot and not origin:
                raise ValueError()
            if 'origin' in body:
                if type(origin) is not str:
                    raise ValueError()
                body={k:v for k,v in body.items() if k!='origin'}
            album=body.get('album_sha256')
            if 'album_sha256' in body:
                if (not origin or snapshot or 'control' in body or type(album)!=str
                        or not re.fullmatch('[a-f0-9]{64}',album)):
                    raise ValueError('album order')
                body={k:v for k,v in body.items() if k!='album_sha256'}
            args = capture.admit(self.folder, body, received)
            if album:
                if not args[1].get('clip') or args[-1] or not (self.folder/'images').is_file():
                    raise ValueError('album source')
                with (self.folder/'images').open('rb') as f:
                    if hashlib.file_digest(f,'sha256').hexdigest()!=album:
                        return dict(error='changed_group')
            if origin is not None and (origin not in args[0] or not args[1].get('clip')
                    or args[1].get('illumination') or (args[-1] and not review_key)):
                raise ValueError()
            if live:
                args=(*args[:2],received,*args[3:])
            if not self.reserve(args):
                return dict(error='cooldown')
            self.review = {}
            self.report = None
            try:
                if album:
                    from datetime import datetime, timezone
                    import zipfile
                    stamp=datetime.fromtimestamp(args[2]/1000,timezone.utc).isoformat(
                        timespec='milliseconds').replace('+00:00','Z').replace(':','-')
                    try:
                        with zipfile.ZipFile(self.folder/'images') as archive:
                            if archive.namelist()!=[origin+'-'+stamp+'.jpg']:
                                return dict(error='album_source')
                    except zipfile.BadZipFile:
                        return dict(error='album_source')
                    photo=execute(self.folder)
                    (self.folder/'images').unlink(missing_ok=True)
                    views=photo.get('views',[])
                    if len(views)!=1 or views[0].get('camera')!=origin or photo.get('error'):
                        return dict(error='album_source')
                    if notify:
                        notify(dict(ordered_ms=args[2],album_sha256=album,photograph=photo,verified=False))
                if snapshot:
                    initial=trigger.snapshot(self.folder,args,origin,execute,live or not args[-1])
                    if notify:
                        notify(dict(ordered_ms=args[2],first=initial,verified=False,
                                    elapsed_ms=round(1000*(time.monotonic()-self.last))))
                # A recent recording may not yet be addressable. Wait once,
                # without polling, while retaining the original event timestamp.
                if live or not args[-1]:
                    time.sleep(max(0, min(30, (args[2]+30000-capture.clock())/1000)))
                    if available() < 950*1024:
                        return dict(error='low_memory')
                # Ask for thumbnails only after admission. Do not change the
                # automatic capture parameters or give it a manual review key.
                evidence = capture.collect(self.folder, *args[:-1], bool(album) or args[-1])
                if not args[-1]:
                    evidence['admission_delay_ms'] = received-args[2]
                thumbs = evidence.pop('thumbnails', {})
                bindings = evidence.pop('thumbnail_bindings', {})
                elapsed = round(1000*(time.monotonic()-self.last))
                if 'error' in evidence or args[1].get('illumination'):
                    result={}
                elif origin and not snapshot and not album:
                    (self.folder/'origin').write_text(origin)
                    def early(first):
                        if notify:
                            notify(dict(ordered_ms=args[2],first=first,verified=False,
                                        elapsed_ms=round(1000*(time.monotonic()-self.last))))
                    result=execute(self.folder,early)
                else:
                    result=execute(self.folder)
                if album:
                    result['album_sha256']=album
                if snapshot:
                    result["first"]=initial
                self.report = dict(result, **{'capture':evidence, 'verified':False,
                    'capture_ms':elapsed, 'total_ms':round(1000*(time.monotonic()-self.last))})
                self.expiry = time.monotonic()+900
                if album or share:
                    self.keep_visit(self.report,thumbs,share,bindings)
                if thumbs and not album:
                    self.review = dict(key=review_key or secrets.token_hex(16), images=thumbs, until=time.monotonic()+180)
                    return dict(self.report, review_key=self.review['key'])
                return self.report
            finally:
                for file in ('images','origin','first','first.tmp'):
                    (self.folder/file).unlink(missing_ok=True)
        if path=='/run':
            if time.monotonic()-self.last<180:
                return dict(error='cooldown')
            if not all((self.folder/k).is_file() for k in ('images','model')):
                return dict(error='missing_files')
            expected=body.get('images_sha256')
            if expected is not None:
                with (self.folder/'images').open('rb') as f:
                    if hashlib.file_digest(f,'sha256').hexdigest()!=expected:
                        return dict(error='changed_group')
            if not self.reserve():
                return dict(error='cooldown')
            self.report=None
            try:
                self.report=execute(self.folder)
                self.expiry=time.monotonic()+900
                return self.report
            finally:
                (self.folder/'images').unlink(missing_ok=True)
        if path=='/clear':
            self.visit=None
            self.review = {}
            if self.assets is not None:
                for name in storage.NAMES:
                    (self.assets/name).unlink(missing_ok=True)
                    (self.assets/(name+'.pending')).unlink(missing_ok=True)
                storage.sync_directory(self.assets)
                self.errors=[]
            self.expiry=0
            self.cleanup()
            (self.folder/'species').unlink(missing_ok=True)
            (self.folder/'model').unlink(missing_ok=True)
            (self.folder/'profile').unlink(missing_ok=True)
            return self.info()
        if path!='/upload' or body.get('name') not in LIMITS:
            raise ValueError()
        name=body['name']
        target=self.folder/name
        staging=self.folder/(name+'.part')
        offset=body['offset']
        chunk=base64.b64decode(body['data'],validate=True)
        if (type(offset)!=int or offset<0 or not chunk or offset+len(chunk)>LIMITS[name] or
                (offset and (not staging.exists() or staging.stat().st_size!=offset))):
            raise ValueError()
        self.expiry=time.monotonic()+900
        if offset==0:
            self.report=None
            if name=='images':
                target.unlink(missing_ok=True)
        with staging.open('ab' if offset else 'wb') as stream:
            stream.write(chunk)
        if body.get('final') is True:
            with staging.open('rb') as stream:
                digest=hashlib.file_digest(stream,'sha256').hexdigest()
            if digest!=body.get('sha256') or (name=='model' and digest!=MODEL_SHA) or (name=='species' and digest!=SPECIES_SHA):
                staging.unlink()
                raise ValueError()
            if name=="profile":
                profile = json.loads(staging.read_bytes())
                self.validate(profile)
            if name in storage.NAMES:
                if self.assets is not None:
                    storage.commit(self.assets,name,staging,digest)
                    self.errors=[n for n in self.errors if n!=name]
                self.visit=None
            staging.replace(target)
        return dict(received=offset+len(chunk),ready=target.exists())


class Handler(BaseHTTPRequestHandler):
    timeout=15

    def log_message(self,*args):
        pass

    def answer(self,data,code=200,mime='application/json'):
        raw=data if isinstance(data,bytes) else json.dumps(data).encode()
        self.send_response(code)
        self.send_header('Content-Type',mime)
        self.send_header('Content-Length',str(len(raw)))
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.client_address[0]!=INGRESS:
            return self.answer({},403)
        self.server.app.cleanup()
        if self.path=='/':
            return self.answer(Path('index.html').read_bytes(),200,'text/html; charset=utf-8')
        visit=re.fullmatch(r'/visit(?:/([a-f0-9]{32}))?',self.path)
        if visit:
            return self.answer(self.server.app.read_visit(visit[1]))
        if self.path=='/status':
            return self.answer(self.server.app.info())
        self.answer({},404)

    def do_POST(self):
        if self.client_address[0]!=INGRESS or self.headers.get_content_type()!='application/json':
            return self.answer({},403)
        sent=False
        def early(first):
            nonlocal sent
            sent=True
            try:
                self.answer(first,202)
                self.wfile.flush()
            except OSError:
                pass  # Complete the original job even after a lost acknowledgement.
        try:
            length=int(self.headers['Content-Length'])
            if not 0<length<=3000000:
                raise ValueError()
            body=json.loads(self.rfile.read(length))
            if not isinstance(body,dict):
                raise ValueError()
            self.server.app.cleanup()
            result=self.server.app.post(self.path,body,early)
        except (TypeError,KeyError,ValueError,OSError):
            if not sent:
                self.answer(dict(error='invalid_request'),400)
            return
        if not sent:
            self.answer(result)


if __name__=='__main__':
    os.umask(0o077)
    with TemporaryDirectory() as d, HTTPServer(('0.0.0.0',8099),Handler) as server:
        server.app=App(Path(d),Path('/data/feeder-assets'))
        server.timeout=30
        while True:
            server.handle_request()
            server.app.cleanup()
