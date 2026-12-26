FROM debian:bookworm-slim

# The Blood bridge the server is tested with.
ARG BRIDGE_REV=3e7ce776d6a810dc1f17b3c541b2441172f4641f
RUN apt-get update && apt-get install -y --no-install-recommends \
    binutils ca-certificates clang-16 curl gcc \
    dbus libglib2.0-bin openbox openssh-client openssh-server python3 xauth xfonts-base xterm xvfb \
    && rm -rf /var/lib/apt/lists/*

ARG TARGETARCH
ARG BLOOD_USE_QEMU=0
RUN if [ "$BLOOD_USE_QEMU" = 1 ]; then \
        test "$TARGETARCH" = amd64 \
        && apt-get update && apt-get install -y --no-install-recommends qemu-user \
        && rm -rf /var/lib/apt/lists/*; \
    fi
RUN case "$TARGETARCH" in \
        arm64) asset=arm64; checksum=d91624e00ac7560d213b17b6e0e44bd147710971a15a4fbd6985bf6efb506d7e ;; \
        amd64) asset=x86_64; checksum=22bc7b4896607dfc0d69dab91db54416b94367b81646e77d12054f682866ec9a ;; \
        *) exit 1 ;; \
    esac \
    && curl -fsSL "https://github.com/anomalyco/blood/releases/download/v0.0.23/blood-0.0.23-linux-$asset.tar.gz" -o /tmp/blood.tar.gz \
    && printf '%s  %s\n' "$checksum" /tmp/blood.tar.gz | sha256sum -c - \
    && mkdir /opt/blood \
    && tar -xzf /tmp/blood.tar.gz -C /opt/blood \
    && rm /tmp/blood.tar.gz

ENV PATH=/opt/blood:$PATH BLOOD_CC=/work/tests/clang-static BLOOD_CPU=generic
WORKDIR /work
COPY tests/clang-static ./tests/
RUN mkdir /tmp/bridge \
    && curl -fsSL "https://github.com/omsubsys/x11-bridge/archive/$BRIDGE_REV.tar.gz" | tar -xz --strip-components 1 -C /tmp/bridge \
    && cd /tmp/bridge/blood/agent \
    && if [ "$BLOOD_USE_QEMU" = 1 ]; then qemu-x86_64 -cpu max /opt/blood/blood build agent.main -o /opt/x11-bridge-agent; \
        else blood build agent.main -o /opt/x11-bridge-agent; fi \
    && rm -rf /tmp/bridge
COPY *.blood ./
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
COPY tests/bridge-gate.py tests/guest-ssh.py ./tests/
CMD ["timeout", "120s", "python3", "tests/guest-ssh.py"]
