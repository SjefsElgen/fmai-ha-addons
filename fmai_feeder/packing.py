"""Two complete 16:9 views per tensor, with optional detail tiles in the gutter."""
from dataclasses import dataclass
from io import BytesIO


@dataclass(frozen=True)
class Tile:
    view: int
    dest: tuple
    source: tuple
    detail: bool = False

    def contains(self,x,y):
        l,t,w,h = self.dest
        return l<=x<l+w and t<=y<t+h

    def restore(self,box,size):
        l,t,w,h = self.dest
        u,v,a,b = self.source
        iw,ih = size
        x,y,r,s = box
        if self.detail and (x<=l or y<=t or r>=l+w or s>=t+h):
            return None
        return [(u+max(0,x-l)*a/w)/iw,(v+max(0,y-t)*b/h)/ih,
                (u+min(w,r-l)*a/w)/iw,(v+min(h,s-t)*b/h)/ih]


def paired_views(cameras,sizes,profile):
    # Preserve the full model input unless the pair has a calibrated detail view.
    if len(cameras)!=4 or any(w*9!=h*16 for w,h in sizes):
        return set()
    return {i for i in (0,2) if profile.get(cameras[i],{}).get('detail')}


def pack(cameras,frames,profile):
    import numpy as np
    from PIL import Image
    sizes = []
    for data in frames:
        with Image.open(BytesIO(data),formats=['JPEG']) as im:
            w,h = im.size
            if min(w,h)<720 or max(w,h)<1280 or w*h>12000000:
                raise ValueError('dimensions')
            sizes.append([w,h])
    pairs = paired_views(cameras,sizes,profile)
    tiles = [[] for _ in range(len(frames)-len(pairs))]
    batch = np.full((len(tiles),3,640,640),114/255,dtype=np.float32)
    for i,(data,(w,h)) in enumerate(zip(frames,sizes,strict=True)):
        index = i-sum(first<i for first in pairs)
        paired = i-i%2 in pairs
        if paired:
            rect = (0,i%2*320,544,306)
        else:
            scale = 640/max(w,h)
            nw,nh = round(w*scale),round(h*scale)
            rect = ((640-nw)//2,(640-nh)//2,nw,nh)
        parts = [Tile(i,rect,(0,0,w,h))]
        camera = profile.get(cameras[i],{})
        if camera and camera['size']!=[w,h]:
            raise ValueError('scene mismatch')
        if paired:
            for j,crop in enumerate(camera.get('detail',[])):
                if j>=6 or i%2 or len(crop)!=4 or any(type(k)!=int for k in crop):
                    raise ValueError('bad detail layout')
                x,y,a,b = crop
                if a!=b or not (0<=x<x+a<=w and 0<=y<y+b<=h):
                    raise ValueError('bad detail region')
                parts.append(Tile(i,(552,(32,224,416,544,128,320)[j],88,88),tuple(crop),True))
        with Image.open(BytesIO(data),formats=['JPEG']) as im:
            rgb = im.convert('RGB')
            for tile in parts:
                l,t,nw,nh = tile.dest
                x,y,a,b = tile.source
                thumb = rgb.resize((nw,nh),Image.Resampling.BILINEAR,box=(x,y,x+a,y+b)) if not tile.detail else rgb.crop((x,y,x+a,y+b)).resize((nw,nh),Image.Resampling.BILINEAR)
                batch[index,:,t:t+nh,l:l+nw] = np.asarray(thumb,dtype=np.float32).transpose(2,0,1)/255
            del rgb
        tiles[index].extend(parts)
    return batch,tiles,sizes


def agrees(coarse, detail, iou):
    """Allow only one clear fine animal over an ambiguous background duplicate."""
    label=int(detail.argmax())
    if label==int(coarse.argmax()) and coarse.max()>=.65 and sorted(coarse)[-1]-sorted(coarse)[-2]>=.2:
        return True
    return (label in (1,2) and (detail[label]>=.90 and iou>=.50 or detail[label]>=.98 and iou>=.40) and
            coarse[label]>=.35 and coarse[0]+coarse[label]>=.98 and
            max(coarse[j] for j in (1,2,3) if j!=label)<=.02)


def unpack(tiles,sizes,boxes,scores,classify,overlap,reasons=None,rough=None):
    import numpy as np
    groups = [[] for _ in sizes]
    uncertain = set()
    def reject(view, reason):
        uncertain.add(view)
        if reasons is not None:
            reasons.setdefault(view,reason)
    for parts,bs,ps in zip(tiles,boxes,scores,strict=True):
        for box,p in zip(bs,ps,strict=True):
            if p[0]>=.65:
                continue
            x,y,r,b = box*640
            tile = next((z for z in parts if z.contains((x+r)/2,(y+b)/2)),None)
            if not tile:
                for z in parts:
                    reject(z.view,'padding')
                continue
            l,t,w,h = tile.dest
            if any(z!=tile and x<z.dest[0]+z.dest[2] and r>z.dest[0] and
                   y<z.dest[1]+z.dest[3] and b>z.dest[1] for z in parts):
                reject(tile.view,'cross_tile')
                continue
            pos = tile.restore((x,y,r,b),sizes[tile.view])
            if pos is None:
                reject(tile.view,'clipped_detail')
                continue
            groups[tile.view].append((tile.detail,pos,p))
    answers = []
    for i,group in enumerate(groups):
        # Replace only an unambiguous coarse duplicate of the same class.
        fine = [(pos,p) for detail,pos,p in group if detail]
        keep = list(fine)
        matched = set()
        for detail,pos,p in group:
            if detail:
                continue
            hits = [j for j,(z,q) in enumerate(fine) if overlap(z,pos)>=.35]
            if not hits:
                keep.append((pos,p))
            elif (len(hits)!=1 or hits[0] in matched or not agrees(
                    p,fine[hits[0]][1],overlap(pos,fine[hits[0]][0]))):
                reject(i,'duplicate_conflict')
            else:
                matched.add(hits[0])
        if rough is not None:
            rough[i]=keep
        answers.append(None if i in uncertain else classify(
            [np.asarray(z) for z,p in keep],[p for z,p in keep],(0,0,640,640)))
        if answers[-1] is None and i not in uncertain:
            reject(i,'class_or_box')
    return answers


def preview(views,profile,abstentions=None):
    """Single-perch preview only. No evidence of common exposure in the HA JPEG API."""
    if len(views)!=4 or len({v['camera'] for v in views} & profile.keys())!=4:
        return None
    support = {}
    unanswered = []
    for v in views:
        camera = v['camera']
        w,h = v['dimensions']
        if profile[camera]['size']!=[w,h]:
            return None
        if v['pred'] is None:
            if (abstentions or {}).get(camera)!='class_or_box':
                return None
            unanswered.append(camera)
            continue
        if set(v['pred'])!={'bird','squirrel'}:
            return None
        for label,boxes in v['pred'].items():
            for x,y,r,b in boxes:
                keys = [key for key,l,t,u,z in profile[camera]['cells']
                        if 0<=l<=x*w<r*w<=u<=w and 0<=t<=y*h<b*h<=z<=h]
                if len(keys)!=1 or not keys[0]:
                    return None
                entry = support.setdefault(keys[0],dict(label=label,cameras=[]))
                if camera in entry['cameras'] or entry['label']!=label:
                    return None
                entry['cameras'].append(camera)
    totals={k:sum(e['label']==k for e in support.values()) for k in ['bird','squirrel']}
    if unanswered:
        if not support:
            return None
        return dict(estimate={k:v or None for k,v in totals.items()},partial=True,
                    unanswered=unanswered,support=support,verified=False)
    return dict(estimate=totals,support=support,verified=False)


def validate_profile(profile):
    import re
    if type(profile) is not dict or not profile:
        raise ValueError('profile')
    if any(type(c) is not dict or type(c.get('dynamic',False)) is not bool for c in profile.values()):
        raise ValueError('dynamic')
    if len({c.get('dynamic',False) for c in profile.values()})!=1:
        raise ValueError('mixed timing')
    for key,cam in profile.items():
        if not re.fullmatch(r'K[1-9][0-9]*',key) or not isinstance(cam,dict):
            raise ValueError('camera')
        size = cam.get('size')
        if type(size)!=list or len(size)!=2 or not all(type(n)==int and n>0 for n in size):
            raise ValueError('size')
        w,h = size
        if 'search' in cam:
            area=cam['search']
            if (type(area)!=list or len(area)!=2 or any(type(k)!=int for k in area)
                    or not (0<=area[0]<=w-640 and 0<=area[1]<=h-640)):
                raise ValueError('search')
        cells,detail = cam.get('cells'),cam.get('detail',[])
        if type(cells)!=list or type(detail)!=list or len(detail)>6:
            raise ValueError('regions')
        if cam.get('dynamic') and (len(cells)>12 or w*h>5000000 or
                len({c[0] for c in cells if isinstance(c,list) and c and type(c[0]) is str})!=len(cells)):
            raise ValueError('dynamic cells')
        for cell in cells:
            if (type(cell)!=list or len(cell)!=5 or type(cell[0])!=str
                    or not re.fullmatch(r'[a-zA-Z0-9_-]{1,48}',cell[0])
                    or any(type(n)!=int for n in cell[1:])):
                raise ValueError('cell')
            _,x,y,r,b = cell
            if not (0<=x<r<=w and 0<=y<b<=h):
                raise ValueError('cell bounds')
        if 'front' in cam and sum(cell[0]==cam['front'] for cell in cells)!=1:
            raise ValueError('front')
        for crop in detail:
            if type(crop)!=list or len(crop)!=4 or any(type(n)!=int for n in crop):
                raise ValueError('crop')
            x,y,a,b = crop
            if a!=b or not (0<=x<x+a<=w and 0<=y<y+b<=h):
                raise ValueError('crop bounds')
    from focus import regions
    regions(profile)
