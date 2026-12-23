# Blood guest control

The first [Blood rewrite issue](https://linear.app/omsubsys/issue/OMS-41) implements the v1 `hello` and `snapshot` responses. `omsubsys-server-blood connect` uses the SSH login's local `DISPLAY` and `XAUTHORITY`. It advertises `snapshot` and keeps handles stable within one connection. Each connection starts a fresh generation. The Rust server still provides the per-user daemon and bridge operations.

From this directory, build and test with Docker. Use `linux/amd64` for x86-64.

```sh
docker build --platform linux/arm64 -f tests/Dockerfile -t omsubsys-blood-control .
docker run --rm --network none omsubsys-blood-control
```

If Docker Desktop runs the x86-64 compiler through Rosetta and reports `bss_size overflow`, add `--build-arg BLOOD_USE_QEMU=1` to the x86-64 build.

The image pins Blood 0.0.19, runs its tests and checks the executable for dynamic dependencies. The SSH fixture starts an unprivileged account and authenticated Xvfb, then checks negotiation, window inventory, request framing and display access.
