"""One bounded second look at ambiguous objects in calibrated regions."""
from io import BytesIO


def regions(profile):
    slots={}
    for camera,cam in profile.items():
        if 'focus' not in cam:
            continue
        item=cam['focus']
        if (type(item)!=list or len(item)!=4 or type(item[0])!=str
                or any(type(n)!=int for n in item[1:])):
            raise ValueError('focus')
        key,slot,x,y=item
        areas=[cell[1:] for cell in cam['cells'] if cell[0]==key]
        w,h=cam['size']
        if (slot not in (0,1) or slot in slots or len(areas)!=1 or
                not (0<=x<=w-928 and 0<=y<=h-464)):
            raise ValueError('focus region')
        l,t,r,b=areas[0]
        if not (x<=(l+r)/2<x+928 and y<=(t+b)/2<y+464):
            raise ValueError('focus center')
        slots[slot]=(camera,x,y,(l/w,t/h,r/w,b/h))
    return slots


def candidate(boxes,zone,iou):
    # Never discard another object, confidently conflicting label or an
    # ambiguity elsewhere in the same view to manufacture a scene count.
    l,t,r,b=zone
    return bool(boxes) and all(l<=(z[0]+z[2])/2<r and t<=(z[1]+z[3])/2<b
        and max(p[1:3])>=.15 and p[3]<.1 and all(iou(z,u)>=.35 for u,_ in boxes)
        for z,p in boxes)


def reconcile(rough,fine,iou):
    if not fine:
        return None
    pos,p=max(fine,key=lambda pair:float(pair[1].max()))
    label=int(p.argmax())
    if label not in (1,2) or p[label]<.8:
        return None
    # All proposals must describe one localized animal of the same class.
    if any(int(q.argmax())!=label or q[label]<.65 or
           any(iou(z,u)<.45 for u,_ in fine) for z,q in fine):
        return None
    if any(iou(pos,z)<.35 or q[3]>=.1 or q[3-label]>.25 or q[3-label]>q[label]
           for z,q in rough):
        return None
    pos=[float(value) for value in pos]
    return dict(bird=[pos] if label==1 else [],squirrel=[pos] if label==2 else [])


def refine(profile,cameras,frames,sizes,rough,preds,reasons,run,iou):
    from packing import Tile
    from PIL import Image
    import numpy as np
    slots=regions(profile)
    parts=[]
    todo=set()
    for slot,(camera,x,y,zone) in slots.items():
        if camera not in cameras:
            continue
        i=cameras.index(camera)
        parts.append(Tile(i,(80,40+320*slot,480,240),(x,y,928,464),True))
        if reasons.get(i)=='class_or_box' and candidate(rough[i],zone,iou):
            todo.add(i)
    if not todo:
        return None
    batch=np.full((1,3,640,640),114/255,dtype=np.float32)
    for tile in parts:
        l,t,w,h=tile.dest
        x,y,a,b=tile.source
        with Image.open(BytesIO(frames[tile.view]),formats=['JPEG']) as im:
            crop=im.crop((x,y,x+a,y+b)).convert('RGB').resize((w,h),Image.Resampling.BILINEAR)
        batch[0,:,t:t+h,l:l+w]=np.asarray(crop,dtype='f').transpose(2,0,1)/255
    boxes,scores=run(batch)
    fine={i:[] for i in todo}
    for z,p in zip(boxes[0],scores[0],strict=True):
        if p[0]>=.65:
            continue
        x,y,r,b=z*640
        tile=next((a for a in parts if a.contains((x+r)/2,(y+b)/2)),None)
        if tile is None:
            return []
        if tile.view in todo:
            pos=tile.restore((x,y,r,b),sizes[tile.view])
            if not pos or pos[0]>=pos[2] or pos[1]>=pos[3]:
                return []
            fine[tile.view].append((pos,p))
    recovered=[]
    for i in sorted(todo):
        result=reconcile(rough[i],fine[i],iou)
        if result:
            preds[i]=result
            del reasons[i]
            recovered.append(cameras[i])
    return recovered
