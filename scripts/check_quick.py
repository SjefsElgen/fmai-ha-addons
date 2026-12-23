"""Verify the fast view uses the same weights with ONNX installed offline."""
from pathlib import Path
import sys
import numpy as np
import onnx
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'fmai_feeder'))
from quick import compact

raw = Path(sys.argv[1]).read_bytes()
model = onnx.load_from_string(raw)
shape = model.graph.input[0].type.tensor_type.shape.dim
shape[2].dim_value,shape[3].dim_value = 256,448
grid = model.graph.initializer[0]
grid.CopyFrom(onnx.numpy_helper.from_array(onnx.numpy_helper.to_array(grid)[:32,:56],'center'))
model.graph.node[622].attribute[0].t.raw_data = np.float32(1/56).tobytes()
onnx.checker.check_model(model)
if model.SerializeToString()!=compact(raw):
    raise ValueError('unexpected model change')
