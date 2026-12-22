"""One frame selected in presentation time relative to video end. Never an exposure clock."""
from io import BytesIO
import json
import os
from pathlib import Path
import resource
import sys
import time


def choose(raw, size, tail_ms):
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
        if not tail_ms < duration <= 12000:
            raise ValueError('duration')
        stream.thread_count = 1
        target = duration - tail_ms
        src.seek(int(target / tick), stream=stream, backward=True, any_frame=False)
        before = previous = key = None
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
        raise ValueError('missing target')


if __name__ == '__main__':
    os.nice(10)
    resource.setrlimit(resource.RLIMIT_CPU, (30,30))
    resource.setrlimit(resource.RLIMIT_FSIZE, (5000000,5000000))
    root = Path(sys.argv[1])
    profile = json.loads((root/'profile').read_bytes())
    timings = []
    for i,k in enumerate(sorted(profile)):
        raw = (root/f'{i}.mp4').read_bytes()
        output, timing = choose(raw, profile[k]['size'], 500)
        (root/f'{i}.jpg').write_bytes(output)
        timings.append(timing)
    print(json.dumps(dict(times=timings,decode_cpu_ms=round(time.process_time()*1000),
                         decode_peak_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)))
