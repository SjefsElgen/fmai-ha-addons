"""Isolated single CPU batch. All paths come from the parent, never from ZIP names."""
import hashlib
import io
import json
import os
from pathlib import Path
import re
import resource
import sys
import time
import zipfile

MODEL_SHA = '98ecb558076658dd7fbb7533e8376ec09d07b3332e62f0cd10b5276420036c25'


def read_group(path):
    with zipfile.ZipFile(path) as z:
        files = sorted(z.infolist(), key=lambda f:f.filename)
        if not 1 <= len(files) <= 4:
            raise ValueError('group size')
        cameras, stamps, hashes, frames = [], set(), set(), []
        for item in files:
            match = re.fullmatch(r'(K[1-9][0-9]*)-((?:live-)?[0-9TZ.\-]{16,32})\.jpg',item.filename)
            if not match or not 0 < item.file_size <= 5000000 or item.flag_bits & 1:
                raise ValueError('invalid JPEG entry')
            camera, stamp = match.groups()
            raw = z.read(item)
            digest = hashlib.sha256(raw).digest()
            if camera in cameras or digest in hashes or (stamps and stamp not in stamps):
                raise ValueError('inconsistent group')
            cameras.append(camera)
            stamps.add(stamp)
            hashes.add(digest)
            frames.append(raw)
        return cameras, frames


def overlap(a,b):
    area = lambda box:(box[2]-box[0])*(box[3]-box[1])
    shared = 1
    for i in (0,1):
        shared *= max(0,min(a[i+2],b[i+2])-max(a[i],b[i]))
    return shared/max(1e-10,area(a)+area(b)-shared)


def classify(boxes, scores, region):
    import numpy as np
    left, top, w, h = region
    candidates = {'bird':[], 'squirrel':[]}
    for box,probs in zip(boxes,scores,strict=True):
        order = np.argsort(probs)
        label = ('background','bird','squirrel','other')[order[-1]]
        confidence = float(probs[order[-1]])
        if label == 'background' and confidence >= .65:
            continue
        x,y,r,b = box*640
        pos = np.clip([(x-left)/w,(y-top)/h,(r-left)/w,(b-top)/h],0,1).tolist()
        if (confidence < .65 or confidence-float(probs[order[-2]]) < .2
                or pos[0]>=pos[2] or pos[1]>=pos[3]):
            return None
        if label in candidates:
            candidates[label].append((confidence,pos))
    result = {}
    for label,items in candidates.items():
        keep = []
        for _,pos in sorted(items,reverse=True):
            if all(overlap(pos,other)<.7 for other in keep):
                keep.append(pos)
        result[label] = keep
    if any(overlap(a,b)>=.7 for a in result['bird'] for b in result['squirrel']):
        return None
    return result


def run(folder):
    os.nice(10)
    begin = time.monotonic()
    import numpy as np
    import onnxruntime as ort
    from PIL import Image
    model = folder/'model'
    with model.open('rb') as f:
        if hashlib.file_digest(f,'sha256').hexdigest()!=MODEL_SHA:
            raise ValueError('model')
    cameras,frames = read_group(folder/'images')
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = opts.inter_op_num_threads = 1
    opts.enable_cpu_mem_arena = opts.enable_mem_pattern = False
    for group in ['intra','inter']:
        opts.add_session_config_entry(f'session.{group}_op.allow_spinning','0')
    engine = ort.InferenceSession(str(model),opts,providers=['CPUExecutionProvider'])
    ready = time.monotonic()
    batch = np.full((len(frames),3,640,640),114/255,dtype=np.float32)
    regions, sizes = [], []
    for i,data in enumerate(frames):
        with Image.open(io.BytesIO(data),formats=['JPEG']) as im:
            w,h = im.size
            if min(w,h)<720 or max(w,h)<1280 or w*h>12000000:
                raise ValueError('dimensions')
            sizes.append([w,h])
            scale = 640/max(w,h)
            nw,nh = round(w*scale),round(h*scale)
            l,t = (640-nw)//2,(640-nh)//2
            regions.append((l,t,nw,nh))
            small = im.convert('RGB').resize((nw,nh),Image.Resampling.BILINEAR)
            batch[i,:,t:t+nh,l:l+nw] = np.asarray(small,dtype=np.float32).transpose(2,0,1)/255
    boxes,scores = engine.run(['boxes','scores'],{'images':batch})
    if (scores.shape!=boxes.shape or scores.shape!=(len(frames),64,4)
            or not np.isfinite(scores).all() or not np.isfinite(boxes).all()
            or not np.allclose(scores.sum(-1),1,rtol=0,atol=.001)
            or np.any((scores<0)|(scores>1)) or np.any((boxes<0)|(boxes>1))
            or np.any(boxes[:,:,:2]>boxes[:,:,2:])):
        raise ValueError('model output')
    views = [dict(camera=name,dimensions=sizes[i],pred=classify(boxes[i],scores[i],regions[i]))
             for i,name in enumerate(cameras)]
    return dict(views=views,verified=False,exposure_ms=None,model=MODEL_SHA,
                load_ms=round(1000*(ready-begin)),batch_ms=round(1000*(time.monotonic()-ready)),
                cpu_ms=round(1000*time.process_time()),peak_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)


if __name__ == '__main__':
    print(json.dumps(run(Path(sys.argv[1])),allow_nan=False))
