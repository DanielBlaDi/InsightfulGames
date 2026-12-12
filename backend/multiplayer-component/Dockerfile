FROM golang:1.24-alpine@sha256:8bee1901f1e530bfb4a7850aa7a479d17ae3a18beb6e09064ed54cfd245b7191 AS build

WORKDIR /src
COPY go.mod ./
RUN go mod download
COPY . .
RUN CGO_ENABLED=0 GOOS=linux go build -trimpath -ldflags="-s -w" -o /out/multiplayer ./cmd/multiplayer

FROM alpine:3.21@sha256:bc21487101ae47172509130ee1092cc273a831968d64b617776d1f69c81e42ab
RUN apk add --no-cache ca-certificates && addgroup -S -g 10001 app && adduser -S -u 10001 -G app app
COPY --from=build /out/multiplayer /usr/local/bin/multiplayer
USER 10001:10001
EXPOSE 8084
HEALTHCHECK --interval=15s --timeout=3s --retries=3 CMD ["/usr/local/bin/multiplayer", "-health"]
ENTRYPOINT ["/usr/local/bin/multiplayer"]