"""One bounded historical Protect batch. No subscriptions or configurable hosts."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
from io import BytesIO
import json
import os
import re
import sys
import subprocess
from tempfile import TemporaryDirectory
from pathlib import Path
import time
from zipfile import ZipFile

CAP = 5_000_000


def clock():
    return time.time_ns() // 1_000_000


def sources(profile, options):
    entry = options.get('entry')
    cameras = options.get('cameras')
    if (not isinstance(entry, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}', entry)
            or not isinstance(cameras, list) or len(cameras) != 4 or len(profile) != 4
            or any(not isinstance(c, str) or not re.fullmatch(r'camera\.[a-z0-9_]+', c)
                   for c in cameras) or len(set(cameras)) != 4):
        raise ValueError('inventory')
    return dict(zip(sorted(profile), cameras, strict=True))


def get_frame(entry, camera, stamp, cap, deadline):
    # Only this fixed supervisor route receives the app's Core credential.
    start = clock()
    video = isinstance(stamp, tuple)
    mime = 'video/mp4' if video else 'image/jpeg'
    connection = HTTPConnection('supervisor', timeout=15 if video else 5)
    route = 'video' if video else 'snapshot'
    path = '/core/api/unifiprotect/' + route + '/' + entry + '/' + camera + '/' + (
        '/'.join(stamp) if video else stamp or "")
    try:
        if stamp is None:
            path = "/core/api/camera_proxy/" + camera
        connection.request('GET', path, headers={
            'Authorization': 'Bearer ' + os.environ['SUPERVISOR_TOKEN'],
            'Accept': mime, 'Cache-Control': 'no-store'})
        with connection.getresponse() as r:
            if r.status != 200:
                return dict(error='source_http', status=r.status)
            if (r.headers.get_content_type() != mime
                    or int(r.getheader('Content-Length', '0')) > cap):
                return dict(error='invalid_response')
            data = bytearray()
            while len(data) <= cap and time.monotonic() < deadline:
                block = r.read1(min(65536, cap + 1 - len(data)))
                if not block:
                    break
                data.extend(block)
            if (time.monotonic() >= deadline or not 0 < len(data) <= cap
                    or len(data) != int(r.getheader('Content-Length', len(data)))
                    or (video and data[4:8] != b'ftyp')
                    or (not video and (not data.startswith(b'\xff\xd8') or not data.endswith(b'\xff\xd9')))):
                return dict(error='incomplete')
            return dict(data=data, requested_ms=start, received_ms=clock(),
                        bytes=len(data), sha256=sha256(data).hexdigest(), exposure_ms=None)
    except (HTTPException, OSError, ValueError, KeyError):
        return dict(error='transport')
    finally:
        connection.close()


def decode_group(root):
    # Separate decoder from the credential-bearing parent and from inference.
    from server import available, swapped
    initial_swap = swapped()
    started = time.monotonic()
    with subprocess.Popen([sys.executable,'-I','-B','clip.py',str(root)],
            env={'OPENBLAS_NUM_THREADS':'1','OMP_NUM_THREADS':'1'},
            stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL) as p:
        try:
            while True:
                try:
                    output, _ = p.communicate(timeout=.1)
                    if p.returncode:
                        raise ValueError('decode')
                    return json.loads(output)
                except subprocess.TimeoutExpired:
                    if available()<320*1024 or swapped()!=initial_swap or time.monotonic()-started>32:
                        raise ValueError('capacity')
        finally:
            if p.poll() is None:
                p.kill()


def collect(folder, profile, options, stamp_ms, limits, review):
    from PIL import Image
    registry = sources(profile, options)
    illumination = options.get('illumination',False)
    def iso(delta):
        return datetime.fromtimestamp((stamp_ms+delta)/1000, timezone.utc).isoformat(
            timespec='milliseconds').replace('+00:00','Z')
    stamps = dict.fromkeys(registry,iso(0))
    shifts = {}
    if options.get('clip'):
        # A late visual response appears later on the recorder timeline.
        # Move both ends equally, retaining the same byte cap and tail selector.
        bounds = (-2000,1000) if illumination else (-500,500)
        for k in registry:
            shift = profile[k].get('video_shift_ms',0)
            if type(shift) is not int or abs(shift)>1250:
                raise ValueError('video shift')
            shifts[k] = shift
            stamps[k] = tuple(iso(shift+d) for d in bounds)
    deadline = time.monotonic() + (15 if options.get('clip') else 5)
    with ThreadPoolExecutor(max_workers=4) as executor:
        jobs = {k: executor.submit(get_frame, options['entry'], v, stamps[k], limits[k], deadline)
                for k, v in registry.items()}
        info = {k: job.result() for k, job in jobs.items()}
    for k,shift in shifts.items():
        info[k]['video_shift_ms'] = shift
        info[k]['target_ms'] = stamp_ms + shift
    data = {k: v.pop('data', None) for k, v in info.items()}
    evidence = dict(ordered_ms=stamp_ms, frames=info, verified=False)
    if any(not b for b in data.values()) or len({v['sha256'] for v in info.values()}) != 4:
        return dict(evidence, error='incomplete')
    if options.get('clip'):
        evidence['basis'] = 'relative_to_requested_end'
        try:
            with TemporaryDirectory(dir=folder) as tmp:
                root = Path(tmp)
                (root/'profile').write_text(json.dumps(profile))
                for i,k in enumerate(registry):
                    (root/f'{i}.mp4').write_bytes(data.pop(k))
                if illumination:
                    (root/'illumination').touch()
                start = time.monotonic()
                stats = decode_group(root)
                evidence['decode_ms'] = round(1000*(time.monotonic()-start))
                timings = stats.pop('times')
                evidence.update(stats)
                for i,k in enumerate(registry):
                    if illumination:
                        info[k].update(timings[i])
                        continue
                    data[k] = (root/f'{i}.jpg').read_bytes()
                    info[k].update(timings[i],image_sha256=sha256(data[k]).hexdigest())
                if illumination:
                    evidence['illumination'] = True
                    if any('error' in t for t in timings):
                        evidence['error'] = 'partial_illumination'
                    return evidence
                offsets = [t['residual_ms'] for t in timings]
                evidence['selection_spread_ms'] = round(max(offsets)-min(offsets),3)
                if max(map(abs,offsets))>125 or len({r['image_sha256'] for r in info.values()})!=4:
                    return dict(evidence, error='selection_unreliable')
        except (OSError, ValueError, subprocess.SubprocessError):
            return dict(evidence, error='decode_failed')
        stamp = datetime.fromtimestamp(stamp_ms/1000, timezone.utc).isoformat(
            timespec='milliseconds').replace('+00:00','Z')
    thumbs = {}
    bindings = {}
    for k, raw in data.items():
        with Image.open(BytesIO(raw), formats=['JPEG']) as im:
            info[k]['size'] = list(im.size)
            if (list(im.size) != profile[k]['size'] or im.width < 1280
                    or im.height < 720 or im.width * im.height > 12_000_000):
                return dict(evidence, error='source_mismatch')
            if review:
                im.draft('RGB', (640, 360))
                im.thumbnail((800, 450))
                buf = BytesIO()
                im.save(buf, 'JPEG', quality=88)
                thumbs[k] = buf.getvalue()
                if 'image_sha256' in info[k]:
                    bindings[k] = dict(camera=k, source=info[k]['image_sha256'],
                                       original=info[k]['size'], preview=list(im.size),
                                       sha256=sha256(thumbs[k]).hexdigest(), bytes=len(thumbs[k]))
    with ZipFile(folder / 'images', 'x') as archive:
        for k, raw in data.items():
            archive.writestr(k + '-' + stamp.replace(':', '-') + '.jpg', raw)
    return dict(evidence, thumbnails=thumbs, thumbnail_bindings=bindings)


def inventory(profile):
    entries = {cam.get('entry') for cam in profile.values()}
    if len(entries) != 1:
        raise ValueError('entry')
    options = dict(entry=entries.pop(), cameras=[profile[k].get('entity') for k in sorted(profile)])
    sources(profile, options)
    return options


def admit(folder, body, now):
    raw = (folder / 'profile').read_bytes()
    profile = json.loads(raw)
    options = inventory(profile)
    registry = sources(profile, options)
    if (body.get('control') is True and body.get('illumination') is True and
            set(body) == {'control','ordered_ms','illumination'}):
        at = body['ordered_ms']
        if type(at) is not int or not 30000 <= now-at <= 86400000:
            raise ValueError('calibration time')
        options.update(clip=True,illumination=True)
        return profile,options,at,dict.fromkeys(registry,CAP),True
    if body.get('control') is True and set(body) <= {'control', 'ordered_ms', 'clip'}:
        if type(body.get('clip', False)) is not bool:
            raise ValueError('clip')
        options['clip'] = body.get('clip', False)
        # Whole UTC seconds match the working historical Protect card.
        at = body.get('ordered_ms', now // 1000 * 1000 - 30000)
        if type(at) is not int or not 5000 <= now - at <= 86400000:
            raise ValueError('control time')
        return profile, options, at, dict.fromkeys(registry, CAP), True
    # Single-threaded HTTPServer may still be finishing the previous
    # request. Never move a queued event forward to the arrival time.
    burst = all(c.get('burst') is True and not c.get('clip') for c in profile.values())
    # A pinned video order may arrive during the existing readiness wait.
    # Leave the event time, reservation interval and source limits untouched.
    video = all(cam.get('clip') is True for cam in profile.values())
    stamp, limits = body.get('round'), body.get('limits')
    if (set(body) != {'round', 'limits', 'profile_sha256'} or type(stamp) is not int
            or not 0 <= now - stamp <= (30000 if burst or video else 5000) or type(limits) is not dict
            or set(limits) != set(registry)
            or any(type(n) is not int or not 0 < n <= CAP for n in limits.values())
            or body['profile_sha256'] != sha256(raw).hexdigest()):
        raise ValueError('claim')
    options['clip'] = video
    return profile, options, stamp, limits, False
