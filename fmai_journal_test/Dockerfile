FROM alpine:3.24
RUN apk add --no-cache nodejs
WORKDIR /verification
COPY . /verification
CMD ["node", "run.mjs"]
