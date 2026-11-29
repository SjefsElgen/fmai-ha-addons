FROM alpine:3.24
RUN apk add --no-cache python3
WORKDIR /app
COPY serve.py package.sha256 ./
CMD ["python3", "serve.py"]
