"""One frame selected in presentation time relative to video end. Never an exposure clock."""
from io import BytesIO
import json
import os
from pathlib import Path
import resource
import sys
import time


def choose(raw, size, tail_ms, illumination=False, cells=None):
    import av
    with av.open(BytesIO(raw), format='mov', options={'enable_drefs':'0'}) as src:
        if len(src.streams.video) != 1:
            raise ValueError('stream count')
        stream = src.streams.video[0]
        if (stream.codec_context.name not in ('h264','hevc') or
                [stream.width, stream.height] != size or stream.start_time != 0 or
                not stream.duration or not stream.time_base or stream.frames > 600):
            raise ValueError('stream metadata')
        tick = stream.time_base * 1000
        duration = stream.duration * tick
        if illumination:
            tail_ms = min(tail_ms,duration)
        if not 0 < tail_ms <= duration <= 12000:
            raise ValueError('duration')
        stream.thread_count = 1
        target = duration - tail_ms
        seek=target
        if cells is not None:
            from selection import GRID,observe,complete
            trace,choices=[],{}
            # Seek the original target. Only reuse pre-roll already in this GOP.
            # Pulling the previous GOP for context can multiply CPU cost.
        src.seek(int(seek / tick), stream=stream, backward=True, any_frame=False)
        before = previous = key = None
        signal = []
        if illumination and duration < 2900:
            raise ValueError('short recording')
        for n, frame in enumerate(src.decode(stream)):
            if (n >= 600 or frame.pts is None or [frame.width,frame.height] != size
                    or frame.is_corrupt):
                raise ValueError('invalid frame')
            pos = frame.pts * tick
            if pos < 0 or pos >= duration or (previous is not None and pos <= previous):
                raise ValueError('invalid time')
            if frame.key_frame:
                key = pos
            previous = pos
            if illumination:
                if pos >= duration-3000:
                    # Only frame-relative time and four spatial averages leave this process.
                    if frame.format.name in ('yuv420p','yuvj420p'):
                        import numpy as np
                        plane = frame.planes[0]
                        y = np.ndarray((frame.height,frame.width), dtype=np.uint8,
                                       buffer=plane, strides=(plane.line_size,1))
                    else:
                        y = frame.to_ndarray(format='gray')
                    h,w = y.shape
                    means = [round(float(y[r*h//10:(r+4)*h//10:16,
                                          c*w//10:(c+4)*w//10:16].mean()),2)
                             for r in (1,5) for c in (1,5)]
                    signal.append([round(float(pos-duration),3),*means])
                continue
            if cells is not None:
                rel=round(float(pos-target),3)
                if rel < -500:
                    continue
                if key is None:
                    raise ValueError('incomplete coverage')
                observe(trace,frame,rel,cells)
                for slot in GRID:
                    if slot not in choices or abs(rel-slot)<abs(choices[slot][0]-slot):
                        choices[slot]=(rel,frame,round(float(pos),3))
                if complete(trace):
                    break
                continue
            if pos < target:
                before = (pos, frame)
                continue
            if key is None or (before is None and pos != target):
                raise ValueError('incomplete coverage')
            at, selected = min([(pos, frame)] + ([before] if before else []),
                               key=lambda item: abs(item[0]-target))
            output = BytesIO()
            selected.to_image().save(output, 'JPEG', quality=96)
            return output.getvalue(), dict(pts_ms=round(float(at),3),
                duration_ms=round(float(duration),3),keyframe=bool(selected.key_frame),
                residual_ms=round(float(at-target),3),decoded=n+1,exposure_ms=None)
        if cells is not None and choices and trace[0][0]<=0<=trace[-1][0]:
            return (trace,choices),dict(duration_ms=round(float(duration),3),
                                        decoded=n+1,exposure_ms=None)
        if illumination and len(signal)>=12 and signal[0][0]<=-2750 and signal[-1][0]>=-250:
            return None,dict(luma=signal,duration_ms=round(float(duration),3),exposure_ms=None)
        raise ValueError('missing target')


if __name__ == '__main__':
    os.nice(10)
    resource.setrlimit(resource.RLIMIT_CPU, (30,30))
    resource.setrlimit(resource.RLIMIT_FSIZE, (5000000,5000000))
    root = Path(sys.argv[1])
    profile = json.loads((root/'profile').read_bytes())
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    timings,groups = [],[]
    measure = (root/'illumination').exists()
    dynamic = not measure and all(v.get('dynamic') is True for v in profile.values())
    metadata = {}
    for i,k in enumerate(sorted(profile)):
        raw = (root/f'{i}.mp4').read_bytes()
        try:
            output, timing = choose(raw, profile[k]['size'], 3000 if measure else 500, measure,
                                    profile[k]['cells'] if dynamic else None)
            if dynamic:
                groups.append(output)
                output=None
        except (ValueError,OSError) as exc:
            if not measure:
                raise
            # Keep evidence of partial diagnostics without exposing input or
            # decoder error strings. Never feed these measurements to inference.
            reason = str(exc)
            allowed = {'stream count','stream metadata','duration','short recording',
                       'invalid frame','invalid time','missing target'}
            output = None
            timing = dict(error=reason if reason in allowed else 'decoder',exposure_ms=None)
        if output is not None:
            (root/f'{i}.jpg').write_bytes(output)
        timings.append(timing)
    if dynamic:
        from selection import select
        rows,errors,alignment=select(groups)
        metadata['alignment']=alignment
        for i,(_,frame,pts) in enumerate(rows):
            frame.to_image().save(root/f'{i}.jpg','JPEG',quality=96)
            timings[i].update(pts_ms=pts,keyframe=bool(frame.key_frame),
                              residual_ms=round(errors[i],3))
    print(json.dumps(dict(times=timings,**metadata,decode_cpu_ms=round(time.process_time()*1000),
                         decode_peak_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)))
