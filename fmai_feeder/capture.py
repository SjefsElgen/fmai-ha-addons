"""One bounded historical Protect batch. No subscriptions or configurable hosts."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
from io import BytesIO
import json
import os
import re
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
    connection = HTTPConnection('supervisor', timeout=5)
    path = '/core/api/unifiprotect/snapshot/' + entry + '/' + camera + '/' + stamp
    try:
        connection.request('GET', path, headers={
            'Authorization': 'Bearer ' + os.environ['SUPERVISOR_TOKEN'],
            'Accept': 'image/jpeg', 'Cache-Control': 'no-store'})
        with connection.getresponse() as r:
            if r.status != 200:
                return dict(error='source_http', status=r.status)
            if (r.headers.get_content_type() != 'image/jpeg'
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
                    or not data.startswith(b'\xff\xd8') or not data.endswith(b'\xff\xd9')):
                return dict(error='incomplete')
            return dict(data=data, requested_ms=start, received_ms=clock(),
                        bytes=len(data), sha256=sha256(data).hexdigest(), exposure_ms=None)
    except (HTTPException, OSError, ValueError, KeyError):
        return dict(error='transport')
    finally:
        connection.close()


def collect(folder, profile, options, stamp_ms, limits, review):
    from PIL import Image
    registry = sources(profile, options)
    stamp = datetime.fromtimestamp(stamp_ms / 1000, timezone.utc).isoformat(
        timespec='milliseconds').replace('+00:00', 'Z')
    deadline = time.monotonic() + 5
    with ThreadPoolExecutor(max_workers=4) as executor:
        jobs = {k: executor.submit(get_frame, options['entry'], v, stamp, limits[k], deadline)
                for k, v in registry.items()}
        info = {k: job.result() for k, job in jobs.items()}
    data = {k: v.pop('data', None) for k, v in info.items()}
    evidence = dict(ordered_ms=stamp_ms, frames=info, verified=False)
    if any(not b for b in data.values()) or len({v['sha256'] for v in info.values()}) != 4:
        return dict(evidence, error='incomplete')
    thumbs = {}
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
    with ZipFile(folder / 'images', 'x') as archive:
        for k, raw in data.items():
            archive.writestr(k + '-' + stamp.replace(':', '-') + '.jpg', raw)
    return dict(evidence, thumbnails=thumbs)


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
    if body.get('control') is True and set(body) <= {'control', 'ordered_ms'}:
        # Whole UTC seconds match the working historical Protect card.
        at = body.get('ordered_ms', now // 1000 * 1000 - 30000)
        if type(at) is not int or not 5000 <= now - at <= 86400000:
            raise ValueError('control time')
        return profile, options, at, dict.fromkeys(registry, CAP), True
    stamp, limits = body.get('round'), body.get('limits')
    if (set(body) != {'round', 'limits', 'profile_sha256'} or type(stamp) is not int
            or not 0 <= now - stamp <= 5000 or type(limits) is not dict
            or set(limits) != set(registry)
            or any(type(n) is not int or not 0 < n <= CAP for n in limits.values())
            or body['profile_sha256'] != sha256(raw).hexdigest()):
        raise ValueError('claim')
    return profile, options, stamp, limits, False
