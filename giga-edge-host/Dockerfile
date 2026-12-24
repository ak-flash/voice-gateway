# giga-edge-host (stand-in IPC server by default).
# For the real SDK build see docs/gigaedge-build.md and giga-edge-host/README.md.
FROM ubuntu:24.04 AS build
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential cmake ca-certificates && rm -rf /var/lib/apt/lists/*
WORKDIR /src
COPY CMakeLists.txt ./
COPY src ./src
RUN cmake -S . -B build -DCMAKE_BUILD_TYPE=Release && cmake --build build -j"$(nproc)"

FROM ubuntu:24.04
RUN apt-get update && apt-get install -y --no-install-recommends libstdc++6 && rm -rf /var/lib/apt/lists/*
COPY --from=build /src/build/giga-edge-host /usr/local/bin/giga-edge-host
RUN mkdir -p /run/voice-gateway
ENTRYPOINT ["/usr/local/bin/giga-edge-host"]
CMD ["--socket", "/run/voice-gateway/gigaedge.sock"]
