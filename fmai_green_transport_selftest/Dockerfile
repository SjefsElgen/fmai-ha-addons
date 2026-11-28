FROM alpine:3.24
RUN apk add --no-cache nodejs
WORKDIR /verification
COPY run.mjs .
CMD ["node", "run.mjs"]
