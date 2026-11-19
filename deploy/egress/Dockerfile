# The per-sandbox egress proxy (ADR 0010 §6, #114): Smokescreen (MIT) v0.1.0 as a
# library, configured for one sandbox (see main.go). Build from the repository root:
#   docker build -f deploy/egress/Dockerfile -t agent-builder-egress .
#
# The tests run as part of the build, and go.sum pins every module.

FROM golang:1.27.3-bookworm AS build
ENV CGO_ENABLED=0 GOFLAGS=-mod=readonly GOTOOLCHAIN=local
WORKDIR /src
COPY deploy/egress/go.mod deploy/egress/go.sum ./
RUN go mod download && go mod verify
COPY deploy/egress/*.go ./
RUN go vet ./... && go test ./... \
  && go build -trimpath -ldflags="-s -w -buildid=" -o /out/egress .

FROM scratch
LABEL org.opencontainers.image.title="agent-builder-egress" \
      org.opencontainers.image.description="A sandbox's allow-listing egress proxy (Smokescreen)" \
      org.opencontainers.image.licenses="Apache-2.0 AND MIT" \
      org.opencontainers.image.source="https://github.com/Sarathi-Inc/agent-builder"
COPY --from=build /out/egress /egress
USER 65532:65532
ENV TMPDIR=/tmp
EXPOSE 4750
ENTRYPOINT ["/egress"]
