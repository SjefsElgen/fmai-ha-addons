"""One optional, local European species suggestion. Never changes a count."""
import hashlib
from io import BytesIO
import time

SPECIES_SHA='2c0188a940a87a5c0b81909b3c66593b276bd6d4334c65efaeeec6f76b5ec050'
LABELS={132:'BLACKBIRD',221:'BLUE_TIT',234:'NUTHATCH',246:'TREE_SPARROW',
        257:'GREENFINCH',262:'ROBIN',303:'GREAT_SPOTTED_WOODPECKER',
        304:'GREAT_TIT',343:'HOUSE_SPARROW'}


def candidate(views):
    best=0
    result=None
    for i,v in enumerate(views):
        w,h=v['dimensions']
        for box in (v['pred'] or {}).get('bird',[]):
            x,y,r,b=box
            area=(r-x)*w*(b-y)*h
            if min(x,y,1-r,1-b)>.01 and min((r-x)*w,(b-y)*h)>=64 and area>best:
                best=area
                result=i,box
    return result


def rank(logits):
    import numpy as np
    if logits.shape!=(707,) or not np.isfinite(logits).all():
        raise ValueError('invalid species output')
    scores=np.exp(logits-logits.max())
    scores/=scores.sum()
    second,top=scores.argsort()[-2:]
    code=LABELS.get(int(top)) if scores[top]>=.30 and scores[top]-scores[second]>=.10 else None
    return code,round(float(scores[top]),5)


def suggest(path,frames,views,options,front=None):
    import numpy as np
    import onnxruntime as ort
    from PIL import Image
    target=front[:2] if front else candidate(views)
    if not target or not path.is_file():
        return None
    start=time.process_time()
    with path.open('rb') as f:
        if hashlib.file_digest(f,'sha256').hexdigest()!=SPECIES_SHA:
            raise ValueError('species weights')
    session=ort.InferenceSession(str(path),options,providers=['CPUExecutionProvider'])
    result=portrait(session,frames,views,target)
    if front:
        result['perch']=front[2]
    if len(views)==1:
        others=[]
        for box in (views[0]['pred'] or {}).get('bird',[]):
            if len(others)>=2:
                break
            if box!=target[1] and candidate([dict(views[0],pred={'bird':[box]})]):
                others.append(portrait(session,frames,views,(0,box)))
        if others:
            result['others']=others
    return dict(result,cpu_ms=round(1000*(time.process_time()-start)))


def portrait(session,frames,views,target):
    import numpy as np
    from PIL import Image
    i,box=target
    with Image.open(BytesIO(frames[i]),formats=['JPEG']) as im:
        x,y,r,b=box
        cx,cy=(x+r)*im.width/2,(y+b)*im.height/2
        pad=max((r-x)*im.width,(b-y)*im.height)*.62
        crop=im.crop(tuple(round(v) for v in (cx-pad,cy-pad,cx+pad,cy+pad)))
        rgb=crop.convert('RGB').resize((256,256),Image.Resampling.BILINEAR)
    a=np.asarray(rgb,dtype=np.float32)/255
    data=((a-(.5248,.5372,.5086))/(.2135,.2103,.2622)).astype('f').transpose(2,0,1)
    code,score=rank(session.run(['logits'],{'crop':data[None]})[0][0])
    return dict(model=SPECIES_SHA,camera=views[i]['camera'],box=box,
                code=code,score=score,verified=False)


def frontal(views,profile,estimate,rough,reasons,overlap):
    """An uncertain box may guide a crop, never increase the count."""
    if not estimate or estimate['estimate']['bird']!=1:
        return None
    key,entry=next((k,v) for k,v in estimate['support'].items() if v['label']=='bird')
    for i,v in enumerate(views):
        camera=v['camera']
        cam=profile[camera]
        if cam.get('front')!=key:
            continue
        w,h=v['dimensions']
        if v['pred'] is not None:
            if camera not in entry['cameras']:
                continue
            boxes=v['pred']['bird']
        elif reasons.get(i)=='class_or_box':
            proposals=rough.get(i,[])
            if not proposals or any(p[1]<.35 or p[2]+p[3]>.10 for _,p in proposals):
                continue
            box=max(proposals,key=lambda proposal:proposal[1][1])[0]
            if any(overlap(box,other)<.5 for other,_ in proposals):
                continue
            boxes=[list(map(float,box))]
        else:
            continue
        if len(boxes)!=1:
            continue
        x,y,r,b=boxes[0]
        cells=[k for k,l,t,u,z in cam['cells'] if l<=x*w<r*w<=u and t<=y*h<b*h<=z]
        if (cells==[key] and min(x,y,1-r,1-b)>.01 and min((r-x)*w,(b-y)*h)>=64):
            return i,boxes[0],key
    return None
