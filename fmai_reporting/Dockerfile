FROM python:3.13.9-alpine3.22
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --require-hashes --only-binary=:all: -r requirements.txt
COPY traffic.py plugs.py reporting.py run.py ./
CMD ["python", "-u", "run.py"]
