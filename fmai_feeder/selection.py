"""Bounded media-time alignment inside a single four-camera decode."""
from statistics import median

GRID = tuple(range(-200,201,50))


def observe(track, frame, relative, cells):
    import numpy as np
    if frame.format.name in ('yuv420p','yuvj420p'):
        plane=frame.planes[0]
        y=np.ndarray((frame.height,frame.width),dtype=np.uint8,buffer=plane,
                     strides=(plane.line_size,1))
    else:
        y=frame.to_ndarray(format='gray')
    global_level=float(y[::32,::32].mean())
    features={}
    for name,l,t,r,b in cells:
        crop=y[t:b:max(1,(b-t)//40),l:r:max(1,(r-l)//40)].astype('float32')
        if min(crop.shape)<3:
            continue
        sharp=float(np.abs(np.diff(crop,axis=1)).mean())
        features[name]=(crop,sharp)
    track.append((relative,global_level,features))


def complete(track):
    """Stop once all candidate times and the settling evidence are covered."""
    if track[-1][0] < GRID[-1]:
        return False
    if track[-1][0] >= 350 or track[0][0] > -220:
        return True
    # Late movement needs the full observation window. Keep looking if any
    # region changed appreciably, even if the transition is not yet usable.
    import numpy as np
    return all(float(np.abs(row[2][name][0]-base).mean()) < 7
               for name,(base,_) in track[0][2].items() for row in track[1:])


def same_side(changes, rows):
    """Prevent matching a landing in one view to the previous empty perch."""
    seen = {}
    for marks, (position, _, _) in zip(changes, rows, strict=True):
        for key, (before, after) in marks.items():
            if before < position < after:
                return False
            arrived = position >= after
            if seen.setdefault(key, arrived) != arrived:
                return False
    return True


def edges(track):
    import numpy as np
    if (len(track)<5 or track[0][0]>-220 or track[-1][0]<200 or
            any(not 0<b[0]-a[0]<=250 for a,b in zip(track,track[1:])) or
            max(p[1] for p in track)-min(p[1] for p in track)>10):
        return {}
    found={}
    for k,(base,_) in track[0][2].items():
        values=[float(np.abs(row[2][k][0]-base).mean()) for row in track]
        # A slow stream may supply only five frames. Require time on
        # both plateaus, not a frame count that depends on camera FPS.
        level=median(values[-3:]) if len(values)>=7 else min(values[-2:])
        if level<12:
            continue
        # Use the strongest sustained rise, not the first glimpse of a
        # wing. Reject competing transitions and large global light changes.
        jumps=[(values[i]-values[i-1],i) for i in range(2,len(values)-1)
               if track[-1][0]-track[i][0]>=120 and track[i-1][0]-track[0][0]>=40
               and values[i]>=max(10,.65*level)
               and min(values[i:])>=max(7,.55*level)]
        if not jumps:
            continue
        rise,i=max(jumps)
        if (rise>=max(4,.2*level) and max(values[:i])<.7*level
                and all(v<.75*rise for v,j in jumps if abs(i-j)>1)):
            found[k]=(track[i-1][0],track[i][0])
    return found


def adjustments(landmarks):
    # One common physical perch. Never combine different movements.
    shared=[k for k in set().union(*landmarks) if sum(k in x for x in landmarks)>=2]
    if len(shared)!=1 or any(len(x)>1 for x in landmarks):
        return [0]*len(landmarks),False
    k=shared[0]
    centers=[sum(x[k])/2 for x in landmarks if k in x]
    if max(centers)-min(centers)>300:
        return [0]*len(landmarks),False
    mid=median(centers)
    shifts=[round(sum(x[k])/2-mid) if k in x else 0 for x in landmarks]
    if any(abs(d)>200 for d in shifts):
        return [0]*len(landmarks),False
    return shifts,True


def select(groups):
    tracks=[g[0] for g in groups]
    changes=[edges(t) for t in tracks]
    # Ignore a secondary region seen in just one view only when a
    # unique shared landmark can be identified in at least three views.
    common=[k for k in set().union(*changes) if sum(k in row for row in changes)>=2]
    if len(common)==1 and sum(common[0] in row for row in changes)>=3:
        changes=[{k:v for k,v in row.items() if k==common[0]} for row in changes]
    shifts,linked=adjustments(changes)
    options=[]
    for phase in (-100,0,100):
        targets=[phase+s for s in shifts]
        if any(abs(t)>200 for t in targets):
            continue
        rows=[min(g[1].values(),key=lambda f:abs(f[0]-t)) for g,t in zip(groups,targets)]
        if linked and not same_side(changes,rows):
            continue
        errors=[row[0]-t for row,t in zip(rows,targets)]
        if max(map(abs,errors))>125 or max(errors)-min(errors)>250:
            continue
        # A shared phase can favor a settled, sharp image. No classifier retries.
        gain=0
        for trace,row in zip(tracks,rows):
            center=min(trace,key=lambda p:abs(p[0]))[2]
            current=min(trace,key=lambda p:abs(p[0]-row[0]))[2]
            for k,(_,base) in center.items():
                gain+=max(-.25,min(.25,(current[k][1]-base)/max(5,base)))
        score=gain-.001*abs(phase)-.0005*sum(map(abs,errors))
        options.append((score,-abs(phase),phase,rows,errors))
    if not options:
        raise ValueError('missing target')
    _,_,phase,rows,errors=max(options,key=lambda x:x[:3])
    alignment=dict(phase_ms=phase,shared_motion=linked,adjustments_ms=shifts)
    if linked:
        key=next(k for k in set().union(*changes) if sum(k in row for row in changes)>=2)
        alignment['transition_ms']=[list(row[key]) if key in row else None for row in changes]
    return rows,errors,alignment
