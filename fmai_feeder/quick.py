"""One trigger image. No preview prediction is a scene count."""
from datetime import datetime, timezone
import hashlib
import json
import time
import capture
from detect import MODEL_SHA

QUICK_SHA = 'aafa8b9d0bafcd096a6b7b52fbd48a34d16c26b13afffe4ebf41df99ab3ee172'


def compact(raw):
    # Specialize only the pinned ONNX input shape, center grid and divisor.
    # Generated protobuf layout checked independently by scripts/check_quick.py.
    if hashlib.sha256(raw).hexdigest() != MODEL_SHA:
        raise ValueError('model')
    grid = 106574
    stride = 80*16
    data = bytearray(raw[:grid])
    for row in range(32):
        start = grid + row*stride
        data.extend(raw[start:start+56*16])
    data.extend(raw[grid+80*stride:])
    for offset, value in [(21,'fde7'),(105044,'254992'),(106552,'e001'),
                          (106555,'20'),(106557,'38'),(106572,'e001'),
                          (37355069,'02'),(37355073,'c003')]:
        data[offset:offset+len(value)//2] = bytes.fromhex(value)
    if hashlib.sha256(data).hexdigest() != QUICK_SHA:
        raise ValueError('shape')
    return bytes(data)


def predict(folder):
    import io
    import numpy as np
    import onnxruntime as ort
    from PIL import Image
    from detect import classify, infer
    with Image.open(io.BytesIO((folder/'trigger.jpg').read_bytes()),formats=['JPEG']) as im:
        if list(im.size)!=json.loads((folder/'trigger.size').read_bytes()) or im.width*im.height>12000000:
            raise ValueError('source')
        im.draft('RGB',(448,256))
        pixels = im.convert('RGB').resize((448,256),Image.Resampling.BILINEAR)
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 2
    opts.inter_op_num_threads = 1
    opts.enable_cpu_mem_arena = opts.enable_mem_pattern = False
    opts.add_session_config_entry('session.intra_op.allow_spinning','0')
    engine = ort.InferenceSession(compact((folder/'model').read_bytes()),opts,
                                  providers=['CPUExecutionProvider'])
    batch = np.asarray(pixels,dtype=np.float32).transpose(2,0,1)[None]/255
    boxes,scores = infer(engine,batch)
    # The head divides both axes by 56. Restore y to full image coordinates.
    boxes[:,:,1::2] *= 56/32
    pred = classify(boxes[0],scores[0],(0,0,640,640))
    return dict(pred=pred if pred and any(pred.values()) else None)


def snapshot(folder, args, origin, execute, live):
    profile,options,stamp,limits,control = args
    cap = min(2000000,limits[origin]//2)
    start = time.monotonic()
    first = dict(camera=origin,source='live' if live else 'archive',state='uncertain',
                 pred=None,verified=False,bytes=0,model=QUICK_SHA)
    try:
        camera = capture.sources(profile,options)[origin]
        at = None if live else datetime.fromtimestamp(stamp/1000,timezone.utc).isoformat(
            timespec='milliseconds').replace('+00:00','Z')
        if cap<1:
            return first
        frame = capture.get_frame(options['entry'],camera,at,cap,start+5)
        # Even an incomplete read consumes the reserved allowance.
        limits[origin] -= frame.get('bytes',cap)
        if 'data' not in frame:
            first['error']='source'
            return first
        first.update(bytes=frame['bytes'],sha256=frame['sha256'],
                     requested_ms=frame['requested_ms'],received_ms=frame['received_ms'])
        (folder/'trigger.jpg').write_bytes(frame['data'])
        (folder/'trigger.size').write_text(json.dumps(profile[origin]['size']))
        out = execute(folder, quick=True)
        if 'error' in out:
            first['error']='runtime'
        else:
            first.update(pred=out['pred'],state='positive' if out['pred'] else 'uncertain',
                         cpu_ms=out['cpu_ms'],peak_kib=out['peak_kib'])
        return first
    finally:
        first['elapsed_ms']=round(1000*(time.monotonic()-start))
        for name in ('trigger.jpg','trigger.size'):
            (folder/name).unlink(missing_ok=True)
