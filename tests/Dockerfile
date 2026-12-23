FROM debian:bookworm-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    binutils ca-certificates clang-16 curl gcc libxcb1-dev libxau-dev libxdmcp-dev \
    openssh-client openssh-server python3 xauth xfonts-base xterm xvfb \
    && rm -rf /var/lib/apt/lists/*

ARG TARGETARCH
ARG BLOOD_USE_QEMU=0
RUN if [ "$BLOOD_USE_QEMU" = 1 ]; then \
        test "$TARGETARCH" = amd64 \
        && apt-get update && apt-get install -y --no-install-recommends qemu-user \
        && rm -rf /var/lib/apt/lists/*; \
    fi
RUN case "$TARGETARCH" in \
        arm64) asset=arm64; checksum=248d179c4d42c238a05ab8508b5de2c9ee32782290532274e8056393e46d1e90 ;; \
        amd64) asset=x86_64; checksum=1ed9c1a22f26a5de04901a0cd2ac4e5dc86fc74dc1151231d30cc01f88a1b9c8 ;; \
        *) exit 1 ;; \
    esac \
    && curl -fsSL "https://github.com/anomalyco/blood/releases/download/v0.0.19/blood-0.0.19-linux-$asset.tar.gz" -o /tmp/blood.tar.gz \
    && printf '%s  %s\n' "$checksum" /tmp/blood.tar.gz | sha256sum -c - \
    && mkdir /opt/blood \
    && tar -xzf /tmp/blood.tar.gz -C /opt/blood \
    && rm /tmp/blood.tar.gz

ENV PATH=/opt/blood:$PATH BLOOD_CC=/work/tests/clang-static BLOOD_CPU=generic
WORKDIR /work
COPY main.blood package.blood x11.c ./
COPY tests/clang-static tests/guest-ssh.py ./tests/
RUN blood_run() { \
        if [ "$BLOOD_USE_QEMU" = 1 ]; then qemu-x86_64 -cpu max /opt/blood/blood "$@"; \
        else blood "$@"; fi; \
    }; \
    blood_run test && blood_run check && blood_run lint \
    && blood_run build -o /usr/local/bin/omsubsys-server-blood \
    && readelf -lW /usr/local/bin/omsubsys-server-blood > /tmp/program-headers \
    && ! grep -q 'INTERP' /tmp/program-headers \
    && readelf -dW /usr/local/bin/omsubsys-server-blood > /tmp/dynamic-section \
    && ! grep -q 'NEEDED' /tmp/dynamic-section
CMD ["timeout", "45s", "python3", "tests/guest-ssh.py"]
