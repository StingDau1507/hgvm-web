# Cổng đường hầm HGVM (build: go build trong golang:1.26 -> bin/hgvm-gate)
FROM alpine:3.22
RUN apk add --no-cache ca-certificates tzdata
COPY bin/hgvm-gate /usr/local/bin/hgvm-gate
USER 1000:1000
ENTRYPOINT ["/usr/local/bin/hgvm-gate"]
