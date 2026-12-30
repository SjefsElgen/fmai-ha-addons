FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2
WORKDIR /opt/feeder
ENV OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.lock .
RUN python -m pip install --disable-pip-version-check --only-binary=:all: --no-cache-dir --require-hashes -r requirements.lock && python -c 'import onnxruntime,numpy,PIL.Image'
COPY start.py storage.py server.py quick.py focus.py capture.py selection.py species.py clip.py detect.py packing.py index.html ./
RUN chmod 0444 start.py storage.py server.py quick.py focus.py capture.py selection.py species.py clip.py detect.py packing.py index.html
CMD ["python","-I","-B","start.py"]
