# Multi-stage сборка giga-edge-host с реальным GigaEdge SDK.
# Для разработки без Docker/SDK используйте сборку без -DGIGAEDGE_USE_SDK=ON (stand-in).
# Модели в образ не входят: смонтируйте их в /models (read-only), предварительно
# применив scripts/apply_overlay.py на хосте (создаёт config.yaml/runtime.yaml).
ARG GIGAEDGE_SDK_COMMIT=2b6ffad3c4f07be7a1447f267c1e12009698c6eb

FROM ubuntu:24.04 AS sdk
ARG GIGAEDGE_SDK_COMMIT
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential cmake git ca-certificates curl unzip xz-utils \
    python3 perl pkg-config \
    && rm -rf /var/lib/apt/lists/*
RUN git clone https://github.com/salute-developers/giga-edge-sdk.git /opt/giga-edge-sdk \
    && cd /opt/giga-edge-sdk \
    && git checkout "${GIGAEDGE_SDK_COMMIT}"
# Исправление отсутствующего include в TTS-модуле (актуально для GCC 13+).
RUN sed -i '1i #include <algorithm>' \
    /opt/giga-edge-sdk/giga_edge/modules/tts/src/interpreter/backends/vits/text/latin.cpp
RUN cd /opt/giga-edge-sdk \
    && tools/scripts/build_giga_edge.sh --target-os linux_x86_64 \
       --preset offline_assistant --skip-tests

FROM sdk AS host
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends cmake pkg-config \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /src/giga-edge-host
COPY CMakeLists.txt ./
COPY src ./src
RUN cmake -S . -B build -DCMAKE_BUILD_TYPE=Release \
      -DGIGAEDGE_USE_SDK=ON \
      -DGIGAEDGE_SDK_DIR=/opt/giga-edge-sdk \
      -DCMAKE_POLICY_VERSION_MINIMUM=3.5 \
    && cmake --build build -j"$(nproc)"

FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates libstdc++6 libgcc-s1 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=host /src/giga-edge-host/build/giga-edge-host /usr/local/bin/giga-edge-host
RUN mkdir -p /run/voice-gateway
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
  CMD test -S /run/voice-gateway/gigaedge.sock || exit 1
ENTRYPOINT ["/usr/local/bin/giga-edge-host"]
CMD ["--sdk", "--models", "/models", "--socket", "/run/voice-gateway/gigaedge.sock"]
