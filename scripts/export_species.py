"""Recreate the optional European bird classifier from the reviewed upstream weights."""
import hashlib
from pathlib import Path
import sys

import numpy as np
import onnx
from onnx import helper, numpy_helper
import torch
import torchvision

SOURCE = 'a984384cbdd41d47ec179b24b49b3a9f097cc71d120caea27c2cce15b0499287'
EXPECTED = '2c0188a940a87a5c0b81909b3c66593b276bd6d4334c65efaeeec6f76b5ec050'


def export(source, target):
    if hashlib.sha256(source.read_bytes()).hexdigest() != SOURCE:
        raise ValueError('unexpected upstream checkpoint')
    checkpoint = torch.load(source, map_location='cpu', weights_only=True)
    model = torchvision.models.regnet_y_1_6gf(num_classes=707)
    state = dict(zip(model.state_dict(), checkpoint['state'].values(), strict=True))
    model.load_state_dict(state, strict=True)
    model.eval()
    torch.set_num_threads(2)
    from io import BytesIO
    buf = BytesIO()
    torch.onnx.export(model, torch.zeros((1,3,256,256)), buf, input_names=['crop'],
                      output_names=['logits'], dynamo=False, opset_version=17)
    graph = onnx.load_model_from_string(buf.getvalue())
    casts = []
    for tensor in graph.graph.initializer:
        array = numpy_helper.to_array(tensor)
        if array.dtype == np.float32 and array.size > 32:
            name = tensor.name
            tensor.CopyFrom(numpy_helper.from_array(array.astype(np.float16),name+'_fp16'))
            casts.append(helper.make_node('Cast',[tensor.name],[name],to=onnx.TensorProto.FLOAT))
    for node in reversed(casts):
        graph.graph.node.insert(0,node)
    onnx.checker.check_model(graph)
    data = graph.SerializeToString()
    if hashlib.sha256(data).hexdigest() != EXPECTED:
        raise ValueError('non-reproducible artifact')
    with target.open('xb') as out:
        out.write(data)


if __name__ == '__main__':
    export(Path(sys.argv[1]),Path(sys.argv[2]))
