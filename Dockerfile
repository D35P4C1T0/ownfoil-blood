# Build ./ownfoil on Debian 13 amd64 with blood --frozen build first.
FROM debian:trixie-slim
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl libssl3t64 \
    && rm -rf /var/lib/apt/lists/* \
    && install -d -m 0700 -o 10001 -g 10001 /app/config /app/data \
    && install -d -m 0755 /games
COPY --chmod=0755 ownfoil /usr/local/bin/ownfoil
COPY LICENSE /usr/share/doc/ownfoil/LICENSE
WORKDIR /app
USER 10001:10001
ENV OWNFOIL_DISCOVERY=false
EXPOSE 8465/tcp
HEALTHCHECK --interval=10s --timeout=3s --start-period=30s --retries=5 \
    CMD ["curl", "--fail", "--silent", "--max-time", "2", "http://127.0.0.1:8465/health"]
ENTRYPOINT ["/usr/local/bin/ownfoil"]
CMD ["--bind", "0.0.0.0:8465", "-l", "/games"]
