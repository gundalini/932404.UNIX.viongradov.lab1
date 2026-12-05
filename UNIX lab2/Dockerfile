FROM alpine:3.20
RUN apk add --no-cache flock
COPY worker.sh /usr/local/bin/worker.sh
RUN chmod 755 /usr/local/bin/worker.sh
VOLUME ["/data"]
ENTRYPOINT ["/usr/local/bin/worker.sh"]
