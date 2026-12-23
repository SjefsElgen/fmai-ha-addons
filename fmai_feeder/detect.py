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


def infer(engine,batch):
    import numpy as np
    boxes,scores = engine.run(['boxes','scores'],{'images':batch})
    if (scores.shape!=boxes.shape or scores.shape!=(len(batch),64,4)
            or not np.isfinite(scores).all() or not np.isfinite(boxes).all()
            or not np.allclose(scores.sum(-1),1,rtol=0,atol=.001)
            or np.any((scores<0)|(scores>1)) or np.any((boxes<0)|(boxes>1))
            or np.any(boxes[:,:,:2]>boxes[:,:,2:])):
        raise ValueError('model output')
    return boxes,scores


def run(folder):
    os.nice(10)
    begin = time.monotonic()
    if sys.argv[-1]=="--quick":
        from quick import predict
        return dict(predict(folder),cpu_ms=round(1000*time.process_time()),
                    peak_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    import numpy as np
    import onnxruntime as ort
    from packing import pack, unpack, preview
    model = folder/'model'
    with model.open('rb') as f:
        if hashlib.file_digest(f,'sha256').hexdigest()!=MODEL_SHA:
            raise ValueError('model')
    cameras,frames = read_group(folder/'images')
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 1
    opts.inter_op_num_threads = 1
    opts.enable_cpu_mem_arena = opts.enable_mem_pattern = False
    for group in ['intra','inter']:
        opts.add_session_config_entry(f'session.{group}_op.allow_spinning','0')
    engine = ort.InferenceSession(str(model),opts,providers=['CPUExecutionProvider'])
    ready = time.monotonic()
    path = folder/'profile'
    profile = json.loads(path.read_bytes()) if path.exists() else {}
    batch,tiles,sizes = pack(cameras,frames,profile)
    first=None
    if (folder/'origin').is_file():
        origin=(folder/'origin').read_text()
        i=cameras.index(origin)
        index=next(j for j,parts in enumerate(tiles) if any(t.view==i for t in parts))
        b1,s1=infer(engine,batch[index:index+1])
        pred=unpack([tiles[index]],sizes,b1,s1,classify,overlap)[i]
        first=dict(camera=origin,pred=pred,verified=False,
                   state='uncertain' if pred is None else 'positive' if any(pred.values()) else 'empty_view',
                   elapsed_ms=round(1000*(time.monotonic()-begin)))
        (folder/'first.tmp').write_text(json.dumps(first,allow_nan=False))
        (folder/'first.tmp').replace(folder/'first')
        remaining=[j for j in range(len(tiles)) if j!=index]
        boxes=np.empty((len(tiles),64,4),dtype=b1.dtype)
        scores=np.empty_like(boxes)
        boxes[index],scores[index]=b1[0],s1[0]
        if remaining:
            boxes[remaining],scores[remaining]=infer(engine,batch[remaining])
    else:
        boxes,scores=infer(engine,batch)
    del batch
    reasons = {}
    rough={}
    preds = unpack(tiles,sizes,boxes,scores,classify,overlap,reasons,rough)
    from focus import refine
    recovered=None if first else refine(profile,cameras,frames,sizes,rough,preds,reasons,lambda x:infer(engine,x),overlap)
    from focus import recover_birds
    search=None if first or recovered is not None else recover_birds(
        profile,cameras,frames,sizes,preds,lambda x:infer(engine,x),overlap)
    del engine
    views = [dict(camera=name,dimensions=sizes[i],pred=preds[i]) for i,name in enumerate(cameras)]
    estimate=preview(views,profile,{cameras[i]:v for i,v in reasons.items()})
    from species import suggest,frontal
    try:
        front=frontal(views,profile,estimate,rough,reasons,overlap)
        species=suggest(folder/'species',frames,views,opts,front)
    except Exception:
        # The optional classifier must not invalidate a successful detection.
        species=dict(error='unavailable',verified=False)
    return dict(views=views,first=first,species=species,abstentions={cameras[i]:v for i,v in reasons.items()},verified=False,exposure_ms=None,model=MODEL_SHA,
                search=search,tensors=len(tiles)+int(recovered is not None or search is not None),focus=recovered,preview=estimate,
                load_ms=round(1000*(ready-begin)),batch_ms=round(1000*(time.monotonic()-ready)),
                cpu_ms=round(1000*time.process_time()),peak_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)


if __name__ == '__main__':
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    print(json.dumps(run(Path(sys.argv[1])),allow_nan=False))
